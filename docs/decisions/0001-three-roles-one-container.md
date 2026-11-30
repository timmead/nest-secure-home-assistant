# 0001 — Three Weave roles in one container

Status: accepted (pending hardware confirmation in spike S1)
Date: 2026-11-29

## Decision

We use option 1, the listen-port patch. `app/secure_alarm_companion/patches/0001-listen-address.patch`
adds a runtime `WeaveMessageLayer::ListenPort`. It defaults to the compile-time
`WEAVE_PORT` (11095) and is used only by the listening TCP/UDP endpoints. The
owner service sets it from `WYSE_LISTEN_PORT`. One container runs three
`owner-service-v2` processes, one per role, each listening on its own port. The
**gateway keeps container port 11095**. All three roles now share one network
namespace. The Guard sends tunnelled traffic to the service-endpoint ULAs on
`service-tun0` at its own compiled-in port 11095, and the kernel hands it to
whichever process holds `[::]:11095`. That process must be the gateway, because
it is the only role with `AcceptServiceEndpoints=1`. The directory and pairing
roles therefore move to container ports 11098 and 11097. Docker maps host ports
onto these container ports, so the Guard-facing ports stay as upstream's
single-IP mode advertises them: 11095 directory, 11096 gateway, 11097 pairing.
The container needs `NET_ADMIN` and `/dev/net/tun` and no `--sysctl`. That is
the same privilege upstream already gives its gateway container.

This changes the brief's option 1 in one place. The brief had the gateway listen
on 11096 inside the container. We did not do that, because the directory would
then own `[::]:11095` and receive (and reject) tunnelled WDM, time and pairing
traffic. `three-roles.sh` would not catch that.

## Evidence

**Step 2 — upstream baseline (three containers, `sac-dev:local`, fabric `0011223344556677`).**
Commands: a throwaway PKI from `create_owner_pki_v2.py --directory-host 192.0.2.10`
(run inside the image with `WEAVE_TOOL=/usr/local/bin/weave`, plus `openssl`
apt-installed in that throwaway container); `enrollment.py --database … init`;
role dirs staged as `stage_files()` does (`cert.weave`/`key.weave` per role,
`gateway/certs/<endpoint-id>.{weave,key.weave}` for tunnel, router, pairing, wdm
and timesync). Then three `docker run -d` calls with exactly the env, flags and
args of `start_v2_containers()`. Those are `--read-only --cap-drop ALL` for
directory and pairing, and `--cap-drop ALL --cap-add NET_ADMIN --device /dev/net/tun`
plus the three `--sysctl` flags for the gateway. Each call publishes
`-p 127.0.0.1:<1109x>:11095/tcp+udp` and passes
`--role … --node-id … --fabric-id 0011223344556677 --node-cert /service/cert.weave --node-key /service/key.weave --no-ca-cert`.
Result:

```
Owner v2 directory ready (node=0x18b4300200000001 fabric=0x0011223344556677 ip4=1 ip6=1 acceptServiceEps=0)
Owner v2 pairing ready (node=0x18b4300200000010 fabric=0x0011223344556677 ip4=1 ip6=1 acceptServiceEps=0)
Owner v2 gateway ready (node=0x18b4300200000011 fabric=0x0011223344556677 ip4=1 ip6=1 acceptServiceEps=1)
tcp 11095 ok / tcp 11096 ok / tcp 11097 ok
```

`service-tun0` carried 10 `fd33:4455:6677:5:1ab4:3002:0:<x>/128` addresses,
including upstream's five (`:11 :12 :10 :3 :5`), none of them tentative.

