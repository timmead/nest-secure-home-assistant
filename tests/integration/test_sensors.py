from datetime import timedelta

from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from .conftest import make_entry, wait_for

GUARD = "18b4300000000001"
DETECT = "18b4300000000002"


def entity_id(hass, platform, unique_id):
    return er.async_get(hass).async_get_entity_id(platform, "secure_alarm_companion", unique_id)


def state(hass, platform, unique_id):
    return hass.states.get(entity_id(hass, platform, unique_id))


async def setup(hass, s, **extra):
    entry = make_entry(s, **extra)
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_guard_sensors(hass, sim):
    await setup(hass, sim)
    assert state(hass, "binary_sensor", f"{GUARD}_power").state == "on"
    assert state(hass, "binary_sensor", f"{GUARD}_tamper").state == "off"
    assert state(hass, "binary_sensor", f"{GUARD}_problem").state == "off"
    assert state(hass, "binary_sensor", f"{GUARD}_battery_low").state == "off"
    assert state(hass, "sensor", f"{GUARD}_battery").state == "100"
    await sim.control(hass, "/sim/guard", ac_present=False)
    await wait_for(hass, lambda: state(hass, "binary_sensor", f"{GUARD}_power").state == "off")
    # On battery: the level is still known, and the problem sensor says why it is on.
    assert state(hass, "sensor", f"{GUARD}_battery").state == "100"
    problem = state(hass, "binary_sensor", f"{GUARD}_problem")
    assert problem.state == "on"
    assert [i["label"] for i in problem.attributes["issues"]] == ["Mains power disconnected"]
    await sim.control(hass, "/sim/guard", ac_present=True)
    await wait_for(hass, lambda: state(hass, "binary_sensor", f"{GUARD}_problem").state == "off")
    assert state(hass, "binary_sensor", f"{GUARD}_power").state == "on"
    await sim.control(hass, "/sim/guard", online=False)
    await wait_for(hass, lambda: state(hass, "binary_sensor", f"{GUARD}_connectivity").state == "off")
    # Connectivity stays available to report the outage; the rest go unavailable.
    assert state(hass, "binary_sensor", f"{GUARD}_power").state == "unavailable"


async def test_detect_sensors(hass, sim):
    await setup(hass, sim)
    opening = state(hass, "binary_sensor", f"{DETECT}_opening")
    assert opening.state == "on" and opening.attributes["device_class"] == "door"
    assert state(hass, "binary_sensor", f"{DETECT}_motion").state == "on"
    assert state(hass, "sensor", f"{DETECT}_battery_health").state == "ok"
    await sim.control(hass, "/sim/detect", open=False, tamper=True)
    await wait_for(hass, lambda: state(hass, "binary_sensor", f"{DETECT}_opening").state == "off")
    assert state(hass, "binary_sensor", f"{DETECT}_tamper").state == "on"


async def test_motion_expires_locally(hass, sim, freezer, monkeypatch):
    # The frozen clock jumps 61 s, which would trip aiohttp's real-time timeouts on the open
    # stream (an artefact of the harness, not of expiry): lift it.
    import aiohttp
    from custom_components.secure_alarm_companion import api
    no_timeout = aiohttp.ClientTimeout(total=None)
    monkeypatch.setattr(api, "STREAM_TIMEOUT", no_timeout)
    await setup(hass, sim)
    assert state(hass, "binary_sensor", f"{DETECT}_motion").state == "on"
    freezer.tick(timedelta(seconds=61))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()
    assert state(hass, "binary_sensor", f"{DETECT}_motion").state == "off"


async def test_app_state_sensor_without_guard(hass, empty_sim):
    # No controller in tests: serve /controller/v1/state from a tiny aiohttp app.
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    async def handler(request):
        assert request.headers["Authorization"] == f"Bearer {empty_sim.token}"
        return web.json_response({"state": "UNPROVISIONED", "problems": []})

    app = web.Application()
    app.router.add_get("/controller/v1/state", handler)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()
    try:
        await setup(hass, empty_sim, controller_port=server.port)
        entry = hass.config_entries.async_entries("secure_alarm_companion")[0]
        s = state(hass, "sensor", f"{entry.entry_id}_app_state")
        assert s.state == "unprovisioned"
        assert s.attributes["options"] == ["unprovisioned", "provisioned", "enrolled", "fault"]
        assert entity_id(hass, "alarm_control_panel", f"{GUARD}_alarm") is None
        await hass.config_entries.async_unload(entry.entry_id)
    finally:
        await server.close()


async def test_pin_issue_follows_the_app_state(hass, empty_sim):
    from aiohttp import web
    from aiohttp.test_utils import TestServer
    from homeassistant.helpers import issue_registry as ir

    answer = {"state": "ENROLLED", "problems": []}

    async def handler(request):
        return web.json_response(answer)

    app = web.Application()
    app.router.add_get("/controller/v1/state", handler)
    server = TestServer(app, host="127.0.0.1")
    await server.start_server()

    def issue():
        return ir.async_get(hass).async_get_issue("secure_alarm_companion", "guard_pins_not_updated")

    try:
        entry = await setup(hass, empty_sim, controller_port=server.port)
        assert issue() is None  # an older app sends no settings
        for pins, raised in [({"delivered": False, "refused": False, "overdue": False}, False),
                             ({"delivered": False, "refused": False, "overdue": True}, True),
                             ({"delivered": True, "refused": False, "overdue": False}, False),
                             ({"delivered": False, "refused": True, "overdue": False}, True),
                             (None, False)]:
            answer["settings"] = {"state": "pending", "pins": pins}
            await entry.runtime_data.app_state.async_refresh()
            assert (issue() is not None) is raised, pins
        await hass.config_entries.async_unload(entry.entry_id)
    finally:
        await server.close()
