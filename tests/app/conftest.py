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
