"""Reading the chosen sensors and turning them into SolarCast's units and signs; suggesting sensors for each role;
the dropdown lists (each sensor shown with what it reads right now); the installation details sent to SolarCast."""
from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Any

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import device_registry as dr, entity_registry as er

from .const import (
    DAILY_WORDS, DEVICE_ICON, FACING, FORECAST_ROLES, OPT_ARRAYS, OPT_BATTERY_STATUS, OPT_DETAIL, OPT_FORECAST,
    OPT_INVERT, OPT_INVERTER_STATUS, OPT_INVERTERS, OPT_LIFETIME, OPT_LOCATION, OPT_MAP, OPT_PARTS, OPT_RESERVE_FIXED,
    OPT_SYSTEM, COUNTER_FIELDS, NOT_A_KIND_DEVICE, PART_FIELDS, PART_META_SENSOR, PART_SIGNED, PART_ZERO_WHEN_UNKNOWN, ZERO_WHEN_UNKNOWN, ROLE_BY_METRIC, SHOW_UNIT, UNITS,
)

BAD_STATES = {STATE_UNAVAILABLE, STATE_UNKNOWN, "", "none", "None"}
FIELD_KIND = {kind: {f: k for f, k, _ in fields} for kind, fields in PART_FIELDS.items()}
FIELD_WORDS = {kind: {f: w for f, _, w in fields} for kind, fields in PART_FIELDS.items()}


# ---- numbers ----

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
    return convert(value, state.attributes.get("unit_of_measurement"), kind)


def convert(value: float, unit: str | None, kind: str) -> float:
    factor = UNITS.get(kind, {}).get(unit, 1.0)
    if factor == "F":
        return (value - 32) * 5 / 9
    if factor == "K":
        return value - 273.15
    return value * factor


def unit_fits(unit: str | None, kind: str) -> bool:
    if kind in ("text", "fixed", "attr"):
        return True
    return unit in UNITS.get(kind, {})


def show(value: float, kind: str) -> str:
    """A reading as a person would say it: 3.42 kW, 64 %, 12.3 kWh."""
    unit = SHOW_UNIT.get(kind, "")
    if kind == "percent":
        return f"{value:.0f} %"
    if kind == "power":
        return f"{value:,.2f} {unit}"
    if kind == "energy":
        return f"{value:,.2f} {unit}" if abs(value) < 1000 else f"{value:,.0f} {unit}"
    if kind == "frequency":
        return f"{value:.2f} {unit}"
    return f"{value:,.1f} {unit}".strip()


def now_text(hass: HomeAssistant, entity_id: str | None, kind: str) -> str:
    """What a sensor reads right now, in SolarCast's unit (before any sign flip)."""
    st = hass.states.get(entity_id) if entity_id else None
    if st is None:
        return "doesn't exist"
    if st.state in BAD_STATES:
        return f"{st.state or 'no reading'} now"
    if kind == "text":
        return f"“{st.state[:40]}”"
    v = to_number(st, kind)
    if v is None:
        return f"“{st.state[:20]}”, not a number"
    return show(v, kind)


def _slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "_", (text or "").lower()).strip("_")
    return s[:32].strip("_") or "x"


def new_key(name: str, taken: set[str]) -> str:
    key, base, n = _slug(name), _slug(name), 2
    while key in taken:
        key = f"{base[:29]}_{n}"
        n += 1
    return key


# ---- 0.1.x options -> parts ----

def _legacy_key(hass: HomeAssistant, entity_id: str, by_name: bool) -> str:
    if not by_name:
        ent = er.async_get(hass).async_get(entity_id)
        if ent and ent.device_id:
            dev = dr.async_get(hass).async_get(ent.device_id)
            if dev:
                return _slug(dev.name_by_user or dev.name or "")
    st = hass.states.get(entity_id)
    return _slug((st.attributes.get("friendly_name") if st else None) or entity_id.split(".", 1)[-1])


