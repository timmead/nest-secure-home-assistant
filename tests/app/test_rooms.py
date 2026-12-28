"""Rooms: Home Assistant's areas, and what the Guard and the Detects are told of them."""
import json
import re
import shutil
import subprocess

import pytest

from sac_controller import room_names
from sac_controller.controller import InvalidRequest, NotReady
from sac_controller.detect_settings import DetectSettings
from sac_controller.room_names import ROOMS, SYNONYMS, nest_room
from sac_controller.rooms import RoomNotFound, Rooms
from sac_controller.settings_push import write_gateway_file
from tests.app.conftest import load_upstream
from tests.app.test_detect_patch import body, gateway  # noqa: F401 - the patched source

GUARD, DOOR, WINDOW = "18b4300000000001", "18b4300000000aaa", "18b4300000000bbb"
SAVED = {"timezone_name": "UTC", "detects": [{"node_id": DOOR.upper(), "where_id": 0, "where_label": "Entryway"},
                                             {"node_id": WINDOW, "where_id": 0, "where_label": "Entryway"}],
         "where_id": 2, "guard_room": "Hallway"}


@pytest.mark.parametrize("name,nest", [
    ("Entry", "Entryway"), ("Ensuite", "Bathroom"), ("En-suite", "Bathroom"), ("En Suite", "Bathroom"),
    ("ENTRYWAY", "Entryway"), (" living  room ", "Living Room"), ("Lounge", "Living Room"), ("Kids' Room", "Kids Room"),
    ("Children's Bedroom", "Kids Room"), ("Main Bedroom", "Master Bedroom"), ("W.C.", "Bathroom"),
    ("Bedroom 2", "Bedroom"), ("2nd Bedroom", "Bedroom"), ("Tim's Bedroom", "Bedroom"), ("Tims Bedroom", "Bedroom"),
    ("Tim Bedroom 2", "Bedroom"), ("Tim's Master Bedroom", "Master Bedroom"), ("Blue Bathroom", "Bathroom"),
    ("Bathroom Upstairs", "Bathroom"), ("Anns Study", "Office"), ("Bike Shed 2", "Shed"), ("Concert Hall", None),
    ("Watershed", None), ("Bathroom Cabinet", None), ("James’ Office", "Office"),
    ("Guest Bedroom", "Guest Room"), ("Guest Bathroom", "Bathroom"), ("Kids' Bathroom", "Bathroom"),
    ("Upstairs Hallway", "Hallway"), ("Upstairs", "Upstairs"), ("Back Porch", "Entryway"), ("Garden Shed", "Shed"),
    ("Föyer", "Entryway"), ("Laundry", None), ("Garden", None), ("Back door", None), ("Hallmark", None),
    ("Office Supplies", None), ("Bedroom Closet", None), ("5", None), ("", None), ("廊下", None),
])
def test_names(name, nest):
    assert ROOMS.get(nest_room(name)) == nest


def test_an_alias_decides_before_a_similar_name():
    assert ROOMS[nest_room("Snug", ["Family Room"])] == "Family Room"
    assert ROOMS[nest_room("Kitchen", ["Den"])] == "Kitchen"
    assert ROOMS[nest_room("Utility", ["Laundry", "Cellar"])] == "Basement"


def test_the_table():
    api = load_upstream("owner-service/wyse_guard_api.py", "wyse_guard_api")
    assert api.PREDEFINED_WHERES.items() <= ROOMS.items()
    words = [w for also in SYNONYMS.values() for w in also]
    assert len(words) == len(set(words)) and not set(words) & set(room_names._EXACT)
    assert [w for w in words if room_names._plain(w) != w] == []
    assert set(SYNONYMS) == set(ROOMS.values()) >= {room for room, _ in room_names.PATTERNS}


def test_the_gateway_can_speak_every_room(gateway):  # noqa: F811
    spoken = body(gateway, "static bool IsSupportedWhereSpokenId(")
    assert {int(n): name for n, name in re.findall(r"case (\d+):\s*// ([\w ]+)", spoken)} == ROOMS


def area(key, name, *aliases):
    return {"id": key, "name": name, "aliases": list(aliases)}


def device(node, where, kind="detect"):
    return {"id": node, "name": f"Device {node[-3:]}", "kind": kind, "area": where}


AREAS = [area("ens", "Ensuite"), area("util", "Utility"), area("hall", "Hall")]


@pytest.fixture
def world(layout):
    layout.sac_dir.mkdir(parents=True, exist_ok=True)
    return layout


def make(layout, settings=SAVED):
    return Rooms(layout, read_settings=lambda: settings)


def sync(rooms, *devices, areas=AREAS, done=()):
    rooms.sync(areas, list(devices), list(done), "d1")


def test_until_home_assistant_has_sent_its_areas_nothing_changes(world):
    rooms = make(world)
    assert rooms.applied(SAVED) is SAVED
    assert rooms.state() == {"digest": None, "wanted": {}, "was": "Hallway"}
    assert rooms.list() == {"known": False, "areas": [], "devices": []}
    with pytest.raises(NotReady):
        rooms.set(GUARD, "ens")


