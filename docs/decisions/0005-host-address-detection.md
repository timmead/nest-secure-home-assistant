# 0005 — Detect the host's LAN address

Date: 2026-11-30. Status: accepted.

## Context

The Guard is given the address of this app inside the signed service config. In 0.1.0 the user had to type it into the `advertise_host` option. Home Assistant hides optional options without a default, so the field was hard to find, and a wrong value means re-enrolling the Guard.

## Decision

- The controller asks the Supervisor for `GET /network/info` and uses the first IPv4 address of the primary, enabled, connected interface (falling back to any connected interface). Loopback, link-local and unspecified addresses are skipped.
- `advertise_host` stays as an override. When set, it wins and detection does not run.
- Detection runs at most once a minute. A failed detection keeps the last good answer.
- The page shows "The Guard will be told to connect to X" and the provision request carries X. A mismatch answers 409, so the Guard never gets an address the user did not see.
- After provisioning, the current address is compared with the recorded one. A difference is a FAULT that says what changed. An unknown current address (Supervisor briefly unreachable) is not a FAULT.

## Consequences

- `config.yaml` gains `hassio_api: true`. The default role allows `/network/info` (V1 pattern `^(?:|/.+/info)$` in `supervisor/api/middleware/security.py`), and `rating_security` (`supervisor/apps/utils.py`) subtracts nothing for it. Checked against Supervisor `main` on 2026-11-30.
- Outside the Supervisor (`app/tests/container.sh`) there is no token, so only the override applies; the container test keeps setting it.
- Detection does not make the address fixed. The docs still ask for a DHCP reservation.
