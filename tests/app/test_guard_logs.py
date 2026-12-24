import io
import os
import zipfile

from sac_controller import guard_logs


def names(data):
    return sorted(zipfile.ZipFile(io.BytesIO(data)).namelist())


def test_empty_or_missing_dir_gives_an_empty_zip(layout):
    assert names(guard_logs.build_zip(layout)) == []
    layout.bdx_dir.mkdir(parents=True)
    assert names(guard_logs.build_zip(layout)) == []


def test_newest_regular_bin_files_only(layout, tmp_path):
    d = layout.bdx_dir
    d.mkdir(parents=True)
    for i in range(5):
        f = d / f"0000{i}-syslog-flintstone.bin"
        f.write_bytes(b"x" * i)
        os.utime(f, (1000 + i, 1000 + i))
    (d / "notes.txt").write_text("no")
    (d / "sub.bin").mkdir()
    secret = tmp_path / "secret.bin"
    secret.write_bytes(b"outside")
    (d / "zz-link.bin").symlink_to(secret)
    assert names(guard_logs.build_zip(layout, limit=3)) == [
        "00002-syslog-flintstone.bin", "00003-syslog-flintstone.bin", "00004-syslog-flintstone.bin"]
    assert "zz-link.bin" not in names(guard_logs.build_zip(layout))


def test_zip_includes_tunnel_logs(layout):
    layout.bdx_dir.mkdir(parents=True)
    (layout.bdx_dir / "00001-syslog.bin").write_bytes(b"g")
    layout.tunnel_log.write_text("a")
    (layout.tunnel_log.parent / "sac-tunnel.log.1").write_text("b")
    assert names(guard_logs.build_zip(layout)) == [
        "00001-syslog.bin", "sac-tunnel.log", "sac-tunnel.log.1"]


def test_zip_skips_symlinked_tunnel_log(layout, tmp_path):
    layout.state_dir.mkdir(parents=True, exist_ok=True)
    outside = tmp_path / "outside.log"
    outside.write_text("secret")
    layout.tunnel_log.symlink_to(outside)
    assert names(guard_logs.build_zip(layout)) == []


def test_zip_without_tunnel_logs(layout):
    layout.bdx_dir.mkdir(parents=True)
    (layout.bdx_dir / "00001-syslog.bin").write_bytes(b"g")
    assert names(guard_logs.build_zip(layout)) == ["00001-syslog.bin"]