def test_what_the_guard_and_the_detects_are_told(world):
    rooms = make(world)
    sync(rooms, device(GUARD, "ens", "guard"), device(DOOR, "util"))
    told = rooms.applied(SAVED)
    assert (told["where_id"], told["guard_room"]) == (9, "Bathroom")
    assert told["detects"][0] == {"node_id": DOOR.upper(), "where_id": -1, "where_label": "Utility"}
    # Home Assistant does not have this one yet, and upstream would call its room Entryway.
    assert (told["detects"][1]["where_id"], told["detects"][1]["where_label"]) == (-1, "")
    assert told["timezone_name"] == "UTC" and SAVED["where_id"] == 2
    assert rooms.state()["was"] is None
    sync(rooms, device(GUARD, None, "guard"), device(DOOR, None))
    told = rooms.applied(SAVED)
    assert (told["where_id"], told["guard_room"]) == (None, "")
    assert (told["detects"][0]["where_id"], told["detects"][0]["where_label"]) == (-1, "")
    assert rooms.applied({}) == {}


def test_a_request_waits_for_home_assistant(world):
    rooms = make(world)
    sync(rooms, device(DOOR, "hall"), device(GUARD, "ens", "guard"))
    listed = rooms.set(DOOR, "util")
    assert [(d["id"], d["area"], d["pending"]) for d in listed["devices"]] == [
        (GUARD, "ens", False), (DOOR, "util", True)]
    assert {a["name"]: a["spoken"] for a in listed["areas"]} == {
        "Ensuite": "Bathroom", "Utility": None, "Hall": "Hallway"}
    assert rooms.applied(SAVED)["detects"][0]["where_label"] == "Hallway"  # not before it is so
    first = rooms.state()["wanted"][DOOR]
    assert first["area"] == "util"
    rooms = make(world)  # a restart keeps it
    assert rooms.state()["wanted"] == {DOOR: first}
    rooms.set(DOOR, "")
    second = rooms.state()["wanted"][DOOR]
    assert second["area"] is None
    # The answer to the first request does not answer the second.
    sync(rooms, device(DOOR, "util"), device(GUARD, "ens", "guard"), done=[first["id"]])
    assert rooms.state()["wanted"] == {DOOR: second}
    sync(rooms, device(DOOR, None), device(GUARD, "ens", "guard"), done=[second["id"]])
    assert rooms.state()["wanted"] == {} and not any(d["pending"] for d in rooms.list()["devices"])


def test_a_request_for_what_is_gone_is_dropped(world):
    rooms = make(world)
    sync(rooms, device(DOOR, None), device(WINDOW, None))
    rooms.set(DOOR, "util")
    rooms.set(WINDOW, "ens")
    sync(rooms, device(DOOR, None), areas=[area("ens", "Ensuite")])
    assert rooms.state()["wanted"] == {}


@pytest.mark.parametrize("node,where,field", [("nope", "util", "device"), (DOOR, "nope", "area")])
def test_unknown(world, node, where, field):
    rooms = make(world)
    sync(rooms, device(DOOR, None))
    with pytest.raises(RoomNotFound) as err:
        rooms.set(node, where)
    assert err.value.field == field and rooms.state()["wanted"] == {}


@pytest.mark.parametrize("areas,devices", [
    ([{"id": "a"}], []), ([area("a", "A", 5)], []), (["a"], []), ([], [device(DOOR, "a")]),
    ([], [device(DOOR, None, "lamp")]), ([], [{}]),
])
def test_an_odd_list_is_refused_whole(world, areas, devices):
    rooms = make(world)
    with pytest.raises(InvalidRequest):
        rooms.sync(areas, devices, [], "d")
    assert rooms.state()["digest"] is None


@pytest.mark.parametrize("text", ["{", "[]", "{}", '{"digest": "d", "areas": [], "devices": [{}], "wanted": {}}'])
def test_a_damaged_record_is_sent_again(world, text):
    world.rooms_file.write_text(text)
    assert make(world).state()["digest"] is None


# -- through the gateway's own code --

