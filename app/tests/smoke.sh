#!/usr/bin/env bash
# Smoke-test a built image: files present, binaries linkable, API importable.
set -euo pipefail
IMAGE="${1:?usage: smoke.sh <image>}"
docker run --rm --entrypoint /bin/bash "$IMAGE" -euc '
  test -x /usr/local/bin/owner-service-v2
  test -x /usr/local/bin/weave
  # SQLite 3.37 has no unixepoch(); the binding SQL must not use it (upstream fix).
  if grep -aq "unixepoch()" /usr/local/bin/owner-service-v2; then echo "owner-service-v2 still uses unixepoch()"; exit 1; fi
  # Patch 0004: staged settings push with a trait allowlist.
  if ! grep -aq "sac_push_traits" /usr/local/bin/owner-service-v2; then echo "owner-service-v2 lacks patch 0004"; exit 1; fi
  test -f /usr/share/zoneinfo/Australia/Sydney
  python3 -c "from zoneinfo import ZoneInfo; ZoneInfo(\"Europe/London\")"
  python3 -c "import websocket"
  test -f /opt/nest-guard-enrollment/openweave/_WeaveDeviceMgr.so
  test -f /opt/nest-guard-enrollment/guard_alarm.py
  test -f /opt/nest-guard-enrollment/detect_enroll.py
  test -f /opt/sac/upstream/owner-service/wyse_guard_api.py
  test "$(readlink /var/lib/nest-guard-controller)" = /data/nest-guard-controller
  test "$(readlink /etc/nest-secure-resurrection.env)" = /data/nest-guard-controller/sac/nsr.env
  for f in /usr/local/bin/owner-service-v2 /usr/local/bin/weave \
           /opt/nest-guard-enrollment/openweave/_WeaveDeviceMgr.so; do
    if ldd "$f" | grep -q "not found"; then echo "unresolved libs in $f"; ldd "$f"; exit 1; fi
  done
  python3 --version | grep -q "Python 3.10"
  cd /opt/sac/upstream/owner-service && python3 -c "import wyse_guard_api"
  cd / && PYTHONPATH=/opt/nest-guard-enrollment python3 -c "from openweave import WeaveDeviceMgr"
  cd / && PYTHONPATH=/opt/nest-guard-enrollment python3 -c "from openweave import ResourceIdentifier, WdmClient, WeaveDeviceMgr"
  # Every device-manager method the upstream scripts call must exist, and every
  # library function WeaveDeviceMgr.py binds must be in the .so (upstream openweave patch).
  cd / && PYTHONPATH=/opt/nest-guard-enrollment python3 - <<"PY"
import ast, ctypes, pathlib, re
from openweave import WeaveDeviceMgr
mgr = pathlib.Path(WeaveDeviceMgr.__file__).read_text()
# WeaveDeviceManager is wrapped by a singleton factory, so read its methods from the source.
cls = next(n for n in ast.parse(mgr).body if isinstance(n, ast.ClassDef) and n.name == "WeaveDeviceManager")
methods = {n.name for n in cls.body if isinstance(n, ast.FunctionDef)}
src = "".join(p.read_text() for p in pathlib.Path("/opt/nest-guard-enrollment").glob("*.py"))
called = set(re.findall(r"\b(?:dev_mgr|dm)\.([A-Z]\w+)\(", src))
assert "ConnectDirectWithAccessToken" in called, sorted(called)
missing = sorted(called - methods)
lib = ctypes.CDLL("/opt/nest-guard-enrollment/openweave/_WeaveDeviceMgr.so")
bound = set(re.findall(r"_dmLib\.(nl_\w+)", mgr))
missing += sorted(s for s in bound if not hasattr(lib, s))
assert not missing, missing
PY
  test -x /init && command -v setpriv >/dev/null && command -v openssl >/dev/null
  id sac | grep -q "uid=990(sac) gid=990(sac)"
  echo SMOKE-OK
'
