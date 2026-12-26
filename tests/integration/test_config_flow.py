from homeassistant import config_entries
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.service_info.hassio import HassioServiceInfo

from custom_components.secure_alarm_companion.const import DOMAIN

from .conftest import make_entry


def discovery(sim, token=None):
    return HassioServiceInfo(
        config={"host": sim.host, "port": sim.port, "token": token or sim.token,
                "controller_port": 8099},
        name="Secure Alarm Companion", slug="abcd1234_secure_alarm_companion", uuid="u1")


async def test_user_flow(hass, sim):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": sim.host, "port": sim.port, "token": sim.token})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"] == {"host": sim.host, "port": sim.port, "token": sim.token, "disarm_right_told": True}
    assert result["result"].unique_id == DOMAIN


async def test_user_flow_errors(hass, sim):
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": sim.host, "port": sim.port, "token": "wrong"})
    assert result["errors"] == {"base": "invalid_auth"}
    sim.stop()
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": sim.host, "port": sim.port, "token": sim.token})
    assert result["errors"] == {"base": "cannot_connect"}


async def test_hassio_discovery(hass, sim):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_HASSIO}, data=discovery(sim))
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "hassio_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"]["controller_port"] == 8099 and result["data"]["token"] == sim.token


async def test_rediscovery_updates_token(hass, sim):
    entry = make_entry(sim)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, data={**entry.data, "token": "old"})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_HASSIO}, data=discovery(sim))
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"
    assert entry.data["token"] == sim.token and entry.data["controller_port"] == 8099


async def test_second_manual_entry_is_refused(hass, sim):
    make_entry(sim).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": sim.host, "port": sim.port, "token": sim.token})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"


async def test_reauth(hass, sim):
    entry = make_entry(sim)
    entry.add_to_hass(hass)
    hass.config_entries.async_update_entry(entry, data={**entry.data, "token": "old"})
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"token": "wrong"})
    assert result["errors"] == {"base": "invalid_auth"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"token": sim.token})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reauth_successful"
    assert entry.data["token"] == sim.token
    # Let the reload finish: a teardown that cancels setup midway leaves its timers behind.
    await hass.async_block_till_done()


def test_strings_and_translation_match():
    import json
    from pathlib import Path
    base = Path(__file__).resolve().parents[2] / "custom_components/secure_alarm_companion"
    assert json.loads((base / "strings.json").read_text()) == json.loads(
        (base / "translations/en.json").read_text())


async def test_token_fields_are_password_fields(hass, sim):
    # A form shown again after an error must not display the token in clear text.
    from homeassistant.helpers.selector import TextSelector, TextSelectorType

    def token_selector(result):
        return next(v for k, v in result["data_schema"].schema.items() if k == "token")

    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": config_entries.SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"host": sim.host, "port": sim.port, "token": "wrong"})
    assert result["errors"] == {"base": "invalid_auth"}
    selector = token_selector(result)
    assert isinstance(selector, TextSelector) and selector.config["type"] == TextSelectorType.PASSWORD
    entry = make_entry(sim)
    entry.add_to_hass(hass)
    result = await entry.start_reauth_flow(hass)
    selector = token_selector(result)
    assert isinstance(selector, TextSelector) and selector.config["type"] == TextSelectorType.PASSWORD