def migrate(hass: HomeAssistant, options: dict) -> dict:
    """0.1.x kept arrays/inverters/status sensors as plain lists; 0.2 keeps parts. Same metric keys as before."""
    o = dict(options)
    parts: list[dict] = [dict(p) for p in (o.get(OPT_PARTS) or [])]
    legacy = [(OPT_ARRAYS, "array", "power", True), (OPT_INVERTERS, "inverter", "power", False),
              (OPT_INVERTER_STATUS, "inverter", "status", False), (OPT_BATTERY_STATUS, "battery", "status", False)]
    for opt, kind, field, by_name in legacy:
        for eid in o.pop(opt, None) or []:
            key = _legacy_key(hass, eid, by_name)
            part = next((p for p in parts if p["kind"] == kind and p["key"] == key), None)
            if part is None:
                st = hass.states.get(eid)
                part = {"kind": kind, "key": key, "name": (st.attributes.get("friendly_name") if st else None) or key,
                        "sensors": {}, "invert": {}, "meta": {}}
                parts.append(part)
            part["sensors"][field] = eid
    o[OPT_PARTS] = parts
    o.setdefault(OPT_DETAIL, "advanced" if parts else "simple")
    return o


# ---- what to send ----

def plan(hass: HomeAssistant, options: dict) -> list[dict]:
    """Every reading to send: [{entity_id, metric, kind, abs, invert, lifetime?, attr?, value?}]."""
    options = migrate(hass, options)
    out: list[dict] = []
    inv = options.get(OPT_INVERT, {})
    lifetime = set(options.get(OPT_LIFETIME) or [])
    mapping = options.get(OPT_MAP) or {}
    for metric, eid in mapping.items():
        role = ROLE_BY_METRIC.get(metric)
        if not role or not eid or role.get("pair_of"):
            continue
        item = {"entity_id": eid, "metric": metric, "kind": role["kind"], "abs": role.get("abs", False),
                "invert": bool(inv.get(metric)), "lifetime": metric in lifetime and metric.startswith("today_"),
                "zero": metric in ZERO_WHEN_UNKNOWN}
        out_eid = mapping.get(f"{metric}_out")
        if out_eid and ROLE_BY_METRIC.get(f"{metric}_out", {}).get("pair_of") == metric:
            item["minus"] = out_eid  # two positive sensors: in - out
        out.append(item)
    fixed = options.get(OPT_RESERVE_FIXED)
    if fixed is not None and not (options.get(OPT_MAP) or {}).get("battery_reserve"):
        out.append({"entity_id": None, "metric": "battery_reserve", "kind": "fixed", "value": float(fixed),
                    "abs": False, "invert": False})
    plain_taken = {i["metric"] for i in out}
    for part in options.get(OPT_PARTS) or []:
        kind, key = part["kind"], part["key"]
        for field, eid in (part.get("sensors") or {}).items():
            fkind = FIELD_KIND.get(kind, {}).get(field)
            if not eid or not fkind or (kind, field) in PART_META_SENSOR:
                continue
            out.append({"entity_id": eid, "metric": f"{kind}.{key}.{field}", "kind": fkind,
                        "abs": fkind == "power" and (kind, field) not in PART_SIGNED,
                        "invert": bool((part.get("invert") or {}).get(field)),
                        "zero": (kind, field) in PART_ZERO_WHEN_UNKNOWN})
            # an EV charger / hot water cylinder also fills SolarCast's own EV and hot water figures (the first one)
            plain = None
            if part.get("type") == "ev_charger":
                plain = {"power": "ev_power", "today": "today_ev", "session": "ev_session_kwh"}.get(field)
            elif part.get("type") == "hot_water" and field == "power":
                plain = "hot_water_power"
            if plain and plain not in plain_taken:
                plain_taken.add(plain)
                out.append({"entity_id": eid, "metric": plain, "kind": fkind, "abs": True, "invert": False})
    for metric, eid in (options.get(OPT_FORECAST) or {}).items():
        if not eid or metric not in FORECAST_ROLES:
            continue
        kind = FORECAST_ROLES[metric][0]
        out.append({"entity_id": eid, "metric": metric, "kind": kind, "abs": True, "invert": False})
        if metric in ("solcast_today", "solcast_tomorrow"):  # Solcast keeps its low and high days as attributes
            for attr, suffix in (("estimate10", "_low"), ("estimate90", "_high")):
                out.append({"entity_id": eid, "metric": metric + suffix, "kind": "attr", "attr": attr,
                            "abs": True, "invert": False})
    return out


