# Plan 2 — App packaging Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship an installable Home Assistant app. Its container runs the three Weave roles and the upstream API under s6. A controller of our own reports the lifecycle state, serves an ingress status page, accepts manually entered Guard IDs, and announces itself through Supervisor discovery. On a Home Assistant Green it starts and reports `UNPROVISIONED`.

**Architecture:**
- **One container.** It holds s6-overlay v3 plus these services:
  - a root `init-sac` oneshot;
  - the `controller` (ours, Python standard library);
  - `guard-api`, which is upstream's API started through our launcher;
  - `directory`, `pairing` and `gateway`, which are upstream's binary.
- **Role start-up.** Each role blocks until the controller has written a provisioning record and staged the service identity. It then drops to the `sac` user with `setpriv`. The gateway is the only role that keeps one capability, `NET_ADMIN`.
- **Files.** Everything persistent lives in upstream's own layout under `/data/nest-guard-controller`. The image symlinks `/var/lib/nest-guard-controller` there, so upstream's hard-coded defaults resolve to the same files. Upstream code is not patched for paths.
- **Distribution.** Images are prebuilt by CI and pulled from GHCR. The Supervisor cannot build this image itself.

**Tech Stack:**
- Ubuntu 22.04 with Python 3.10 (standard library only in the controller)
- s6-overlay 3.2.3.2
- util-linux `setpriv`
- Docker Buildx
- GitHub Actions, with native amd64 and arm64 runners
- pytest

**Spec:** `docs/superpowers/specs/2026-11-29-nest-secure-home-assistant-design.md`

**Inputs:**
- `docs/superpowers/plans/2026-11-29-plan-1-results.md`, section "Inputs for plan 2"
- `docs/decisions/0001-three-roles-one-container.md`, section "What plan 2 must do"

## Global Constraints

- **Architectures:** `amd64` and `aarch64` only (spec §2). The Docker arch names are `amd64` and `arm64`. Home Assistant's arch names are `amd64` and `aarch64`.
- **Runtime:** Ubuntu 22.04 with Python 3.10, because the device-manager binding is built against it (spec §2). The controller uses only the standard library: there is no pip in the image. Code must run on Python 3.10, even though local development may use a newer interpreter.
- **Naming:**
  - App name: "Secure Alarm Companion".
  - Slug and discovery service: `secure_alarm_companion`.
  - "Nest" appears only descriptively, alongside a non-affiliation notice (spec, Naming).
- **Ports (ADR 0001), host → container, TCP and UDP, no host IP:**

  | Host port | Container port | Role |
  |---|---|---|
  | 11095 | 11098 | directory |
  | 11096 | 11095 | gateway |
  | 11097 | 11097 | pairing |

  Port 8420 (API) and 8099 (ingress) are never published.
- **Gateway:**
  - It keeps container port 11095, so `WYSE_LISTEN_PORT` is unset for it.
  - Always set `WYSE_GATEWAY_PORT=11096` and `WYSE_PAIRING_PORT=11097` explicitly on the directory.
  - Set `WYSE_ALLOWED_GUARD_NODE_ID` on all three roles.
- **Container privileges:**
  - `NET_ADMIN` and `/dev/net/tun` only.
  - No `--sysctl`, no `SYS_ADMIN`, no `host_network`, no `hassio_api`.
  - Never write sysctls from inside the container.
- **API surface:** `/ghome/*` and `/api/v1/ghome*` return 404 (spec §5.7, §8).
- **Secrets:**
  - The API token and `SUPERVISOR_TOKEN` are never logged.
  - `SUPERVISOR_TOKEN` is never passed to the role processes or to `guard-api`.
- **Licensing:**
  - Our files are MIT.
  - `app/secure_alarm_companion/Dockerfile` stays Apache-2.0 (see its header and `NOTICE`).
- **Tooling:**
  - Pin every downloaded artefact by version and sha256.
  - Pin every GitHub Action by commit SHA.

### How to build and run container tests

Docker is not installed on the development Mac. Use the Intel Mac Mini (amd64, Docker Desktop):

```bash
rsync -a --delete --exclude .venv --exclude .upstream --exclude .superpowers --exclude .git \
  ./ timmead@192.168.1.225:~/sac-build/
ssh timmead@192.168.1.225 'export PATH=$PATH:/usr/local/bin; cd ~/sac-build && \
  docker build -f app/secure_alarm_companion/Dockerfile -t sac-dev:local . && \
  app/tests/smoke.sh sac-dev:local'
```

arm64 is verified only by the CI `ubuntu-24.04-arm` job on a pull request.

Run Python tests locally with `.venv/bin/python -m pytest -q`. The `.upstream/` checkout must exist; run `scripts/fetch-upstream.sh` first if it does not.

### Rulings made while writing this plan

These are recorded in ADR 0003 (Task 9).

1. **Paths: no path patch.** Spec §5.7 asks for configurable paths. Two mechanisms cover it with zero upstream diff:
   - The API is started by our launcher, which passes every path to `GuardApiContext` explicitly. Upstream's `main()` never passes `accounts_db`, `detect_enroll_script`, `gateway_container` or `ghome_enabled`.
   - The image symlinks `/var/lib/nest-guard-controller` to `/data/nest-guard-controller`. It also installs the enrollment scripts and the `openweave` package at `/opt/nest-guard-enrollment`, which is upstream's install path. That makes the hard-coded defaults in `detect_enroll.py` (called by the API with no path arguments) and `guard_enroll.py` resolve.

   The gateway's command and result files are derived from `dirname(WYSE_WDM_STATE_PATH)` (`GetStateDir()` in `wyse_owner_service_v2.cpp`). They therefore equal `Layout.command_file` and `Layout.command_result_file`.
2. **`/ghome/*`.** Upstream already answers 404 when `GoogleHomeBridge.enabled` is false. The launcher forces `ghome_enabled=False` and also rejects those paths itself, so a future upstream change cannot re-open them.
3. **One service user.** Upstream code `chmod`s keys, the accounts database and the token to `0600`. All non-root processes therefore run as a single `sac` user (uid and gid 990), which owns `/data/nest-guard-controller`:
   - Directory, pairing, `guard-api` and the controller have an empty capability bounding set.
   - The gateway has only `NET_ADMIN` (bounding, inheritable and ambient).
   - Only `init-sac` and the role launchers' few lines before `exec setpriv` run as root.

   Separate uids per role would be stronger, but they would mean patching upstream's `chmod` calls.
4. **Controller stack.** It uses the standard library only (`http.server`, `urllib`). Plan 5 needs a websocket relay, and may then move the HTTP layer to `python3-aiohttp`, which exists for jammy on both architectures. That would rewrite about 150 lines of `server.py`.
5. **`advertise_host` is optional in the schema** (`str?`). The app therefore starts with it blank and reports `UNPROVISIONED` with a problem message. Provisioning refuses until it is set. A required option would stop the Supervisor from starting the app at all.
6. **AppArmor.** Plan 2 ships no custom `apparmor.txt`, so the Supervisor's default profile applies. Tightening is plan 9. A wrong custom profile stops the app from starting.
7. **Images.** `config.yaml` sets `image: ghcr.io/timmead/{arch}-secure-alarm-companion`, which still supports the per-architecture `{arch}` placeholder. The CI publish workflow (Task 8) pushes `<version>` tags. Docs: `https://contributors.home-assistant.io/apps/reference/configuration/` (`image`) and `/apps/guides/publishing/`.
8. **LAN enrollment, re-provisioning and the wizard are out of scope:**
   - `guard_enroll.py` checks for upstream's three Docker containers. It is adapted in plan 4, when a Guard exists to test against.
   - The provisioning record is write-once in plan 2. A second provision answers 409.
9. **The OpenSSL 1.1.0e exposure decision belongs to the user.** Task 2 finds out whether the system OpenSSL 3 works and records the facts. It does not decide whether to expose the ports on the LAN.

### Facts checked against Home Assistant sources

These are cited in ADR 0003.

- **`ports`:** `"container-port/protocol": host-port`. Source: contributors.home-assistant.io/apps/reference/configuration/.
- **`watchdog`:** `[PORT:n]` is a *container* port, and the watchdog connects to the app's own IP address (same page). So `http://[HOST]:[PORT:8420]/api/v1/health` works for an unpublished port.
- **Discovery:**
  - `POST http://supervisor/discovery` with body `{"service": <domain>, "config": {...}}` and `Authorization: Bearer $SUPERVISOR_TOKEN`.
  - The response is `{"result": "ok", "data": {"uuid": ...}}`.
  - The domain must be listed under `discovery:`.
  - `/discovery.*` is on the Supervisor's app API bypass list (`supervisor/api/middleware/security.py`), so `hassio_api` is not needed.
  - The host is the app's `hostname` (the Bashio example on /apps/guides/services-discovery/).
- **Options:** `str?` makes a key optional. `list(a|b)` is an enum. Options are written to `/data/options.json` at every start (/apps/guides/options/).
- **Image labels:** `io.hass.type` is `app` (the legacy value is `addon`), plus `io.hass.arch`, `io.hass.version`, `io.hass.name` and `io.hass.url` (`supervisor/const.py`).
- **How the Supervisor finds apps:** it globs `**/config.*` with suffix `.json`, `.yaml` or `.yml`, skipping any path containing a dot-directory or `rootfs` (`supervisor/store/data.py`). **No other file in this repository may be named `config.yaml`, `config.yml` or `config.json`** outside dot-directories and `rootfs/`.

---

## File structure

```
.dockerignore                                     # new (Task 1): allow-list build context
.github/workflows/ci.yml                          # Tasks 1, 7: SHA pins, rootdir, container test
.github/workflows/publish.yml                     # new (Task 8)
pyproject.toml                                    # Task 3: controller on pythonpath
app/secure_alarm_companion/
  Dockerfile                                      # Tasks 1, 2, 7
  config.yaml  DOCS.md  translations/en.yaml      # new (Task 7)
  controller/sac_controller/
    __init__.py        # version string
    paths.py           # Layout: every path under /data/nest-guard-controller
    options.py         # /data/options.json and advertise_host validation
    provisioning.py    # ID normalisation, provisioning record, enrolled marker
    lifecycle.py       # State enum, tunnel ULA check, derive_state()
    init_data.py       # directories and API token (run by init-sac)
    staging.py         # PKI generation and the port of upstream stage_files()
    roles.py           # per-role argv/env and setpriv prefixes
    exec_role.py       # s6 entry point: wait for provisioning, exec the role
    api_launcher.py    # upstream API with explicit paths and /ghome blocked
    controller.py      # Controller: refresh(), provision(), snapshot()
    discovery.py       # Supervisor discovery client
    server.py          # ingress page and /controller/v1/* HTTP
    page.html          # ingress status page
    main.py            # controller process entry point
  rootfs/etc/s6-overlay/
    s6-rc.d/{init-sac,controller,guard-api,directory,pairing,gateway,user}/...
    scripts/{init-sac,service-finish}
app/tests/smoke.sh                                # Tasks 1, 7
app/tests/container.sh                            # new (Task 7)
tests/app/                                        # new: controller unit tests
docs/decisions/0003-app-packaging.md              # new (Task 9)
docs/decisions/0004-openssl.md                    # new (Task 2)
docs/superpowers/plans/2026-11-29-plan-2-results.md  # new (Task 9)
```

---

### Task 1: Build and CI hygiene

**Files:**
- Create: `.dockerignore`
- Modify: `app/secure_alarm_companion/Dockerfile` (steps 3–3c; runtime `COPY` lines for the enrollment layout)
- Modify: `app/tests/smoke.sh`
- Modify: `.github/workflows/ci.yml`

**Interfaces:**
- Produces: an image layout that later tasks rely on:
  - `/opt/nest-guard-enrollment/{*.py, openweave/, openweave/_WeaveDeviceMgr.so}`
  - `/opt/sac/upstream/owner-service/*.py`
  - `/usr/local/bin/{owner-service-v2,weave}`
  - `/var/lib/nest-guard-controller`, a symlink to `/data/nest-guard-controller`
- `/opt/openweave-python` and `/opt/sac/upstream/enrollment` no longer exist.

- [ ] **Step 1: Write `.dockerignore` as an allow-list**

```
# Build context allow-list: only what the Dockerfile copies.
*
!upstream.lock
!app/secure_alarm_companion/
```

- [ ] **Step 2: Apply our patch before the first `./bootstrap` and drop the second**

Replace steps 3 and 3b of the Dockerfile with the following. Step 3c stays as it is.

```dockerfile
# 3. Apply upstream's patches and add its sources, then our build fix
# (docs/decisions/0002-amd64-build.md: compile MockTunnelServer.cpp into
# mock_device). Both touch Makefile.am, so bootstrap runs once, after both.
COPY app/secure_alarm_companion/patches/ /build/sac-patches/
RUN cp upstream/server/patches/GuardEnrollment.h upstream/server/patches/GuardEnrollment.cpp \
       upstream/server/patches/MockTunnelServer.cpp openweave-src/src/test-apps/ \
    && mkdir owner-service \
    && cp upstream/server/owner-service/wyse_owner_service_v2.cpp \
          upstream/server/owner-service/wyse_owner_service_v2.mk owner-service/ \
    && cd openweave-src \
    && git apply /build/upstream/server/patches/openweave-core.patch \
    && git apply /build/sac-patches/mock-device-tunnel-server.patch \
    && ./bootstrap
```

- [ ] **Step 3: Move the enrollment scripts and `openweave` to upstream's install path**

In the runtime stage, replace the three `COPY --from=builder` lines for `openweave`, `_WeaveDeviceMgr.so` and `enrollment/*.py` with the lines below. Keep the `owner-service/*.py` line.

```dockerfile
# Upstream's install layout (NSR_INSTALL_DIR default): enrollment scripts with
# the openweave package beside them. Upstream scripts put this directory on
# sys.path themselves.
COPY --from=builder /build/upstream/server/enrollment/*.py /opt/nest-guard-enrollment/
COPY --from=builder /build/openweave-src/src/device-manager/python/openweave /opt/nest-guard-enrollment/openweave
COPY --from=builder /build/openweave-build/src/device-manager/python/.libs/_WeaveDeviceMgr.so /opt/nest-guard-enrollment/openweave/_WeaveDeviceMgr.so
# Upstream's hard-coded data root resolves into the app's /data volume.
RUN ln -s /data/nest-guard-controller /var/lib/nest-guard-controller
```

- [ ] **Step 4: Update `smoke.sh` for the new layout and import `openweave`**

Replace the body of the `docker run` script with:

```bash
  test -x /usr/local/bin/owner-service-v2
  test -x /usr/local/bin/weave
  test -f /opt/nest-guard-enrollment/openweave/_WeaveDeviceMgr.so
  test -f /opt/nest-guard-enrollment/guard_alarm.py
  test -f /opt/nest-guard-enrollment/detect_enroll.py
  test -f /opt/sac/upstream/owner-service/wyse_guard_api.py
  test "$(readlink /var/lib/nest-guard-controller)" = /data/nest-guard-controller
  for f in /usr/local/bin/owner-service-v2 /usr/local/bin/weave \
           /opt/nest-guard-enrollment/openweave/_WeaveDeviceMgr.so; do
    if ldd "$f" | grep -q "not found"; then echo "unresolved libs in $f"; ldd "$f"; exit 1; fi
  done
  python3 --version | grep -q "Python 3.10"
  cd /opt/sac/upstream/owner-service && python3 -c "import wyse_guard_api"
  cd / && PYTHONPATH=/opt/nest-guard-enrollment python3 -c "from openweave import WeaveDeviceMgr"
  echo SMOKE-OK
```

