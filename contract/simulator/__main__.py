"""Run the simulator by hand: python -m contract.simulator [--port 8420]"""
import argparse
import tempfile
import time
from pathlib import Path

from . import Simulator
from .fixtures import OWNER_PIN

parser = argparse.ArgumentParser()
parser.add_argument("--port", type=int, default=8420)
parser.add_argument("--exit-delay", type=float, default=5.0)
args = parser.parse_args()

with tempfile.TemporaryDirectory(prefix="sac-sim-") as tmp:
    sim = Simulator(Path(tmp), port=args.port, exit_delay_s=args.exit_delay)
    sim.start()
    print(f"Simulator: {sim.base_url}\nToken:     {sim.token}\nOwner PIN: {OWNER_PIN}")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        sim.stop()
