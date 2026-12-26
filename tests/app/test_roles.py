import pytest

from sac_controller import exec_role, provisioning, roles
from sac_controller.provisioning import Provisioning
from sac_controller.roles import guard_api_command, role_argv, role_env, setpriv_prefix
from tests.app.test_staging import Recorder, fake_identity

PROV = Provisioning("18b430000000a001", "0011223344556677", "192.168.1.20")


def test_setpriv_prefixes():
    assert setpriv_prefix(net_admin=False) == [
        "setpriv", "--reuid=sac", "--regid=sac", "--init-groups",
        "--inh-caps=-all", "--bounding-set=-all", "--no-new-privs"]
    assert setpriv_prefix(net_admin=True) == [
        "setpriv", "--reuid=sac", "--regid=sac", "--init-groups",
        "--inh-caps=-all,+net_admin", "--ambient-caps=-all,+net_admin",
        "--bounding-set=-all,+net_admin", "--no-new-privs"]


def test_directory_env(layout):
    env = role_env("directory", layout, PROV)
    assert env["WYSE_LISTEN_PORT"] == "11098"
    assert env["WYSE_ADVERTISE_HOST"] == env["WYSE_GATEWAY_HOST"] == env["WYSE_PAIRING_HOST"] == "192.168.1.20"
    assert env["WYSE_GATEWAY_PORT"] == "11096"
    assert env["WYSE_PAIRING_PORT"] == "11097"
    assert env["WYSE_ALLOWED_GUARD_NODE_ID"] == "18b430000000a001"
    assert "GUARD_ENROLLMENT_DB" not in env


def test_pairing_env(layout):
    env = role_env("pairing", layout, PROV)
    assert env["WYSE_LISTEN_PORT"] == "11097"
    assert env["GUARD_ENROLLMENT_DB"] == str(layout.accounts_db)
    assert env["WYSE_ALLOWED_GUARD_NODE_ID"] == "18b430000000a001"


def test_gateway_env(layout):
    env = role_env("gateway", layout, PROV)
    assert "WYSE_LISTEN_PORT" not in env  # keeps compiled-in 11095 (ADR 0001)
    assert env["WYSE_CERT_DIR"] == str(layout.certs_dir)
    assert env["GUARD_ENROLLMENT_DB"] == str(layout.accounts_db)
    assert env["WYSE_WDM_STATE_PATH"] == str(layout.state_file)
    assert env["WYSE_GUARD_SETTINGS_PATH"] == str(layout.gateway_settings_file)
    assert env["WYSE_GUARD_SETTINGS_PATH"].endswith("sac/gateway-settings.json")
    assert env["WYSE_ALLOWED_GUARD_NODE_ID"] == "18b430000000a001"


def test_no_role_env_leaks_container_secrets(layout, monkeypatch):
    monkeypatch.setenv("SUPERVISOR_TOKEN", "secret")
    for role in ("directory", "pairing", "gateway"):
        assert "SUPERVISOR_TOKEN" not in role_env(role, layout, PROV)
    assert "SUPERVISOR_TOKEN" not in guard_api_command(layout)[1]


def test_role_argv(layout):
    argv = role_argv("gateway", layout, PROV)
    assert argv[: len(setpriv_prefix(net_admin=True))] == setpriv_prefix(net_admin=True)
    tail = argv[len(setpriv_prefix(net_admin=True)):]
    rd = layout.role_dir("gateway")
    assert tail == ["--", "/usr/local/bin/owner-service-v2", "--role", "gateway",
                    "--node-id", "18b4300200000011", "--fabric-id", "0011223344556677",
                    "--node-cert", str(rd / "cert.weave"), "--node-key", str(rd / "key.weave"),
                    "--no-ca-cert"]
    assert role_argv("directory", layout, PROV)[: 7] == setpriv_prefix(net_admin=False)
    assert "18b4300200000001" in role_argv("directory", layout, PROV)
    assert "18b4300200000010" in role_argv("pairing", layout, PROV)


def test_guard_api_command(layout):
    argv, env = guard_api_command(layout)
    assert argv[:7] == setpriv_prefix(net_admin=False)
    assert argv[7:] == ["--", "/usr/bin/python3", "-m", "sac_controller.api_launcher",
                        "--host", "0.0.0.0", "--port", "8420"]
    assert env["SAC_DATA_ROOT"] == str(layout.root)
    assert env["PYTHONPATH"] == "/opt/sac/controller"


