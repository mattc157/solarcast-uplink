"""Reading the chosen sensors and turning them into SolarCast's units and signs; suggesting sensors for each role."""
from __future__ import annotations

import math
import re
from typing import Any

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import (
    DAILY_WORDS, ENERGY_UNITS, OPT_LIFETIME, OPT_RESERVE_FIXED, OPT_ARRAYS, OPT_BATTERY_STATUS, OPT_INVERT, OPT_INVERTER_STATUS, OPT_INVERTERS, OPT_MAP,
    POWER_UNITS, ROLE_BY_METRIC, ROLES,
)

BAD_STATES = {STATE_UNAVAILABLE, STATE_UNKNOWN, "", "none", "None"}


def to_number(state: State | None, kind: str) -> float | None:
    """A state as a number in SolarCast's unit for its kind, or None if it can't be used."""
    if state is None or state.state in BAD_STATES:
        return None
    try:
        value = float(state.state)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    unit = state.attributes.get("unit_of_measurement")
    if kind == "power":
        value *= POWER_UNITS.get(unit, 1.0)
    elif kind == "energy":
        value *= ENERGY_UNITS.get(unit, 1.0)
    return value


def unit_fits(unit: str | None, kind: str) -> bool:
    if kind == "power":
        return unit in POWER_UNITS
    if kind == "energy":
        return unit in ENERGY_UNITS
    if kind == "percent":
        return unit == "%"
    if kind == "voltage":
        return unit in ("V", "kV")
    if kind == "frequency":
        return unit == "Hz"
    return True


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")
    return s[:32].strip("_") or "x"


def part_key(hass: HomeAssistant, entity_id: str) -> str:
    """A short key for an array/inverter/battery: its device's name, else the sensor's name."""
    ent = er.async_get(hass).async_get(entity_id)
    if ent and ent.device_id:
        dev = dr.async_get(hass).async_get(ent.device_id)
        if dev:
            return _slug(dev.name_by_user or dev.name or "")
    st = hass.states.get(entity_id)
    name = (st.attributes.get("friendly_name") if st else None) or entity_id.split(".", 1)[-1]
    return _slug(name)


def _unique_keys(hass: HomeAssistant, entity_ids: list[str], by_name: bool = False) -> list[tuple[str, str]]:
    out, used = [], set()
    for eid in entity_ids:
        if by_name:
            st = hass.states.get(eid)
            key = _slug((st.attributes.get("friendly_name") if st else None) or eid.split(".", 1)[-1])
        else:
            key = part_key(hass, eid)
        base, n = key, 2
        while key in used:
            key = f"{base[:29]}_{n}"
            n += 1
        used.add(key)
        out.append((eid, key))
    return out


def plan(hass: HomeAssistant, options: dict) -> list[dict]:
    """Every sensor to send: [{entity_id, metric, kind, abs, invert}] (kind "text" for status words)."""
    out: list[dict] = []
    inv = options.get(OPT_INVERT, {})
    lifetime = set(options.get(OPT_LIFETIME) or [])
    for metric, eid in (options.get(OPT_MAP) or {}).items():
        role = ROLE_BY_METRIC.get(metric)
        if not role or not eid:
            continue
        out.append({"entity_id": eid, "metric": metric, "kind": role["kind"], "abs": role.get("abs", False),
                    "invert": bool(inv.get(metric)), "lifetime": metric in lifetime and metric.startswith("today_")})
    fixed = options.get(OPT_RESERVE_FIXED)
    if fixed is not None and not (options.get(OPT_MAP) or {}).get("battery_reserve"):
        out.append({"entity_id": None, "metric": "battery_reserve", "kind": "fixed", "value": float(fixed),
                    "abs": False, "invert": False})
    # arrays are named after the sensor (several arrays often share one inverter device)
    for eid, key in _unique_keys(hass, options.get(OPT_ARRAYS) or [], by_name=True):
        out.append({"entity_id": eid, "metric": f"array.{key}.power", "kind": "power", "abs": True, "invert": False})
    for eid, key in _unique_keys(hass, options.get(OPT_INVERTERS) or []):
        out.append({"entity_id": eid, "metric": f"inverter.{key}.power", "kind": "power", "abs": True, "invert": False})
    for eid, key in _unique_keys(hass, options.get(OPT_INVERTER_STATUS) or []):
        out.append({"entity_id": eid, "metric": f"inverter.{key}.status", "kind": "text", "abs": False, "invert": False})
    for eid, key in _unique_keys(hass, options.get(OPT_BATTERY_STATUS) or []):
        out.append({"entity_id": eid, "metric": f"battery.{key}.status", "kind": "text", "abs": False, "invert": False})
    return out


def shape(item: dict, value: float) -> float:
    if item["abs"]:
        value = abs(value)
    if item["invert"]:
        value = -value
    return round(value, 4) + 0.0  # + 0.0 turns -0.0 into 0.0


def snapshot(hass: HomeAssistant, items: list[dict],
             baselines: dict[str, dict] | None = None) -> tuple[dict[str, float], dict[str, str]]:
    """What to send now. A lifetime counter is sent as today's part: its value less its value at midnight
    (baselines: entity_id -> {"date", "value"}); without a baseline for it, it's left out."""
    values: dict[str, float] = {}
    texts: dict[str, str] = {}
    for item in items:
        if item["kind"] == "fixed":
            values[item["metric"]] = item["value"]
            continue
        st = hass.states.get(item["entity_id"])
        if item["kind"] == "text":
            if st is not None and st.state not in BAD_STATES:
                texts[item["metric"]] = st.state[:100]
            continue
        v = to_number(st, item["kind"])
        if v is None:
            continue
        if item.get("lifetime"):
            base = (baselines or {}).get(item["entity_id"])
            if base is None:
                continue
            v = max(v - base["value"], 0.0)
        values[item["metric"]] = shape(item, v)
    return values, texts


