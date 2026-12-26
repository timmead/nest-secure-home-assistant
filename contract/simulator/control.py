"""Tiny HTTP control surface for a simulator run as a subprocess (tests only)."""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .sim_gateway import SimGateway


def start_control(gateway: SimGateway, port: int) -> ThreadingHTTPServer:
    routes = {"/sim/guard": gateway.set_guard, "/sim/detect": gateway.set_detect,
              "/sim/push": gateway.set_push, "/sim/silent": gateway.set_silent,
              "/sim/provision": lambda: gateway.provision()}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):  # noqa: N802
            action = routes.get(self.path)
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                if action is None:
                    raise KeyError(self.path)
                action(**body)
                status, payload = 200, {"ok": True}
            except Exception as err:  # report, never crash the simulator
                status, payload = 400, {"ok": False, "error": f"{type(err).__name__}: {err}"}
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    threading.Thread(target=server.serve_forever, name="sim-control", daemon=True).start()
    return server
