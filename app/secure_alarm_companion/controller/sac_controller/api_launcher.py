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
