"""What the iOS app sees: the sections of contract/companion, and who may see them."""
from __future__ import annotations

from typing import Any

from homeassistant.auth.models import User
from homeassistant.auth.permissions.const import POLICY_CONTROL, POLICY_READ
from homeassistant.components import websocket_api
from homeassistant.components.alarm_control_panel import DOMAIN as PANEL_DOMAIN, AlarmControlPanelState
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util
from homeassistant.util.hass_dict import HassKey

from .const import ARM_AWAY, ARM_HOME, DOMAIN, LOGGER
from .entity import guard_node_id
from .mapping import mains, panel_state, plain, problems

MODES = {"DISARMED": "disarmed", ARM_HOME: "home", ARM_AWAY: "away"}
PHASES = {AlarmControlPanelState.DISARMED: "disarmed", AlarmControlPanelState.ARMING: "arming",
          AlarmControlPanelState.ARMED_HOME: "armed", AlarmControlPanelState.ARMED_AWAY: "armed",
          AlarmControlPanelState.PENDING: "entry_delay", AlarmControlPanelState.TRIGGERED: "alarm"}
COUNTDOWNS = {"arming": "expected_arm_time_ms", "entry_delay": "prealarm_end_time_ms"}
ADMIN_SECTIONS = ("setup", "settings", "job")


def epoch_ms(value: Any) -> int | None:
    """Upstream calls these fields milliseconds; the real Guard sent seconds."""
    if type(value) is not int or value <= 0:
        return None
    return value * 1000 if value < 100_000_000_000 else value


def _flag(value: Any, on: str, off: str) -> bool | None:
    return {on: True, off: False}.get(value)


def _detect(d: dict[str, Any]) -> dict[str, Any]:
    placement = str(d.get("placement") or "").lower() or None
    return {
        "id": d["node_id"],
        "name": plain(d.get("fixture_label")) or d.get("where_label") or "Detect",
        "room": d.get("where_label") or None,
        "placement": placement,
        "online": bool(d.get("online")),
        # Mounted on a wall it senses motion only, and "open" would mean nothing.
        "open": None if placement == "wall" else _flag(d.get("open_close_state"), "OPEN", "CLOSED"),
        "last_motion": d.get("last_motion_utc"),
        "tampered": d.get("tamper_state") == "TAMPERED",
        "battery": str(d.get("battery_health") or "").lower() or None,
    }


def guard_section(status: dict[str, Any] | None, *, stale: bool) -> dict[str, Any] | None:
    node = guard_node_id(status)
    if status is None or node is None:
        return None
    phase = PHASES.get(panel_state(status))
    power, device = status.get("power") or {}, status.get("device") or {}
    heard = status.get("subscription") or {}
    return {
        "id": node,
        "name": plain(device.get("guard_label")) or "Guard",
        "online": bool(status.get("online")),
        "stale": stale,  # Home Assistant has lost the app, so all of this may be out of date
        "last_report": max(filter(None, (heard.get("last_notify_utc"), heard.get("last_keepalive_utc"))),
                           default=None),
        "mode": MODES.get(status.get("arm_mode")),
        "phase": phase,
        "countdown_ends": epoch_ms(status.get(COUNTDOWNS[phase])) if phase in COUNTDOWNS else None,
        "pin_to_arm": bool((status.get("guard_options") or {}).get("arming_requires_auth")),
        "tampered": status.get("tamper_state") == "TAMPERED",
        "power": {"mains": mains(status), "battery_pct": power.get("battery_pct"),
                  "battery": str(power.get("battery_health") or "").lower() or None},
        "problems": [{"code": p.get("code"), "label": p.get("label")} for p in problems(status)],
        # The Guard can be listed among its own Detects (entity.py).
        "detects": [_detect(d) for d in status.get("detects") or [] if d.get("node_id") not in (None, node)],
    }


