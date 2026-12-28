"""Patch 0007 applies, separates Detects from the Guard, and its delivery logic works."""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from sac_controller import detect_settings
from tests.app.conftest import ROOT, UPSTREAM_SERVER

APP = ROOT / "app/secure_alarm_companion"
PATCHES = ("0001-listen-address", "0004-safe-settings-push", "0005-tunnel-keepalive", "0006-guard-address",
           "0007-detect-settings", "0008-guard-room-name")
HARNESS = Path(__file__).with_name("detect_push_harness.cpp")


@pytest.fixture(scope="module")
def gateway(tmp_path_factory):
    source = UPSTREAM_SERVER / "owner-service/wyse_owner_service_v2.cpp"
    if not source.is_file():
        pytest.skip("upstream not fetched")
    root = tmp_path_factory.mktemp("gateway")
    (root / "owner-service").mkdir()
    shutil.copy(source, root / "owner-service")
    for name in PATCHES:
        subprocess.run(["git", "apply", "--include=owner-service/*", str(APP / f"patches/{name}.patch")],
                       cwd=root, check=True, capture_output=True)
    return (root / "owner-service" / source.name).read_text(encoding="utf-8")


def body(text, start, end="\n}\n"):
    at = text.index(start)
    return text[at:text.index(end, at) + len(end)]


def test_the_image_applies_every_patch_in_order():
    dockerfile = (APP / "Dockerfile").read_text()
    places = [dockerfile.index(f"{name}.patch") for name in PATCHES]
    assert places == sorted(places)


def test_the_two_files_stay_apart(gateway):
    uses = {m.start(): m.group(1) for m in re.finditer(r"LoadGuardSettings\((\w+)", gateway)}
    assert list(uses.values()).count("GetDetectSettingsPath") == 3  # start, subscribe, push
    timer = body(gateway, "static void CheckSettingsReloadTimer(")
    assert "GetGuardSettingsPath()" in timer and "PushSettingsToDetect" not in timer
    assert "SyncDynamicDetectsFromConfig" not in timer
    detects = body(gateway, "static void CheckDetectSettingsFile()")
    assert "SendSettingsPushPart" not in detects and "gSettingsDataVersion" not in detects


def test_the_file_has_every_setting_the_gateway_sends_to_detects(gateway):
    sent = body(gateway, "static WEAVE_ERROR BuildDetectSettingsNotification(")
    located = body(gateway, "static WEAVE_ERROR WriteDetectLocatedSettingsTrait(")
    spoken = body(gateway, "static uint64_t ResolveFixtureSpokenAnnotationId(")
    keys = body(gateway, "static WEAVE_ERROR WriteApplicationKeysTrait(")
    load = body(gateway, "static bool LoadGuardSettings(")
    parse = body(gateway, "static void ParseDetectsArray(")

    top = dict((f, k) for k, f in re.findall(r'ExtractJson\w+\(json, "(\w+)", out\.(\w+)\)', load))
    top.update((f, k) for k, f in re.findall(r'"(\w+_hex)", keyHex\)\)\n\s+HexToBytesExact\(keyHex, \d+U, out\.(\w+)',
                                             load))
    used = set(re.findall(r"\bcfg\.(\w+)", sent + keys))
    assert {top[f] for f in used} == set(detect_settings.TOP)

    each = dict((f, k) for k, f in re.findall(r'ExtractJson\w+\(obj, "(\w+)", entry\.(\w+)\)', parse))
    each.update((f, k) for k, f in re.findall(r'ExtractJson\w+\(obj, "(\w+)", val\)[^\n]*\n\s+entry\.(\w+)', parse))
    used = set(re.findall(r"\bdcfg\.(\w+)", sent + located + spoken))
    assert {each[f] for f in used} <= set(detect_settings.DETECT)
    assert set(detect_settings.DETECT) - {each[f] for f in used} <= {"node_id", "where_label"}


def test_delivery(gateway, tmp_path):
    compiler = shutil.which("c++")
    if not compiler:
        pytest.skip("no C++ compiler")
    state = body(gateway, "struct DetectWdmState {", "\n};\n")
    start = gateway.index("static void PushSettingsFileToDetect(DetectWdmState &d);")
    delivery = gateway[start:gateway.index("static void CheckSettingsReloadTimer(")]
    source = tmp_path / "h.cpp"
    source.write_text(HARNESS.read_text().replace("//@STATE@", state).replace("//@DELIVERY@", delivery))
    subprocess.run([compiler, "-std=c++11", "-Wall", "-fsanitize=address,undefined", "-o", tmp_path / "h", source],
                   check=True)
    done = subprocess.run([tmp_path / "h"], capture_output=True, text=True, env={"ASAN_OPTIONS": "detect_leaks=0"})
    assert done.stdout.endswith("ok\n"), done.stderr
    assert done.returncode == 0, done.stderr