`openweave/WeaveDeviceMgr.py` is the module that loads `_WeaveDeviceMgr.so`. If the import fails for a reason other than a missing shared library, record the traceback in the report. Then change the import to the module that loads the `.so`, with a one-line comment saying why.

- [ ] **Step 5: Pin Actions by SHA and give the upstream baseline its own rootdir**

For each action, resolve the commit SHA of the tag currently used:

```bash
for a in actions/checkout@v4 actions/setup-python@v5 docker/setup-buildx-action@v3 docker/build-push-action@v6; do
  repo=${a%@*}; tag=${a#*@}
  sha=$(gh api "repos/$repo/commits/$tag" --jq .sha)
  echo "$repo@$sha # $tag"
done
```

Replace each `uses:` with `owner/repo@<sha> # vN`. Change the baseline step to:

```yaml
      - name: Upstream baseline
        run: python -m pytest .upstream/server/tests -q --rootdir=.upstream -p no:cacheprovider
```

- [ ] **Step 6: Build on the Mac Mini and run smoke**

Run the rsync and ssh commands from "How to build and run container tests".
Expected: the build succeeds and the last line is `SMOKE-OK`.

- [ ] **Step 7: Commit**

```bash
git add .dockerignore app/secure_alarm_companion/Dockerfile app/tests/smoke.sh .github/workflows/ci.yml
git commit -m "build: single bootstrap, upstream install layout, pinned actions"
```

---

### Task 2: OpenSSL — measure whether the system OpenSSL 3 can replace the vendored 1.1.0e

The plan 1 review found that OpenWeave's internal OpenSSL 1.1.0e (end of life) is statically linked into a network-facing service. OpenWeave's `configure.ac` uses `NL_WITH_OPTIONAL_INTERNAL_PACKAGE([OpenSSL] ...)`, so `--with-openssl=internal` selects the vendored copy and `--with-openssl=<prefix>` selects an external build. Ubuntu 22.04 ships OpenSSL 3.0.2 with security backports (`libssl-dev`, already installed in the builder).

This task gathers facts and makes the build change only if every test passes. **It does not decide whether the app may be exposed on the LAN. That decision is the user's.**

**Files:**
- Create: `docs/decisions/0004-openssl.md`
- Modify (only if Step 3 passes): `app/secure_alarm_companion/Dockerfile`

- [ ] **Step 1: Record what the current image links against**

On the Mac Mini, using the `sac-dev:local` image from Task 1 and its builder stage:

```bash
docker build -f app/secure_alarm_companion/Dockerfile --target builder -t sac-builder:local .
docker run --rm sac-builder:local bash -c '
  grep -E "^(nl_with_openssl|OPENSSL_(CPPFLAGS|LDFLAGS|LIBS))=" /build/openweave-build/config.log
  ls /build/openweave-build/third_party/ 2>/dev/null
  strings /build/owner-service/owner-service-v2 | grep -E "^OpenSSL [0-9]" | sort -u'
docker run --rm --entrypoint bash sac-dev:local -c 'ldd /usr/local/bin/owner-service-v2 /opt/nest-guard-enrollment/openweave/_WeaveDeviceMgr.so | grep -Ei "ssl|crypto" || echo "no dynamic libssl/libcrypto"'
```

Write the output in the report. Expected: `nl_with_openssl='internal'`, the string `OpenSSL 1.1.0e`, and no dynamic libcrypto.

- [ ] **Step 2: Try the system OpenSSL**

Make these changes on a scratch copy of the Dockerfile:
- add `--with-openssl=/usr` to the `configure` line;
- add `libssl3` to the runtime `apt-get install` list.

Rebuild the image on the Mac Mini as `sac-ossl3:local`. If `configure` or `make` fails, save the first 40 error lines to the report, and Step 3 is skipped.

- [ ] **Step 3: If it builds, run every test against it**

```bash
app/tests/smoke.sh sac-ossl3:local
docker run --rm --entrypoint bash sac-ossl3:local -c 'strings /usr/local/bin/owner-service-v2 | grep -E "^OpenSSL [0-9]" | sort -u; ldd /usr/local/bin/owner-service-v2 | grep -Ei "ssl|crypto"'
```

Then run the ADR 0001 spike in this image: start the three roles and run `app/tests/three-roles.sh`. Use exactly the `docker run` that ADR 0001 Step 4 used to create `sac-s2`, with `sac-ossl3:local` as the image. Expected: `SMOKE-OK`, `S2-OK`, and the binary linked dynamically to `libcrypto.so.3`.

Also run the PKI generator once, because it exercises the `weave` tool's crypto:

```bash
docker run --rm --entrypoint bash sac-ossl3:local -c 'apt-get update -qq && apt-get install -y -qq openssl >/dev/null && \
  python3 /opt/sac/upstream/owner-service/create_owner_pki_v2.py --identity-dir /tmp/id --owner-config /tmp/sc.weave --directory-host 192.0.2.10 && echo PKI-OK'
```

Expected: `PKI-OK`.

- [ ] **Step 4: Decide the build change**

- **If Step 3 passed completely:** keep `--with-openssl=/usr` and `libssl3` in the real Dockerfile.
- **Otherwise:** leave the Dockerfile unchanged.

Either way, the ADR records the facts.

- [ ] **Step 5: Write `docs/decisions/0004-openssl.md`**

Sections:
- Status: `accepted` if the switch was made; `open — user decision` otherwise.
- Context: three sentences.
- Evidence: Steps 1–3 output, trimmed to the lines that matter.
- Decision: what the build now uses.
- What remains for the user. Either:
  - "nothing for the build; Ubuntu security updates now reach libssl3 when the image is rebuilt"; or
  - the exposure question, with three options:
    - (a) accept 1.1.0e on the LAN, with the Weave ports never forwarded to the internet;
    - (b) block installation on the Green until a fix exists;
    - (c) a follow-up task to port to OpenSSL 3 or to vendor 1.1.1w.

- [ ] **Step 6: Commit**

```bash
git add docs/decisions/0004-openssl.md app/secure_alarm_companion/Dockerfile
git commit -m "build: measure system OpenSSL 3 for OpenWeave (ADR 0004)"
```

---

### Task 3: Controller foundations — layout, options, provisioning record, lifecycle

**Files:**
- Modify: `pyproject.toml`
- Create:
  - `app/secure_alarm_companion/controller/sac_controller/__init__.py`
  - `paths.py`, `options.py`, `provisioning.py`, `lifecycle.py`, `init_data.py` (same directory)
- Create tests:
  - `tests/app/__init__.py`, `tests/app/conftest.py`
  - `tests/app/test_paths_options.py`, `tests/app/test_provisioning.py`, `tests/app/test_lifecycle.py`, `tests/app/test_init_data.py`

**Interfaces:**
- Produces, for later tasks:
  - `sac_controller.__version__: str`
  - `paths.Layout(root: Path)`. Properties:
    - `identity_dir`, `owner_root`, `accounts_dir`, `state_dir`, `accounts_db`, `settings_file`, `token_file`, `state_file`, `history_db`, `command_file`, `command_result_file`, `certs_dir`, `sac_dir`, `provisioning_file`, `enrolled_file`
    - method `role_dir(role: str) -> Path`
    - classmethod `from_env() -> Layout`, reading `SAC_DATA_ROOT` with default `/data/nest-guard-controller`
  - `paths.ROLES = ("directory", "pairing", "gateway")`
  - `options.Options(advertise_host: str, log_level: str)`
  - `options.load_options(path: Path) -> Options`
  - `options.advertise_host_problem(host: str) -> str | None`
  - `options.DEFAULT_OPTIONS_FILE = Path("/data/options.json")`
  - `provisioning.normalise_id(value: str) -> str`, which raises `ValueError`
  - `provisioning.Provisioning(guard_node_id: str, fabric_id: str, advertise_host: str)`
  - `provisioning.load(layout) -> Provisioning | None`
  - `provisioning.save(layout, p) -> None`
  - `provisioning.mark_enrolled(layout) -> None`
  - `provisioning.write_private_json(path: Path, data: dict) -> None`
  - `lifecycle.State`, a str Enum with `UNPROVISIONED`, `PROVISIONED`, `ENROLLED`, `FAULT`
  - `lifecycle.expected_tunnel_addresses(fabric_id: str) -> dict[str, ipaddress.IPv6Address]`
  - `lifecycle.tunnel_problems(ip_output: str, fabric_id: str) -> list[str]`
  - `lifecycle.derive_state(*, provisioning, advertise_host: str, staged: bool, enrolled: bool, tunnel_problems: list[str]) -> tuple[State, list[str]]`
  - `init_data.init_data(layout) -> None`
  - `init_data.ensure_token(path: Path) -> str`
  - `init_data.read_token(path: Path) -> str`

- [ ] **Step 1: Put the controller on pytest's path**

In `pyproject.toml`:

```toml
[tool.pytest.ini_options]
testpaths = ["tests"]
pythonpath = [".", "app/secure_alarm_companion/controller"]
```

- [ ] **Step 2: Write the test helpers (`tests/app/conftest.py`)**

```python
import importlib.util
import sys
from pathlib import Path

import pytest

from sac_controller.paths import Layout

ROOT = Path(__file__).resolve().parents[2]
UPSTREAM_SERVER = ROOT / ".upstream/server"


def load_upstream(relpath: str, name: str):
    """Import an upstream module by file path, once per process, for cross-checks."""
    if name in sys.modules:
        return sys.modules[name]
    path = UPSTREAM_SERVER / relpath
    if not path.is_file():
        pytest.skip("upstream not fetched; run scripts/fetch-upstream.sh")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(name, None)
        raise
    return module


@pytest.fixture
def layout(tmp_path) -> Layout:
    return Layout(tmp_path / "nest-guard-controller")
```

Also create an empty `tests/app/__init__.py`.

- [ ] **Step 3: Write the failing tests**

`tests/app/test_paths_options.py`:

```python
import json
from pathlib import Path

from sac_controller.options import Options, advertise_host_problem, load_options
from sac_controller.paths import Layout


def test_layout_matches_upstream_layout(layout):
    r = layout.root
    assert layout.identity_dir == r / "service-identity-v2"
    assert layout.owner_root == r / "owner-service-v2"
    assert layout.accounts_db == r / "owner-service-v2/accounts/accounts.sqlite"
    assert layout.settings_file == r / "owner-service-v2/accounts/guard-settings.json"
    assert layout.token_file == r / "owner-service-v2/accounts/api-token"
    assert layout.state_file == r / "owner-service-v2/state/guard-wdm-state.json"
    assert layout.history_db == r / "owner-service-v2/state/guard-history.sqlite"
    assert layout.command_file == r / "owner-service-v2/state/guard-command.json"
    assert layout.command_result_file == r / "owner-service-v2/state/guard-command-result.json"
    assert layout.certs_dir == r / "owner-service-v2/gateway/certs"
    assert layout.role_dir("pairing") == r / "owner-service-v2/pairing"
    assert layout.provisioning_file == r / "sac/provisioning.json"
    assert layout.enrolled_file == r / "sac/enrolled.json"


def test_layout_from_env(monkeypatch, tmp_path):
    monkeypatch.setenv("SAC_DATA_ROOT", str(tmp_path))
    assert Layout.from_env().root == tmp_path
    monkeypatch.delenv("SAC_DATA_ROOT")
    assert Layout.from_env().root == Path("/data/nest-guard-controller")


def test_upstream_defaults_resolve_into_layout_via_symlink(layout, tmp_path):
    # The image links /var/lib/nest-guard-controller -> /data/nest-guard-controller.
    from tests.app.conftest import load_upstream
    api = load_upstream("owner-service/wyse_guard_api.py", "wyse_guard_api")
    prefix = Path("/var/lib/nest-guard-controller")
    for name in ("STATE_FILE", "SETTINGS_FILE", "ACCOUNTS_DB", "TOKEN_FILE",
                 "HISTORY_DB", "COMMAND_FILE", "COMMAND_RESULT_FILE"):
        upstream = getattr(api, "DEFAULT_" + name)
        ours = getattr(layout, name.lower())
        assert upstream.relative_to(prefix) == ours.relative_to(layout.root), name


def test_load_options(tmp_path):
    p = tmp_path / "options.json"
    assert load_options(p) == Options(advertise_host="", log_level="info")
    p.write_text(json.dumps({"advertise_host": " 192.168.1.20 ", "log_level": "debug"}))
    assert load_options(p) == Options(advertise_host="192.168.1.20", log_level="debug")


def test_advertise_host_problem():
    assert advertise_host_problem("192.168.1.20") is None
    assert advertise_host_problem("homeassistant.local") is None
    assert "not set" in advertise_host_problem("")
    assert advertise_host_problem("fd00::1") is not None
    assert advertise_host_problem("1.2.3") is not None
    assert advertise_host_problem("bad host") is not None
```


`tests/app/test_provisioning.py`:

```python
import json
import os
import stat

import pytest

from sac_controller import provisioning
from sac_controller.provisioning import Provisioning, normalise_id


@pytest.mark.parametrize("raw,expected", [
    ("18B430000000A001", "18b430000000a001"),
    ("0x18b430000000a001", "18b430000000a001"),
    ("  11223344556677 ", "0011223344556677"),
    ("1", "0000000000000001"),
])
def test_normalise_id_accepts(raw, expected):
    assert normalise_id(raw) == expected


@pytest.mark.parametrize("raw", ["", "0", "0x0", "xyz", "1" * 17, "12 34"])
def test_normalise_id_rejects(raw):
    with pytest.raises(ValueError):
        normalise_id(raw)


def test_normalise_id_matches_upstream_identifier():
    from tests.app.conftest import load_upstream
    enrollment = load_upstream("enrollment/enrollment.py", "upstream_enrollment")
    for raw in ("18B430000000A001", "11223344556677", "1"):
        assert normalise_id(raw) == enrollment.identifier(raw)


def test_save_and_load_round_trip(layout):
    assert provisioning.load(layout) is None
    p = Provisioning("18b430000000a001", "0011223344556677", "192.168.1.20")
    provisioning.save(layout, p)
    assert provisioning.load(layout) == p
    mode = stat.S_IMODE(os.stat(layout.provisioning_file).st_mode)
    assert mode == 0o600
    assert json.loads(layout.provisioning_file.read_text())["fabric_id"] == "0011223344556677"


def test_mark_enrolled(layout):
    assert not layout.enrolled_file.exists()
    provisioning.mark_enrolled(layout)
    assert "enrolled_at" in json.loads(layout.enrolled_file.read_text())
```

`tests/app/test_lifecycle.py`:

