# Guard address discovery — design

Status: draft for approval, 2026-12-24.

## Why

The user does not want anyone to reserve an IP address in the router. The app stores
the Guard address typed at Enrol and keeps using it afterwards: for fabric-secret sync,
and (via `NSR_GUARD_IP`) for upstream tools such as Detect pairing. If the router
gives the Guard a new address, those uses break. The page also tells the user to
reserve addresses in the router.

## Goal

**The stored Guard address follows the Guard.** After enrolment, the app learns the
Guard's current LAN address from the Guard's own connections to the gateway. When it
changes, the app updates the stored address and everything derived from it, with no
user action.

## Non-goals (deferred, tracked)

- **Finding the Guard at Enrol.** Enrol keeps the typed address for now. Guard
  activation will move to the planned iOS app. It talks to the Guard directly over
  Bluetooth, so it can read the Guard's identity (and its current address) and hand
  them to the HA app. No scan is needed, and the Entry Key never goes to a device
  that hasn't been identified. A LAN scan with an identity check was considered and
  dropped for this reason.
- **Following an HA host address change.** The HA host address is still detected
  automatically at Provision and assumed to stay the same. Pushing a new address to
  an enrolled Guard needs a hardware test of whether its firmware accepts a
  service-config update.
- Changing the app's network mode (it stays bridged with the ADR 0001 port mapping).

## Anti-goals

- No new waits or work on the arm/disarm path.
- A wrong learned address must never replace a correct stored one (see the
  safeguard below).
- Existing secret rules hold. The fabric secret and other state are never logged or
  returned.

## Approaches considered

- **Learn from the tunnel — chosen.** The gateway records the Guard's address when the
  tunnel opens, and the controller adopts it.
- Scan the LAN at Enrol, plus learn from the tunnel. Deferred to the iOS app (see
  non-goals).
- Host networking plus an ARP lookup of Nest's MAC prefix. Rejected: it changes the
  app's network mode and port arrangement for no gain over the tunnel.

## How it works

- **Gateway (a new patch 0006, or an addition to 0005; builder's call).** On `tun-open`,
  the gateway writes a small private state file `{node_id, lan_addr, at_utc}` next to
  the other state files, atomically. It also adds `addr=` to the `tun-open` log line.
  The address is the tunnel connection's peer address, which is what `conn-received`
  already logs. Never edit `.upstream/`.
- **The address is real.** On the real Guard, the bridged container logged
  `conn-received ... addr=192.168.1.159`, the Guard's actual LAN address. Docker keeps
  the source address for mapped ports.
- **Safeguard.** The controller accepts a learned address only if all of these hold:
  - the node ID matches the enrolled Guard;
  - it is a private IPv4 address;
  - it is inside the HA host's /24;
  - it is neither the HA host's own address nor a Docker bridge address.
- **Adoption.** When an accepted address differs from the stored one:
  - call `save_guard_ip`;
  - rewrite the derived env with `nsr_env.write`, which is atomic, so a rewrite
    during a fabric sync or pairing is safe;
  - log one line, `Guard address changed: <old> -> <new>`.

  The stored-address file holds only the address. Nothing treats it as a
  "provisioned" or "enrolled" flag.
- **When it runs.** The controller re-reads the file on its existing status refresh,
  with no new thread. A stale file after a gateway restart is harmless: it still holds
  the newest address the Guard was seen at. Before the first tunnel connection there
  is no file, and the address typed at Enrol is used.
- **Page.** The app page shows the Guard's current address and where it came from:
  "learned from the Guard's connection" or "entered at Enrol".

## Page copy

- Enrol panel: drop "reserve it there". Replace it with: "Its address is in your
  router's device list. The app keeps track of it after enrolment."
- Provision confirmation: replace "Make sure this address never changes: reserve it
  in your router." with: "The Guard is given this address once. If this host's address
  ever changes, the Guard must be enrolled again."

## Constraints

- IPv4 only, matching the rest of the app.
- Lock Link (another stream) takes app 0.5.0, so this ships as the next 0.4.x.

## Left to the builder

- The state file's name.
- How the controller detects Docker bridge addresses.
- Test design. The gateway patch gets the same applied-patch tests as 0005.
  Controller adoption is tested with fakes, covering mismatched node, out-of-subnet,
  host address and unchanged address. A contract or simulator check covers the path
  end to end if the harness supports it cheaply.
