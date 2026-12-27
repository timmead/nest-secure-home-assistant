"""Run the simulator by hand or from tests.

python -u -m contract.simulator [--port 8420] [--control-port 0] [--workdir DIR] [--empty]
The API token is written to DIR/accounts/api-token.

With --controller-port it runs the whole app: its commands, jobs and settings delivery, and its
page, which this computer's browser may open. --empty then starts before setup. Enrolling works
with any Entry Key except BADKEY. The token is in DIR/owner-service-v2/accounts/api-token.
"""
import argparse
import faulthandler
import signal
import socket
import tempfile
import threading
from pathlib import Path

from . import AppSimulator, Simulator
from .control import start_control
from .fixtures import OWNER_PIN

parser = argparse.ArgumentParser()
parser.add_argument("--port", type=int, default=8420)
parser.add_argument("--control-port", type=int, default=None)
parser.add_argument("--exit-delay", type=float, default=5.0)
parser.add_argument("--workdir", type=Path, default=None)
parser.add_argument("--empty", action="store_true", help="start with no Guard (unprovisioned app)")
parser.add_argument("--controller-port", type=int, default=None, help="run the whole app (0: any port)")
args = parser.parse_args()

stop = threading.Event()
signal.signal(signal.SIGTERM, lambda *_: stop.set())
signal.signal(signal.SIGINT, lambda *_: stop.set())
# http.server looks up its own name before it listens. Nothing here uses the name, and where the
# lookup has no answer, as on some Macs, it holds up every server for seconds.
socket.getfqdn = lambda name="": name or "localhost"
faulthandler.dump_traceback_later(15)  # says where it hangs, should it not start

with tempfile.TemporaryDirectory(prefix="sac-sim-") as tmp:
    workdir = args.workdir or Path(tmp)
    common = {"port": args.port, "exit_delay_s": args.exit_delay, "empty": args.empty}
    sim = (Simulator(workdir, **common) if args.controller_port is None else
           AppSimulator(workdir, controller_port=args.controller_port, ingress=True, **common))
    sim.start()
    control = start_control(sim.gateway, args.control_port) if args.control_port is not None else None
    print(f"Simulator: {sim.base_url}\nToken:     {sim.token}\nOwner PIN: {OWNER_PIN}", flush=True)
    if args.controller_port is not None:
        print(f"App page:  {sim.controller_url}/", flush=True)
    if control is not None:
        print(f"Control:   http://127.0.0.1:{control.server_address[1]}", flush=True)
    faulthandler.cancel_dump_traceback_later()
    stop.wait()
    if control is not None:
        control.shutdown()
    sim.stop()