def reading(hass: HomeAssistant, item: dict) -> float | None:
    """One power/energy/... item's number now, before shape(): in - out for a pair, 0 for an unknown power
    sensor that should read 0 (solar at night). None when there's nothing to send."""
    st = hass.states.get(item["entity_id"])
    v = to_number(st, item["kind"])
    if item.get("minus"):
        st2 = hass.states.get(item["minus"])
        m = to_number(st2, item["kind"])
        if v is None and m is None:
            return 0.0 if item.get("zero") and st is not None and st2 is not None else None
        return abs(v or 0.0) - abs(m or 0.0)
    if v is None and item.get("zero") and st is not None and st.state in BAD_STATES:
        return 0.0
    return v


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
        if item["kind"] == "attr":
            try:
                v = float(st.attributes.get(item["attr"])) if st is not None else None
            except (TypeError, ValueError):
                v = None
            if v is not None and math.isfinite(v):
                values[item["metric"]] = shape(item, v)
            continue
        if item["kind"] == "text":
            if st is not None and st.state not in BAD_STATES:
                texts[item["metric"]] = st.state[:100]
            continue
        v = reading(hass, item)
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


# ---- installation details for SolarCast (PUT /site) ----

def site_body(options: dict, hass: HomeAssistant | None = None) -> dict[str, Any]:
    detail = options.get(OPT_DETAIL) or "simple"
    loc = options.get(OPT_LOCATION)
    parts: list[dict] = []
    body: dict[str, Any] = {"detail": detail, "location": loc, "parts": parts}
    if detail == "simple":
        system = options.get(OPT_SYSTEM) or {}
        meta = {}
        if system.get("kwp"):
            meta["kwp"] = system["kwp"]
        if system.get("facing") in FACING:
            meta["azimuth"] = FACING[system["facing"]]
        if system.get("tilt") is not None:
            meta["tilt"] = system["tilt"]
        if meta:
            parts.append({"kind": "array", "key": "solar", "name": "Solar panels", "meta": meta})
        if system.get("inverter_kw"):
            parts.append({"kind": "inverter", "key": "main", "name": "Inverter", "meta": {"rated_kw": system["inverter_kw"]}})
        if system.get("battery_kwh"):
            parts.append({"kind": "battery", "key": "main", "name": "Battery", "meta": {"capacity_kwh": system["battery_kwh"]}})
        return body
    for p in options.get(OPT_PARTS) or []:
        meta = {k: v for k, v in (p.get("meta") or {}).items() if v not in (None, "")}
        if p["kind"] == "array" and meta.get("facing") in FACING and "azimuth" not in meta:
            meta["azimuth"] = FACING[meta["facing"]]
        meta.pop("facing", None)
        if p["kind"] == "device":
            meta.setdefault("icon", DEVICE_ICON.get(p.get("type") or "other", "mdi:flash"))
        if hass is not None:  # details read from sensors (a battery's capacity when new, its full capacity now)
            sensors = p.get("sensors") or {}
            for (kind, field), meta_key in PART_META_SENSOR.items():
                if kind == p["kind"] and sensors.get(field) and meta_key not in meta:
                    v = to_number(hass.states.get(sensors[field]), FIELD_KIND[kind][field])
                    if v is not None:
                        meta[meta_key] = round(v, 2)
            if p["kind"] == "battery" and "capacity_kwh" not in meta and sensors.get("capacity"):
                v = to_number(hass.states.get(sensors["capacity"]), "energy")
                if v is not None:
                    meta["capacity_kwh"] = round(v, 2)
        parts.append({"kind": p["kind"], "key": p["key"], "name": p.get("name") or p["key"], "meta": meta})
    return body


def site_hash(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16]


# ---- suggestions and dropdown lists for the setup screens ----

def _haystack(st: State) -> str:
    return (st.entity_id + " " + str(st.attributes.get("friendly_name") or "")).lower().replace(" ", "_")


def _score(role: dict, st: State) -> int:
    a = st.attributes
    if a.get("restored"):  # a sensor that no longer exists, only remembered by Home Assistant
        return -1
    if not unit_fits(a.get("unit_of_measurement"), role["kind"]):
        return -1
    if role.get("step") == "totals" and a.get("device_class") == "energy_storage":
        return -1  # a battery's size, not a counter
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
    if any(w in hay for w in role.get("prefer_not", [])):
        score -= 3  # half of a pair: a signed sensor wins if there is one
    if role.get("dc") and a.get("device_class") in role["dc"]:
        score += 3
    if role["kind"] == "energy" and role.get("step") == "totals":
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
        role = ROLE_BY_METRIC.get(metric)
        if role is None and metric in FORECAST_ROLES:
            kind, words, avoid = FORECAST_ROLES[metric]
            role = {"kind": kind, "words": words, "avoid": avoid, "must": [["solcast", "forecast"]]}
        if role is None:
            continue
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
    if is_half(entity_id):
        return False  # the charge half of a pair is positive while charging already
    return metric in ("battery_power", "battery.power") and ("solarnet" in eid or "fronius" in eid)


