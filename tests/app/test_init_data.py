import os
import stat

from sac_controller.init_data import ensure_token, init_data, read_token


def test_init_data_creates_private_dirs_and_token(layout):
    init_data(layout)
    for d in (layout.root, layout.sac_dir, layout.owner_root, layout.accounts_dir, layout.state_dir):
        assert d.is_dir()
        assert stat.S_IMODE(os.stat(d).st_mode) == 0o700
    token = read_token(layout.token_file)
    assert len(token) == 64 and int(token, 16) >= 0
    assert stat.S_IMODE(os.stat(layout.token_file).st_mode) == 0o600


def test_token_is_stable_and_upstream_compatible(layout):
    from tests.app.conftest import load_upstream
    api = load_upstream("owner-service/wyse_guard_api.py", "wyse_guard_api")
    first = ensure_token(layout.token_file)
    assert ensure_token(layout.token_file) == first
    assert api.ensure_api_token(layout.token_file) == first


def test_short_token_is_replaced(layout):
    layout.token_file.parent.mkdir(parents=True)
    layout.token_file.write_text("short\n")
    assert len(ensure_token(layout.token_file)) == 64