def test_wait_for_provisioning_blocks_until_staged(layout, tmp_path):
    sleeps = []

    def sleep(s):
        sleeps.append(s)
        if len(sleeps) == 2:
            provisioning.save(layout, PROV)
        if len(sleeps) == 3:
            fake_identity(layout)
            from sac_controller.staging import stage
            stage(layout, enrollment_dir=tmp_path, run=Recorder(layout))

    assert exec_role.wait_for_provisioning(layout, "gateway", sleep=sleep) == PROV
    assert sleeps == [2.0, 2.0, 2.0]


def test_exec_role_rejects_unknown_role():
    with pytest.raises(SystemExit):
        exec_role.main(["nonsense"])


def test_wait_for_provisioning_survives_a_corrupt_record(layout, tmp_path, capsys):
    layout.provisioning_file.parent.mkdir(parents=True)
    layout.provisioning_file.write_text("")  # torn: created, never written
    sleeps = []

    def sleep(s):
        sleeps.append(s)
        if len(sleeps) == 3:  # still corrupt after several polls: it must keep waiting
            provisioning.save(layout, PROV)
            fake_identity(layout)
            from sac_controller.staging import stage
            stage(layout, enrollment_dir=tmp_path, run=Recorder(layout))

    assert exec_role.wait_for_provisioning(layout, "gateway", sleep=sleep) == PROV
    assert len(sleeps) == 3
    out = capsys.readouterr().out
    assert out.count("provisioning record is unreadable") == 1  # logged once


def test_gateway_exec_clears_leftover_settings_files(layout, monkeypatch):
    monkeypatch.setattr(exec_role.Layout, "from_env", classmethod(lambda cls: layout))
    monkeypatch.setattr(exec_role, "wait_for_provisioning", lambda layout, role: PROV)
    monkeypatch.setattr(exec_role, "role_argv", lambda *a: ["gw"])
    monkeypatch.setattr(exec_role, "role_env", lambda *a: {})
    monkeypatch.setattr(exec_role.os, "execvpe", lambda *a: None)
    layout.sac_dir.mkdir(parents=True, exist_ok=True)
    layout.gateway_settings_file.write_text("{}")
    tmp = layout.sac_dir / ".gateway-settings.json.xyz"
    tmp.write_text("{}")
    exec_role.main(["gateway"])
    assert not layout.gateway_settings_file.exists() and not tmp.exists()
    exec_role.main(["gateway"])  # absent files never raise


def test_other_roles_leave_the_settings_file_alone(layout, monkeypatch):
    monkeypatch.setattr(exec_role.Layout, "from_env", classmethod(lambda cls: layout))
    monkeypatch.setattr(exec_role, "wait_for_provisioning", lambda layout, role: PROV)
    monkeypatch.setattr(exec_role, "role_argv", lambda *a: ["x"])
    monkeypatch.setattr(exec_role, "role_env", lambda *a: {})
    monkeypatch.setattr(exec_role.os, "execvpe", lambda *a: None)
    layout.sac_dir.mkdir(parents=True, exist_ok=True)
    layout.gateway_settings_file.write_text("{}")
    exec_role.main(["pairing"])
    assert layout.gateway_settings_file.exists()


def test_guard_api_env_pins_sse_keepalive(layout):
    _, env = roles.guard_api_command(layout)
    assert env["NSR_SSE_KEEPALIVE_SEC"] == "15"


def test_gateway_env_names_tunnel_log(layout):
    assert role_env("gateway", layout, PROV)["SAC_TUNNEL_LOG"] == str(layout.tunnel_log)
    for role in ("directory", "pairing"):
        assert "SAC_TUNNEL_LOG" not in role_env(role, layout, PROV)


def test_gateway_env_names_guard_addr_file(layout):
    assert role_env("gateway", layout, PROV)["SAC_GUARD_ADDR_FILE"] == str(layout.guard_addr_file)
    for role in ("directory", "pairing"):
        assert "SAC_GUARD_ADDR_FILE" not in role_env(role, layout, PROV)