**Step 3 — OpenWeave at `e3c8ca3d`.**
- The listen port is a compile-time constant. `WEAVE_PORT` is `#define`d to 11095
  in `src/lib/core/WeaveConfig.h:1365`. `WeaveMessageLayer::RefreshEndpoints()`
  (`WeaveMessageLayer.cpp` around lines 2000–2121) passes it to all six listening
  endpoints: TCP v4/v6, UDP v4/v6, v6 multicast and v4 broadcast. No runtime field
  exists, so the patch has to touch OpenWeave as well as the owner service.
  Every other `WEAVE_PORT` use is a send-side default destination port (the
  peer's port), and the patch leaves those alone.
- `FabricState.ListenIPv4Addr`/`ListenIPv6Addr` exist and are honoured at this commit.
  `WEAVE_CONFIG_ENABLE_TARGETED_LISTEN` is on for sockets builds. They are set
  from the existing `-a/--node-addr` option in `ToolCommon.cpp:1179-1184`
  (`InitWeaveStack`), and from `WEAVE_IPV4/6_LISTEN_ADDR` env, but only in
  `DEBUG` builds. However, `IPv6ListenEnabled()` is
  `IsBoundToLocalIPv6Address() || !IsBoundToLocalIPv4Address()`
  (`WeaveMessageLayer.h:904`). Binding a role to one IPv4 address therefore
  turns IPv6 listening off (`ip6=0`). The gateway must receive IPv6 on
  `service-tun0`, so option 2 fails for the gateway without a further OpenWeave
  change.
- The owner service initialises the stack in `main()` of `wyse_owner_service_v2.cpp`:
  `ParseArgs` (with `gNetworkOptions`), `InitSystemLayer()`, `InitNetwork()`,
  `InitWeaveStack(true, true)` (ToolCommon, which calls `MessageLayer.Init` →
  `RefreshEndpoints`), then the role-specific handlers. The patch sets
  `MessageLayer.ListenPort` just before `InitSystemLayer()`.

**Step 4 — options tried.**
1. Listen-port patch: **passes**. In one container (`sac-s2`) with
   `--cap-add NET_ADMIN --device /dev/net/tun` and no sysctls:
   ```
   Owner v2 directory listening on port 11098
   Owner v2 directory ready (… ip4=1 ip6=1 acceptServiceEps=0)
   Owner v2 pairing listening on port 11097
   Owner v2 pairing ready (… ip4=1 ip6=1 acceptServiceEps=0)
   Owner v2 gateway listening on port 11095
   Owner v2 gateway ready (… ip4=1 ip6=1 acceptServiceEps=1)
   ```
   `docker exec sac-s2 ss -tulnp`: TCP and UDP, v4 and v6, on 11095 are all held
   by the gateway process (pid 10). 11097 is held by pairing (pid 8) and 11098 by
   directory (pid 7).
2. Bind address plus DNAT: not attempted, because option 1 passed. From Step 3,
   the bind half needs no patch (`--node-addr`). It would break gateway IPv6 for
   the reason given above, and it would add `iptables` to the image.
3. Network namespaces: not attempted, because option 1 passed. It would also
   need `SYS_ADMIN`.

**Step 5 — tunnel in the chosen layout (no `--sysctl`).**
`docker exec sac-s2 ip -6 addr show dev service-tun0`: 10 `inet6 fd33:4455:6677:5:1ab4:3002:0:<x>/128`
lines, including `:11 :12 :10 :3 :5`, and 0 `tentative`. Values inside the container:
`all/disable_ipv6=0 default/disable_ipv6=0 all/accept_dad=0 default/accept_dad=1
service-tun0/accept_dad=-1 eth0/disable_ipv6=1`. Writing a sysctl from inside fails even
with NET_ADMIN, because `/proc/sys` is mounted read-only:
`echo 0 > /proc/sys/net/ipv6/conf/all/accept_dad` → `Read-only file system`.
None of these sysctls were needed here. `service-tun0` is a NOARP point-to-point
tun device, so DAD does not run on it (`accept_dad=-1`), and IPv6 was not disabled
at the `all` level.

**Step 6 — acceptance test.** `app/tests/three-roles.sh` → `S2-OK`, run twice on
the Mac Mini. `app/tests/smoke.sh sac-dev:local` → `SMOKE-OK` after the rebuild
that includes the patch. The test as briefed piped `docker logs` into `grep -q`
under `pipefail`. It reported `FAIL: directory never logged ready` with exit 141
(SIGPIPE) even though the line was present. It now reads the logs into a
variable once.

**Step 7 — simulated Guard (`test_simulated_guard_enrollment.cpp`).**
It was built in the builder stage
(`make -C src/test-apps mock_device-MockDDServer.o` and then the upstream `.mk`
target `test-sim-guard`). It ran from a second container with
NET_ADMIN and tun, and the PKI was regenerated with directory host
`host.docker.internal` (192.168.65.254). Test setup: a throwaway self-signed
Guard CA, a device cert for node `18b430000000a001`, a token from
`enrollment.py issue`, and the service roles given `GUARD_ALLOW_SELF_TEST=1`,
`GUARD_SELF_TEST_CA_FILE` and `WYSE_ALLOWED_GUARD_NODE_ID`. Results:
- The directory leg works end to end through the single-container mapping. The
  Guard reached host 11095, which maps to container 11098. CASE succeeded
  (`CASE peer validation node=0x18b430000000a001 res=0`), and the directory answered
  `Owner directory authenticated node=0x18b430000000a001 response=0 entries=5 host=192.168.65.254 gw=192.168.65.254:11096 pair=192.168.65.254:11097`.
- The Guard then opened TCP to host 11096 and reached the gateway on container 11095
  (`WEAVE:WT: Connection received from node`). CASE was then refused:
  `CASE peer validation node=0x18b430000000a001 res=4087 (Certificate not trusted)`,
  and the simulator ended `SIMULATED_GUARD: FAIL tunnel did not reach PrimaryTunModeEstablished`.
- Control: the same simulator against upstream's own three-container layout fails
  the same way (directory `res=0` twice, gateway `res=4087` three times). The cause
  is not the layout. Upstream's `openweave-core.patch` (`CASEOptions::HandleCertValidationResult`)
  rejects any device cert that does not chain to the Nest production root in every
  role that has `GUARD_ENROLLMENT_DB` set (gateway and pairing). A self-signed test
  Guard therefore cannot get past the gateway, and the tunnel and pairing steps
  cannot be simulated without a production-signed device cert. We stopped there,
  well inside the hour.

## What plan 2 must do

- Per-role environment and arguments (binary `/usr/local/bin/owner-service-v2`; common
  args `--fabric-id <fabric> --node-cert <role>/cert.weave --node-key <role>/key.weave --no-ca-cert`):
  - directory: `--role directory --node-id 18b4300200000001`;
    `WYSE_LISTEN_PORT=11098`, `WYSE_ADVERTISE_HOST=<HA host LAN IP>`,
    `WYSE_GATEWAY_HOST=<HA host LAN IP>`, `WYSE_GATEWAY_PORT=11096`,
    `WYSE_PAIRING_HOST=<HA host LAN IP>`, `WYSE_PAIRING_PORT=11097`.
  - pairing: `--role pairing --node-id 18b4300200000010`; `WYSE_LISTEN_PORT=11097`,
    `GUARD_ENROLLMENT_DB=<data>/accounts/accounts.sqlite`.
  - gateway: `--role gateway --node-id 18b4300200000011`; **`WYSE_LISTEN_PORT` unset (11095)**,
    `WYSE_CERT_DIR=<data>/gateway/certs`, `GUARD_ENROLLMENT_DB=<data>/accounts/accounts.sqlite`,
    `WYSE_WDM_STATE_PATH=<data>/state/guard-wdm-state.json`,
    `WYSE_GUARD_SETTINGS_PATH=<data>/accounts/guard-settings.json`.
  - all three roles: `WYSE_ALLOWED_GUARD_NODE_ID=<guard node id>` (and optionally
    `WYSE_ALLOWED_PEER_IDS`), as upstream does. If it is not set, the gateway accepts only
    the default `0x18b4300000000001` and ignores a real Guard.
  - `WYSE_GATEWAY_PORT`/`WYSE_PAIRING_PORT` are the *advertised host* ports;
    `WYSE_LISTEN_PORT` is the *in-container* port. They differ for the gateway.
    `WYSE_GATEWAY_PORT` must always be set explicitly: upstream's unset default (11098)
    equals the directory's in-container listen port and is not published on the host,
    so a missing value would fail silently.
  - The service config's directory endpoint is `<HA host LAN IP>:11095`
    (`create_owner_pki_v2.py --directory-host`).
  - A supervisor must run the three processes and exit (or restart) if any one dies.
    The spike used `bash` with `wait -n`.
- Container capabilities and devices: `NET_ADMIN` and `/dev/net/tun`, nothing else.
  The spike ran with Docker's default capability set plus those two, no `--sysctl`,
  and no `SYS_ADMIN`.
  Upstream ran directory and pairing with `--read-only --cap-drop ALL`. In one container
  they now share a NET_ADMIN-capable container. Plan 2 may drop capabilities per
  process (for example with `setpriv`/`capsh`) if that is wanted.
- Port mapping (host → container, TCP **and** UDP, no host-IP binding):
  `11095 → 11098` (directory), `11096 → 11095` (gateway), `11097 → 11097` (pairing).
  In the app config, `ports:` is `11098/tcp: 11095`, `11098/udp: 11095`,
  `11095/tcp: 11096`, `11095/udp: 11096`, `11097/tcp: 11097`, `11097/udp: 11097`.
- IPv6 and sysctl handling: no sysctl was needed. `service-tun0` addresses were not
  tentative, and `all/disable_ipv6` was already 0. Sysctls cannot be set from
  inside the container (`/proc/sys` is read-only even with NET_ADMIN). Plan 2
  should check at startup that `service-tun0` has the five ULAs and no
  `tentative` flag, and fail loudly if not. It should not try to write sysctls.

## Not verified

- No real Guard was used. Spike S1 must confirm the Guard's tunnel, WDM, time
  and pairing traffic reaches the gateway on in-container 11095, and that pairing
  works on advertised port 11097. The simulator could not get past gateway CASE
  without a production device cert, so this layout's tunnel and pairing path has
  not been exercised.
- Behaviour on a Home Assistant Green (HAOS, aarch64). The spike ran on amd64
  under Docker Desktop's VM. Unchecked there: the Supervisor network's IPv6
  defaults (`all/disable_ipv6`, `accept_dad`), whether `/dev/net/tun` is present,
  and whether `NET_ADMIN` lets the gateway create `service-tun0` and add addresses.
  The patch itself is not architecture-specific: it only changes a `uint16_t`
  port, with no layout or endianness assumptions.
- Whether the HA Supervisor honours different container and host port numbers for
  both TCP and UDP. This is documented behaviour of the app `ports:` map, but it
  was not tested here.
