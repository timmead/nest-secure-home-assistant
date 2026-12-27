import json
import stat

import pytest

from sac_controller.detect_settings import DetectSettings
from sac_controller.settings_push import for_gateway

NODE = "18b4300000000aaa"
DETECT = {"node_id": NODE, "major_fixture_type": 1, "where_label": "Entryway", "fixture_label": "Front Door",
          "motion_enabled": True, "chime_sound": 1, "home_enabled": True}
SETTINGS = {"users": [{"name": "Ann", "pin": "424242"}], "pin": "424242", "fabric_secret_hex": "ab" * 36,
            "epoch_key_hex": "cd" * 32, "pet_rejection_enabled": True, "version": 9, "detects": [DETECT]}


class World:
    def __init__(self, layout):
        self.layout, self.now = layout, 1_800_000_000.0
        self.box = DetectSettings(layout, clock=lambda: self.now)

    def file(self):
        return json.loads(self.layout.detect_settings_file.read_text())

    def gateway(self, **state):
        self.layout.state_dir.mkdir(parents=True, exist_ok=True)
        self.layout.detects_state_file.write_text(json.dumps({"detects": {NODE: state}}))

    def state(self):
        [one] = self.box.status(SETTINGS)
        return one["state"], one["reason"]


@pytest.fixture
def world(layout):
    return World(layout)


def test_no_file_without_detects(world):
    world.box.update({**SETTINGS, "detects": []})
    world.box.update({})
    assert not world.layout.detect_settings_file.exists()


def test_only_what_detects_need(world):
    world.box.update(SETTINGS)
    text = world.layout.detect_settings_file.read_text()
    assert "424242" not in text and "fabric" not in text and "Ann" not in text
    assert text.startswith('{\n  "version"') or text.startswith('{"version"')
    assert world.file()["epoch_key_hex"] == "cd" * 32 and world.file()["pet_rejection_enabled"] is True
    assert set(world.file()["detects"][0]) == set(DETECT) - {"chime_sound", "home_enabled"}
    assert stat.S_IMODE(world.layout.detect_settings_file.stat().st_mode) == 0o600


def test_written_only_when_a_detect_would_notice(world):
    world.box.update(SETTINGS)
    before, inode = world.file(), world.layout.detect_settings_file.stat().st_ino
    world.now += 60
    world.box.update({**SETTINGS, "version": 10, "users": [], "detects": [{**DETECT, "chime_sound": 2}]})
    assert world.file() == before and world.layout.detect_settings_file.stat().st_ino == inode
    world.box.update({**SETTINGS, "pet_rejection_enabled": False})
    assert world.file()["version"] == before["version"] + 60


def test_the_version_always_rises(world):
    world.box.update(SETTINGS)
    first = world.file()["version"]
    world.now -= 1000  # the clock was set back
    world.box.update(SETTINGS, again=True)
    assert world.file()["version"] == first + 1


def test_removing_the_last_detect_empties_the_list(world):
    world.box.update(SETTINGS)
    world.box.update({**SETTINGS, "detects": []})
    assert world.file()["detects"] == []


def test_a_damaged_file_is_written_again(world):
    world.box.update(SETTINGS)
    good = world.file()
    for damage in ("{", "[]", '{"version": "x"}'):
        world.layout.detect_settings_file.write_text(damage)
        world.box.update(SETTINGS)
        assert world.file()["detects"] == good["detects"]


def test_states(world):
    assert world.state() == ("pending", "detect_offline")
    world.box.update(SETTINGS)
    version = world.file()["version"]
    assert world.state() == ("pending", "detect_offline")
    world.gateway(counter_sub_confirmed=True, sac_settings_sent=version)
    assert world.state() == ("pending", None)
    world.gateway(counter_sub_confirmed=True, sac_settings_acked=version)
    assert world.state() == ("delivered", None)
    world.gateway(counter_sub_confirmed=True, sac_settings_acked=version - 1, sac_settings_refused=version)
    assert world.state() == ("refused", None)
    world.box.update(SETTINGS, again=True)
    assert world.state() == ("pending", None)  # that was an answer to the older version
    assert world.box.status(SETTINGS)[0]["name"] == "Entryway Front Door"


def test_brackets_in_names_do_not_cut_the_lists():
    """Upstream's parser ends a list at a "]" and an entry at a "}", also inside a name."""
    sent = for_gateway({"users": [{"name": "Ann ]}", "pin": "1", "user_id": "a"}],
                        "detects": [{"node_id": NODE, "where_label": "Den [back] {1}"}], "guard_room": "x]"})
    text = json.dumps(sent)
    assert "Ann" not in text and sent["users"] == [{"user_id": "a", "pin": "1"}]
    assert sent["detects"][0]["where_label"] == "Den (back) (1)"
    assert text.count("[") == text.count("]") == 2 and sent["guard_room"] == "x)"
    assert for_gateway({"guard_room": 'Ann\'s "Den" \\ 5\n'}) == {"guard_room": "Ann's 'Den' / 5 "}
