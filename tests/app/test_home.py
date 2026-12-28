"""The home screen's data. That it is the integration's section is checked in tests/integration."""
from sac_controller.guard_api import GuardApiError
from sac_controller.home import Home

STATUS = {"online": True, "arm_mode": "DISARMED", "device": {"node_id": "g"}, "power": {"ac_present": True},
          "detects": [{"node_id": "a", "where_label": "Den"}, {"node_id": "b", "where_label": "Attic"}, {"node_id": "c"}]}
ROOMS = {"known": True, "areas": [{"id": "hall", "name": "Hallway"}],
         "devices": [{"id": "g", "area": "hall"}, {"id": "a", "area": "hall"}, {"id": "b", "area": None}]}


class Api:
    def __init__(self, answer):
        self.answer = answer

    def status(self):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class Rooms:
    def list(self):
        return ROOMS


def get(answer):
    return Home(Api(answer), Rooms(), clock=lambda: 1.5).get()


def test_rooms_are_the_areas_of_home_assistant():
    seen = get(STATUS)
    assert seen["server_time"] == 1500
    assert seen["guard"]["room"] == "Hallway"
    assert [d["room"] for d in seen["guard"]["detects"]] == ["Hallway", None, None]


def test_no_guard_is_an_answer_too():
    assert get(GuardApiError(503, "x"))["guard"] is None
    assert get({})["guard"] is None