```python
import ipaddress

from sac_controller.lifecycle import State, derive_state, expected_tunnel_addresses, tunnel_problems
from sac_controller.provisioning import Provisioning

FABRIC = "0011223344556677"
PROV = Provisioning("18b430000000a001", FABRIC, "192.168.1.20")


def ip_output(fabric, *, drop=(), tentative=()):
    lines = ["5: service-tun0: <POINTOPOINT,MULTICAST,NOARP,UP,LOWER_UP> mtu 1500 state UNKNOWN qlen 500"]
    for suffix, addr in expected_tunnel_addresses(fabric).items():
        if suffix in drop:
            continue
        flag = " tentative" if suffix in tentative else ""
        lines.append(f"    inet6 {addr.compressed}/128 scope global{flag} ")
        lines.append("       valid_lft forever preferred_lft forever")
    return "\n".join(lines) + "\n"


def test_expected_addresses_match_upstream_formula():
    from tests.app.conftest import load_upstream
    deploy = load_upstream("owner-service/deploy_owner_service_v2.py", "upstream_deploy")
    prefix = deploy.ula_prefix_for_fabric(FABRIC)
    for suffix, addr in expected_tunnel_addresses(FABRIC).items():
        assert addr == ipaddress.IPv6Address(f"{prefix}:5:1ab4:3002:0{suffix}")
    assert set(expected_tunnel_addresses(FABRIC)) == {":11", ":12", ":10", ":3", ":5"}


def test_tunnel_ok():
    assert tunnel_problems(ip_output(FABRIC), FABRIC) == []


def test_tunnel_ok_for_fabric_with_zero_groups():
    # ip prints compressed addresses; compare parsed addresses, not strings.
    fabric = "0000000100020003"
    assert tunnel_problems(ip_output(fabric), fabric) == []


def test_tunnel_missing_and_tentative():
    problems = tunnel_problems(ip_output(FABRIC, drop=(":3",), tentative=(":11",)), FABRIC)
    assert len(problems) == 2
    assert any("missing" in p and ":3" in p for p in problems)
    assert any("tentative" in p for p in problems)


def test_tunnel_absent():
    assert tunnel_problems("", FABRIC) == ["service-tun0 does not exist or has no addresses"]


def test_derive_unprovisioned_reports_missing_host():
    state, problems = derive_state(provisioning=None, advertise_host="", staged=False,
                                   enrolled=False, tunnel_problems=[])
    assert state is State.UNPROVISIONED
    assert len(problems) == 1 and "advertise_host" in problems[0]


def test_derive_provisioned_and_enrolled():
    kw = dict(provisioning=PROV, advertise_host="192.168.1.20", staged=True, tunnel_problems=[])
    assert derive_state(enrolled=False, **kw) == (State.PROVISIONED, [])
    assert derive_state(enrolled=True, **kw) == (State.ENROLLED, [])


def test_derive_faults():
    base = dict(provisioning=PROV, advertise_host="192.168.1.20", staged=True,
                enrolled=False, tunnel_problems=[])
    state, problems = derive_state(**{**base, "advertise_host": "192.168.1.99"})
    assert state is State.FAULT and "re-enrol" in problems[0]
    state, problems = derive_state(**{**base, "staged": False})
    assert state is State.FAULT and "staged" in problems[0]
    state, problems = derive_state(**{**base, "tunnel_problems": ["service-tun0 is missing x"]})
    assert state is State.FAULT and problems == ["service-tun0 is missing x"]
```

`tests/app/test_init_data.py`:

```python
import os
import stat

from sac_controller.init_data import ensure_token, init_data, read_token


def test_init_data_creates_private_dirs_and_token(layout):
    init_data(layout)
    for d in (layout.root, layout.sac_dir, layout.owner_root, layout.accounts_dir, layout.state_dir):
        assert d.is_dir()
        assert stat.S_IMODE(os.stat(d).st_mode) == 0o700
    token = read_token(layout.token_file)
    assert len(token) == 64 and int(token, 16) >= 0
    assert stat.S_IMODE(os.stat(layout.token_file).st_mode) == 0o600


def test_token_is_stable_and_upstream_compatible(layout):
    from tests.app.conftest import load_upstream
    api = load_upstream("owner-service/wyse_guard_api.py", "wyse_guard_api")
    first = ensure_token(layout.token_file)
    assert ensure_token(layout.token_file) == first
    assert api.ensure_api_token(layout.token_file) == first


def test_short_token_is_replaced(layout):
    layout.token_file.parent.mkdir(parents=True)
    layout.token_file.write_text("short\n")
    assert len(ensure_token(layout.token_file)) == 64
```

- [ ] **Step 4: Run the tests to verify they fail**

Run: `.venv/bin/python -m pytest tests/app -q`
Expected: collection errors, `ModuleNotFoundError: No module named 'sac_controller'`.

- [ ] **Step 5: Implement**

`app/secure_alarm_companion/controller/sac_controller/__init__.py`:

```python
"""Secure Alarm Companion controller."""

__version__ = "0.1.0"
```

`paths.py`:

```python
"""Every path the app uses, in upstream's own layout under the /data volume.

The image symlinks /var/lib/nest-guard-controller (upstream's hard-coded root)
to /data/nest-guard-controller, so upstream defaults and this Layout agree.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

DEFAULT_ROOT = Path("/data/nest-guard-controller")
ROLES = ("directory", "pairing", "gateway")


@dataclass(frozen=True)
class Layout:
    root: Path

    @classmethod
    def from_env(cls) -> "Layout":
        return cls(Path(os.environ.get("SAC_DATA_ROOT", str(DEFAULT_ROOT))))

    @property
    def identity_dir(self) -> Path:
        return self.root / "service-identity-v2"

    @property
    def owner_root(self) -> Path:
        return self.root / "owner-service-v2"

    @property
    def accounts_dir(self) -> Path:
        return self.owner_root / "accounts"

    @property
    def state_dir(self) -> Path:
        return self.owner_root / "state"

    @property
    def accounts_db(self) -> Path:
        return self.accounts_dir / "accounts.sqlite"

    @property
    def settings_file(self) -> Path:
        return self.accounts_dir / "guard-settings.json"

    @property
    def token_file(self) -> Path:
        return self.accounts_dir / "api-token"

    @property
    def state_file(self) -> Path:
        return self.state_dir / "guard-wdm-state.json"

    @property
    def history_db(self) -> Path:
        return self.state_dir / "guard-history.sqlite"

    @property
    def command_file(self) -> Path:
        # The gateway derives this from dirname(WYSE_WDM_STATE_PATH).
        return self.state_dir / "guard-command.json"

    @property
    def command_result_file(self) -> Path:
        return self.state_dir / "guard-command-result.json"

    @property
    def certs_dir(self) -> Path:
        return self.owner_root / "gateway" / "certs"

    @property
    def sac_dir(self) -> Path:
        return self.root / "sac"

    @property
    def provisioning_file(self) -> Path:
        return self.sac_dir / "provisioning.json"

    @property
    def enrolled_file(self) -> Path:
        return self.sac_dir / "enrolled.json"

    def role_dir(self, role: str) -> Path:
        if role not in ROLES:
            raise ValueError(f"unknown role {role!r}")
        return self.owner_root / role
```

`options.py`:

```python
"""App options written by the Supervisor to /data/options.json."""
from __future__ import annotations

import ipaddress
import json
import re
from dataclasses import dataclass
from pathlib import Path

DEFAULT_OPTIONS_FILE = Path("/data/options.json")
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_HOSTNAME = re.compile(rf"^(?=.{{1,253}}$){_LABEL}(?:\.{_LABEL})*$")


@dataclass(frozen=True)
class Options:
    advertise_host: str
    log_level: str


def load_options(path: Path = DEFAULT_OPTIONS_FILE) -> Options:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raw = {}
    return Options(
        advertise_host=str(raw.get("advertise_host") or "").strip(),
        log_level=str(raw.get("log_level") or "info"),
    )


def advertise_host_problem(host: str) -> str | None:
    """Return why host cannot be given to the Guard, or None if it can."""
    if not host:
        return ("advertise_host is not set. Set it to this Home Assistant host's fixed "
                "LAN IPv4 address in the app's Configuration tab, then restart the app.")
    try:
        ipaddress.IPv4Address(host)
        return None
    except ValueError:
        pass
    if ":" not in host and not host.replace(".", "").isdigit() and _HOSTNAME.fullmatch(host):
        return None
    return f"advertise_host {host!r} is not an IPv4 address or a hostname."
```

`provisioning.py`:

```python
"""The provisioning record: which Guard and fabric this app serves."""
from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from .paths import Layout

_HEX = re.compile(r"[0-9a-fA-F]{1,16}")


def normalise_id(value: str) -> str:
    """Upstream's rule (enrollment.py identifier()): nonzero hex, up to 16 digits."""
    v = value.strip()
    if v[:2].lower() == "0x":
        v = v[2:]
    if not _HEX.fullmatch(v) or int(v, 16) == 0:
        raise ValueError(f"expected a nonzero hexadecimal ID of up to 16 digits, got {value!r}")
    return f"{int(v, 16):016x}"


@dataclass(frozen=True)
class Provisioning:
    guard_node_id: str
    fabric_id: str
    advertise_host: str


def write_private_json(path: Path, data: dict) -> None:
    """Atomically write JSON readable only by the owner."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def load(layout: Layout) -> Provisioning | None:
    try:
        raw = json.loads(layout.provisioning_file.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    return Provisioning(
        guard_node_id=normalise_id(raw["guard_node_id"]),
        fabric_id=normalise_id(raw["fabric_id"]),
        advertise_host=str(raw["advertise_host"]),
    )


def save(layout: Layout, record: Provisioning) -> None:
    write_private_json(layout.provisioning_file, asdict(record))


def mark_enrolled(layout: Layout) -> None:
    write_private_json(layout.enrolled_file,
                       {"enrolled_at": datetime.now(timezone.utc).isoformat()})
```

`lifecycle.py`:

```python
"""Lifecycle state (spec §5.4) and the gateway tunnel check (ADR 0001)."""
from __future__ import annotations

import ipaddress
from enum import Enum

from .provisioning import Provisioning

# Upstream start_v2_containers() checks these five of the gateway's ten
# endpoint ULAs. The gateway adds one /128 per entry of kGatewayEndpoints in
# wyse_owner_service_v2.cpp (log upload, software update, time, pairing, tunnel,
# router, file download, bastion, device CA, WDM), which is why ten appear.
TUNNEL_SUFFIXES = (":11", ":12", ":10", ":3", ":5")


class State(str, Enum):
    UNPROVISIONED = "UNPROVISIONED"
    PROVISIONED = "PROVISIONED"
    ENROLLED = "ENROLLED"
    FAULT = "FAULT"


def _ula_prefix(fabric_id: str) -> str:
    # Same formula as upstream deploy_owner_service_v2.ula_prefix_for_fabric().
    fid = int(fabric_id, 16)
    return f"fd{(fid >> 32) & 0xFF:02x}:{(fid >> 16) & 0xFFFF:04x}:{fid & 0xFFFF:04x}"


def expected_tunnel_addresses(fabric_id: str) -> dict[str, ipaddress.IPv6Address]:
    prefix = _ula_prefix(fabric_id)
    return {s: ipaddress.IPv6Address(f"{prefix}:5:1ab4:3002:0{s}") for s in TUNNEL_SUFFIXES}


def tunnel_problems(ip_output: str, fabric_id: str) -> list[str]:
    """Check `ip -6 addr show dev service-tun0` output for the five service ULAs."""
    present: dict[ipaddress.IPv6Address, bool] = {}
    for line in ip_output.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "inet6":
            present[ipaddress.IPv6Address(parts[1].split("/")[0])] = "tentative" in parts
    if not present:
        return ["service-tun0 does not exist or has no addresses"]
    problems = []
    for suffix, addr in expected_tunnel_addresses(fabric_id).items():
        if addr not in present:
            problems.append(f"service-tun0 is missing {addr.compressed} (endpoint {suffix})")
        elif present[addr]:
            problems.append(f"service-tun0 address {addr.compressed} is tentative")
    return problems


def derive_state(*, provisioning: Provisioning | None, advertise_host: str, staged: bool,
                 enrolled: bool, tunnel_problems: list[str]) -> tuple[State, list[str]]:
    from .options import advertise_host_problem

    if provisioning is None:
        problem = advertise_host_problem(advertise_host)
        return State.UNPROVISIONED, [problem] if problem else []
    if provisioning.advertise_host != advertise_host:
        return State.FAULT, [
            f"advertise_host changed from {provisioning.advertise_host!r} to {advertise_host!r}. "
            "The Guard still connects to the old address; set it back, or re-enrol the Guard "
            "(re-enrolment arrives in a later version)."
        ]
    if not staged:
        return State.FAULT, ["The service identity is provisioned but not staged."]
    if tunnel_problems:
        return State.FAULT, list(tunnel_problems)
    return (State.ENROLLED if enrolled else State.PROVISIONED), []
```

`init_data.py`:

```python
"""Create the data directories and the API token. Run by init-sac as user sac."""
from __future__ import annotations

import os
import secrets
from pathlib import Path

from .paths import Layout


def read_token(path: Path) -> str:
    return path.read_text(encoding="utf-8").strip()


def ensure_token(path: Path) -> str:
    """Same format and rules as upstream ensure_api_token(): keep >= 32 chars, else 64 hex."""
    if path.exists():
        existing = read_token(path)
        if len(existing) >= 32:
            os.chmod(path, 0o600)
            return existing
    path.parent.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(32)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(token + "\n")
    os.replace(tmp, path)
    return token


def init_data(layout: Layout) -> None:
    for d in (layout.root, layout.sac_dir, layout.owner_root, layout.accounts_dir, layout.state_dir):
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    ensure_token(layout.token_file)


def main() -> int:
    init_data(Layout.from_env())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 6: Run the tests to verify they pass**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass, including plan 1's 12 tests.

- [ ] **Step 7: Commit**

```bash
git add pyproject.toml app/secure_alarm_companion/controller tests/app
git commit -m "feat(controller): layout, options, provisioning record, lifecycle"
```

---

### Task 4: API launcher

**Files:**
- Create: `app/secure_alarm_companion/controller/sac_controller/api_launcher.py`
- Test: `tests/app/test_api_launcher.py`

**Interfaces:**
- Consumes: `paths.Layout`, `init_data.init_data`
- Produces:
  - `api_launcher.build_server(layout, *, host: str, port: int, upstream_dir: Path, enrollment_dir: Path) -> tuple[server, ctx]`
  - `api_launcher.main(argv=None) -> int`, run as `python3 -m sac_controller.api_launcher --host 0.0.0.0 --port 8420`
  - `DEFAULT_UPSTREAM_DIR = Path("/opt/sac/upstream/owner-service")`, which can be overridden with env `SAC_UPSTREAM_DIR`
  - `DEFAULT_ENROLLMENT_DIR = Path("/opt/nest-guard-enrollment")`, which can be overridden with env `SAC_ENROLLMENT_DIR`

- [ ] **Step 1: Write the failing tests**

```python
import json
import threading
import urllib.error
import urllib.request

import pytest

from sac_controller.api_launcher import build_server
from sac_controller.init_data import init_data, read_token
from tests.app.conftest import UPSTREAM_SERVER


@pytest.fixture
def running(layout):
    if not (UPSTREAM_SERVER / "owner-service/wyse_guard_api.py").is_file():
        pytest.skip("upstream not fetched")
    init_data(layout)
    enrollment_dir = UPSTREAM_SERVER / "enrollment"
    server, ctx = build_server(layout, host="127.0.0.1", port=0,
                               upstream_dir=UPSTREAM_SERVER / "owner-service",
                               enrollment_dir=enrollment_dir)
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{server.server_address[1]}", ctx, read_token(layout.token_file)
    ctx.stop()
    server.shutdown()
    server.server_close()
    t.join(timeout=5)


def call(url, method="GET", token=None, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"null")
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read() or b"null")


def test_context_uses_layout_paths(running, layout):
    _, ctx, token = running
    assert ctx.state_file == layout.state_file
    assert ctx.settings_file == layout.settings_file
    assert ctx.accounts_db == layout.accounts_db
    assert ctx.command_file == layout.command_file
    assert ctx.command_result_file == layout.command_result_file
    assert ctx.detect_enroll_script.name == "detect_enroll.py"
    assert ctx.gateway_container is None
    assert ctx.ghome.enabled is False
    assert ctx.token == token


def test_health_is_open(running):
    base, _, _ = running
    status, body = call(base + "/api/v1/health")
    assert status == 200 and body["ok"] is True


@pytest.mark.parametrize("method,path", [
    ("GET", "/ghome/oauth/authorize"),
    ("POST", "/ghome/oauth/token"),
    ("POST", "/api/v1/ghome/sync"),
    ("GET", "/api/v1/ghome"),
])
def test_ghome_routes_are_gone(running, method, path):
    base, _, token = running
    status, body = call(base + path, method=method, token=token,
                        body={} if method == "POST" else None)
    assert status == 404
    assert body == {"error": "Not found"}


