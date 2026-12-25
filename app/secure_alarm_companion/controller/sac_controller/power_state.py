"""Read the Guard's power traits the way Weave defines them.

0x0019 (mains) is a PowerSourceTrait and 0x001c (battery) a BatteryPowerSourceTrait.
Both number their fields the same (openweave-core, PowerSourceTrait.h):
  2 assessed_voltage (mV, nullable), 5 condition (1 nominal, 2 critical),
  6 status (1 active, 2 standby, 3 inactive), 7 present (bool).

Upstream's guard_alarm differs in two ways, both corrected here:
- It takes mains field 5 (condition) for "mains present". Condition can stay nominal
  with the plug pulled; the status is what changes.
- It replaces the whole trait when a change arrives at the trait's root. WDM sends only
  the changed fields there, to be merged at the first level (openweave-core,
  NotificationEngine.cpp), so a battery status change wiped the battery voltage.

Only the power traits are merged. WDM's rule is the same for every trait, but the alarm
and arm traits are verified on a real Guard as upstream reads them.
"""
from __future__ import annotations

from typing import Any, Callable

MAINS = 0x0019
BATTERY = 0x001C
MAINS_KEY, BATTERY_KEY = f"0x{MAINS:08x}", f"0x{BATTERY:08x}"
STATUS_ACTIVE = 1


def mains_active(mains: dict[str, Any], battery: dict[str, Any]) -> bool:
    """True if the Guard runs from mains, from the two traits' raw fields (string keys)."""
    return (mains.get("6") == STATUS_ACTIVE and mains.get("7") is not False
            and battery.get("6") != STATUS_ACTIVE)


def wrap_apply(apply: Callable[[dict, dict], None]) -> Callable[[dict, dict], None]:
    def merged(traits: dict[str, dict[str, Any]], elem: dict[str, Any]) -> None:
        if elem.get("profile_id") in (MAINS, BATTERY) and not elem.get("sub_path"):
            old = (traits.get(f"0x{elem['profile_id']:08x}") or {}).get("data")
            if isinstance(old, dict) and isinstance(elem.get("data"), dict):
                elem = {**elem, "data": {**old, **elem["data"]}}
        apply(traits, elem)

    merged.__wrapped__ = apply  # type: ignore[attr-defined]
    return merged


def wrap_reconstruct(reconstruct: Callable[..., dict]) -> Callable[..., dict]:
    def corrected(snapshot: dict[str, Any], *, include_raw: bool = False, **kwargs: Any) -> dict:
        out = reconstruct(snapshot, include_raw=True, **kwargs)  # field 7 is only in the raw traits
        mains, battery = ((out["raw_traits"].get(key) or {}).get("data") for key in (MAINS_KEY, BATTERY_KEY))
        mains = mains if isinstance(mains, dict) else {}
        battery = battery if isinstance(battery, dict) else {}
        # Upstream derives ac_present, its alerts and its history from ac_field_5 == 1.
        out["power"]["ac_field_5"] = int(mains_active(mains, battery))
        out["sac_power"] = {MAINS_KEY: mains, BATTERY_KEY: battery}  # as reported, for diag
        if not include_raw:
            del out["raw_traits"], out["events"]
        return out

    corrected.__wrapped__ = reconstruct  # type: ignore[attr-defined]
    return corrected


def install(api: Any) -> None:
    """Wrap the loaded upstream API module once (idempotent)."""
    ga = api.guard_alarm
    if not hasattr(ga.reconstruct_guard_state, "__wrapped__"):
        ga._apply_data_element = wrap_apply(ga._apply_data_element)
        ga.reconstruct_guard_state = wrap_reconstruct(ga.reconstruct_guard_state)