def is_half(entity_id: str | None) -> bool:
    """One of two positive sensors (grid import, battery charge) rather than one signed sensor."""
    e = (entity_id or "").lower()
    return "import" in e or ("charge" in e and "discharge" not in e and "state_of_charge" not in e)


NOT_USED = ""


def choices(hass: HomeAssistant, kind: str, words: list[str] | None = None, current: str | None = None,
            avoid: list[str] | None = None, counter: bool = False) -> list[dict[str, str]]:
    """The dropdown for one sensor: every sensor that could fit, each shown with what it reads right now.
    Likely matches first, then the rest A to Z. The first entry is "Not used"."""
    words = words or []
    avoid = avoid or []
    rows: list[tuple[int, str, str]] = []
    domains = ("sensor", "select", "text", "input_select") if kind == "text" else ("sensor", "input_number", "number")
    for st in hass.states.async_all(domains):
        a = st.attributes
        if a.get("restored"):
            continue
        unit = a.get("unit_of_measurement")
        if kind == "text":
            if unit is not None:
                continue
            try:
                float(st.state)
                continue  # a number, not words
            except (TypeError, ValueError):
                pass
        elif not unit_fits(unit, kind):
            continue
        if counter and a.get("device_class") == "energy_storage" and st.entity_id != current:
            continue  # a battery's size, not a counter
        hay = _haystack(st)
        score = sum(2 for w in words if w in hay) - sum(3 for w in avoid if w in hay)
        if st.state in BAD_STATES:
            score -= 1
        name = str(a.get("friendly_name") or st.entity_id)
        label = f"{name} — {now_text(hass, st.entity_id, kind)}  ·  {st.entity_id}"
        rows.append((score, label, st.entity_id))
    rows.sort(key=lambda r: (-(r[0] > 0), -r[0] if r[0] > 0 else 0, r[1].lower()))
    out = [{"value": NOT_USED, "label": "— Not used —"}]
    out += [{"value": eid, "label": label} for _, label, eid in rows]
    if current and not any(o["value"] == current for o in out):
        out.insert(1, {"value": current, "label": f"{current} — {now_text(hass, current, kind)} (doesn't fit: check it)"})
    return out


# ---- the check screen ----

def describe(values: dict[str, float], texts: dict[str, str], names: dict[str, str] | None = None) -> str:
    """What would be sent right now, in plain words. names: "kind.key" -> the part's name."""
    names = names or {}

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
    plain = {"today_pv": "Solar today", "today_load": "House today", "today_import": "Bought today",
             "today_export": "Sold today", "today_charge": "Battery charged today",
             "today_discharge": "Battery gave today", "battery_kwh": "Battery stored",
             "solcast_today": "Forecast today", "solcast_tomorrow": "Forecast tomorrow"}
    for m, label in plain.items():
        if m in values:
            lines.append(f"- {label}: {values[m]:.2f} kWh")
    if "battery_reserve" in values:
        lines.append(f"- Battery reserve: {values['battery_reserve']:.0f}%")
    if "grid.grid.voltage" in values:
        lines.append(f"- Grid voltage: {values['grid.grid.voltage']:.0f} V")
    if "grid.grid.frequency" in values:
        lines.append(f"- Grid frequency: {values['grid.grid.frequency']:.2f} Hz")
    # parts, grouped
    groups: dict[str, list[str]] = {}
    for m, v in values.items():
        parts = m.split(".")
        if len(parts) != 3 or parts[0] == "grid":
            continue
        kind, key, field = parts
        fk = FIELD_KIND.get(kind, {}).get(field, "")
        groups.setdefault(f"{kind}.{key}", []).append(f"{field.replace('_', ' ')} {show(v, fk) if fk else v}")
    for m, t in texts.items():
        parts = m.split(".")
        if len(parts) == 3:
            groups.setdefault(f"{parts[0]}.{parts[1]}", []).append(f"{parts[2]} “{t}”")
    for k, bits in groups.items():
        kind = k.split(".")[0]
        lines.append(f"- {kind.capitalize()} {names.get(k, k.split('.')[1])}: " + ", ".join(bits))
    # a balance check catches a sign the wrong way round
    need = {"pv_power", "load_power", "grid_power", "battery_power"}
    if need <= values.keys():
        gap = values["pv_power"] + values["grid_power"] - values["battery_power"] - values["load_power"]
        lines.append("")
        if abs(gap) > max(0.5, 0.25 * max(values["load_power"], 0.1)):
            lines.append(f"**These don't add up** (solar + grid − battery − house is {gap:+.2f} kW, it should be close to 0). "
                         "A sign may be the wrong way round: check the grid and battery “flip the sign” boxes.")
        else:
            lines.append("Solar, grid, battery and house add up, so the signs look right.")
    return "\n".join(lines) if lines else "Nothing is chosen yet, or the chosen sensors have no readings right now."