def looks_lifetime(hass: HomeAssistant, entity_id: str | None) -> bool:
    """A counter with no "today"/"daily"/"day" in its id or name is taken as one that counts forever."""
    if not entity_id:
        return False
    st = hass.states.get(entity_id)
    hay = _haystack(st) if st else entity_id.lower()
    return not any(w in hay for w in DAILY_WORDS) and not hay.endswith("_day")


# ---- suggestions for the setup screens ----

def _haystack(st: State) -> str:
    return (st.entity_id + " " + str(st.attributes.get("friendly_name") or "")).lower().replace(" ", "_")


def _score(role: dict, st: State) -> int:
    a = st.attributes
    if a.get("restored"):  # a sensor that no longer exists, only remembered by Home Assistant
        return -1
    if not unit_fits(a.get("unit_of_measurement"), role["kind"]):
        return -1
    hay = _haystack(st)
    if any(w in hay for w in role.get("avoid", [])):
        return -1
    for group in role.get("must", []):
        if not any(w in hay for w in group):
            return -1
    hits = sum(1 for w in role["words"] if w in hay)
    if hits == 0:
        return -1
    score = hits * 2
    if role["dc"] and a.get("device_class") in role["dc"]:
        score += 3
    if role["kind"] == "energy" and role["step"] == "totals":
        if a.get("state_class") in ("total_increasing", "total"):
            score += 1
        if any(w in hay for w in DAILY_WORDS) or hay.endswith("_day"):
            score += 3
    if st.state in BAD_STATES:
        score -= 2
    return score


def suggest(hass: HomeAssistant, metrics: list[str], taken: set[str]) -> dict[str, str]:
    """Best guess per metric, each sensor used once at most."""
    states = hass.states.async_all("sensor")
    out: dict[str, str] = {}
    for metric in metrics:
        role = ROLE_BY_METRIC[metric]
        best, best_score = None, 0
        for st in states:
            if st.entity_id in taken:
                continue
            s = _score(role, st)
            if s > best_score:
                best, best_score = st.entity_id, s
        if best:
            out[metric] = best
            taken.add(best)
    return out


def guess_invert(hass: HomeAssistant, metric: str, entity_id: str | None) -> bool:
    """Fronius's own integration reports the battery positive while it's giving power, so tick invert for it."""
    if not entity_id:
        return False
    eid = entity_id.lower()
    if metric == "battery_power" and ("solarnet" in eid or "fronius" in eid):
        return True
    return False


def describe(values: dict[str, float], texts: dict[str, str]) -> str:
    """The check screen: what would be sent right now, in plain words."""
    def kw(v: float) -> str:
        return f"{abs(v):.2f} kW"

    lines: list[str] = []
    if "pv_power" in values:
        lines.append(f"- Solar: making {kw(values['pv_power'])}")
    if "load_power" in values:
        lines.append(f"- House: using {kw(values['load_power'])}")
    if "grid_power" in values:
        g = values["grid_power"]
        lines.append(f"- Grid: {'buying' if g > 0 else 'selling' if g < 0 else 'nothing'} {kw(g) if g else ''}".rstrip())
    if "battery_power" in values:
        b = values["battery_power"]
        lines.append(f"- Battery: {'charging' if b > 0 else 'giving power' if b < 0 else 'resting'} {kw(b) if b else ''}".rstrip())
    if "battery_soc" in values:
        lines.append(f"- Battery charge: {values['battery_soc']:.0f}%")
    names = {"today_pv": "Solar today", "today_load": "House today", "today_import": "Bought today",
             "today_export": "Sold today", "today_charge": "Battery charged today",
             "today_discharge": "Battery gave today", "battery_kwh": "Battery stored"}
    for m, label in names.items():
        if m in values:
            lines.append(f"- {label}: {values[m]:.2f} kWh")
    if "battery_reserve" in values:
        lines.append(f"- Battery reserve: {values['battery_reserve']:.0f}%")
    if "grid.grid.voltage" in values:
        lines.append(f"- Grid voltage: {values['grid.grid.voltage']:.0f} V")
    if "grid.grid.frequency" in values:
        lines.append(f"- Grid frequency: {values['grid.grid.frequency']:.2f} Hz")
    for m, v in values.items():
        if m.startswith(("array.", "inverter.")):
            kind, key, _ = m.split(".")
            lines.append(f"- {'Array' if kind == 'array' else 'Inverter'} {key}: {kw(v)}")
    for m, t in texts.items():
        kind, key, _ = m.split(".")
        lines.append(f"- {kind.capitalize()} {key} status: {t}")
    # a balance check catches a sign the wrong way round
    need = {"pv_power", "load_power", "grid_power", "battery_power"}
    if need <= values.keys():
        gap = values["pv_power"] + values["grid_power"] - values["battery_power"] - values["load_power"]
        if abs(gap) > max(0.5, 0.25 * max(values["load_power"], 0.1)):
            lines.append("")
            lines.append(f"**These don't add up** (solar + grid − battery − house is {gap:+.2f} kW, it should be close to 0). "
                         "A sign may be the wrong way round: check the grid and battery invert boxes.")
        else:
            lines.append("")
            lines.append("Solar, grid, battery and house add up, so the signs look right.")
    return "\n".join(lines) if lines else "Nothing is mapped yet, or the chosen sensors have no readings right now."
