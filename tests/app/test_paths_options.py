import json
from pathlib import Path

from sac_controller.options import Options, advertise_host_problem, load_options
from sac_controller.paths import Layout


def test_layout_matches_upstream_layout(layout):
    r = layout.root
    assert layout.identity_dir == r / "service-identity-v2"
    assert layout.owner_root == r / "owner-service-v2"
    assert layout.accounts_db == r / "owner-service-v2/accounts/accounts.sqlite"
    assert layout.settings_file == r / "owner-service-v2/accounts/guard-settings.json"
    assert layout.token_file == r / "owner-service-v2/accounts/api-token"
    assert layout.state_file == r / "owner-service-v2/state/guard-wdm-state.json"
    assert layout.history_db == r / "owner-service-v2/state/guard-history.sqlite"
    assert layout.command_file == r / "owner-service-v2/state/guard-command.json"
    assert layout.command_result_file == r / "owner-service-v2/state/guard-command-result.json"
    assert layout.certs_dir == r / "owner-service-v2/gateway/certs"
    assert layout.role_dir("pairing") == r / "owner-service-v2/pairing"
    assert layout.provisioning_file == r / "sac/provisioning.json"
    assert layout.enrolled_file == r / "sac/enrolled.json"
    assert layout.arm_history_file == r / "sac/arm-history.json"
    assert layout.pending_disarm_file == r / "sac/pending-disarm.json"
    assert layout.lock_links_file == r / "sac/lock-links.json"


def test_layout_from_env(monkeypatch, tmp_path):
    monkeypatch.setenv("SAC_DATA_ROOT", str(tmp_path))
    assert Layout.from_env().root == tmp_path
    monkeypatch.delenv("SAC_DATA_ROOT")
    assert Layout.from_env().root == Path("/data/nest-guard-controller")


def test_upstream_defaults_resolve_into_layout_via_symlink(layout, tmp_path):
    # The image links /var/lib/nest-guard-controller -> /data/nest-guard-controller.
    from tests.app.conftest import load_upstream
    api = load_upstream("owner-service/wyse_guard_api.py", "wyse_guard_api")
    prefix = Path("/var/lib/nest-guard-controller")
    for name in ("STATE_FILE", "SETTINGS_FILE", "ACCOUNTS_DB", "TOKEN_FILE",
                 "HISTORY_DB", "COMMAND_FILE", "COMMAND_RESULT_FILE"):
        upstream = getattr(api, "DEFAULT_" + name)
        ours = getattr(layout, name.lower())
        assert upstream.relative_to(prefix) == ours.relative_to(layout.root), name


def test_load_options(tmp_path):
    p = tmp_path / "options.json"
    assert load_options(p) == Options(advertise_host="", log_level="info")
    p.write_text(json.dumps({"advertise_host": " 192.168.1.20 ", "log_level": "debug"}))
    assert load_options(p) == Options(advertise_host="192.168.1.20", log_level="debug")


def test_advertise_host_problem():
    assert advertise_host_problem("192.168.1.20") is None
    assert advertise_host_problem("homeassistant.local") is None
    assert "not set" in advertise_host_problem("") and "could not be detected" in advertise_host_problem("")
    assert advertise_host_problem("fd00::1") is not None
    assert advertise_host_problem("1.2.3") is not None
    assert advertise_host_problem("bad host") is not None


def test_unreadable_options_use_defaults(tmp_path, monkeypatch, caplog):
    p = tmp_path / "options.json"
    p.write_text("{}")

    def denied(self, *a, **k):
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(type(p), "read_text", denied)
    opts = load_options(p)
    assert opts == Options(advertise_host="", log_level="info")
    assert advertise_host_problem(opts.advertise_host) is not None
    assert "cannot read" in caplog.text


def test_tunnel_log_path(layout):
    assert layout.tunnel_log == layout.state_dir / "sac-tunnel.log"


def test_guard_addr_file_path(layout):
    assert layout.guard_addr_file == layout.state_dir / "guard-addr.json"