def test_auth_still_enforced(running):
    base, _, token = running
    assert call(base + "/api/v1/status")[0] == 401
    assert call(base + "/api/v1/status", token=token)[0] != 401
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/bin/python -m pytest tests/app/test_api_launcher.py -q`
Expected: `ModuleNotFoundError: No module named 'sac_controller.api_launcher'`.

- [ ] **Step 3: Implement `api_launcher.py`**

```python
"""Start upstream's Guard API with our paths and without the Google Home bridge.

Upstream main() cannot be given accounts_db, detect_enroll_script,
gateway_container or ghome_enabled, so the context is built here instead
(the same way contract/simulator/harness.py does).
"""
from __future__ import annotations

import argparse
import os
import sys
from http import HTTPStatus
from pathlib import Path
from urllib.parse import urlparse

from .paths import Layout

DEFAULT_UPSTREAM_DIR = Path("/opt/sac/upstream/owner-service")
DEFAULT_ENROLLMENT_DIR = Path("/opt/nest-guard-enrollment")


def _is_blocked(path: str) -> bool:
    return path.startswith("/ghome/") or path == "/api/v1/ghome" or path.startswith("/api/v1/ghome/")


def load_upstream_api(upstream_dir: Path):
    if "wyse_guard_api" in sys.modules:
        return sys.modules["wyse_guard_api"]
    if str(upstream_dir) not in sys.path:
        sys.path.insert(0, str(upstream_dir))
    import wyse_guard_api  # type: ignore[import-not-found]

    return wyse_guard_api


def build_server(layout: Layout, *, host: str, port: int, upstream_dir: Path, enrollment_dir: Path):
    api = load_upstream_api(upstream_dir)
    ctx = api.GuardApiContext(
        state_file=layout.state_file,
        settings_file=layout.settings_file,
        accounts_db=layout.accounts_db,
        detect_enroll_script=enrollment_dir / "detect_enroll.py",
        gateway_container=None,  # same network namespace: no docker/nsenter
        token_file=layout.token_file,
        history_db=layout.history_db,
        command_file=layout.command_file,
        command_result_file=layout.command_result_file,
        ghome_enabled=False,
    )
    base = api.make_handler(ctx)

    class Handler(base):  # type: ignore[misc, valid-type]
        def _reject_blocked(self) -> bool:
            if not _is_blocked(urlparse(self.path).path):
                return False
            self.close_connection = True
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return True

        def do_GET(self) -> None:  # noqa: N802
            if not self._reject_blocked():
                super().do_GET()

        def do_POST(self) -> None:  # noqa: N802
            if not self._reject_blocked():
                super().do_POST()

        def do_PUT(self) -> None:  # noqa: N802
            if not self._reject_blocked():
                super().do_PUT()

        def do_DELETE(self) -> None:  # noqa: N802
            if not self._reject_blocked():
                super().do_DELETE()

    server = api.QuietThreadingHTTPServer((host, port), Handler)
    return server, ctx


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--host", default="0.0.0.0")
    p.add_argument("--port", type=int, default=8420)
    args = p.parse_args(argv)
    layout = Layout.from_env()
    server, ctx = build_server(
        layout,
        host=args.host,
        port=args.port,
        upstream_dir=Path(os.environ.get("SAC_UPSTREAM_DIR", str(DEFAULT_UPSTREAM_DIR))),
        enrollment_dir=Path(os.environ.get("SAC_ENROLLMENT_DIR", str(DEFAULT_ENROLLMENT_DIR))),
    )
    sys.stderr.write(f"[sac-api] listening on {args.host}:{args.port}\n")
    try:
        server.serve_forever()
    finally:
        ctx.stop()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
```

If upstream's handler class has no `do_PUT` or `do_DELETE` (it has both at the pinned commit, at lines 3483 and 3651), the override would raise `AttributeError` only when called. Keep the overrides as written.

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add app/secure_alarm_companion/controller/sac_controller/api_launcher.py tests/app/test_api_launcher.py
git commit -m "feat(controller): launch upstream API with explicit paths, ghome removed"
```

---

### Task 5: Staging, role commands and the role launcher

**Files:**
- Create in `app/secure_alarm_companion/controller/sac_controller/`: `staging.py`, `roles.py`, `exec_role.py`
- Test: `tests/app/test_staging.py`, `tests/app/test_roles.py`

**Interfaces:**
- Consumes: `paths.Layout`, `provisioning.Provisioning`, `provisioning.load`
- Produces:
  - `staging.ENDPOINTS: dict[str, str]`
  - `staging.StagingError(Exception)`
  - `staging.Runner = Callable[[Sequence[str], Mapping[str, str] | None], None]`
  - `staging.subprocess_runner`
  - `staging.generate_pki(layout, advertise_host, *, pki_script: Path, weave_tool: str, run: Runner) -> None`
  - `staging.stage(layout, *, enrollment_dir: Path, run: Runner) -> None`
  - `staging.staged_files(layout) -> list[Path]`
  - `staging.is_staged(layout) -> bool`
  - `roles.SERVICE_USER = "sac"`
  - `roles.ROLE_NODE_IDS`, `roles.LISTEN_PORTS`, `roles.ADVERTISED_PORTS`
  - `roles.setpriv_prefix(*, net_admin: bool) -> list[str]`
  - `roles.role_env(role, layout, prov) -> dict[str, str]`
  - `roles.role_argv(role, layout, prov) -> list[str]`
  - `roles.guard_api_command(layout) -> tuple[list[str], dict[str, str]]`
  - `exec_role.main(argv) -> NoReturn`, run as `python3 -m sac_controller.exec_role <directory|pairing|gateway|guard-api>`
  - `exec_role.wait_for_provisioning(layout, role, *, sleep, poll_s=2.0) -> Provisioning`

- [ ] **Step 1: Write the failing tests**

`tests/app/test_staging.py`:

```python
import os
import stat
import sys

import pytest

from sac_controller import staging
from sac_controller.staging import ENDPOINTS, StagingError, generate_pki, is_staged, stage, staged_files


def fake_identity(layout):
    """What create_owner_pki_v2.py leaves in the identity directory."""
    ident = layout.identity_dir
    ident.mkdir(parents=True, exist_ok=True)
    (ident / "service-config.weave").write_bytes(b"\xd5sc")
    for name in ENDPOINTS:
        (ident / f"{name}.weave").write_bytes(b"\xd5cert-" + name.encode())
        (ident / f"{name}.key.weave").write_bytes(b"\xd5key-" + name.encode())


class Recorder:
    def __init__(self, layout=None):
        self.calls = []
        self.layout = layout

    def __call__(self, argv, env=None):
        self.calls.append((list(argv), dict(env or {})))
        if self.layout is not None and "init" in argv:
            self.layout.accounts_db.parent.mkdir(parents=True, exist_ok=True)
            self.layout.accounts_db.write_bytes(b"SQLite format 3\x00")


def test_endpoints_match_upstream():
    from tests.app.conftest import load_upstream
    pki = load_upstream("owner-service/create_owner_pki_v2.py", "upstream_pki")
    deploy = load_upstream("owner-service/deploy_owner_service_v2.py", "upstream_deploy")
    assert ENDPOINTS == pki.ENDPOINTS == deploy.ENDPOINTS


def test_generate_pki_invokes_upstream_script(layout, tmp_path):
    run = Recorder()
    generate_pki(layout, "192.168.1.20", pki_script=tmp_path / "pki.py", weave_tool="/w", run=run)
    (argv, _), = run.calls
    assert argv == [sys.executable, str(tmp_path / "pki.py"),
                    "--identity-dir", str(layout.identity_dir),
                    "--owner-config", str(layout.owner_root / "service-config.weave"),
                    "--weave-tool", "/w",
                    "--directory-host", "192.168.1.20", "--directory-port", "11095"]


def test_stage_requires_identity(layout, tmp_path):
    with pytest.raises(StagingError):
        stage(layout, enrollment_dir=tmp_path, run=Recorder(layout))


def test_stage_mirrors_upstream_stage_files(layout, tmp_path):
    fake_identity(layout)
    run = Recorder(layout)
    assert not is_staged(layout)
    stage(layout, enrollment_dir=tmp_path / "enr", run=run)
    assert is_staged(layout)

    (argv, env), = run.calls
    assert argv == [sys.executable, str(tmp_path / "enr/enrollment.py"),
                    "--database", str(layout.accounts_db), "init"]
    assert env == {"PYTHONPATH": str(tmp_path / "enr")}

    gw = layout.role_dir("gateway")
    assert (gw / "cert.weave").read_bytes() == b"\xd5cert-tunnel"
    assert (layout.role_dir("directory") / "key.weave").read_bytes() == b"\xd5key-directory"
    assert (layout.certs_dir / "18b4300200000003.weave").read_bytes() == b"\xd5cert-wdm"
    assert (layout.owner_root / "service-config.weave").read_bytes() == b"\xd5sc"
    for p in staged_files(layout):
        mode = stat.S_IMODE(os.stat(p).st_mode)
        assert mode == (0o600 if p.name.endswith("key.weave") or p.suffix == ".sqlite" else 0o644), p


def test_stage_is_idempotent_and_keeps_db(layout, tmp_path):
    fake_identity(layout)
    run = Recorder(layout)
    stage(layout, enrollment_dir=tmp_path, run=run)
    stage(layout, enrollment_dir=tmp_path, run=run)
    assert len(run.calls) == 1


def test_subprocess_runner_raises_with_output(tmp_path):
    with pytest.raises(StagingError, match="boom"):
        staging.subprocess_runner([sys.executable, "-c", "import sys; print('boom'); sys.exit(3)"], None)
    staging.subprocess_runner([sys.executable, "-c", "pass"], {"X": "1"})
```

`tests/app/test_roles.py`:

```python
import pytest

from sac_controller import exec_role, provisioning, roles
from sac_controller.provisioning import Provisioning
from sac_controller.roles import guard_api_command, role_argv, role_env, setpriv_prefix
from tests.app.test_staging import Recorder, fake_identity

PROV = Provisioning("18b430000000a001", "0011223344556677", "192.168.1.20")


def test_setpriv_prefixes():
    assert setpriv_prefix(net_admin=False) == [
        "setpriv", "--reuid=sac", "--regid=sac", "--init-groups",
        "--inh-caps=-all", "--bounding-set=-all", "--no-new-privs"]
    assert setpriv_prefix(net_admin=True) == [
        "setpriv", "--reuid=sac", "--regid=sac", "--init-groups",
        "--inh-caps=-all,+net_admin", "--ambient-caps=-all,+net_admin",
        "--bounding-set=-all,+net_admin", "--no-new-privs"]


def test_directory_env(layout):
    env = role_env("directory", layout, PROV)
    assert env["WYSE_LISTEN_PORT"] == "11098"
    assert env["WYSE_ADVERTISE_HOST"] == env["WYSE_GATEWAY_HOST"] == env["WYSE_PAIRING_HOST"] == "192.168.1.20"
    assert env["WYSE_GATEWAY_PORT"] == "11096"
    assert env["WYSE_PAIRING_PORT"] == "11097"
    assert env["WYSE_ALLOWED_GUARD_NODE_ID"] == "18b430000000a001"
    assert "GUARD_ENROLLMENT_DB" not in env


def test_pairing_env(layout):
    env = role_env("pairing", layout, PROV)
    assert env["WYSE_LISTEN_PORT"] == "11097"
    assert env["GUARD_ENROLLMENT_DB"] == str(layout.accounts_db)
    assert env["WYSE_ALLOWED_GUARD_NODE_ID"] == "18b430000000a001"


def test_gateway_env(layout):
    env = role_env("gateway", layout, PROV)
    assert "WYSE_LISTEN_PORT" not in env  # keeps compiled-in 11095 (ADR 0001)
    assert env["WYSE_CERT_DIR"] == str(layout.certs_dir)
    assert env["GUARD_ENROLLMENT_DB"] == str(layout.accounts_db)
    assert env["WYSE_WDM_STATE_PATH"] == str(layout.state_file)
    assert env["WYSE_GUARD_SETTINGS_PATH"] == str(layout.settings_file)
    assert env["WYSE_ALLOWED_GUARD_NODE_ID"] == "18b430000000a001"


def test_no_role_env_leaks_container_secrets(layout, monkeypatch):
    monkeypatch.setenv("SUPERVISOR_TOKEN", "secret")
    for role in ("directory", "pairing", "gateway"):
        assert "SUPERVISOR_TOKEN" not in role_env(role, layout, PROV)
    assert "SUPERVISOR_TOKEN" not in guard_api_command(layout)[1]


def test_role_argv(layout):
    argv = role_argv("gateway", layout, PROV)
    assert argv[: len(setpriv_prefix(net_admin=True))] == setpriv_prefix(net_admin=True)
    tail = argv[len(setpriv_prefix(net_admin=True)):]
    rd = layout.role_dir("gateway")
    assert tail == ["--", "/usr/local/bin/owner-service-v2", "--role", "gateway",
                    "--node-id", "18b4300200000011", "--fabric-id", "0011223344556677",
                    "--node-cert", str(rd / "cert.weave"), "--node-key", str(rd / "key.weave"),
                    "--no-ca-cert"]
    assert role_argv("directory", layout, PROV)[: 7] == setpriv_prefix(net_admin=False)
    assert "18b4300200000001" in role_argv("directory", layout, PROV)
    assert "18b4300200000010" in role_argv("pairing", layout, PROV)


def test_guard_api_command(layout):
    argv, env = guard_api_command(layout)
    assert argv[:7] == setpriv_prefix(net_admin=False)
    assert argv[7:] == ["--", "/usr/bin/python3", "-m", "sac_controller.api_launcher",
                        "--host", "0.0.0.0", "--port", "8420"]
    assert env["SAC_DATA_ROOT"] == str(layout.root)
    assert env["PYTHONPATH"] == "/opt/sac/controller"


def test_wait_for_provisioning_blocks_until_staged(layout, tmp_path):
    sleeps = []

    def sleep(s):
        sleeps.append(s)
        if len(sleeps) == 2:
            provisioning.save(layout, PROV)
        if len(sleeps) == 3:
            fake_identity(layout)
            from sac_controller.staging import stage
            stage(layout, enrollment_dir=tmp_path, run=Recorder(layout))

    assert exec_role.wait_for_provisioning(layout, "gateway", sleep=sleep) == PROV
    assert sleeps == [2.0, 2.0, 2.0]


def test_exec_role_rejects_unknown_role():
    with pytest.raises(SystemExit):
        exec_role.main(["nonsense"])
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/bin/python -m pytest tests/app/test_staging.py tests/app/test_roles.py -q`
Expected: `ModuleNotFoundError`.

- [ ] **Step 3: Implement**

`staging.py`:

