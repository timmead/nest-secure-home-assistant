"""scripts/guard_shutdown.py over real HTTP: Home Assistant, the integration, the simulated Guard."""
import importlib.util

import pytest

from homeassistant.setup import async_setup_component

from .conftest import OWNER_PIN, REPO, wait_for
from .test_alarm_panel import ENTITY, call, setup

spec = importlib.util.spec_from_file_location("guard_shutdown", REPO / "scripts/guard_shutdown.py")
gs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gs)


@pytest.fixture
async def ha(hass, sim, hass_client, hass_access_token):
    assert await async_setup_component(hass, "homeassistant", {})
    assert await async_setup_component(hass, "api", {})
    await setup(hass, sim, options={"codeless_disarm": False})
    client = await hass_client()
    return gs.HomeAssistant(str(client.make_url("")), hass_access_token)


async def run(hass, ha, code=OWNER_PIN, **kw):
    asked = []

    def get_code():
        asked.append(1)
        return code

    kw = {"timeout": 2.0, "hold": 0.5, **kw}
    await hass.async_add_executor_job(lambda: gs.shut_down(ha, None, get_code, **kw))
    return len(asked)


async def arm(hass, service="alarm_arm_home", state="armed_home"):
    await call(hass, service)
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == state)


@pytest.mark.parametrize(("service", "state"), [
    ("alarm_arm_home", "armed_home"), ("alarm_arm_away", "armed_away")])
async def test_disarms_an_armed_guard(hass, ha, service, state):
    await arm(hass, service, state)
    assert await run(hass, ha) == 1
    assert hass.states.get(ENTITY).state == "disarmed"


async def test_already_disarmed_needs_no_passcode(hass, ha):
    assert await run(hass, ha) == 0


async def test_wrong_passcode_is_not_safe(hass, ha):
    await arm(hass)
    with pytest.raises(gs.ShutdownError, match="still reports 'armed_home'"):
        await run(hass, ha, code="0000")


async def test_offline_guard_is_not_safe(hass, sim, ha):
    await sim.control(hass, "/sim/guard", online=False)
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == "unavailable")
    with pytest.raises(gs.ShutdownError, match="offline"):
        await run(hass, ha)


async def test_alarm_still_sounding_is_not_safe(hass, sim, ha):
    await sim.control(hass, "/sim/guard", alarm=3)  # the simulator's alarm outlives a disarm
    await wait_for(hass, lambda: hass.states.get(ENTITY).state == "triggered")
    with pytest.raises(gs.ShutdownError, match="still reports 'triggered'"):
        await run(hass, ha)


async def test_rearming_during_the_check_restarts_it(hass, ha, monkeypatch):
    states = iter(["disarmed", "disarmed", "armed_home"])
    monkeypatch.setattr(ha, "fresh_state", lambda entity: next(states, "armed_home"))
    with pytest.raises(gs.ShutdownError, match="armed_home"):
        await run(hass, ha, hold=1.5)


async def test_already_on_battery_is_reported(hass, sim, ha, capsys):
    await sim.control(hass, "/sim/guard", ac_present=False)
    await wait_for(hass, lambda: hass.states.get("binary_sensor.nest_guard_mains_power").state == "off")
    await run(hass, ha)
    assert "already running on its backup battery" in capsys.readouterr().out


async def test_bad_token_is_not_safe(hass, ha):
    ha._token = "nope"
    with pytest.raises(gs.ShutdownError, match="401"):
        await run(hass, ha)
