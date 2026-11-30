import json
import urllib.error
import urllib.request

import pytest

from contract.simulator import Simulator


@pytest.fixture
def sim(tmp_path):
    simulator = Simulator(tmp_path, exit_delay_s=0.5)
    simulator.start()
    yield simulator
    simulator.stop()


def api(sim, method, path, body=None, auth=True):
    """Call the simulator. Returns (status, parsed JSON body)."""
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(sim.base_url + path, data=data, method=method)
    if auth:
        req.add_header("Authorization", f"Bearer {sim.token}")
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode())