```python
"""Generate the service PKI and stage it per role (port of upstream stage_files()).

Upstream's stage_files() also copies the binary into each role directory for its
per-container mounts; one container does not need that, so it is not ported.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, Mapping, Optional, Sequence

from .paths import Layout

ENDPOINTS = {
    "directory": "18b4300200000001",
    "tunnel": "18b4300200000011",
    "router": "18b4300200000012",
    "pairing": "18b4300200000010",
    "wdm": "18b4300200000003",
    "timesync": "18b4300200000005",
}
ROLE_CERT_SOURCE = {"directory": "directory", "pairing": "pairing", "gateway": "tunnel"}
GATEWAY_CERT_ROLES = ("tunnel", "router", "pairing", "wdm", "timesync")

Runner = Callable[[Sequence[str], Optional[Mapping[str, str]]], None]


class StagingError(RuntimeError):
    pass


def subprocess_runner(argv: Sequence[str], env: Optional[Mapping[str, str]]) -> None:
    full_env = {**os.environ, **env} if env else None
    proc = subprocess.run(list(argv), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                          text=True, env=full_env, check=False)
    if proc.returncode != 0:
        raise StagingError(f"{Path(argv[1] if len(argv) > 1 else argv[0]).name} failed "
                           f"({proc.returncode}): {proc.stdout.strip()[-2000:]}")


def generate_pki(layout: Layout, advertise_host: str, *, pki_script: Path, weave_tool: str,
                 run: Runner) -> None:
    run([sys.executable, str(pki_script),
         "--identity-dir", str(layout.identity_dir),
         "--owner-config", str(layout.owner_root / "service-config.weave"),
         "--weave-tool", weave_tool,
         "--directory-host", advertise_host, "--directory-port", "11095"], None)


def _copy(src: Path, dst: Path, mode: int) -> None:
    tmp = dst.with_name(dst.name + ".tmp")
    shutil.copyfile(src, tmp)
    os.chmod(tmp, mode)
    os.replace(tmp, dst)


def _plan(layout: Layout) -> list[tuple[Path, Path, int]]:
    ident = layout.identity_dir
    items = [(ident / "service-config.weave", layout.owner_root / "service-config.weave", 0o644)]
    for role, src in ROLE_CERT_SOURCE.items():
        rd = layout.role_dir(role)
        items.append((ident / f"{src}.weave", rd / "cert.weave", 0o644))
        items.append((ident / f"{src}.key.weave", rd / "key.weave", 0o600))
    for name in GATEWAY_CERT_ROLES:
        ep = ENDPOINTS[name]
        items.append((ident / f"{name}.weave", layout.certs_dir / f"{ep}.weave", 0o644))
        items.append((ident / f"{name}.key.weave", layout.certs_dir / f"{ep}.key.weave", 0o600))
    return items


def staged_files(layout: Layout) -> list[Path]:
    return [dst for _, dst, _ in _plan(layout)] + [layout.accounts_db]


def is_staged(layout: Layout) -> bool:
    return all(p.exists() for p in staged_files(layout))


def stage(layout: Layout, *, enrollment_dir: Path, run: Runner) -> None:
    if not (layout.identity_dir / "service-config.weave").exists():
        raise StagingError("The service identity has not been generated.")
    dirs = [layout.owner_root, layout.accounts_dir, layout.state_dir, layout.certs_dir,
            *(layout.role_dir(r) for r in ROLE_CERT_SOURCE)]
    for d in dirs:
        d.mkdir(parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    for src, dst, mode in _plan(layout):
        _copy(src, dst, mode)
    if not layout.accounts_db.exists():
        run([sys.executable, str(enrollment_dir / "enrollment.py"),
             "--database", str(layout.accounts_db), "init"],
            {"PYTHONPATH": str(enrollment_dir)})
    os.chmod(layout.accounts_db, 0o600)
```

`roles.py`:

```python
"""How each long-running service is started (ADR 0001 'What plan 2 must do')."""
from __future__ import annotations

from .paths import Layout
from .provisioning import Provisioning
from .staging import ENDPOINTS

BINARY = "/usr/local/bin/owner-service-v2"
PYTHON = "/usr/bin/python3"
CONTROLLER_DIR = "/opt/sac/controller"
SERVICE_USER = "sac"
BASE_ENV = {"PATH": "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"}

ROLE_NODE_IDS = {
    "directory": ENDPOINTS["directory"],
    "pairing": ENDPOINTS["pairing"],
    "gateway": ENDPOINTS["tunnel"],
}
# In-container listen ports. The gateway keeps the compiled-in 11095 because
# tunnelled traffic arrives at the Guard's compiled-in port.
LISTEN_PORTS = {"directory": 11098, "pairing": 11097}
# Host ports the Guard is told about (config.yaml maps them to LISTEN_PORTS).
ADVERTISED_PORTS = {"directory": 11095, "gateway": 11096, "pairing": 11097}


def setpriv_prefix(*, net_admin: bool) -> list[str]:
    caps = "-all,+net_admin" if net_admin else "-all"
    argv = ["setpriv", f"--reuid={SERVICE_USER}", f"--regid={SERVICE_USER}", "--init-groups",
            f"--inh-caps={caps}"]
    if net_admin:
        argv.append(f"--ambient-caps={caps}")
    argv += [f"--bounding-set={caps}", "--no-new-privs"]
    return argv


def role_env(role: str, layout: Layout, prov: Provisioning) -> dict[str, str]:
    env = dict(BASE_ENV)
    env["WYSE_ALLOWED_GUARD_NODE_ID"] = prov.guard_node_id
    if role in LISTEN_PORTS:
        env["WYSE_LISTEN_PORT"] = str(LISTEN_PORTS[role])
    if role == "directory":
        host = prov.advertise_host
        env.update({
            "WYSE_ADVERTISE_HOST": host,
            "WYSE_GATEWAY_HOST": host,
            "WYSE_GATEWAY_PORT": str(ADVERTISED_PORTS["gateway"]),
            "WYSE_PAIRING_HOST": host,
            "WYSE_PAIRING_PORT": str(ADVERTISED_PORTS["pairing"]),
        })
    elif role == "pairing":
        env["GUARD_ENROLLMENT_DB"] = str(layout.accounts_db)
    elif role == "gateway":
        env.update({
            "WYSE_CERT_DIR": str(layout.certs_dir),
            "GUARD_ENROLLMENT_DB": str(layout.accounts_db),
            "WYSE_WDM_STATE_PATH": str(layout.state_file),
            "WYSE_GUARD_SETTINGS_PATH": str(layout.settings_file),
        })
    else:
        raise ValueError(f"unknown role {role!r}")
    return env


def role_argv(role: str, layout: Layout, prov: Provisioning) -> list[str]:
    rd = layout.role_dir(role)
    return [*setpriv_prefix(net_admin=role == "gateway"), "--", BINARY,
            "--role", role, "--node-id", ROLE_NODE_IDS[role], "--fabric-id", prov.fabric_id,
            "--node-cert", str(rd / "cert.weave"), "--node-key", str(rd / "key.weave"),
            "--no-ca-cert"]


def guard_api_command(layout: Layout) -> tuple[list[str], dict[str, str]]:
    argv = [*setpriv_prefix(net_admin=False), "--", PYTHON, "-m", "sac_controller.api_launcher",
            "--host", "0.0.0.0", "--port", "8420"]
    env = {**BASE_ENV, "PYTHONPATH": CONTROLLER_DIR, "SAC_DATA_ROOT": str(layout.root),
           "PYTHONDONTWRITEBYTECODE": "1"}
    return argv, env
```

`exec_role.py`:

```python
"""s6 entry point for one long-running service.

Runs as root only long enough to wait for provisioning, then execs setpriv,
which drops to the sac user before the service starts. Never exits while waiting,
because any exit of a longrun stops the container (spec §5.2).
"""
from __future__ import annotations

import os
import sys
import time
from typing import Callable, NoReturn

from . import provisioning, staging
from .paths import ROLES, Layout
from .provisioning import Provisioning
from .roles import guard_api_command, role_argv, role_env


def wait_for_provisioning(layout: Layout, role: str, *, sleep: Callable[[float], None] = time.sleep,
                          poll_s: float = 2.0) -> Provisioning:
    announced = False
    while True:
        record = provisioning.load(layout)
        if record is not None and staging.is_staged(layout):
            return record
        if not announced:
            print(f"[sac] {role}: waiting for the Guard to be provisioned", flush=True)
            announced = True
        sleep(poll_s)


def main(argv: list[str] | None = None) -> NoReturn:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 1 or args[0] not in (*ROLES, "guard-api"):
        raise SystemExit(f"usage: exec_role {{{'|'.join((*ROLES, 'guard-api'))}}}")
    role = args[0]
    layout = Layout.from_env()
    if role == "guard-api":
        cmd, env = guard_api_command(layout)
    else:
        record = wait_for_provisioning(layout, role)
        cmd, env = role_argv(role, layout, record), role_env(role, layout, record)
    print(f"[sac] starting {role}", flush=True)
    os.execvpe(cmd[0], cmd, env)


if __name__ == "__main__":
    main()
```

- [ ] **Step 4: Run all tests to verify they pass**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add app/secure_alarm_companion/controller/sac_controller/{staging,roles,exec_role}.py tests/app/test_staging.py tests/app/test_roles.py
git commit -m "feat(controller): stage service identity and launch roles with dropped privileges"
```

---

### Task 6: Controller service — lifecycle loop, ingress page, discovery

**Files:**
- Create in `app/secure_alarm_companion/controller/sac_controller/`: `controller.py`, `discovery.py`, `server.py`, `page.html`, `main.py`
- Test: `tests/app/test_controller.py`, `tests/app/test_server.py`, `tests/app/test_discovery.py`

**Interfaces:**
- Consumes: everything from Tasks 3 and 5
- Produces:
  - `controller.ProvisionError(Exception)` with attribute `status: int`, and subclasses:
    - `InvalidRequest` (400)
    - `AlreadyProvisioned` (409)
    - `NotReady` (412)
    - `ProvisionFailed` (500)
  - `controller.Controller(layout, *, options_loader, generate_pki, stage, read_tunnel, api_health, clock=time.monotonic, tunnel_grace_s=30.0)`, with:
    - `.refresh() -> dict`
    - `.provision(guard_node_id: str, fabric_id: str) -> dict`
    - `.snapshot() -> dict`
  - The snapshot dict has keys `state`, `problems`, `guard_node_id`, `fabric_id`, `advertise_host`, `guard_connected`, `version`. The ID values are `None` when unprovisioned.
  - `discovery.SERVICE = "secure_alarm_companion"`
  - `discovery.build_config(*, host: str, token: str, api_port: int = 8420, controller_port: int = 8099) -> dict`
  - `discovery.announce(config, *, supervisor_url: str, supervisor_token: str, timeout: float = 10) -> str`, which returns the uuid
  - `discovery.announce_forever(config_factory, *, supervisor_url, supervisor_token, api_ready, sleep=time.sleep, max_backoff=60.0) -> str`
  - `discovery.DiscoveryError`
  - `server.INGRESS_PEERS = frozenset({"172.30.32.2"})`
  - `server.make_server(controller, *, host: str, port: int, token_reader: Callable[[], str], ingress_peers=INGRESS_PEERS) -> ThreadingHTTPServer`
  - `main.main() -> int`, run as `python3 -m sac_controller.main`
- HTTP contract used by plan 3 and by `container.sh`:

  | Request | Who | Responses |
  |---|---|---|
  | `GET /` | ingress only | `200 text/html`, otherwise `403` |
  | `GET /controller/v1/state` | ingress, or `Authorization: Bearer <api token>` | `200` with the snapshot JSON, otherwise `401` |
  | `POST /controller/v1/provision` | ingress only | see below |

  `POST /controller/v1/provision` takes the JSON body `{"guard_node_id": "...", "fabric_id": "..."}`. It answers:
  - `200` with the snapshot
  - `400`, `409`, `412` or `500` with `{"error": msg}`
  - `403` if the caller is not ingress
  - `415` if `Content-Type` is not `application/json`
  - `413` if the body is over 4096 bytes

  Unknown paths answer `404`.
- Discovery config sent to the Supervisor: `{"host": <hostname>, "port": 8420, "token": <api token>, "controller_port": 8099}`.

- [ ] **Step 1: Write the failing tests**

`tests/app/test_controller.py`:

```python
import pytest

from sac_controller import provisioning
from sac_controller.controller import AlreadyProvisioned, Controller, InvalidRequest, NotReady, ProvisionFailed
from sac_controller.lifecycle import expected_tunnel_addresses
from sac_controller.options import Options
from sac_controller.staging import StagingError, stage
from tests.app.test_staging import Recorder, fake_identity

FABRIC = "0011223344556677"


def good_tunnel():
    return "\n".join(f"    inet6 {a.compressed}/128 scope global"
                     for a in expected_tunnel_addresses(FABRIC).values())


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def make(layout, tmp_path, *, host="192.168.1.20", tunnel=good_tunnel, health=lambda: {"guard_connected": False}):
    clock = Clock()
    opts = {"value": Options(host, "info")}
    pki_calls = []

    def gen(lay, advertise_host):
        pki_calls.append(advertise_host)
        fake_identity(lay)

    c = Controller(
        layout,
        options_loader=lambda: opts["value"],
        generate_pki=gen,
        stage=lambda lay: stage(lay, enrollment_dir=tmp_path, run=Recorder(lay)),
        read_tunnel=lambda: tunnel(),
        api_health=lambda: health(),
        clock=clock,
        tunnel_grace_s=30.0,
    )
    return c, clock, opts, pki_calls


def test_unprovisioned_snapshot(layout, tmp_path):
    c, *_ = make(layout, tmp_path, host="")
    snap = c.refresh()
    assert snap["state"] == "UNPROVISIONED"
    assert snap["guard_node_id"] is None and snap["fabric_id"] is None
    assert "advertise_host" in snap["problems"][0]
    assert snap["version"] == "0.1.0"


def test_provision_then_tunnel_grace(layout, tmp_path):
    calls = {"n": 0}

    def tunnel():
        calls["n"] += 1
        return good_tunnel()

    c, clock, _, pki = make(layout, tmp_path, tunnel=tunnel)
    snap = c.provision("18B430000000A001", "11223344556677")
    assert pki == ["192.168.1.20"]
    assert snap["state"] == "PROVISIONED"
    assert snap["guard_node_id"] == "18b430000000a001" and snap["fabric_id"] == FABRIC
    assert calls["n"] == 0  # inside the grace period the tunnel is not checked
    clock.t += 31
    assert c.refresh()["state"] == "PROVISIONED"
    assert calls["n"] == 1


def test_tunnel_fault_after_grace(layout, tmp_path):
    c, clock, *_ = make(layout, tmp_path, tunnel=lambda: "")
    c.provision("18b430000000a001", FABRIC)
    clock.t += 31
    snap = c.refresh()
    assert snap["state"] == "FAULT"
    assert snap["problems"] == ["service-tun0 does not exist or has no addresses"]


def test_enrolled_is_sticky(layout, tmp_path):
    connected = {"v": False}
    c, clock, *_ = make(layout, tmp_path, health=lambda: {"guard_connected": connected["v"]})
    c.provision("18b430000000a001", FABRIC)
    clock.t += 31
    connected["v"] = True
    snap = c.refresh()
    assert snap["state"] == "ENROLLED" and snap["guard_connected"] is True
    connected["v"] = False
    snap = c.refresh()
    assert snap["state"] == "ENROLLED" and snap["guard_connected"] is False


def test_api_down_is_not_connected(layout, tmp_path):
    c, *_ = make(layout, tmp_path, health=lambda: None)
    assert c.refresh()["guard_connected"] is False


def test_provision_errors(layout, tmp_path):
    c, _, opts, _ = make(layout, tmp_path, host="")
    with pytest.raises(NotReady):
        c.provision("18b430000000a001", FABRIC)
    opts["value"] = Options("192.168.1.20", "info")
    with pytest.raises(InvalidRequest):
        c.provision("zz", FABRIC)
    c.provision("18b430000000a001", FABRIC)
    with pytest.raises(AlreadyProvisioned):
        c.provision("18b430000000a001", FABRIC)


def test_provision_failure_writes_no_record(layout, tmp_path):
    def boom(lay):
        raise StagingError("enrollment.py failed (1): nope")

    c = Controller(layout, options_loader=lambda: Options("192.168.1.20", "info"),
                   generate_pki=lambda lay, host: fake_identity(lay), stage=boom,
                   read_tunnel=lambda: "", api_health=lambda: None)
    with pytest.raises(ProvisionFailed, match="nope"):
        c.provision("18b430000000a001", FABRIC)
    assert provisioning.load(layout) is None


