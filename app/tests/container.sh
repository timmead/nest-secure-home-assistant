#!/usr/bin/env bash
# End-to-end test of the app image: s6 services, controller, ingress rules,
# manual provisioning, three roles with dropped privileges, tunnel ULAs,
# restart persistence, and crash handling.
# Needs Docker with NET_ADMIN and /dev/net/tun. Usage: container.sh <image>
set -euo pipefail
IMAGE="${1:?usage: container.sh <image>}"
NAME=sac-ct
NET=sac-ct-net
APP_IP=172.30.33.10
DATA="$(mktemp -d)"
chmod 0755 "$DATA"  # a Supervisor-created /data, not mktemp's 0700
cleanup() {
  docker rm -f "$NAME" >/dev/null 2>&1 || true
  docker network rm "$NET" >/dev/null 2>&1 || true
  docker run --rm -v "$DATA:/d" --entrypoint /bin/rm "$IMAGE" -rf /d/nest-guard-controller >/dev/null 2>&1 || true
  rm -rf "$DATA"
}
trap cleanup EXIT
fail() { echo "FAIL: $*"; docker logs "$NAME" 2>&1 | tail -n 60 || true; exit 1; }

echo '{"advertise_host": "127.0.0.1", "log_level": "debug"}' > "$DATA/options.json"
docker network create --subnet 172.30.32.0/23 "$NET" >/dev/null

start_app() {
  docker run -d --name "$NAME" --network "$NET" --ip "$APP_IP" \
    --cap-add NET_ADMIN --device /dev/net/tun -v "$DATA:/data" \
    -p 127.0.0.1:11095:11098/tcp -p 127.0.0.1:11095:11098/udp \
    -p 127.0.0.1:11096:11095/tcp -p 127.0.0.1:11096:11095/udp \
    -p 127.0.0.1:11097:11097/tcp -p 127.0.0.1:11097:11097/udp \
    "$IMAGE" >/dev/null
}

# Run Python as a client container at a given IP on the app's network.
# 172.30.32.2 is the Supervisor's ingress proxy address.
py_at() {
  local ip="$1"; shift
  docker run --rm --network "$NET" --ip "$ip" --entrypoint /usr/bin/python3 "$IMAGE" -c "
import json, sys, urllib.request, urllib.error
def call(method, path, body=None, token=None, port=8099):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(f'http://$APP_IP:{port}{path}', data=data, method=method)
    if data is not None: req.add_header('Content-Type', 'application/json')
    if token: req.add_header('Authorization', 'Bearer ' + token)
    try:
        with urllib.request.urlopen(req, timeout=10) as r: return r.status, r.read().decode()
    except urllib.error.HTTPError as e: return e.code, e.read().decode()
$1"
}
ingress() { py_at 172.30.32.2 "$1"; }
outsider() { py_at 172.30.33.20 "$1"; }

# Read a field of /proc/<pid>/status for the process whose argv contains $1.
proc_field() {
  docker exec "$NAME" /usr/bin/python3 -c "
import os, sys
needle, field = sys.argv[1], sys.argv[2]
for pid in filter(str.isdigit, os.listdir('/proc')):
    if int(pid) == os.getpid(): continue  # do not match this script's own argv
    try: argv = open(f'/proc/{pid}/cmdline', 'rb').read().split(b'\0')
    except OSError: continue
    n = needle.encode()
    if any(a == n or a.endswith(b'/' + n) for a in argv) and not argv[0].endswith((b'setpriv', b's6-supervise')):
        for line in open(f'/proc/{pid}/status'):
            if line.startswith(field + ':'): print(line.split(':', 1)[1].strip()); sys.exit(0)
sys.exit(1)" "$1" "$2"
}

wait_state() {  # wait_state <STATE> <seconds>
  local want="$1" deadline=$((SECONDS + $2)) got=""
  while (( SECONDS < deadline )); do
    got="$(ingress "s, b = call('GET', '/controller/v1/state'); print(json.loads(b)['state'] if s == 200 else s)" 2>/dev/null || true)"
    [[ "$got" == "$want" ]] && return 0
    sleep 2
  done
  fail "state is '$got', expected $want"
}

wait_ready() {  # all three roles logged ready since $1 (docker logs --since)
  local since="$1" deadline=$((SECONDS + 90)) logs
  while (( SECONDS < deadline )); do
    logs="$(docker logs --since "$since" "$NAME" 2>&1)"
    if grep -q "Owner v2 directory ready" <<<"$logs" && grep -q "Owner v2 pairing ready" <<<"$logs" \
       && grep -q "Owner v2 gateway ready" <<<"$logs"; then return 0; fi
    sleep 2
  done
  fail "roles did not all log ready"
}

start_app
wait_state UNPROVISIONED 90
echo "ok: UNPROVISIONED"

[[ "$(outsider "print(call('GET', '/')[0])")" == 403 ]] || fail "page reachable outside ingress"
[[ "$(outsider "print(call('GET', '/controller/v1/state')[0])")" == 401 ]] || fail "state readable without token"
[[ "$(outsider "print(call('POST', '/controller/v2/commands/setup/provision', {'guard_node_id': '1', 'fabric_id': '1'})[0])")" == 401 ]] \
  || fail "provision allowed without ingress or token"