class CompanionHub:
    """Outlives the config entry, so subscriptions survive a reload."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self._subscriptions: set[Subscription] = set()
        self.entry: ConfigEntry | None = None  # the entry that is set up

    @callback
    def attach(self, entry: ConfigEntry) -> None:
        self.entry = entry
        runtime = entry.runtime_data
        for coordinator in (runtime.coordinator, runtime.app_state):
            if coordinator is not None:
                entry.async_on_unload(coordinator.async_add_listener(self.notify))
        entry.async_on_unload(self._detach)
        self.notify()

    @callback
    def _detach(self) -> None:
        self.entry = None
        self.notify()

    @callback
    def notify(self) -> None:
        for subscription in list(self._subscriptions):
            try:
                subscription.send()
            except Exception as err:  # noqa: BLE001 - one client must not stop the others
                LOGGER.error("cannot update a companion client: %s", type(err).__name__)

    def panel_entity_id(self) -> str | None:
        """The alarm panel, whose permissions decide. Found also while the app is down."""
        entries = [self.entry] if self.entry else self._hass.config_entries.async_entries(DOMAIN)
        panels = [e for entry in entries
                  for e in er.async_entries_for_config_entry(er.async_get(self._hass), entry.entry_id)
                  if e.domain == PANEL_DOMAIN]
        node = guard_node_id(self.entry.runtime_data.coordinator.data) if self.entry else None
        current = [e for e in panels if e.unique_id == f"{node}_alarm"]
        # After a Guard is replaced, the old one's panel may still be registered.
        return next((e.entity_id for e in current or (panels if node is None else [])), None)

    def may(self, user: User, policy: str) -> bool:
        if user.is_admin:
            return True
        entity_id = self.panel_entity_id()
        return entity_id is not None and user.permissions.check_entity(entity_id, policy)

    def rights(self, user: User) -> dict[str, bool]:
        return {"view": self.may(user, POLICY_READ), "control": self.may(user, POLICY_CONTROL),
                "manage": user.is_admin}

    def right_to_disarm(self, user: User) -> str | None:
        """no, pin or yes, as the app will decide. None: an older app, which wants a PIN."""
        if not self.may(user, POLICY_CONTROL):
            return "no"
        app = self.entry.runtime_data.app_state if self.entry else None
        rights = ((app.document if app else None) or {}).get("people", {}).get("rights")
        if rights is None:
            return None
        return rights.get(user.id) or ("yes" if user.is_admin else "no")

    def sections(self, *, admin: bool, last_guard: dict[str, Any] | None = None) -> dict[str, Any]:
        runtime = self.entry.runtime_data if self.entry else None
        app = runtime.app_state if runtime else None
        connected = runtime is not None and runtime.coordinator.last_update_success
        guard = (guard_section(runtime.coordinator.data, stale=not connected) if runtime
                 else {**last_guard, "stale": True} if last_guard else None)
        if runtime and guard:
            self._add_rooms(guard)
        document = (app.document if app else None) or {}
        setup = document.get("setup") or (app.data if app else None) or {}
        out = {"guard": guard, "app": {
            # The Guard's own stream fails before there is a Guard, so ask the controller's.
            "reachable": app.last_update_success if app else connected,
            "too_old": app is not None and app.too_old,
            "state": str(setup["state"]).lower() if setup.get("state") else None,
            "setup_step": setup.get("step")}}
        if admin:
            out.update({name: document.get(name) for name in ADMIN_SECTIONS})
        return out

    def _add_rooms(self, guard: dict[str, Any]) -> None:
        """The areas of the devices. A Detect without a device yet has none, unless the app is too
        old to know the areas."""
        app = self.entry.runtime_data.app_state
        knows_areas = "rooms" in ((app.document if app else None) or {})
        areas = ar.async_get(self._hass)
        rooms = {}
        for device in dr.async_entries_for_config_entry(dr.async_get(self._hass), self.entry.entry_id):
            area = areas.async_get_area(device.area_id) if device.area_id else None
            rooms.update({node: area.name if area else None for domain, node in device.identifiers if domain == DOMAIN})
        guard["room"] = rooms.get(guard["id"])
        for detect in guard["detects"]:
            detect["room"] = rooms.get(detect["id"], None if knows_areas else detect["room"])

    @callback
    def subscribe(self, connection: websocket_api.ActiveConnection, msg_id: int) -> None:
        subscription = Subscription(self, connection, msg_id)
        self._subscriptions.add(subscription)
        connection.subscriptions[msg_id] = lambda: self._subscriptions.discard(subscription)
        connection.send_result(msg_id)
        subscription.send()


class Subscription:
    def __init__(self, hub: CompanionHub, connection: websocket_api.ActiveConnection, msg_id: int) -> None:
        self._hub, self._connection, self._msg_id = hub, connection, msg_id
        self._last: dict[str, Any] = {}

    @callback
    def send(self) -> None:
        """Send the sections that changed. Rights are checked each time: they can be taken away."""
        user = self._connection.user
        now = {}
        if self._hub.may(user, POLICY_READ):
            now = self._hub.sections(admin=user.is_admin, last_guard=self._last.get("guard"))
            now["me"] = {"may": self._hub.rights(user), "disarm": self._hub.right_to_disarm(user)}
        gone = {name: None for name, value in self._last.items() if name not in now and value is not None}
        changed = {name: value for name, value in now.items()
                   if name not in self._last or self._last[name] != value}
        if not (changed or gone):
            return
        self._last = {**self._last, **changed, **gone}
        self._connection.send_event(self._msg_id, {
            "server_time": int(dt_util.utcnow().timestamp() * 1000), "sections": {**changed, **gone}})


_HUB: HassKey[CompanionHub] = HassKey(f"{DOMAIN}_companion")


@callback
def async_get_hub(hass: HomeAssistant) -> CompanionHub:
    if _HUB not in hass.data:
        hass.data[_HUB] = CompanionHub(hass)
    return hass.data[_HUB]
