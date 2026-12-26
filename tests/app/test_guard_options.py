import pytest

from sac_controller import guard_options as mod
from sac_controller.controller import Conflict, InvalidRequest, NotReady
from sac_controller.guard_api import GuardApiError
from sac_controller.guard_options import FIELDS, GuardOptions, Unreachable
from tests.app.conftest import load_upstream

SAVED = {"exit_allowance_sec": 60, "prealarm_home_sec": 30, "prealarm_away_sec": 30,
         "arming_requires_auth": False, "motion_detection_enabled": True, "home_motion_enabled": False,
         "away_motion_enabled": True, "pet_rejection_enabled": False, "bypass_feature_enabled": True,
         "microphone_enabled": True, "home_glass_break_enabled": False, "away_glass_break_enabled": True,
         "where_id": None, "guard_room": "", "guard_label": "Nest Guard"}


class FakeApi:
    def __init__(self):
        self.saved, self.puts, self.fail = dict(SAVED), [], None

    def guard_options(self):
        if self.fail:
            raise self.fail
        return dict(self.saved)

    def put_guard_options(self, values):
        self.puts.append(values)
        self.saved.update(values)


@pytest.fixture
def api():
    return FakeApi()


@pytest.fixture
def options(api):
    return GuardOptions(api, ready=lambda: True)


def test_get(options):
    answer = options.get()
    assert set(answer["values"]) == set(FIELDS) == set(answer["fields"])
    assert "guard_label" not in answer["values"]


def test_set_sends_only_the_changes(options, api):
    before = options.get()
    after = options.set(before["revision"], {"exit_allowance_sec": 30, "where_id": 4})
    assert api.puts == [{"exit_allowance_sec": 30, "where_id": 4}]
    assert after["values"]["exit_allowance_sec"] == 30 and after["revision"] != before["revision"]


def test_an_old_revision_is_a_conflict(options, api):
    old = options.get()["revision"]
    options.set(old, {"exit_allowance_sec": 30})
    with pytest.raises(Conflict):
        options.set(old, {"exit_allowance_sec": 45})
    assert len(api.puts) == 1


def test_other_saved_things_do_not_change_the_revision(options, api):
    old = options.get()["revision"]
    api.saved["guard_label"] = "x"
    assert options.get()["revision"] == old


@pytest.mark.parametrize("values,field", [
    ({"exit_allowance_sec": 31}, "exit_allowance_sec"),  # upstream would save 30
    ({"exit_allowance_sec": True}, "exit_allowance_sec"),
    ({"prealarm_home_sec": 10}, "prealarm_home_sec"),
    ({"microphone_enabled": 1}, "microphone_enabled"),
    ({"where_id": None}, "where_id"), ({"where_id": 17}, "where_id"),
    ({"guard_label": "x"}, "values"),
    ({"microphone_enabled": False, "home_glass_break_enabled": True}, "home_glass_break_enabled"),
])
def test_refused_values(options, api, values, field):
    with pytest.raises(InvalidRequest) as err:
        options.set(options.get()["revision"], values)
    assert err.value.field == field and api.puts == []


def test_not_before_setup_and_not_without_the_api(options, api):
    with pytest.raises(NotReady):
        GuardOptions(api, ready=lambda: False).get()
    api.fail = GuardApiError(0, "not reachable")
    with pytest.raises(Unreachable):
        options.get()


def test_the_choices_are_upstreams():
    api = load_upstream("owner-service/wyse_guard_api.py", "wyse_guard_api")
    assert mod.EXIT_S == api.VALID_EXIT_DELAYS_SEC and mod.ENTRY_S == api.VALID_PREALARM_DELAYS_SEC
    assert mod.ROOMS == api.PREDEFINED_WHERES
    assert set(api.DEFAULT_GUARD_OPTIONS) - set(FIELDS) == {"guard_room", "guard_label"}
    for name, value in api.DEFAULT_GUARD_OPTIONS.items():
        if name in FIELDS and value is not None:
            assert mod._allowed(name, value), name
