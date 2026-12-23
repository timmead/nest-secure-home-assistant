"""The ingress page's inline script must parse: a syntax error blanks the whole page.

0.2.2 shipped with a stray fragment of the old enrol form handler after the new
one, so `node --check` failed and the page never loaded its state.
"""
import shutil
import subprocess
from importlib import resources

import pytest


def test_inline_script_parses(tmp_path):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not installed")
    page = resources.files("sac_controller").joinpath("page.html").read_text(encoding="utf-8")
    assert page.count("<script>") == 1
    script = page[page.index("<script>") + len("<script>"):page.index("</script>")]
    path = tmp_path / "page.js"
    path.write_text(script, encoding="utf-8")
    proc = subprocess.run([node, "--check", str(path)], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr
