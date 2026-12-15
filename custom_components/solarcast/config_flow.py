"""Setup screens.

Pair with SolarCast, then choose Simple or Advanced:
- Simple: power now -> today's totals -> extra details -> your system -> location -> check -> history.
- Advanced: main readings first, then a menu: main readings, inverters, solar arrays, batteries, other devices,
  forecast, location, finish.
Every sensor picker is a dropdown that shows what each sensor reads right now, likely matches first.
"""
from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow

try:  # Home Assistant 2025.8 and later reload the integration after the Configure screens by themselves
    from homeassistant.config_entries import OptionsFlowWithReload as _OptionsBase
    RELOADS_ITSELF = True
except ImportError:  # older: __init__.py reloads on an update listener
    _OptionsBase = OptionsFlow
    RELOADS_ITSELF = False

from homeassistant.const import __version__ as HA_VERSION
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers import selector as sel

from .api import BadRequest, CannotConnect, KeyRefused, SolarCastClient, TooOften, normalise_url
from .const import (
    CONF_CODE, CONF_EVERY, CONF_HISTORY_DAYS, CONF_HISTORY_DONE, CONF_KEY, CONF_STATION, CONF_URL, DEFAULT_EVERY,
    DEFAULT_URL, DEVICE_TYPES, DOMAIN, FACING, FIELD, FORECAST_ROLES, HISTORY_CHOICES, OPT_DETAIL, OPT_FORECAST,
    COUNTER_FIELDS, OPT_INVERT, OPT_LIFETIME, OPT_LOCATION, OPT_MAP, OPT_PARTS, OPT_RESERVE_FIXED, OPT_SYSTEM, PART_FIELDS, PART_MAX,
    ROLE_BY_METRIC, ROLES,
)
from .mapping import (
    NOT_USED, capacity_guess, choices, describe, device_guess, guess_invert, is_half, looks_lifetime, reading, migrate, new_key, now_text, plan, shape, show,
    snapshot, suggest, to_number,
)

TICK = sel.BooleanSelector()
TEXT = sel.TextSelector()
PERCENT = sel.NumberSelector(sel.NumberSelectorConfig(min=0, max=100, step=1, mode=sel.NumberSelectorMode.BOX,
                                                      unit_of_measurement="%"))
INVERT_FIELD = {"grid_power": "grid_invert", "battery_power": "battery_invert"}
TODAY_METRICS = [r["metric"] for r in ROLES if r["metric"].startswith("today_")]
LIFETIME = sel.SelectSelector(sel.SelectSelectorConfig(options=TODAY_METRICS, multiple=True,
                                                       translation_key="lifetime", mode=sel.SelectSelectorMode.LIST))
FACING_SEL = sel.SelectSelector(sel.SelectSelectorConfig(options=list(FACING), translation_key="facing",
                                                         mode=sel.SelectSelectorMode.DROPDOWN))
KIND_STEP = {"inverter": "inverters", "array": "arrays", "battery": "batteries", "device": "devices"}
PART_STEPS = {k: f"part_{k}" for k in PART_FIELDS}
SAY_METRIC = {
    "pv_power": "Solar", "load_power": "House", "grid_power": "Grid", "battery_power": "Battery",
    "battery_soc": "Battery charge", "today_pv": "Solar today", "today_load": "House today",
    "today_import": "Bought today", "today_export": "Sold today", "today_charge": "Battery charged today",
    "today_discharge": "Battery gave out today", "battery_reserve": "Battery reserve", "battery_kwh": "Battery energy",
}
CHECK_AGAIN = "\n\n_Here's what your choices read. Press Submit again if they look right._"


def number(lo: float, hi: float, step: float, unit: str) -> sel.NumberSelector:
    return sel.NumberSelector(sel.NumberSelectorConfig(min=lo, max=hi, step=step, mode=sel.NumberSelectorMode.BOX,
                                                       unit_of_measurement=unit))


def dropdown(options: list[dict]) -> sel.SelectSelector:
    return sel.SelectSelector(sel.SelectSelectorConfig(options=options, mode=sel.SelectSelectorMode.DROPDOWN,
                                                       custom_value=False, sort=False))


PART_META: dict[str, list[tuple[str, Any]]] = {
    "inverter": [("rated_kw", number(0, 100, 0.1, "kW")), ("model", TEXT)],
    "array": [("kwp", number(0, 100, 0.01, "kWp")), ("facing", FACING_SEL), ("tilt", number(0, 90, 1, "°")),
              ("panels", number(0, 500, 1, "panels"))],
    "battery": [("capacity_kwh", number(0, 500, 0.1, "kWh")), ("new_kwh", number(0, 500, 0.1, "kWh")), ("model", TEXT)],
    "device": [],
}