[[ "$(outsider "print(call('GET', '/controller/v2/events')[0])")" == 401 ]] || fail "events readable without token"
token="$(docker exec "$NAME" cat /data/nest-guard-controller/owner-service-v2/accounts/api-token)"
[[ "$(outsider "print(call('GET', '/controller/v1/state', token='$token')[0])")" == 200 ]] || fail "token rejected"
[[ "$(outsider "s, b = call('POST', '/controller/v2/commands/setup/get', {}, token='$token'); print(s, json.loads(b)['result']['setup']['step'])")" == "200 provision" ]] \
  || fail "setup/get with the token"
[[ "$(outsider "s, b = call('GET', '/api/v1/health', port=8420); print(s, json.loads(b)['ok'])")" == "200 True" ]] \
  || fail "API health"
[[ "$(outsider "print(call('GET', '/ghome/oauth/authorize', port=8420)[0])")" == 404 ]] || fail "ghome route open"
if proc_field owner-service-v2 Uid >/dev/null; then fail "a role is running before provisioning"; fi
echo "ok: access rules, API health, no roles yet"

since="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
out="$(ingress "s, b = call('POST', '/controller/v2/commands/setup/provision', {'guard_node_id': '18b430000000a001', 'fabric_id': '0011223344556677'}); print(s, json.loads(b)['result']['setup']['state'])")"
[[ "$out" == "200 PROVISIONED" ]] || fail "provision returned: $out"
wait_ready "$since"
echo "ok: provisioned, three roles ready"

for role in directory pairing; do
  [[ "$(proc_field "$role" Uid | awk '{print $1}')" == 990 ]] || fail "$role not running as sac"
  [[ "$(proc_field "$role" CapEff)" == 0000000000000000 ]] || fail "$role has capabilities"
  [[ "$(proc_field "$role" CapBnd)" == 0000000000000000 ]] || fail "$role bounding set not empty"
done
[[ "$(proc_field gateway Uid | awk '{print $1}')" == 990 ]] || fail "gateway not running as sac"
[[ "$(proc_field gateway CapEff)" == 0000000000001000 ]] || fail "gateway CapEff is not NET_ADMIN only"
[[ "$(proc_field gateway CapBnd)" == 0000000000001000 ]] || fail "gateway bounding set is not NET_ADMIN only"
for svc in sac_controller.api_launcher sac_controller.main; do
  [[ "$(proc_field "$svc" Uid | awk '{print $1}')" == 990 ]] || fail "$svc not running as sac"
  [[ "$(proc_field "$svc" CapEff)" == 0000000000000000 ]] || fail "$svc has capabilities"
done
echo "ok: privileges"

for port in 11095 11096 11097; do
  python3 -c "import socket,sys; socket.create_connection(('127.0.0.1', int(sys.argv[1])), 3).close()" "$port" \
    || fail "nothing accepting TCP on host port $port"
done
sleep 35  # past the controller's 30 s tunnel grace period
state="$(ingress "s, b = call('GET', '/controller/v1/state'); d = json.loads(b); print(d['state'], len(d['problems']))")"
[[ "$state" == "PROVISIONED 0" ]] || fail "after tunnel check: $state"
echo "ok: ports and tunnel ULAs"

# The gateway reads the Detects' own settings file, as the user that writes it. No Guard needed.
docker exec -u 990:990 "$NAME" /usr/bin/python3 -c "
import json, os
path = '/data/nest-guard-controller/sac/detect-settings.json'
with open(path + '.new', 'w') as f:
    json.dump({'version': 1800000000, 'detects': [{'node_id': '18b430000000d001', 'where_label': 'Den'},
                                                  {'node_id': '18b430000000d002'}]}, f)
os.replace(path + '.new', path)"
for _ in $(seq 1 10); do
  docker logs "$NAME" 2>&1 | grep -q "WDM detect settings loaded detects=2 ver=1800000000" && break
  sleep 1
done
docker logs "$NAME" 2>&1 | grep -q "WDM detect settings loaded detects=2 ver=1800000000" \
  || fail "the gateway did not load the Detect settings"
echo "ok: Detect settings file"

since="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
docker restart "$NAME" >/dev/null
wait_ready "$since"
wait_state PROVISIONED 60
echo "ok: survives restart"

gw_pid="$(docker exec "$NAME" /usr/bin/python3 -c "
import os
for pid in filter(str.isdigit, os.listdir('/proc')):
    argv = open(f'/proc/{pid}/cmdline', 'rb').read().split(b'\0')
    if b'gateway' in argv and argv[0].endswith(b'owner-service-v2'): print(pid)")"
[[ -n "$gw_pid" ]] || fail "gateway pid not found"
docker exec "$NAME" kill -9 "$gw_pid"
for _ in $(seq 1 30); do
  [[ "$(docker inspect -f '{{.State.Running}}' "$NAME")" == false ]] && { echo "ok: crash stops the app"; echo CONTAINER-OK; exit 0; }
  sleep 1
done
fail "container still running 30 s after the gateway was killed"
