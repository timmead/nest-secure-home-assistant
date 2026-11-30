#!/usr/bin/env bash
# Acceptance test for spike S2: three roles, one container, three host ports.
# The container must be started by the spike's chosen method and named sac-s2,
# publishing host ports 11095 (directory), 11096 (gateway), 11097 (pairing).
set -euo pipefail
# Read the logs once: piping docker logs into grep -q under pipefail fails with
# SIGPIPE (141) whenever the match is not on the last lines.
logs="$(docker logs sac-s2 2>&1)"
for role in directory pairing gateway; do
  grep -q "Owner v2 ${role} ready" <<<"$logs" \
    || { echo "FAIL: ${role} never logged ready"; exit 1; }
done
for port in 11095 11096 11097; do
  python3 - "$port" <<'PY' || { echo "FAIL: nothing accepting TCP on ${port}"; exit 1; }
import socket, sys
socket.create_connection(("127.0.0.1", int(sys.argv[1])), 3).close()
PY
done
# ADR 0001: upstream's start_v2_containers() requires non-tentative service-tun0
# ULAs <fd... fabric prefix>:5:1ab4:3002:0 + :11 :12 :10 :3 :5.
tun="$(docker exec sac-s2 ip -6 addr show dev service-tun0)"
if grep -q tentative <<<"$tun"; then
  echo "FAIL: service-tun0 has tentative addresses"; exit 1
fi
for suffix in :11 :12 :10 :3 :5; do
  grep -Eq "inet6 fd[0-9a-f:]*:5:1ab4:3002:0${suffix}/" <<<"$tun" \
    || { echo "FAIL: service-tun0 missing ULA suffix ${suffix}"; exit 1; }
done
echo S2-OK