def test_host_change_after_provisioning_faults(layout, tmp_path):
    c, _, opts, _ = make(layout, tmp_path)
    c.provision("18b430000000a001", FABRIC)
    opts["value"] = Options("192.168.1.99", "info")
    snap = c.refresh()
    assert snap["state"] == "FAULT" and "re-enrol" in snap["problems"][0]
    assert snap["advertise_host"] == "192.168.1.20"  # the address the Guard was given
```

`tests/app/test_server.py`:

```python
import json
import threading
import urllib.error
import urllib.request

import pytest

from sac_controller.controller import Controller
from sac_controller.options import Options
from sac_controller.server import make_server
from sac_controller.staging import stage
from tests.app.test_staging import Recorder, fake_identity

TOKEN = "t" * 64


@pytest.fixture
def serve(layout, tmp_path):
    servers = []

    def start(ingress: bool, host="192.168.1.20"):
        c = Controller(layout, options_loader=lambda: Options(host, "info"),
                       generate_pki=lambda lay, h: fake_identity(lay),
                       stage=lambda lay: stage(lay, enrollment_dir=tmp_path, run=Recorder(lay)),
                       read_tunnel=lambda: "", api_health=lambda: None)
        srv = make_server(c, host="127.0.0.1", port=0, token_reader=lambda: TOKEN,
                          ingress_peers=frozenset({"127.0.0.1"}) if ingress else frozenset())
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
        return f"http://127.0.0.1:{srv.server_address[1]}"

    yield start
    for s in servers:
        s.shutdown()
        s.server_close()