async def _pair(hass: HomeAssistant, url: str, code: str) -> tuple[dict | None, str | None]:
    client = SolarCastClient(async_get_clientsession(hass), url)
    try:
        return await client.pair(code, HA_VERSION), None
    except (BadRequest, KeyRefused):
        return None, "invalid_code"
    except TooOften:
        return None, "too_often"
    except CannotConnect:
        return None, "cannot_connect"
    except Exception:  # noqa: BLE001 - shown to the person as "something went wrong"
        return None, "unknown"


class _Setup:
    """The sensor-choosing screens, shared by first setup and the Configure button."""

    hass: HomeAssistant
    _opts: dict[str, Any]
    _first_time: bool
    _editing: dict | None

    # ---------- the station's main readings (power / totals / extras) ----------

    def _metrics(self, step: str) -> list[str]:
        return [r["metric"] for r in ROLES if r["step"] == step]

    def _schema(self, step: str) -> vol.Schema:
        mapping = self._opts.get(OPT_MAP) or {}
        fields: dict = {}
        for metric in self._metrics(step):
            role = ROLE_BY_METRIC[metric]
            opts = choices(self.hass, role["kind"], role["words"], mapping.get(metric), role.get("avoid"),
                           counter=metric.startswith("today_"))
            fields[vol.Optional(FIELD[metric], default=NOT_USED)] = dropdown(opts)
            if metric == "battery_reserve":
                fields[vol.Optional(OPT_RESERVE_FIXED)] = PERCENT
            if metric in INVERT_FIELD:
                fields[vol.Optional(INVERT_FIELD[metric], default=False)] = TICK
        if step == "totals":
            fields[vol.Optional(OPT_LIFETIME)] = LIFETIME
        return vol.Schema(fields)

    def _suggested(self, step: str) -> dict[str, Any]:
        mapping = self._opts.setdefault(OPT_MAP, {})
        inv = self._opts.setdefault(OPT_INVERT, {})
        metrics = self._metrics(step)
        if self._first_time and not self._opts.get(f"_seen_{step}"):
            taken = set(mapping.values())
            for metric, eid in suggest(self.hass, [m for m in metrics if m not in mapping], taken).items():
                mapping[metric] = eid
            # a pair's second sensor only belongs when the first is one half (grid import, battery charge)
            for metric in metrics:
                partner = ROLE_BY_METRIC[metric].get("pair_of")
                if partner and not self._opts.get(f"_seen_{step}") and not is_half(mapping.get(partner)):
                    mapping.pop(metric, None)
            for metric in INVERT_FIELD:
                if metric in metrics and metric not in inv:
                    inv[metric] = guess_invert(self.hass, metric, mapping.get(metric))
        out: dict[str, Any] = {FIELD[m]: mapping.get(m) or NOT_USED for m in metrics}
        for metric, field in INVERT_FIELD.items():
            if metric in metrics:
                out[field] = bool(inv.get(metric))
        if step == "totals":
            if OPT_LIFETIME not in self._opts:
                self._opts[OPT_LIFETIME] = [m for m in metrics if looks_lifetime(self.hass, mapping.get(m))]
            out[OPT_LIFETIME] = list(self._opts[OPT_LIFETIME])
        if step == "extras" and self._opts.get(OPT_RESERVE_FIXED) is not None:
            out[OPT_RESERVE_FIXED] = self._opts[OPT_RESERVE_FIXED]
        return out

    def _picks(self, step: str) -> tuple:
        m = self._opts.get(OPT_MAP) or {}
        inv = self._opts.get(OPT_INVERT) or {}
        return (tuple((x, m.get(x), bool(inv.get(x))) for x in self._metrics(step)),
                tuple(sorted(self._opts.get(OPT_LIFETIME) or [])), self._opts.get(OPT_RESERVE_FIXED))

    def _take(self, step: str, user_input: dict) -> None:
        mapping = self._opts.setdefault(OPT_MAP, {})
        inv = self._opts.setdefault(OPT_INVERT, {})
        for metric in self._metrics(step):
            eid = user_input.get(FIELD[metric]) or None
            if eid:
                mapping[metric] = eid
            else:
                mapping.pop(metric, None)
            if metric in INVERT_FIELD:
                inv[metric] = bool(user_input.get(INVERT_FIELD[metric]))
        if step == "totals":
            self._opts[OPT_LIFETIME] = [m for m in (user_input.get(OPT_LIFETIME) or []) if mapping.get(m)]
        if step == "extras":
            fixed = user_input.get(OPT_RESERVE_FIXED)
            self._opts[OPT_RESERVE_FIXED] = None if fixed in (None, "") else max(0.0, min(100.0, float(fixed)))
        self._opts[f"_seen_{step}"] = True

    def _live(self, step: str) -> str:
        """The step's chosen sensors as SolarCast will see them (after any sign flip)."""
        mapping = self._opts.get(OPT_MAP) or {}
        lifetime = set(self._opts.get(OPT_LIFETIME) or [])
        lines = []
        for metric in self._metrics(step):
            eid = mapping.get(metric)
            if not eid:
                continue
            role = ROLE_BY_METRIC[metric]
            if role.get("pair_of"):
                continue  # shown together with its first half
            label = SAY_METRIC.get(metric, metric.replace("_", " "))
            pair = mapping.get(f"{metric}_out")
            v = reading(self.hass, {"entity_id": eid, "kind": role["kind"], "minus": pair,
                                    "zero": metric in ("pv_power", "battery_power")})
            if pair:
                label += " (in − out)"
            if v is None:
                lines.append(f"- {label}: **{now_text(self.hass, eid, role['kind'])}**")
                continue
            if metric in lifetime:
                lines.append(f"- {label}: meter at {v:,.1f} kWh (today is worked out from it)")
                continue
            v = shape({"abs": role.get("abs", False), "invert": bool((self._opts.get(OPT_INVERT) or {}).get(metric))}, v)
            words = ""
            if metric == "grid_power" and v:
                words = "buying " if v > 0 else "selling "
            if metric == "battery_power" and v:
                words = "charging " if v > 0 else "giving power "
            lines.append(f"- {label}: {words}**{show(abs(v) if words else v, role['kind'])}**")
        if step == "totals" and not lines:
            lines.append("- No counters chosen. That's fine: SolarCast works out the day's totals from the power "
                         "readings instead, a little less exactly.")
        if step == "extras" and not mapping.get("battery_reserve") and self._opts.get(OPT_RESERVE_FIXED) is not None:
            lines.append(f"- battery reserve: typed in, **{self._opts[OPT_RESERVE_FIXED]:.0f} %**")
        return ("**As SolarCast will see them:**\n" + "\n".join(lines)) if lines else ""

    async def _main_step(self, step: str, user_input: dict | None, next_step) -> ConfigFlowResult:
        note = ""
        if user_input is not None:
            self._take(step, user_input)
            if self._picks(step) == self._opts.get(f"_shown_{step}"):
                return await next_step()
            note = CHECK_AGAIN  # something changed: show what it reads, then go on
        values = self._suggested(step)  # fills the guesses the first time, so the dropdowns open on them
        self._opts[f"_shown_{step}"] = self._picks(step)
        return self.async_show_form(
            step_id=step,
            data_schema=self.add_suggested_values_to_schema(self._schema(step), values),
            description_placeholders={"current": self._live(step) + note},
            last_step=False,
        )

    async def async_step_power(self, user_input=None) -> ConfigFlowResult:
        return await self._main_step("power", user_input, self.async_step_totals)

    async def async_step_totals(self, user_input=None) -> ConfigFlowResult:
        return await self._main_step("totals", user_input, self.async_step_extras)

    async def async_step_extras(self, user_input=None) -> ConfigFlowResult:
        nxt = self.async_step_system if self._opts.get(OPT_DETAIL) == "simple" else self.async_step_hub
        return await self._main_step("extras", user_input, nxt)

    # ---------- simple: your system ----------

    async def async_step_system(self, user_input=None) -> ConfigFlowResult:
        if user_input is not None:
            self._opts[OPT_SYSTEM] = {k: v for k, v in user_input.items() if v not in (None, "")}
            return await self.async_step_location()
        schema = vol.Schema({
            vol.Optional("kwp"): number(0, 100, 0.01, "kWp"),
            vol.Optional("facing"): FACING_SEL,
            vol.Optional("tilt"): number(0, 90, 1, "°"),
            vol.Optional("inverter_kw"): number(0, 100, 0.1, "kW"),
            vol.Optional("battery_kwh"): number(0, 500, 0.1, "kWh"),
        })
        known = dict(self._opts.get(OPT_SYSTEM) or {})
        if "battery_kwh" not in known and OPT_SYSTEM not in self._opts:
            cap = capacity_guess(self.hass)
            if cap:
                known["battery_kwh"] = cap
        return self.async_show_form(
            step_id="system",
            data_schema=self.add_suggested_values_to_schema(schema, known),
            last_step=False,
        )

    # ---------- location ----------

    async def async_step_location(self, user_input=None) -> ConfigFlowResult:
        advanced = self._opts.get(OPT_DETAIL) == "advanced"
        if user_input is not None:
            loc = user_input.get("where")
            if loc and abs(float(loc["latitude"])) < 0.01 and abs(float(loc["longitude"])) < 0.01:
                loc = None  # 0,0 is "not set", not a place
            if user_input.get("share", True) and not loc:
                return self.async_show_form(
                    step_id="location", data_schema=self._location_schema(True, None),
                    errors={"base": "pick_location"}, last_step=False)
            if user_input.get("share", True) and loc:
                self._opts[OPT_LOCATION] = {"lat": round(float(loc["latitude"]), 2), "lon": round(float(loc["longitude"]), 2)}
            else:
                self._opts[OPT_LOCATION] = None
            if advanced and not self._opts.pop("_finishing", False):
                return await self.async_step_hub()
            return await self.async_step_check()
        loc = self._opts.get(OPT_LOCATION)
        here = {"latitude": loc["lat"], "longitude": loc["lon"]} if loc else \
            {"latitude": self.hass.config.latitude, "longitude": self.hass.config.longitude}
        if abs(here["latitude"] or 0) < 0.01 and abs(here["longitude"] or 0) < 0.01:
            here = None  # Home Assistant has no home location set
        share = loc is not None or OPT_LOCATION not in self._opts
        return self.async_show_form(step_id="location", data_schema=self._location_schema(share, here), last_step=False)

    def _location_schema(self, share: bool, here: dict | None) -> vol.Schema:
        where = vol.Optional("where", default=here) if here else vol.Optional("where")
        return vol.Schema({
            vol.Required("share", default=share): TICK,
            where: sel.LocationSelector(sel.LocationSelectorConfig(radius=False)),
        })

    # ---------- advanced: the menu ----------

    def _parts(self, kind: str | None = None) -> list[dict]:
        parts = self._opts.setdefault(OPT_PARTS, [])
        return [p for p in parts if kind is None or p["kind"] == kind]

    async def async_step_hub(self, user_input=None) -> ConfigFlowResult:
        def names(kind: str) -> str:
            got = [p.get("name") or p["key"] for p in self._parts(kind)]
            return ", ".join(got) if got else "none yet"
        mapping = self._opts.get(OPT_MAP) or {}
        loc = self._opts.get(OPT_LOCATION)
        return self.async_show_menu(
            step_id="hub",
            menu_options=["main", "inverters", "arrays", "batteries", "devices", "forecast", "location", "finish"],
            description_placeholders={
                "main": f"{len(mapping)} sensors chosen",
                "inverters": names("inverter"), "arrays": names("array"),
                "batteries": names("battery"), "devices": names("device"),
                "forecast": f"{len([v for v in (self._opts.get(OPT_FORECAST) or {}).values() if v])} sensors chosen",
                "location": f"{loc['lat']}, {loc['lon']}" if loc else
                ("not shared" if OPT_LOCATION in self._opts else "not set yet (needed for weather and forecasts)"),
            },
        )

    async def async_step_main(self, user_input=None) -> ConfigFlowResult:
        return await self.async_step_power()

    async def async_step_inverters(self, user_input=None) -> ConfigFlowResult:
        return await self._pick("inverter", user_input)

    async def async_step_arrays(self, user_input=None) -> ConfigFlowResult:
        return await self._pick("array", user_input)

    async def async_step_batteries(self, user_input=None) -> ConfigFlowResult:
        return await self._pick("battery", user_input)

    async def async_step_devices(self, user_input=None) -> ConfigFlowResult:
        return await self._pick("device", user_input)

    async def _pick(self, kind: str, user_input: dict | None) -> ConfigFlowResult:
        """Which part to change, or add one, or go back."""
        parts = self._parts(kind)
        if user_input is not None:
            choice = user_input["choice"]
            if choice == "back":
                return await self.async_step_hub()
            self._editing = None if choice == "add" else next((p for p in parts if p["key"] == choice), None)
            self._prefill = None
            if choice == "add" and kind in ("inverter", "battery"):
                others = self._parts()
                taken = {e for p in others for e in (p.get("sensors") or {}).values() if e}
                self._prefill = device_guess(self.hass, kind, {p["device"] for p in others if p.get("device")}, taken)
            self._opts.pop("_shown_part", None)
            return await self._part_form(kind, None)
        opts = [{"value": p["key"], "label": f"Change “{p.get('name') or p['key']}”"} for p in parts]
        if len(parts) < PART_MAX[kind]:
            opts.append({"value": "add", "label": "Add one"})
        opts.append({"value": "back", "label": "Back to the menu"})
        default = "add" if not parts else opts[0]["value"]
        return self.async_show_form(
            step_id=KIND_STEP[kind],
            data_schema=vol.Schema({vol.Required("choice", default=default): sel.SelectSelector(
                sel.SelectSelectorConfig(options=opts, mode=sel.SelectSelectorMode.LIST))}),
            description_placeholders={"count": str(len(parts)), "max": str(PART_MAX[kind])},
            last_step=False,
        )

    def _part_schema(self, kind: str, part: dict | None) -> vol.Schema:
        fields: dict = {vol.Required("name"): TEXT}
        if kind == "device":
            fields[vol.Required("type", default="other")] = sel.SelectSelector(sel.SelectSelectorConfig(
                options=DEVICE_TYPES, translation_key="device_type", mode=sel.SelectSelectorMode.DROPDOWN))
        sensors = (part or {}).get("sensors") or {}
        name_words = [w for w in ((part or {}).get("name") or "").lower().split() if len(w) > 2]
        for field, fkind, words in PART_FIELDS[kind]:
            opts = choices(self.hass, fkind, words + name_words, sensors.get(field), counter=field in COUNTER_FIELDS)
            fields[vol.Optional(field, default=NOT_USED)] = dropdown(opts)
            if (kind, field) == ("battery", "power"):
                fields[vol.Optional("invert_power", default=False)] = TICK
        for meta, selector in PART_META[kind]:
            fields[vol.Optional(meta)] = selector
        if kind == "array":
            invs = [{"value": p["key"], "label": p.get("name") or p["key"]} for p in self._parts("inverter")]
            if invs:
                fields[vol.Optional("inverter")] = sel.SelectSelector(sel.SelectSelectorConfig(
                    options=invs, mode=sel.SelectSelectorMode.DROPDOWN))
        if part is not None and part in self._parts():
            fields[vol.Optional("remove", default=False)] = TICK
        return vol.Schema(fields)

    def _part_values(self, part: dict | None) -> dict:
        if not part:
            return {}
        out: dict[str, Any] = {"name": part.get("name") or part["key"]}
        out.update({f: e for f, e in (part.get("sensors") or {}).items() if e})
        out.update({k: v for k, v in (part.get("meta") or {}).items() if v not in (None, "")})
        if part.get("type"):
            out["type"] = part["type"]
        if (part.get("invert") or {}).get("power"):
            out["invert_power"] = True
        return out

    def _part_live(self, kind: str, part: dict | None) -> str:
        if not part:
            return ""
        lines = []
        for field, fkind, _ in PART_FIELDS[kind]:
            eid = (part.get("sensors") or {}).get(field)
            if not eid:
                continue
            txt = now_text(self.hass, eid, fkind)
            if (kind, field) == ("battery", "power"):
                v = to_number(self.hass.states.get(eid), "power")
                if v is not None:
                    v = -v if (part.get("invert") or {}).get("power") else v
                    txt = ("charging " if v > 0 else "giving power " if v < 0 else "") + f"{abs(v):.2f} kW"
            lines.append(f"- {field.replace('_', ' ')}: **{txt}**")
        return ("**As SolarCast will see them:**\n" + "\n".join(lines)) if lines else ""

    async def _part_form(self, kind: str, user_input: dict | None) -> ConfigFlowResult:
        part = self._editing
        errors: dict[str, str] = {}
        note = ""
        if user_input is not None:
            if user_input.get("remove") and part is not None:
                self._opts[OPT_PARTS] = [p for p in self._parts() if p is not part]
                self._editing = None
                return await self._pick(kind, None)
            name = (user_input.get("name") or "").strip()
            if not name:
                errors["name"] = "name_needed"
            else:
                if part is None or part not in self._parts():
                    part = {"kind": kind, "key": new_key(name, {p["key"] for p in self._parts(kind)}),
                            "sensors": {}, "invert": {}, "meta": {}}
                    if getattr(self, "_prefill", None):
                        part["device"] = self._prefill["device_id"]
                    self._prefill = None
                    self._opts[OPT_PARTS].append(part)
                part["name"] = name
                part["sensors"] = {f: user_input[f] for f, _, _ in PART_FIELDS[kind] if user_input.get(f)}
                part["invert"] = {"power": True} if user_input.get("invert_power") else {}
                part["meta"] = {m: user_input[m] for m, _ in PART_META[kind] if user_input.get(m) not in (None, "")}
                if "panels" in part["meta"]:
                    part["meta"]["panels"] = int(part["meta"]["panels"])
                if kind == "array" and user_input.get("inverter"):
                    part["meta"]["inverter"] = user_input["inverter"]
                if kind == "device":
                    part["type"] = user_input.get("type") or "other"
                self._editing = part
                now = (tuple(sorted(part["sensors"].items())), tuple(sorted(part["invert"].items())))
                if now == self._opts.get("_shown_part") or not part["sensors"]:
                    return await self._pick(kind, None)
                note = CHECK_AGAIN  # show what the new choices read before going back to the list
        prefill = getattr(self, "_prefill", None) if part is None else None
        if part is not None and part in self._parts():
            self._opts["_shown_part"] = (tuple(sorted((part.get("sensors") or {}).items())),
                                         tuple(sorted((part.get("invert") or {}).items())))
        elif prefill:
            self._opts["_shown_part"] = (tuple(sorted(prefill["sensors"].items())), ())
        values = user_input if errors else self._part_values(part)
        if prefill and not errors and user_input is None:
            values = {"name": prefill["name"], **prefill["sensors"]}
        return self.async_show_form(
            step_id=PART_STEPS[kind],
            data_schema=self.add_suggested_values_to_schema(self._part_schema(kind, part), values or {}),
            errors=errors,
            description_placeholders={"current": (self._part_live(kind, part) if part or not prefill else
                                                  self._part_live(kind, {"sensors": prefill["sensors"]}) +
                                                  f"\n\n_Filled in from “{prefill['name']}”. Check them, change any you like._")
                                      + note},
            last_step=False,
        )

    async def async_step_part_inverter(self, user_input=None) -> ConfigFlowResult:
        return await self._part_form("inverter", user_input)

    async def async_step_part_array(self, user_input=None) -> ConfigFlowResult:
        return await self._part_form("array", user_input)

    async def async_step_part_battery(self, user_input=None) -> ConfigFlowResult:
        return await self._part_form("battery", user_input)

    async def async_step_part_device(self, user_input=None) -> ConfigFlowResult:
        return await self._part_form("device", user_input)

    async def async_step_forecast(self, user_input=None) -> ConfigFlowResult:
        fc = self._opts.setdefault(OPT_FORECAST, {})
        if user_input is not None:
            self._opts[OPT_FORECAST] = {m: user_input[m] for m in FORECAST_ROLES if user_input.get(m)}
            return await self.async_step_hub()
        if not fc and not self._opts.get("_seen_forecast"):
            self._opts["_seen_forecast"] = True
            for m, eid in suggest(self.hass, [m for m in FORECAST_ROLES if m not in fc], set()).items():
                fc[m] = eid
        fields = {}
        for metric, (kind, words, avoid) in FORECAST_ROLES.items():
            fields[vol.Optional(metric, default=NOT_USED)] = dropdown(choices(self.hass, kind, words, fc.get(metric), avoid))
        return self.async_show_form(
            step_id="forecast",
            data_schema=self.add_suggested_values_to_schema(vol.Schema(fields), {m: fc.get(m) or NOT_USED for m in FORECAST_ROLES}),
            last_step=False,
        )

    async def async_step_finish(self, user_input=None) -> ConfigFlowResult:
        if OPT_LOCATION not in self._opts:  # never asked yet: ask once before the check
            self._opts["_finishing"] = True
            return await self.async_step_location()
        return await self.async_step_check()

    # ---------- check ----------

    async def async_step_check(self, user_input=None) -> ConfigFlowResult:
        if user_input is not None:
            if not user_input.get("looks_right", True):
                return await (self.async_step_hub() if self._opts.get(OPT_DETAIL) == "advanced" else self.async_step_power())
            return await self._mapping_done()
        clean = self._clean()
        items = plan(self.hass, clean)
        if not items:
            self._opts.pop("_shown_power", None)
            return self.async_show_form(
                step_id="power",
                data_schema=self.add_suggested_values_to_schema(self._schema("power"), self._suggested("power")),
                errors={"base": "nothing_chosen"}, description_placeholders={"current": ""}, last_step=False)
        values, texts = snapshot(self.hass, items)
        names = {f"{p['kind']}.{p['key']}": p.get("name") or p["key"] for p in clean.get(OPT_PARTS) or []}
        readings = describe(values, texts, names)
        forever = [i for i in items if i.get("lifetime")]
        if forever:
            readings += ("\n\nWorked out each day from meters that count forever: " +
                         ", ".join(i["entity_id"] for i in forever) + ".")
        readings += "\n\n" + self._install_summary(clean)
        return self.async_show_form(
            step_id="check",
            data_schema=vol.Schema({vol.Required("looks_right", default=True): TICK}),
            description_placeholders={"readings": readings},
            last_step=not isinstance(self, ConfigFlow),
        )

    def _install_summary(self, o: dict) -> str:
        lines = ["**Your system, for SolarCast's forecasts:**"]
        facing = {k: k.upper() for k in FACING}
        if o.get(OPT_DETAIL) == "simple":
            s = o.get(OPT_SYSTEM) or {}
            bits = []
            if s.get("kwp"):
                bits.append(f"{s['kwp']:g} kWp of panels")
            if s.get("facing"):
                bits.append(f"facing {facing.get(s['facing'], s['facing'])}")
            if s.get("tilt") is not None:
                bits.append(f"tilted {s['tilt']:.0f}°")
            if s.get("inverter_kw"):
                bits.append(f"{s['inverter_kw']:g} kW inverter")
            if s.get("battery_kwh"):
                bits.append(f"{s['battery_kwh']:g} kWh battery")
            lines.append("- " + (", ".join(bits) if bits else "not filled in (SolarCast can't forecast without the panel size)"))
        else:
            inv_names = {p["key"]: p.get("name") for p in o.get(OPT_PARTS) or [] if p["kind"] == "inverter"}
            say = {
                "kwp": lambda v: f"{v:g} kWp", "facing": lambda v: f"facing {facing.get(v, v)}",
                "tilt": lambda v: f"tilted {v:.0f}°", "panels": lambda v: f"{v:.0f} panels",
                "rated_kw": lambda v: f"{v:g} kW", "capacity_kwh": lambda v: f"{v:g} kWh", "kwp": lambda v: f"{v:g} kWp",
                "facing": lambda v: f"facing {facing.get(v, v)}", "tilt": lambda v: f"tilted {v:.0f}°",
                "panels": lambda v: f"{v:.0f} panels", "model": lambda v: str(v),
                "new_kwh": lambda v: f"{v:g} kWh when new",
                "inverter": lambda v: f"on {inv_names.get(v, v)}",
            }
            kinds = {"inverter": "Inverter", "array": "Array", "battery": "Battery", "device": "Device"}
            for p in o.get(OPT_PARTS) or []:
                meta = p.get("meta") or {}
                m = [f(meta[k]) for k, f in say.items() if meta.get(k) not in (None, "")]
                lines.append(f"- {kinds[p['kind']]} “{p.get('name')}”" + (": " + ", ".join(m) if m else ""))
            if len(lines) == 1:
                lines.append("- no inverters, arrays, batteries or devices added")
        loc = o.get(OPT_LOCATION)
        lines.append(f"- Location: {loc['lat']}, {loc['lon']} (to about 1 km)" if loc else
                     "- Location: not shared (no local weather or forecast)")
        return "\n".join(lines)

    def _clean(self) -> dict[str, Any]:
        mapping = {m: e for m, e in (self._opts.get(OPT_MAP) or {}).items() if e}
        advanced = self._opts.get(OPT_DETAIL) == "advanced"
        return {
            OPT_DETAIL: "advanced" if advanced else "simple",
            OPT_MAP: mapping,
            OPT_INVERT: {m: True for m, v in (self._opts.get(OPT_INVERT) or {}).items() if v},
            OPT_LIFETIME: [m for m in (self._opts.get(OPT_LIFETIME) or []) if mapping.get(m)],
            OPT_RESERVE_FIXED: self._opts.get(OPT_RESERVE_FIXED),
            OPT_PARTS: [dict(p) for p in (self._opts.get(OPT_PARTS) or [])] if advanced else [],
            OPT_FORECAST: dict(self._opts.get(OPT_FORECAST) or {}) if advanced else {},
            OPT_SYSTEM: dict(self._opts.get(OPT_SYSTEM) or {}),
            OPT_LOCATION: self._opts.get(OPT_LOCATION),
        }

    # ---------- simple or advanced ----------

    async def async_step_detail(self, user_input=None) -> ConfigFlowResult:
        return self.async_show_menu(step_id="detail", menu_options=["simple", "advanced"])

    async def async_step_simple(self, user_input=None) -> ConfigFlowResult:
        self._opts[OPT_DETAIL] = "simple"
        return await self.async_step_power()

    async def async_step_advanced(self, user_input=None) -> ConfigFlowResult:
        self._opts[OPT_DETAIL] = "advanced"
        if self._first_time and not self._opts.get("_seen_extras"):
            return await self.async_step_power()  # the main readings first, then the menu
        return await self.async_step_hub()

    async def _mapping_done(self) -> ConfigFlowResult:
        raise NotImplementedError