HARNESS = r"""
#include <cassert>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <fstream>
#include <iostream>
#include <iterator>
#include <string>
#include <vector>
typedef int WEAVE_ERROR; typedef int TLVType;
#define SuccessOrExit(e) do { if (e) return 1; } while (0)
static const int kTLVType_NotSpecified = 0, kTLVType_Array = 1, AnonymousTag = 99;
static int ContextTag(int t) { return t; }
namespace LittleEndian {
static void Put16(uint8_t *p, uint16_t v) { p[0] = v & 255; p[1] = v >> 8; }
static void Put64(uint8_t *p, uint64_t v) { for (int i = 0; i < 8; ++i) p[i] = (v >> (8 * i)) & 255; }
}
struct Writer {
    int PutBytes(int t, const uint8_t *p, size_t n) { assert(n == 10 && p[0] == 7); printf(" %d:id=%d", t, p[2]); return 0; }
    int PutString(int t, const char *s) { printf(" %d:%s", t, s); return 0; }
    int StartContainer(int, int, int &) { return 0; }
    int EndContainer(int) { return 0; }
};
struct Config { int32_t whereAnnotationId = -1; std::string guardRoom; };
static bool PushTraitAllowed(const Config &, uint32_t) { return true; }
static int BeginServiceDataElement(Writer &, uint32_t, uint64_t, uint64_t, int &, int &) { printf("trait"); return 0; }
//@CODE@
static int guard(const Config &cfg) {
    Writer writer; int err = 0, traitCountOut = 0; uint64_t guardNodeId = 1, dataVer = 1;
//@TRAIT@
    return err;
}
static std::string read(const char *path) {
    std::ifstream f(path); return std::string(std::istreambuf_iterator<char>(f), std::istreambuf_iterator<char>());
}
int main(int, char **argv) {
    std::string json = read(argv[1]); Config cfg; int64_t val = 0;
    if (ExtractJsonInt64(json, "where_id", val) && val >= 0 && val <= 65535) cfg.whereAnnotationId = val;
    ExtractJsonString(json, "guard_room", cfg.guardRoom);
    guard(cfg); printf("\n");
    std::vector<DetectSettingsEntry> detects; ParseDetectsArray(read(argv[2]), detects);
    for (auto &d : detects) printf("%d %s\n", d.whereAnnotationId, d.whereLabel.c_str());
}
"""


@pytest.fixture(scope="module")
def reads(gateway, tmp_path_factory):  # noqa: F811
    compiler = shutil.which("c++")
    if not compiler:
        pytest.skip("no C++ compiler")
    code = "\n".join([body(gateway, "struct DetectSettingsEntry", "\n};\n"),
                      *(body(gateway, f"static {head}(") for head in (
                          "bool ExtractJsonString", "bool ExtractJsonInt64", "bool ExtractJsonBool",
                          "bool IsSupportedWhereSpokenId", "void ParseDetectsArray"))])
    trait = body(gateway, "    if ((cfg.whereAnnotationId >= 0 || !cfg.guardRoom.empty())", "\n    }\n")
    root = tmp_path_factory.mktemp("rooms")
    (root / "h.cpp").write_text(HARNESS.replace("//@CODE@", code).replace("//@TRAIT@", trait))
    subprocess.run([compiler, "-std=c++11", "-o", root / "h", root / "h.cpp"], check=True)

    def run(layout, settings):
        layout.sac_dir.mkdir(parents=True, exist_ok=True)
        write_gateway_file(layout, settings, "235a2103", 7)
        DetectSettings(layout).update(settings)
        done = subprocess.run([root / "h", layout.gateway_settings_file, layout.detect_settings_file],
                              check=True, capture_output=True, encoding="utf-8")
        return done.stdout.splitlines()
    return run


@pytest.mark.parametrize("name,told,label", [
    ("Ensuite", "trait 2:id=9 5:Bathroom 99:id=9", "9 Bathroom"),
    ("Büro [oben] \"2\"", "trait 5:Büro (oben) '2'", "-1 Büro (oben) '2'"),
    ("x\", \"where_id\": 5, \"y", "trait 5:x', 'where_id': 5, 'y", "-1 x', 'where_id': 5, 'y"),
])
def test_what_the_gateway_reads(world, reads, name, told, label):
    rooms = make(world)
    sync(rooms, device(GUARD, "a", "guard"), device(DOOR, "a"), areas=[area("a", name)])
    assert reads(world, rooms.applied(SAVED)) == [told, label, "-1 "]


def test_a_new_detect_waits_for_its_device(world):
    rooms, new = make(world), "18b43000000000aa"
    sync(rooms, device(GUARD, None, "guard"))
    rooms.expect(new, "hall")
    rooms.expect(DOOR, "nowhere")  # the area is gone in the meantime
    [(node, request)] = rooms.state()["wanted"].items()
    assert (node, request["area"]) == (new, "hall")
    told = rooms.applied({"detects": [{"node_id": new}]})
    assert told["detects"][0]["where_label"] == "Hallway"  # at once, so that it connects with it
    rooms = make(world)  # a restart keeps it
    sync(rooms, device(GUARD, None, "guard"))
    assert new in rooms.state()["wanted"]
    sync(rooms, device(GUARD, None, "guard"), device(new, "hall"), done=[request["id"]])
    assert rooms.state()["wanted"] == {}
    rooms.expect(new, "util")
    rooms.forget(new)
    assert rooms.state()["wanted"] == {}


@pytest.mark.parametrize("settings", [SAVED, {"detects": SAVED["detects"]}])
def test_a_guard_without_a_room_does_not_get_a_detects(world, reads, settings):
    rooms = make(world)
    sync(rooms, device(GUARD, None, "guard"), device(DOOR, None))
    assert reads(world, rooms.applied(settings)) == ["", "-1 ", "-1 "]