def call(url, method="GET", body=None, token=None, ctype="application/json", raw=None):
    data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
    req = urllib.request.Request(url, data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", ctype)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read().decode()
    except urllib.error.HTTPError as err:
        return err.code, err.headers.get("Content-Type", ""), err.read().decode()


def test_page_is_ingress_only(serve):
    status, ctype, body = call(serve(ingress=True) + "/")
    assert status == 200 and ctype.startswith("text/html") and "Secure Alarm Companion" in body
    assert call(serve(ingress=False) + "/")[0] == 403


def test_state_needs_ingress_or_token(serve):
    outside = serve(ingress=False)
    assert call(outside + "/controller/v1/state")[0] == 401
    assert call(outside + "/controller/v1/state", token="wrong")[0] == 401
    status, _, body = call(outside + "/controller/v1/state", token=TOKEN)
    assert status == 200 and json.loads(body)["state"] == "UNPROVISIONED"
    assert call(serve(ingress=True) + "/controller/v1/state")[0] == 200


def test_provision_over_ingress(serve):
    base = serve(ingress=True)
    status, _, body = call(base + "/controller/v1/provision", "POST",
                           {"guard_node_id": "18b430000000a001", "fabric_id": "0011223344556677"})
    assert status == 200 and json.loads(body)["state"] == "PROVISIONED"
    status, _, body = call(base + "/controller/v1/provision", "POST",
                           {"guard_node_id": "18b430000000a001", "fabric_id": "0011223344556677"})
    assert status == 409 and "error" in json.loads(body)


@pytest.mark.parametrize("kwargs,expected", [
    (dict(body={"guard_node_id": "zz", "fabric_id": "1"}), 400),
    (dict(body={"fabric_id": "1"}), 400),
    (dict(raw=b"not json"), 400),
    (dict(body={"guard_node_id": "1", "fabric_id": "1"}, ctype="text/plain"), 415),
    (dict(raw=b"{" + b" " * 5000 + b"}"), 413),
])
def test_provision_rejects_bad_requests(serve, kwargs, expected):
    assert call(serve(ingress=True) + "/controller/v1/provision", "POST", **kwargs)[0] == expected


def test_provision_needs_host(serve):
    status, _, body = call(serve(ingress=True, host="") + "/controller/v1/provision", "POST",
                           {"guard_node_id": "1", "fabric_id": "1"})
    assert status == 412 and "advertise_host" in json.loads(body)["error"]


def test_provision_refused_outside_ingress(serve):
    status, *_ = call(serve(ingress=False) + "/controller/v1/provision", "POST",
                      {"guard_node_id": "1", "fabric_id": "1"}, token=TOKEN)
    assert status == 403


def test_unknown_path(serve):
    assert call(serve(ingress=True) + "/nope")[0] == 404
```

`tests/app/test_discovery.py`:

```python
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from sac_controller.discovery import DiscoveryError, announce, announce_forever, build_config


class FakeSupervisor:
    def __init__(self, failures=0):
        self.requests = []
        self.failures = failures
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append((self.path, self.headers.get("Authorization"), body))
                if outer.failures > 0:
                    outer.failures -= 1
                    self.send_response(500)
                    self.end_headers()
                    return
                payload = json.dumps({"result": "ok", "data": {"uuid": "u-123"}}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def supervisor():
    made = []

    def make(failures=0):
        s = FakeSupervisor(failures)
        made.append(s)
        return s

    yield make
    for s in made:
        s.close()


def test_build_config():
    assert build_config(host="abc-secure-alarm-companion", token="T") == {
        "host": "abc-secure-alarm-companion", "port": 8420, "token": "T", "controller_port": 8099}


def test_announce(supervisor):
    sup = supervisor()
    uuid = announce({"host": "h"}, supervisor_url=sup.url, supervisor_token="ST")
    assert uuid == "u-123"
    path, auth, body = sup.requests[0]
    assert path == "/discovery"
    assert auth == "Bearer ST"
    assert body == {"service": "secure_alarm_companion", "config": {"host": "h"}}


def test_announce_error(supervisor):
    sup = supervisor(failures=1)
    with pytest.raises(DiscoveryError):
        announce({}, supervisor_url=sup.url, supervisor_token="ST")


def test_announce_forever_waits_for_api_and_retries(supervisor):
    sup = supervisor(failures=2)
    ready = iter([False, False, True])
    sleeps = []
    uuid = announce_forever(lambda: {"host": "h"}, supervisor_url=sup.url, supervisor_token="ST",
                            api_ready=lambda: next(ready), sleep=sleeps.append)
    assert uuid == "u-123"
    assert len(sup.requests) == 3
    assert sleeps == [2.0, 2.0, 5.0, 10.0]
```

- [ ] **Step 2: Run them to verify they fail**

Run: `.venv/bin/python -m pytest tests/app/test_controller.py tests/app/test_server.py tests/app/test_discovery.py -q`
Expected: `ModuleNotFoundError`.

- [ ] **Step 3: Implement `controller.py`**

```python
"""The controller's model: lifecycle snapshot and manual provisioning."""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Optional

from . import __version__, provisioning, staging
from .lifecycle import State, derive_state, tunnel_problems
from .options import Options, advertise_host_problem
from .paths import Layout
from .provisioning import Provisioning, normalise_id

log = logging.getLogger("sac.controller")


class ProvisionError(Exception):
    status = 400


class InvalidRequest(ProvisionError):
    status = 400


class AlreadyProvisioned(ProvisionError):
    status = 409


class NotReady(ProvisionError):
    status = 412


class ProvisionFailed(ProvisionError):
    status = 500


class Controller:
    def __init__(self, layout: Layout, *, options_loader: Callable[[], Options],
                 generate_pki: Callable[[Layout, str], None], stage: Callable[[Layout], None],
                 read_tunnel: Callable[[], str], api_health: Callable[[], Optional[dict]],
                 clock: Callable[[], float] = time.monotonic, tunnel_grace_s: float = 30.0):
        self._layout = layout
        self._options_loader = options_loader
        self._generate_pki = generate_pki
        self._stage = stage
        self._read_tunnel = read_tunnel
        self._api_health = api_health
        self._clock = clock
        self._grace = tunnel_grace_s
        self._lock = threading.RLock()
        self._provisioned_at: Optional[float] = None
        self._last_state: Optional[State] = None
        self._snapshot: Optional[dict] = None

    def provision(self, guard_node_id: str, fabric_id: str) -> dict:
        with self._lock:
            try:
                node, fabric = normalise_id(guard_node_id), normalise_id(fabric_id)
            except ValueError as err:
                raise InvalidRequest(str(err)) from None
            if provisioning.load(self._layout) is not None:
                raise AlreadyProvisioned("This app is already provisioned. Re-provisioning "
                                         "arrives in a later version.")
            host = self._options_loader().advertise_host
            problem = advertise_host_problem(host)
            if problem:
                raise NotReady(problem)
            try:
                self._generate_pki(self._layout, host)
                self._stage(self._layout)
            except staging.StagingError as err:
                log.error("provisioning failed: %s", err)
                raise ProvisionFailed(str(err)) from None
            # Written last: the roles start as soon as this record exists.
            provisioning.save(self._layout, Provisioning(node, fabric, host))
            self._provisioned_at = self._clock()
            log.info("provisioned guard=%s fabric=%s host=%s", node, fabric, host)
        return self.refresh()

    def refresh(self) -> dict:
        with self._lock:
            opts = self._options_loader()
            record = provisioning.load(self._layout)
            staged = staging.is_staged(self._layout)
            if record is not None and self._provisioned_at is None:
                self._provisioned_at = self._clock()  # provisioned before this boot
            tunnel: list[str] = []
            if (record is not None and staged and self._provisioned_at is not None
                    and self._clock() - self._provisioned_at >= self._grace):
                tunnel = tunnel_problems(self._read_tunnel(), record.fabric_id)
            health = self._api_health()
            connected = bool(health and health.get("guard_connected"))
            if record is not None and connected and not self._layout.enrolled_file.exists():
                provisioning.mark_enrolled(self._layout)
                log.info("guard connected; state is ENROLLED")
            state, problems = derive_state(
                provisioning=record, advertise_host=opts.advertise_host, staged=staged,
                enrolled=self._layout.enrolled_file.exists(), tunnel_problems=tunnel)
            if state is State.FAULT and self._last_state is not State.FAULT:
                for p in problems:
                    log.error("FAULT: %s", p)
            elif state is not self._last_state:
                log.info("state %s", state.value)
            self._last_state = state
            self._snapshot = {
                "state": state.value,
                "problems": problems,
                "guard_node_id": record.guard_node_id if record else None,
                "fabric_id": record.fabric_id if record else None,
                "advertise_host": record.advertise_host if record else opts.advertise_host,
                "guard_connected": connected,
                "version": __version__,
            }
            return dict(self._snapshot)

    def snapshot(self) -> dict:
        with self._lock:
            if self._snapshot is None:
                return self.refresh()
            return dict(self._snapshot)
```

- [ ] **Step 4: Implement `discovery.py`**

```python
"""Supervisor discovery: tell Home Assistant where the API is (spec §5.4, §6.1)."""
from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from typing import Callable

SERVICE = "secure_alarm_companion"
log = logging.getLogger("sac.discovery")


class DiscoveryError(RuntimeError):
    pass


def build_config(*, host: str, token: str, api_port: int = 8420, controller_port: int = 8099) -> dict:
    return {"host": host, "port": api_port, "token": token, "controller_port": controller_port}


def announce(config: dict, *, supervisor_url: str, supervisor_token: str, timeout: float = 10) -> str:
    body = json.dumps({"service": SERVICE, "config": config}).encode()
    req = urllib.request.Request(f"{supervisor_url}/discovery", data=body, method="POST")
    req.add_header("Authorization", f"Bearer {supervisor_token}")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            payload = json.loads(resp.read())
    except (urllib.error.URLError, OSError, ValueError) as err:
        raise DiscoveryError(f"discovery request failed: {err}") from None
    if payload.get("result") != "ok" or "uuid" not in (payload.get("data") or {}):
        raise DiscoveryError(f"unexpected discovery response: {payload.get('result')!r}")
    return payload["data"]["uuid"]


def announce_forever(config_factory: Callable[[], dict], *, supervisor_url: str,
                     supervisor_token: str, api_ready: Callable[[], bool],
                     sleep: Callable[[float], None] = time.sleep, max_backoff: float = 60.0) -> str:
    while not api_ready():
        sleep(2.0)
    backoff = 5.0
    while True:
        try:
            uuid = announce(config_factory(), supervisor_url=supervisor_url,
                            supervisor_token=supervisor_token)
            log.info("announced to Home Assistant (discovery %s)", uuid)
            return uuid
        except DiscoveryError as err:
            log.warning("%s; retrying in %.0fs", err, backoff)
            sleep(backoff)
            backoff = min(backoff * 2, max_backoff)
```

- [ ] **Step 5: Implement `server.py` and `page.html`**

`server.py`:

```python
"""Ingress page and controller HTTP API.

Ingress requests arrive only from 172.30.32.2 (the Supervisor's proxy, which has
already checked that the user is a Home Assistant admin: panel_admin). Every
other caller may only read state, with the API bearer token.
"""
from __future__ import annotations

import hmac
import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from typing import Callable
from urllib.parse import urlparse

from .controller import Controller, InvalidRequest, ProvisionError

INGRESS_PEERS = frozenset({"172.30.32.2"})
MAX_BODY = 4096


class ControllerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True


def make_server(controller: Controller, *, host: str, port: int, token_reader: Callable[[], str],
                ingress_peers: frozenset = INGRESS_PEERS) -> ControllerHTTPServer:
    page = resources.files("sac_controller").joinpath("page.html").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        server_version = "sac-controller"

        def log_message(self, fmt, *args):  # quiet; never logs headers or bodies
            pass

        def _ingress(self) -> bool:
            return self.client_address[0] in ingress_peers

        def _bearer_ok(self) -> bool:
            auth = self.headers.get("Authorization") or ""
            return auth.startswith("Bearer ") and hmac.compare_digest(auth[7:].strip(), token_reader())

        def _send(self, status: int, body: bytes, ctype: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def _json(self, status: int, payload) -> None:
            self._send(status, (json.dumps(payload) + "\n").encode(), "application/json; charset=utf-8")

        def do_GET(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                if not self._ingress():
                    return self._json(HTTPStatus.FORBIDDEN, {"error": "Forbidden"})
                return self._send(HTTPStatus.OK, page, "text/html; charset=utf-8")
            if path == "/controller/v1/state":
                if not (self._ingress() or self._bearer_ok()):
                    return self._json(HTTPStatus.UNAUTHORIZED, {"error": "Unauthorized"})
                return self._json(HTTPStatus.OK, controller.snapshot())
            self._json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_POST(self) -> None:  # noqa: N802
            path = urlparse(self.path).path
            if path != "/controller/v1/provision":
                return self._json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            if not self._ingress():
                return self._json(HTTPStatus.FORBIDDEN, {"error": "Forbidden"})
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self._json(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, {"error": "Expected application/json"})
            length = int(self.headers.get("Content-Length") or "0")
            if length > MAX_BODY:
                self.close_connection = True
                return self._json(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, {"error": "Body too large"})
            try:
                body = json.loads(self.rfile.read(length) or b"null")
                if not isinstance(body, dict):
                    raise InvalidRequest("Body must be a JSON object")
                node, fabric = body.get("guard_node_id"), body.get("fabric_id")
                if not isinstance(node, str) or not isinstance(fabric, str):
                    raise InvalidRequest("guard_node_id and fabric_id are required strings")
                return self._json(HTTPStatus.OK, controller.provision(node, fabric))
            except ValueError:
                return self._json(HTTPStatus.BAD_REQUEST, {"error": "Body is not valid JSON"})
            except ProvisionError as err:
                return self._json(err.status, {"error": str(err)})

    return ControllerHTTPServer((host, port), Handler)
```

`ProvisionError` is not a `ValueError`, so the `except ValueError` clause catches only `json.loads` errors. Keep the clause order as written.

`page.html` is a minimal page. All URLs are relative, so it works under the ingress path `/api/hassio_ingress/<token>/`.

```html
<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Secure Alarm Companion</title>
<style>
  body { font: 15px/1.5 system-ui, sans-serif; margin: 0; padding: 24px; max-width: 640px; }
  h1 { font-size: 20px; margin: 0 0 16px; }
  .state { display: inline-block; padding: 2px 10px; border-radius: 12px; font-weight: 600; background: #e5e7eb; }
  .FAULT { background: #fee2e2; color: #991b1b; } .ENROLLED { background: #dcfce7; color: #166534; }
  .problems li { color: #991b1b; }
  dl { display: grid; grid-template-columns: max-content 1fr; gap: 4px 16px; }
  dt { color: #6b7280; } dd { margin: 0; font-family: ui-monospace, monospace; }
  form { margin-top: 24px; display: grid; gap: 8px; max-width: 360px; }
  input { font: inherit; padding: 6px 8px; } button { font: inherit; padding: 6px 12px; width: max-content; }
  .note { color: #6b7280; font-size: 13px; }
</style>
</head>
<body>
<h1>Secure Alarm Companion</h1>
<p>State: <span id="state" class="state">…</span></p>
<ul id="problems" class="problems"></ul>
<dl>
  <dt>Guard node ID</dt><dd id="node">–</dd>
  <dt>Fabric ID</dt><dd id="fabric">–</dd>
  <dt>Advertised host</dt><dd id="host">–</dd>
  <dt>Guard connected</dt><dd id="connected">–</dd>
  <dt>Version</dt><dd id="version">–</dd>
</dl>
<form id="provision" hidden>
  <strong>Enter the Guard's IDs</strong>
  <span class="note">From upstream's BLE provisioning output. Both are hexadecimal.</span>
  <input name="guard_node_id" placeholder="Guard node ID, e.g. 18b4300000000001" required>
  <input name="fabric_id" placeholder="Fabric ID" required>
  <button type="submit">Provision</button>
  <span id="result" class="note"></span>
</form>
<p class="note">Not affiliated with Google. "Nest" names identify the supported hardware only.</p>
<script>
const $ = (id) => document.getElementById(id);
function render(s) {
  $("state").textContent = s.state; $("state").className = "state " + s.state;
  $("problems").replaceChildren(...s.problems.map((p) => { const li = document.createElement("li"); li.textContent = p; return li; }));
  $("node").textContent = s.guard_node_id || "–"; $("fabric").textContent = s.fabric_id || "–";
  $("host").textContent = s.advertise_host || "–"; $("connected").textContent = s.guard_connected ? "yes" : "no";
  $("version").textContent = s.version; $("provision").hidden = s.state !== "UNPROVISIONED";
}
async function load() {
  const r = await fetch("controller/v1/state", { cache: "no-store" });
  if (r.ok) render(await r.json());
}
$("provision").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  $("result").textContent = "Provisioning…";
  const r = await fetch("controller/v1/provision", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ guard_node_id: f.get("guard_node_id"), fabric_id: f.get("fabric_id") }),
  });
  const body = await r.json();
  $("result").textContent = r.ok ? "" : body.error;
  if (r.ok) render(body);
});
load(); setInterval(load, 5000);
</script>
</body>
</html>
```

- [ ] **Step 6: Implement `main.py`**

```python
"""Controller process: lifecycle loop, ingress server, discovery."""
from __future__ import annotations

import json
import logging
import os
import socket
import subprocess
import sys
import threading
import time
import urllib.request
from functools import partial
from pathlib import Path

from . import discovery, staging
from .controller import Controller
from .init_data import read_token
from .options import DEFAULT_OPTIONS_FILE, load_options
from .paths import Layout
from .server import make_server

API_HEALTH_URL = "http://127.0.0.1:8420/api/v1/health"
INGRESS_PORT = 8099
PKI_SCRIPT = Path("/opt/sac/upstream/owner-service/create_owner_pki_v2.py")
ENROLLMENT_DIR = Path("/opt/nest-guard-enrollment")
WEAVE_TOOL = "/usr/local/bin/weave"


def read_tunnel() -> str:
    proc = subprocess.run(["ip", "-6", "addr", "show", "dev", "service-tun0"],
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=False)
    return proc.stdout if proc.returncode == 0 else ""


def api_health() -> dict | None:
    try:
        with urllib.request.urlopen(API_HEALTH_URL, timeout=3) as resp:
            return json.loads(resp.read())
    except (OSError, ValueError):
        return None


def main() -> int:
    options_file = Path(os.environ.get("SAC_OPTIONS_FILE", str(DEFAULT_OPTIONS_FILE)))
    level = load_options(options_file).log_level.upper()
    logging.basicConfig(stream=sys.stdout, level=getattr(logging, level, logging.INFO),
                        format="[sac] %(levelname)s %(name)s: %(message)s")
    layout = Layout.from_env()
    controller = Controller(
        layout,
        options_loader=partial(load_options, options_file),
        generate_pki=partial(staging.generate_pki, pki_script=PKI_SCRIPT, weave_tool=WEAVE_TOOL,
                             run=staging.subprocess_runner),
        stage=partial(staging.stage, enrollment_dir=ENROLLMENT_DIR, run=staging.subprocess_runner),
        read_tunnel=read_tunnel,
        api_health=api_health,
    )
    token = partial(read_token, layout.token_file)
    server = make_server(controller, host="0.0.0.0", port=INGRESS_PORT, token_reader=token)
    threading.Thread(target=server.serve_forever, name="http", daemon=True).start()

    supervisor_token = os.environ.get("SUPERVISOR_TOKEN")
    if supervisor_token:
        threading.Thread(
            target=discovery.announce_forever, name="discovery", daemon=True,
            args=(lambda: discovery.build_config(host=socket.gethostname(), token=token()),),
            kwargs=dict(supervisor_url="http://supervisor", supervisor_token=supervisor_token,
                        api_ready=lambda: api_health() is not None),
        ).start()
    else:
        logging.getLogger("sac").warning("SUPERVISOR_TOKEN not set; not announcing discovery")

    while True:
        controller.refresh()
        time.sleep(5)


if __name__ == "__main__":
    raise SystemExit(main())
```

- [ ] **Step 7: Make `page.html` available to `importlib.resources`**

The controller is copied into the image as a plain directory, not installed. `resources.files("sac_controller")` resolves to the package directory, so no packaging metadata is needed. Confirm by running the server tests.

- [ ] **Step 8: Run all tests to verify they pass**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass.

- [ ] **Step 9: Commit**

```bash
git add app/secure_alarm_companion/controller/sac_controller tests/app
git commit -m "feat(controller): lifecycle loop, ingress page, Supervisor discovery"
```

---

### Task 7: The app — s6 services, `config.yaml`, runtime image, container test

**Files:**
- Create in `app/secure_alarm_companion/`: `config.yaml`, `DOCS.md`, `translations/en.yaml`
- Create: `app/secure_alarm_companion/rootfs/etc/s6-overlay/` (tree below)
- Modify: `app/secure_alarm_companion/Dockerfile` (s6 stage, runtime stage)
- Modify: `app/tests/smoke.sh` (two more checks)
- Create: `app/tests/container.sh`
- Modify: `.github/workflows/ci.yml` (run `container.sh` in the image job)

**Interfaces:**
- Consumes:
  - `python3 -m sac_controller.init_data`
  - `python3 -m sac_controller.main`
  - `python3 -m sac_controller.exec_role <role|guard-api>`
  - the HTTP contract from Task 6
- Produces:
  - an image whose `ENTRYPOINT` is `/init`
  - labels `io.hass.type=app`, `io.hass.arch`, `io.hass.version`, `io.hass.name` and `io.hass.url`
  - build args `BUILD_VERSION` and `BUILD_ARCH`, which Task 8 uses

- [ ] **Step 1: Write the s6-rc tree**

Every file below lives under `app/secure_alarm_companion/rootfs/etc/s6-overlay/`. Run `chmod +x` on every `run`, `finish` and `scripts/*` file before `git add`.

```
s6-rc.d/init-sac/type                 -> oneshot
s6-rc.d/init-sac/up                   -> /etc/s6-overlay/scripts/init-sac
s6-rc.d/init-sac/dependencies.d/base  (empty)
s6-rc.d/<svc>/type                    -> longrun          for svc in controller guard-api directory pairing gateway
s6-rc.d/<svc>/run                     (below)
s6-rc.d/<svc>/finish                  -> see finish below
s6-rc.d/<svc>/dependencies.d/init-sac (empty)
s6-rc.d/user/contents.d/{init-sac,controller,guard-api,directory,pairing,gateway} (empty)
scripts/init-sac
scripts/service-finish
```

`type` files contain the single word and a newline. The `up` file contains exactly the one line shown.

`scripts/init-sac`:

```bash
#!/bin/bash
# Oneshot, as root: hand the data root to the sac user, then create the
# directories and the API token as that user.
set -euo pipefail
ROOT=/data/nest-guard-controller
install -d -m 0700 -o sac -g sac "$ROOT"
chown -R sac:sac "$ROOT"
# The Supervisor rewrites options.json at every start; the controller runs as sac.
if [ -f /data/options.json ]; then chmod 0644 /data/options.json; fi
export PYTHONPATH=/opt/sac/controller PYTHONDONTWRITEBYTECODE=1
exec setpriv --reuid=sac --regid=sac --init-groups --inh-caps=-all --bounding-set=-all \
  --no-new-privs -- /usr/bin/python3 -m sac_controller.init_data
```

`scripts/service-finish`:

```sh
#!/bin/sh
# s6 finish for every longrun. $1 is the exit code (256 if killed by a signal),
# $2 the signal. Any failure stops the container so the Supervisor watchdog
# restarts the app (spec §5.2). Same pattern as the Home Assistant base images.
if [ "$1" -eq 256 ]; then code=$((128 + $2)); else code="$1"; fi
if [ "$code" -ne 0 ]; then
  echo "[sac] service exited with code $code; stopping the app" >&2
  echo "$code" > /run/s6-linux-init-container-results/exitcode
  exec /run/s6/basedir/bin/halt
fi
```

Each `s6-rc.d/<svc>/finish`:

```sh
#!/bin/sh
exec /etc/s6-overlay/scripts/service-finish "$@"
```

`s6-rc.d/controller/run`. This is the only service that gets the container environment, because it needs `SUPERVISOR_TOKEN`:

```sh
#!/command/with-contenv sh
export PYTHONPATH=/opt/sac/controller PYTHONDONTWRITEBYTECODE=1
exec setpriv --reuid=sac --regid=sac --init-groups --inh-caps=-all --bounding-set=-all \
  --no-new-privs -- /usr/bin/python3 -m sac_controller.main
```

`s6-rc.d/guard-api/run`. Use the same body for `directory`, `pairing` and `gateway`, with the service name as the last argument:

```sh
#!/bin/sh
export PYTHONPATH=/opt/sac/controller PYTHONDONTWRITEBYTECODE=1
exec /usr/bin/python3 -m sac_controller.exec_role guard-api
```

- [ ] **Step 2: Write `config.yaml`, `translations/en.yaml` and `DOCS.md`**

`config.yaml`:

```yaml
name: Secure Alarm Companion
version: "0.1.0"
slug: secure_alarm_companion
description: Local service for Nest Secure alarm hardware (Guard, Detect, Tag). Not affiliated with Google.
url: https://github.com/timmead/nest-secure-home-assistant
arch:
  - amd64
  - aarch64
image: ghcr.io/timmead/{arch}-secure-alarm-companion
init: false
startup: services
boot: auto
ingress: true
ingress_port: 8099
panel_icon: mdi:shield-home
panel_title: Secure Alarm
panel_admin: true
discovery:
  - secure_alarm_companion
watchdog: http://[HOST]:[PORT:8420]/api/v1/health
backup: cold
privileged:
  - NET_ADMIN
devices:
  - /dev/net/tun
# Container port: host port (ADR 0001). The Guard is told 11095/11096/11097.
ports:
  11098/tcp: 11095
  11098/udp: 11095
  11095/tcp: 11096
  11095/udp: 11096
  11097/tcp: 11097
  11097/udp: 11097
options:
  log_level: info
schema:
  advertise_host: "str?"
  log_level: list(debug|info|warning|error)
```

`translations/en.yaml`:

```yaml
configuration:
  advertise_host:
    name: Advertised host
    description: >-
      The fixed LAN IPv4 address of this Home Assistant host. The Guard is told to
      connect here. Changing it later means re-enrolling the Guard.
  log_level:
    name: Log level
    description: How much the app logs.
network:
  11098/tcp: Weave directory (the Guard connects here first)
  11098/udp: Weave directory (UDP)
  11095/tcp: Weave gateway (tunnel)
  11095/udp: Weave gateway (UDP)
  11097/tcp: Weave pairing
  11097/udp: Weave pairing (UDP)
```

`DOCS.md` must cover, in short sections:
- what the app does (two sentences);
- the non-affiliation and not-a-monitored-alarm disclaimer (spec §8);
- **Before you start:** give the Home Assistant host a fixed LAN IP and enter it as *Advertised host*;
- **Ports:** 11095–11097 TCP and UDP on the LAN. Never forward them to the internet;
- **State:**
  - `UNPROVISIONED` means waiting for the Guard's IDs.
  - `PROVISIONED` means the Weave services are running.
  - `ENROLLED` means the Guard has connected.
  - `FAULT` shows its reason on the page.
- **Manual provisioning:** enter the Guard node ID and fabric ID from upstream's BLE provisioning output on the app's page. The wizard and phone-relay provisioning arrive later;
- **Backups:** they contain the service's private keys and the Guard passcodes (spec §5.1).

- [ ] **Step 3: Rewrite the runtime part of the Dockerfile**

Insert this s6 stage before the runtime `FROM`:

```dockerfile
# s6-overlay v3, pinned by version and sha256 (released 2026-07-16).
FROM ubuntu:22.04 AS s6
ARG TARGETARCH
ARG S6_OVERLAY_VERSION=3.2.3.2
ARG S6_SHA256_NOARCH=5379750ed30a84bbd2e2dd74847ba6b5bd29cd0b2e3ea2ec58049b57eb2eda12
ARG S6_SHA256_X86_64=e6befcc96a437a3831386ecfc51808c5d3e939dc5fe3c02ae9284599e8aa2408
ARG S6_SHA256_AARCH64=b17f17a82e7a515c682a91edaf2ffdabb73f891981b6c1fd712115693a2f8b4c
RUN apt-get update && apt-get install -y --no-install-recommends curl ca-certificates xz-utils \
    && rm -rf /var/lib/apt/lists/*
RUN set -eu; \
    case "${TARGETARCH:?BuildKit must set TARGETARCH}" in \
      amd64) arch=x86_64; sum="$S6_SHA256_X86_64" ;; \
      arm64) arch=aarch64; sum="$S6_SHA256_AARCH64" ;; \
      *) echo "unsupported TARGETARCH $TARGETARCH" >&2; exit 1 ;; \
    esac; \
    base="https://github.com/just-containers/s6-overlay/releases/download/v${S6_OVERLAY_VERSION}"; \
    curl -fsSL -o /tmp/noarch.tar.xz "$base/s6-overlay-noarch.tar.xz"; \
    curl -fsSL -o /tmp/arch.tar.xz "$base/s6-overlay-${arch}.tar.xz"; \
    echo "${S6_SHA256_NOARCH}  /tmp/noarch.tar.xz" | sha256sum -c -; \
    echo "${sum}  /tmp/arch.tar.xz" | sha256sum -c -; \
    mkdir /s6root; \
    tar -C /s6root -Jxpf /tmp/noarch.tar.xz; \
    tar -C /s6root -Jxpf /tmp/arch.tar.xz
```

Replace the runtime stage with the block below. Keep any `libssl3` line from Task 2 if it was adopted.

```dockerfile
FROM ubuntu:22.04
ARG BUILD_VERSION=dev
ARG BUILD_ARCH=amd64
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    libstdc++6 libsqlite3-0 iproute2 python3 openssl \
    && rm -rf /var/lib/apt/lists/*
COPY --from=s6 /s6root/ /
RUN groupadd --system --gid 990 sac \
    && useradd --system --uid 990 --gid sac --home-dir /nonexistent --no-create-home \
       --shell /usr/sbin/nologin sac

COPY --from=builder /build/owner-service/owner-service-v2 /usr/local/bin/owner-service-v2
COPY --from=builder /build/openweave-build/src/tools/weave/weave /usr/local/bin/weave
COPY --from=builder /build/upstream/server/owner-service/*.py /opt/sac/upstream/owner-service/
# Upstream's install layout (NSR_INSTALL_DIR default): enrollment scripts with
# the openweave package beside them. Upstream scripts put this directory on
# sys.path themselves.
COPY --from=builder /build/upstream/server/enrollment/*.py /opt/nest-guard-enrollment/
COPY --from=builder /build/openweave-src/src/device-manager/python/openweave /opt/nest-guard-enrollment/openweave
COPY --from=builder /build/openweave-build/src/device-manager/python/.libs/_WeaveDeviceMgr.so /opt/nest-guard-enrollment/openweave/_WeaveDeviceMgr.so
# Upstream's hard-coded data root resolves into the app's /data volume.
RUN ln -s /data/nest-guard-controller /var/lib/nest-guard-controller

COPY app/secure_alarm_companion/controller/sac_controller /opt/sac/controller/sac_controller
COPY app/secure_alarm_companion/rootfs/ /

ENV S6_CMD_WAIT_FOR_SERVICES_MAXTIME=0 \
    S6_BEHAVIOUR_IF_STAGE2_FAILS=2 \
    PYTHONDONTWRITEBYTECODE=1
LABEL io.hass.type="app" \
      io.hass.name="Secure Alarm Companion" \
      io.hass.version="${BUILD_VERSION}" \
      io.hass.arch="${BUILD_ARCH}" \
      io.hass.url="https://github.com/timmead/nest-secure-home-assistant"
ENTRYPOINT ["/init"]
```

`smoke.sh` runs with `--entrypoint /bin/bash`, so it is unaffected by `/init`. Add these two lines before `echo SMOKE-OK`:

```bash
  test -x /init && command -v setpriv >/dev/null && command -v openssl >/dev/null
  id sac | grep -q "uid=990(sac) gid=990(sac)"
```

- [ ] **Step 4: Write `app/tests/container.sh`**

```bash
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
    try: argv = open(f'/proc/{pid}/cmdline', 'rb').read().split(b'\0')
    except OSError: continue
    n = needle.encode()
    if any(a == n or a.endswith(b'/' + n) for a in argv) and not argv[0].endswith(b'setpriv'):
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
[[ "$(outsider "print(call('POST', '/controller/v1/provision', {'guard_node_id': '1', 'fabric_id': '1'})[0])")" == 403 ]] \
  || fail "provision allowed outside ingress"
token="$(docker exec "$NAME" cat /data/nest-guard-controller/owner-service-v2/accounts/api-token)"
[[ "$(outsider "print(call('GET', '/controller/v1/state', token='$token')[0])")" == 200 ]] || fail "token rejected"
[[ "$(outsider "s, b = call('GET', '/api/v1/health', port=8420); print(s, json.loads(b)['ok'])")" == "200 True" ]] \
  || fail "API health"
[[ "$(outsider "print(call('GET', '/ghome/oauth/authorize', port=8420)[0])")" == 404 ]] || fail "ghome route open"
if proc_field owner-service-v2 Uid >/dev/null; then fail "a role is running before provisioning"; fi
echo "ok: access rules, API health, no roles yet"

since="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
out="$(ingress "s, b = call('POST', '/controller/v1/provision', {'guard_node_id': '18b430000000a001', 'fabric_id': '0011223344556677'}); print(s, json.loads(b).get('state'))")"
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
```

The test ends with the container stopped. `cleanup` removes it.

- [ ] **Step 5: Add the container test to CI**

In `.github/workflows/ci.yml`, after the `smoke.sh` step of the `image` job:

```yaml
      - run: app/tests/container.sh sac-dev:ci
```

- [ ] **Step 6: Build on the Mac Mini and run both tests**

```bash
rsync -a --delete --exclude .venv --exclude .upstream --exclude .superpowers --exclude .git \
  ./ timmead@192.168.1.225:~/sac-build/
ssh timmead@192.168.1.225 'export PATH=$PATH:/usr/local/bin; cd ~/sac-build && \
  docker build -f app/secure_alarm_companion/Dockerfile -t sac-dev:local . && \
  app/tests/smoke.sh sac-dev:local && app/tests/container.sh sac-dev:local'
```

Expected: `SMOKE-OK`, then `CONTAINER-OK`. Debug any failure with `superpowers:systematic-debugging`. Known risks and what to do about them:
- **`setpriv --ambient-caps` after `--reuid`.** If the gateway's `CapEff` is 0 or it logs a TUN or netlink permission error, check `setpriv --help` in the image for keep-caps behaviour. If it cannot be made to work, run the gateway as uid 0 with `--bounding-set=-all,+net_admin,+dac_override` and record the ruling. Do **not** keep the full capability set.
- **`/dev/net/tun` permissions.** If `open(/dev/net/tun)` fails as `sac`, check the device mode inside the container. It is normally `0666`.
- **s6 halting on exit 0.** If a role exits 0 while waiting, that is a bug in `exec_role`; it must never exit while waiting.

- [ ] **Step 7: Commit**

```bash
git add app/secure_alarm_companion app/tests .github/workflows/ci.yml
git commit -m "feat(app): s6 services, app config, container test"
```

---

### Task 8: Publish images to GHCR

The workflow pushes images only after a merge to `main`, which is the user's action. Writing the file has no outside effect. Mention in the report that the first push creates a **private** GHCR package. The user must set each package's visibility to public, otherwise the Supervisor cannot pull it.

**Files:**
- Create: `.github/workflows/publish.yml`

- [ ] **Step 1: Write the workflow**

Use the same SHA-pinned actions as `ci.yml`. Pin `docker/login-action@v3` to its SHA the same way, by resolving it with `gh api`.

```yaml
name: Publish
on:
  push:
    branches: [main]
    paths:
      - app/secure_alarm_companion/**
      - upstream.lock
  workflow_dispatch:

permissions:
  contents: read
  packages: write

jobs:
  image:
    strategy:
      fail-fast: false
      matrix:
        include:
          - runner: ubuntu-24.04
            arch: amd64
          - runner: ubuntu-24.04-arm
            arch: aarch64
    runs-on: ${{ matrix.runner }}
    steps:
      - uses: actions/checkout@<sha> # v4
        with:
          persist-credentials: false
      - id: meta
        run: |
          version="$(sed -n 's/^version: *"\{0,1\}\([^"]*\)"\{0,1\} *$/\1/p' app/secure_alarm_companion/config.yaml)"
          test -n "$version"
          echo "version=$version" >> "$GITHUB_OUTPUT"
          echo "image=ghcr.io/${GITHUB_REPOSITORY_OWNER,,}/${{ matrix.arch }}-secure-alarm-companion" >> "$GITHUB_OUTPUT"
      - uses: docker/login-action@<sha> # v3
        with:
          registry: ghcr.io
          username: ${{ github.actor }}
          password: ${{ secrets.GITHUB_TOKEN }}
      - id: exists
        run: |
          if docker manifest inspect "${{ steps.meta.outputs.image }}:${{ steps.meta.outputs.version }}" >/dev/null 2>&1; then
            echo "skip=true" >> "$GITHUB_OUTPUT"; echo "version already published"
          else
            echo "skip=false" >> "$GITHUB_OUTPUT"
          fi
      - if: steps.exists.outputs.skip == 'false'
        uses: docker/setup-buildx-action@<sha> # v3
      - if: steps.exists.outputs.skip == 'false'
        uses: docker/build-push-action@<sha> # v6
        with:
          context: .
          file: app/secure_alarm_companion/Dockerfile
          load: true
          tags: ${{ steps.meta.outputs.image }}:${{ steps.meta.outputs.version }}
          build-args: |
            BUILD_VERSION=${{ steps.meta.outputs.version }}
            BUILD_ARCH=${{ matrix.arch }}
          cache-from: type=gha,scope=image-${{ matrix.arch == 'aarch64' && 'arm64' || 'amd64' }}
      - if: steps.exists.outputs.skip == 'false'
        run: |
          app/tests/smoke.sh "${{ steps.meta.outputs.image }}:${{ steps.meta.outputs.version }}"
          app/tests/container.sh "${{ steps.meta.outputs.image }}:${{ steps.meta.outputs.version }}"
          docker push "${{ steps.meta.outputs.image }}:${{ steps.meta.outputs.version }}"
```

The cache scope reuses the `ci.yml` caches, which are named by the Docker architecture names.

- [ ] **Step 2: Check the workflow syntax locally**

Run:

```bash
.venv/bin/python -c "import sys, yaml" 2>/dev/null || .venv/bin/pip install -q pyyaml
.venv/bin/python -c "import yaml; d = yaml.safe_load(open('.github/workflows/publish.yml')); print(sorted(d['jobs']['image']))"
```

Expected: `['runs-on', 'steps', 'strategy']`. Then check that every `uses:` line has a 40-character SHA:

```bash
grep -E '^\s+(- )?uses:' .github/workflows/*.yml | grep -vE '@[0-9a-f]{40} # v[0-9]+' && echo "UNPINNED" || echo "all pinned"
```

Expected: `all pinned`.

- [ ] **Step 3: Commit**

```bash
git add .github/workflows/publish.yml
git commit -m "ci: publish per-arch app images to GHCR on main"
```

---

### Task 9: Documents — ADR 0003, spec updates, README, plan 2 results

**Files:**
- Create: `docs/decisions/0003-app-packaging.md`
- Modify: `docs/superpowers/specs/2026-11-29-nest-secure-home-assistant-design.md` (§4, §5.1, §5.2, §5.7)
- Modify: `README.md`
- Create: `docs/superpowers/plans/2026-11-29-plan-2-results.md`

- [ ] **Step 1: Write ADR 0003**

The sections are Status (accepted), Date, Decision and Consequences. Cover each of the nine rulings at the top of this plan, and the "Facts checked against Home Assistant sources" list, with their URLs and Supervisor file paths. Add:
- the measured outcome of each container test step, quoted from the Task 7 run;
- the final privilege model (uid, and `CapEff`/`CapBnd` per process), as `container.sh` verified it;
- why ten ULAs appear (the ten `kGatewayEndpoints`) and why only five are checked;
- what replaced ADR 0001's "no copy-paste reproduction command": `app/tests/container.sh`.

- [ ] **Step 2: Update the spec**

- **§5.1 Container.** Replace "Base and build" and "`config.yaml` essentials" with what was built:
  - multi-stage build with s6-overlay 3.2.3.2;
  - images from GHCR (`image:` with `{arch}`);
  - `ports` as in ADR 0001, written container-port to host-port;
  - `privileged: [NET_ADMIN]`, `devices: [/dev/net/tun]`;
  - no `hassio_api`;
  - `watchdog` on the API health endpoint;
  - `backup: cold`;
  - the default AppArmor profile until plan 9.

  Change the option to `advertise_host` (`str?`): optional, and provisioning refuses until it is set.
- **§5.2 Processes.** Rename `init-nest` to `init-sac`. Add the privilege column: everything runs as `sac`, and only the gateway keeps `NET_ADMIN`.
- **§5.7 Patches.** Replace the "configurable paths" bullet with "Not needed: the API is started by our launcher with explicit paths, and `/var/lib/nest-guard-controller` is symlinked into `/data` (ADR 0003)". Change the `/ghome` bullet to "Done without a patch: disabled in the launcher (ADR 0003)".
- **§4 layout.** Add `controller/sac_controller/`.

- [ ] **Step 3: Update `README.md`**

Add an "Install (development)" section:
1. Add this repository in Home Assistant under Settings → Apps → Repositories (`https://github.com/timmead/nest-secure-home-assistant`).
2. Install Secure Alarm Companion.
3. Set *Advertised host*.
4. Start the app.
5. Open its page; it shows `UNPROVISIONED`.

Note that images exist only after the first publish and that the GHCR packages must be public.

- [ ] **Step 4: Write the plan 2 results**

`docs/superpowers/plans/2026-11-29-plan-2-results.md` has the same shape as the plan 1 results file:
- **Outcome:** what was verified and where (Mac Mini amd64, CI arm64).
- **Not verified:** a real Green, the Supervisor's handling of the port map and the discovery round trip, and the AppArmor default.
- **Inputs for plan 3:**
  - discovery config keys;
  - the `/controller/v1/state` contract;
  - the API host is the app hostname on port 8420.
- **Inputs for plan 4:**
  - adapt `guard_enroll.py` (it checks for Docker containers);
  - S1 on the single-container layout;
  - the OpenSSL decision if it is still open.
- **Manual acceptance checklist for the user on the Green:**
  1. Merge the PR, wait for Publish, and make both GHCR packages public.
  2. Add the repository, install the app, set *Advertised host*, and start it.
  3. Open the app page and expect `UNPROVISIONED`, with no problems listed.
  4. In Settings → Devices & services, expect a discovered "Secure Alarm Companion" once plan 3's integration is installed. Before that, the Supervisor log shows the discovery message.
  5. The app log shows `waiting for the Guard to be provisioned` for each role, and no restarts.

- [ ] **Step 5: Run the whole suite once more and commit**

Run: `.venv/bin/python -m pytest -q`
Expected: all pass.

```bash
git add docs README.md
git commit -m "docs: ADR 0003 app packaging, spec updates, plan 2 results"
```

---

## Self-review notes

**Spec coverage:**

| Spec section | Where it is covered |
|---|---|
| §5.1 container, `config.yaml`, options and persistence | Tasks 1, 7 and 9 |
| §5.2 processes and crash handling | Task 7 (s6 tree, `service-finish`, the crash check in `container.sh`) |
| §5.3 three roles | Tasks 5 and 7, from ADR 0001 |
| §5.4 lifecycle states, `/controller/v1/state` and discovery | Tasks 3 and 6 |
| §5.5 wizard | Only manual provisioning here (ruling 8); the wizard is plan 5 |
| §5.6 Bluetooth | Plan 5 |
| §5.7 patches: paths and `/ghome` | Tasks 4 and 9, rulings 1 and 2 |
| §8 security: token only on the Supervisor network, 8420 unpublished, `/ghome` removed | Tasks 4, 6 and 7 |

The other §5.7 patches (structured actor, sanitising names) belong to plan 6. Re-enrollment belongs to plan 5.

**Plan 1 results inputs:**

| Input | Where it is handled |
|---|---|
| Privilege drop | Tasks 5 and 7 |
| OpenSSL | Task 2, with the user's decision |
| `openweave` import | Task 1 |
| `.dockerignore`, single bootstrap | Task 1 |
| SHA pins, `--rootdir` | Task 1 |
| ULA startup check and why ten appear | Task 3 (`lifecycle.py` comment) and Task 6 |
| Explicit `WYSE_GATEWAY_PORT` | Task 5 |
| Cited port-map source | Ruling and ADR 0003 |
| Spec §5.1 | Task 9 |
| Reproduction command | `container.sh` |