PART_SKIP_GUESS = {("battery", "power")}
KEY_FIELD = {"inverter": "power", "battery": "soc"}  # a device without one of these isn't that kind  # the station's battery power covers it; a pair can't go in one box


# ---- a new inverter or battery: fill its sensors from one Home Assistant device ----

def _field_score(st: State, fkind: str, words: list[str], field: str) -> int:
    a = st.attributes
    if a.get("restored"):
        return -1
    if fkind != "text" and not unit_fits(a.get("unit_of_measurement"), fkind):
        return -1
    if fkind == "text":
        if a.get("unit_of_measurement") is not None:
            return -1
        try:
            float(st.state)
            return -1
        except (TypeError, ValueError):
            pass
    if field in COUNTER_FIELDS and a.get("device_class") == "energy_storage":
        return -1
    hay = _haystack(st)
    if fkind == "text" and "error" in hay:
        return -1
    if field == "kwh" and "capacity" in hay:
        return -1  # its size, not what's in it now
    n = len(words)
    return sum(n - i for i, w in enumerate(words) if w in hay)  # earlier words count more


def device_guess(hass: HomeAssistant, kind: str, used_devices: set[str], taken: set[str]) -> dict[str, Any] | None:
    """The Home Assistant device that looks most like a {kind} (most of its fields matched by its own sensors),
    with those sensors and the device's name. None when nothing fits at least two fields."""
    ents = er.async_get(hass)
    devs = dr.async_get(hass)
    by_device: dict[str, list[State]] = {}
    for st in hass.states.async_all(("sensor", "select", "text")):
        if st.entity_id in taken:
            continue
        ent = ents.async_get(st.entity_id)
        if ent and ent.device_id and ent.device_id not in used_devices:
            by_device.setdefault(ent.device_id, []).append(st)
    best = None
    for device_id, states in by_device.items():
        dev = devs.async_get(device_id)
        if dev is None:
            continue
        name = dev.name_by_user or dev.name or ""
        if any(w in name.lower() for w in NOT_A_KIND_DEVICE):
            continue
        picked: dict[str, str] = {}
        used: set[str] = set()
        score = 0
        for field, fkind, words in PART_FIELDS[kind]:
            if (kind, field) in PART_SKIP_GUESS:
                continue
            cands = sorted(((_field_score(st, fkind, words, field), st.entity_id) for st in states
                            if st.entity_id not in used), reverse=True)
            if cands and cands[0][0] > 0:
                picked[field] = cands[0][1]
                used.add(cands[0][1])
                score += 1
        if KEY_FIELD.get(kind) in picked and score >= 2 and (best is None or score > best["score"]):
            best = {"score": score, "device_id": device_id, "name": name, "sensors": picked}
    return best


def capacity_guess(hass: HomeAssistant) -> float | None:
    """A battery's full size from a sensor (a BYD's "Maximum capacity"), for the Simple setup's battery size."""
    best = None
    for st in hass.states.async_all("sensor"):
        a = st.attributes
        if a.get("device_class") != "energy_storage" or a.get("restored"):
            continue
        hay = _haystack(st)
        if not any(w in hay for w in ("maximum_capacity", "max_capacity", "full_capacity", "capacity")):
            continue
        v = to_number(st, "energy")
        if v is None or v <= 0:
            continue
        rank = 2 if "max" in hay or "full" in hay else 1
        if best is None or rank > best[0]:
            best = (rank, v)
    return round(best[1], 2) if best else None
