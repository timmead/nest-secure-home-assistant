"""Wire upstream's real API to the fake gateway."""
from __future__ import annotations

import importlib.util
import sys
import threading
from pathlib import Path

from .sim_gateway import SimGateway

REPO_ROOT = Path(__file__).resolve().parents[2]
UPSTREAM_API = REPO_ROOT / ".upstream/server/owner-service/wyse_guard_api.py"
CONTROLLER_DIR = REPO_ROOT / "app/secure_alarm_companion/controller"


def _install_app_wrappers(module) -> None:
    """Wrap the module as the app does (sac_controller.diag, command_retry), so the simulator
    sends commands exactly as the app would, whatever loaded the module first."""
    if str(CONTROLLER_DIR) not in sys.path:
        sys.path.insert(0, str(CONTROLLER_DIR))
    from sac_controller import command_retry, diag
    diag.install(module, lambda line: None)
    command_retry.install(module, write=lambda line: None)


def _configure_like_app(ctx) -> None:
    if str(CONTROLLER_DIR) not in sys.path:
        sys.path.insert(0, str(CONTROLLER_DIR))
    from sac_controller import api_launcher
    api_launcher.configure_context(ctx)


def load_upstream_api():
    """Import upstream's API module from .upstream/ (once per process)."""
    if "wyse_guard_api" in sys.modules:
        module = sys.modules["wyse_guard_api"]
        _install_app_wrappers(module)  # idempotent
        return module
    if not UPSTREAM_API.is_file():
        raise RuntimeError("Upstream not fetched. Run scripts/fetch-upstream.sh first.")
    spec = importlib.util.spec_from_file_location("wyse_guard_api", UPSTREAM_API)
    module = importlib.util.module_from_spec(spec)
    sys.modules["wyse_guard_api"] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop("wyse_guard_api", None)
        raise
    _install_app_wrappers(module)
    return module


class Simulator:
    def __init__(self, workdir: Path, port: int = 0, exit_delay_s: float = 0.5,
                 empty: bool = False):
        self._state_dir = workdir / "state"
        self._accounts_dir = workdir / "accounts"
        self._port = port
        self._exit_delay_s = exit_delay_s
        self._empty = empty
        self._ctx = None
        self._server = None
        self._gateway = None
        self._thread = None
        self.base_url = ""
        self.token = ""

    def start(self) -> None:
        api = load_upstream_api()
        self._state_dir.mkdir(parents=True, exist_ok=True)
        self._accounts_dir.mkdir(parents=True, exist_ok=True)
        self._gateway = SimGateway(self._state_dir, self._accounts_dir, self._exit_delay_s)
        self._gateway.seed(empty=self._empty)
        self._ctx = api.GuardApiContext(
            state_file=self._gateway.state_file,
            settings_file=self._gateway.settings_file,
            accounts_db=self._accounts_dir / "accounts.sqlite",
            gateway_container=None,
            token_file=self._accounts_dir / "api-token",
            history_db=self._state_dir / "guard-history.sqlite",
            command_file=self._gateway.command_file,
            command_result_file=self._gateway.result_file,
            ghome_enabled=False,
            homekit_enabled=False,
        )
        _configure_like_app(self._ctx)
        self._server = api.QuietThreadingHTTPServer(
            ("127.0.0.1", self._port), api.make_handler(self._ctx)
        )
        self.base_url = f"http://127.0.0.1:{self._server.server_address[1]}"
        self.token = self._ctx.token
        self._gateway.start()
        self._thread = threading.Thread(
            target=self._server.serve_forever, name="sim-api", daemon=True
        )
        self._thread.start()

    @property
    def gateway(self) -> SimGateway:
        return self._gateway

    def stop(self) -> None:
        if self._ctx is not None:
            self._ctx.stop()
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)
        if self._gateway is not None:
            self._gateway.stop()
