"""Run the simulator by hand or from tests.

python -u -m contract.simulator [--port 8420] [--control-port 0] [--workdir DIR] [--empty]
The API token is written to DIR/accounts/api-token.
"""
import argparse
import signal
import tempfile
import threading
from pathlib import Path

from . import Simulator
from .control import start_control
from .fixtures import OWNER_PIN

parser = argparse.ArgumentParser()
parser.add_argument("--port", type=int, default=8420)
parser.add_argument("--control-port", type=int, default=None)
parser.add_argument("--exit-delay", type=float, default=5.0)
parser.add_argument("--workdir", type=Path, default=None)
parser.add_argument("--empty", action="store_true", help="start with no Guard (unprovisioned app)")
args = parser.parse_args()

stop = threading.Event()
signal.signal(signal.SIGTERM, lambda *_: stop.set())
signal.signal(signal.SIGINT, lambda *_: stop.set())

with tempfile.TemporaryDirectory(prefix="sac-sim-") as tmp:
    workdir = args.workdir or Path(tmp)
    sim = Simulator(workdir, port=args.port, exit_delay_s=args.exit_delay, empty=args.empty)
    sim.start()
    control = start_control(sim.gateway, args.control_port) if args.control_port is not None else None
    print(f"Simulator: {sim.base_url}\nToken:     {sim.token}\nOwner PIN: {OWNER_PIN}", flush=True)
    if control is not None:
        print(f"Control:   http://127.0.0.1:{control.server_address[1]}", flush=True)
    stop.wait()
    if control is not None:
        control.shutdown()
    sim.stop()