class SolarCastConfigFlow(_Setup, ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._opts = {}
        self._first_time = True
        self._paired: dict[str, Any] = {}
        self._editing = None
        self._prefill = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return SolarCastOptionsFlow()

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            url = normalise_url(user_input[CONF_URL])
            res, err = await _pair(self.hass, url, user_input[CONF_CODE])
            if err:
                errors["base"] = err
            elif not res.get("key") or not isinstance(res.get("station"), dict):
                errors["base"] = "unknown"
            else:
                station = res["station"]
                await self.async_set_unique_id(station.get("slug") or res["key"][-12:], raise_on_progress=False)
                self._abort_if_unique_id_configured()
                self._paired = {
                    CONF_URL: url,
                    CONF_KEY: res["key"],
                    CONF_STATION: station,
                    CONF_EVERY: int(res.get("every_seconds") or DEFAULT_EVERY),
                }
                return await self.async_step_detail()
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({vol.Required(CONF_URL): str, vol.Required(CONF_CODE): str}),
                user_input or {CONF_URL: DEFAULT_URL},
            ),
            errors=errors,
            last_step=False,
        )

    async def _mapping_done(self) -> ConfigFlowResult:
        return await self.async_step_history()

    async def async_step_history(self, user_input=None) -> ConfigFlowResult:
        if user_input is not None:
            station = self._paired[CONF_STATION]
            return self.async_create_entry(
                title=station.get("name") or station.get("slug") or "SolarCast",
                data={**self._paired, CONF_HISTORY_DAYS: user_input[CONF_HISTORY_DAYS], CONF_HISTORY_DONE: False},
                options=self._clean(),
            )
        return self.async_show_form(
            step_id="history",
            data_schema=vol.Schema({
                vol.Required(CONF_HISTORY_DAYS, default="all"): sel.SelectSelector(sel.SelectSelectorConfig(
                    options=HISTORY_CHOICES, translation_key="history_days", mode=sel.SelectSelectorMode.LIST)),
            }),
            description_placeholders={"station": self._paired[CONF_STATION].get("name", "")},
            last_step=True,
        )

    async def async_step_reauth(self, entry_data) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input=None) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            res, err = await _pair(self.hass, entry.data[CONF_URL], user_input[CONF_CODE])
            if err:
                errors["base"] = err
            elif (res.get("station") or {}).get("slug") != entry.data[CONF_STATION].get("slug"):
                errors["base"] = "wrong_station"
            else:
                return self.async_update_reload_and_abort(
                    entry, data={**entry.data, CONF_KEY: res["key"], CONF_STATION: res["station"]},
                )
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_CODE): str}),
            errors=errors,
            description_placeholders={"station": entry.data[CONF_STATION].get("name", "")},
        )


class SolarCastOptionsFlow(_Setup, _OptionsBase):
    """The Configure button: change what is sent and the installation details."""

    def __init__(self) -> None:
        self._opts = {}
        self._first_time = False
        self._editing = None

    async def async_step_init(self, user_input=None) -> ConfigFlowResult:
        o = migrate(self.hass, dict(self.config_entry.options))
        self._opts = {
            OPT_DETAIL: o.get(OPT_DETAIL) or "simple",
            OPT_MAP: dict(o.get(OPT_MAP) or {}),
            OPT_INVERT: dict(o.get(OPT_INVERT) or {}),
            OPT_LIFETIME: list(o.get(OPT_LIFETIME) or []),
            OPT_RESERVE_FIXED: o.get(OPT_RESERVE_FIXED),
            OPT_PARTS: [dict(p) for p in o.get(OPT_PARTS) or []],
            OPT_FORECAST: dict(o.get(OPT_FORECAST) or {}),
            OPT_SYSTEM: dict(o.get(OPT_SYSTEM) or {}),
            OPT_LOCATION: o.get(OPT_LOCATION),
        }
        return await self.async_step_detail()

    async def _mapping_done(self) -> ConfigFlowResult:
        return self.async_create_entry(title="", data=self._clean())
