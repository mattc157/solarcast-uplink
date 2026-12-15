"""Setup screens: pair with SolarCast, choose the sensors (with suggestions), check them, choose how much history."""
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
    DEFAULT_URL, DOMAIN, FIELD, HISTORY_CHOICES, METRIC_OF_FIELD, OPT_ARRAYS, OPT_BATTERY_STATUS, OPT_INVERT,
    OPT_INVERTER_STATUS, OPT_INVERTERS, OPT_LIFETIME, OPT_MAP, ROLE_BY_METRIC, ROLES,
)
from .mapping import describe, guess_invert, looks_lifetime, plan, snapshot, suggest, unit_fits

SENSOR = sel.EntitySelector(sel.EntitySelectorConfig(domain="sensor"))
SENSORS = sel.EntitySelector(sel.EntitySelectorConfig(domain="sensor", multiple=True))
STATUS = sel.EntitySelector(sel.EntitySelectorConfig(domain=["sensor", "select", "text"], multiple=True))
TICK = sel.BooleanSelector()
INVERT_FIELD = {"grid_power": "grid_invert", "battery_power": "battery_invert"}
TODAY_METRICS = [r["metric"] for r in ROLES if r["metric"].startswith("today_")]
LIFETIME = sel.SelectSelector(sel.SelectSelectorConfig(options=TODAY_METRICS, multiple=True,
                                                       translation_key="lifetime", mode=sel.SelectSelectorMode.LIST))
EXTRA_LISTS = {OPT_ARRAYS: SENSORS, OPT_INVERTERS: SENSORS, OPT_INVERTER_STATUS: STATUS, OPT_BATTERY_STATUS: STATUS}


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


class _Mapping:
    """The sensor-choosing steps, shared by first setup and the Configure button."""

    hass: HomeAssistant
    _opts: dict[str, Any]
    _first_time: bool

    def _metrics(self, step: str) -> list[str]:
        return [r["metric"] for r in ROLES if r["step"] == step]

    def _schema(self, step: str) -> vol.Schema:
        fields: dict = {}
        for metric in self._metrics(step):
            fields[vol.Optional(FIELD[metric])] = SENSOR
            if metric in INVERT_FIELD:
                fields[vol.Optional(INVERT_FIELD[metric], default=False)] = TICK
        if step == "totals":
            fields[vol.Optional(OPT_LIFETIME)] = LIFETIME
        if step == "extras":
            for key, selector in EXTRA_LISTS.items():
                fields[vol.Optional(key)] = selector
        return vol.Schema(fields)

    def _suggested(self, step: str) -> dict[str, Any]:
        mapping = self._opts.setdefault(OPT_MAP, {})
        inv = self._opts.setdefault(OPT_INVERT, {})
        metrics = self._metrics(step)
        if self._first_time and not self._opts.get(f"_seen_{step}"):
            taken = set(mapping.values())
            for metric, eid in suggest(self.hass, [m for m in metrics if m not in mapping], taken).items():
                mapping[metric] = eid
            for metric in INVERT_FIELD:
                if metric in metrics and metric not in inv:
                    inv[metric] = guess_invert(self.hass, metric, mapping.get(metric))
        out: dict[str, Any] = {FIELD[m]: mapping[m] for m in metrics if mapping.get(m)}
        for metric, field in INVERT_FIELD.items():
            if metric in metrics:
                out[field] = bool(inv.get(metric))
        if step == "totals":
            if OPT_LIFETIME not in self._opts:
                self._opts[OPT_LIFETIME] = [m for m in metrics if looks_lifetime(self.hass, mapping.get(m))]
            out[OPT_LIFETIME] = list(self._opts[OPT_LIFETIME])
        if step == "extras":
            for key in EXTRA_LISTS:
                if self._opts.get(key):
                    out[key] = list(self._opts[key])
        return out

    def _take(self, step: str, user_input: dict) -> dict[str, str]:
        errors: dict[str, str] = {}
        mapping = self._opts.setdefault(OPT_MAP, {})
        inv = self._opts.setdefault(OPT_INVERT, {})
        for metric in self._metrics(step):
            eid = user_input.get(FIELD[metric])
            if eid:
                st = self.hass.states.get(eid)
                unit = st.attributes.get("unit_of_measurement") if st else None
                if unit is not None and not unit_fits(unit, ROLE_BY_METRIC[metric]["kind"]):
                    errors[FIELD[metric]] = f"wrong_unit_{ROLE_BY_METRIC[metric]['kind']}"
                mapping[metric] = eid
            else:
                mapping.pop(metric, None)
            if metric in INVERT_FIELD:
                inv[metric] = bool(user_input.get(INVERT_FIELD[metric]))
        if step == "totals":
            self._opts[OPT_LIFETIME] = [m for m in (user_input.get(OPT_LIFETIME) or []) if mapping.get(m)]
        if step == "extras":
            for key in EXTRA_LISTS:
                self._opts[key] = list(user_input.get(key) or [])
            for eid in self._opts[OPT_ARRAYS] + self._opts[OPT_INVERTERS]:
                st = self.hass.states.get(eid)
                unit = st.attributes.get("unit_of_measurement") if st else None
                if unit is not None and not unit_fits(unit, "power"):
                    errors[OPT_ARRAYS if eid in self._opts[OPT_ARRAYS] else OPT_INVERTERS] = "wrong_unit_power"
        self._opts[f"_seen_{step}"] = True
        return errors

    async def _map_step(self, step: str, user_input: dict | None, next_step) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = self._take(step, user_input)
            if not errors:
                return await next_step()
        schema = self._schema(step)
        return self.async_show_form(
            step_id=step,
            data_schema=self.add_suggested_values_to_schema(schema, user_input if errors else self._suggested(step)),
            errors=errors,
        )

    async def async_step_power(self, user_input=None) -> ConfigFlowResult:
        return await self._map_step("power", user_input, self.async_step_totals)

    async def async_step_totals(self, user_input=None) -> ConfigFlowResult:
        return await self._map_step("totals", user_input, self.async_step_extras)

    async def async_step_extras(self, user_input=None) -> ConfigFlowResult:
        return await self._map_step("extras", user_input, self.async_step_check)

    async def async_step_check(self, user_input=None) -> ConfigFlowResult:
        if user_input is not None:
            if not user_input.get("looks_right", True):
                return await self.async_step_power()
            return await self._mapping_done()
        clean = self._clean()
        if not clean[OPT_MAP] and not any(clean[k] for k in EXTRA_LISTS):
            return self.async_show_form(step_id="power", data_schema=self._schema("power"),
                                        errors={"base": "nothing_chosen"})
        items = plan(self.hass, clean)
        values, texts = snapshot(self.hass, items)
        readings = describe(values, texts)
        forever = [i for i in items if i.get("lifetime")]
        if forever:
            readings += "\n\nWorked out each day from counters that count forever (shown in SolarCast from tonight's midnight, or straight away where Home Assistant's statistics have last midnight's reading): " + ", ".join(
                f"{i['metric'].replace('today_', '').replace('pv', 'solar').replace('load', 'house')} from {i['entity_id']}" for i in forever)
        return self.async_show_form(
            step_id="check",
            data_schema=vol.Schema({vol.Required("looks_right", default=True): TICK}),
            description_placeholders={"readings": readings},
        )

    def _clean(self) -> dict[str, Any]:
        return {
            OPT_MAP: {m: e for m, e in (self._opts.get(OPT_MAP) or {}).items() if e},
            OPT_INVERT: {m: bool(v) for m, v in (self._opts.get(OPT_INVERT) or {}).items() if v},
            OPT_LIFETIME: [m for m in (self._opts.get(OPT_LIFETIME) or []) if (self._opts.get(OPT_MAP) or {}).get(m)],
            **{k: list(self._opts.get(k) or []) for k in EXTRA_LISTS},
        }

    async def _mapping_done(self) -> ConfigFlowResult:
        raise NotImplementedError


class SolarCastConfigFlow(_Mapping, ConfigFlow, domain=DOMAIN):
    VERSION = 1

    def __init__(self) -> None:
        self._opts = {}
        self._first_time = True
        self._paired: dict[str, Any] = {}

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
                await self.async_set_unique_id(station.get("slug") or res["key"][-12:])
                self._abort_if_unique_id_configured()
                self._paired = {
                    CONF_URL: url,
                    CONF_KEY: res["key"],
                    CONF_STATION: station,
                    CONF_EVERY: int(res.get("every_seconds") or DEFAULT_EVERY),
                }
                return await self.async_step_power()
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({vol.Required(CONF_URL): str, vol.Required(CONF_CODE): str}),
                user_input or {CONF_URL: DEFAULT_URL},
            ),
            errors=errors,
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


class SolarCastOptionsFlow(_Mapping, _OptionsBase):
    """The Configure button: change which sensors are sent."""

    def __init__(self) -> None:
        self._opts = {}
        self._first_time = False

    async def async_step_init(self, user_input=None) -> ConfigFlowResult:
        o = self.config_entry.options
        self._opts = {
            OPT_MAP: dict(o.get(OPT_MAP) or {}),
            OPT_INVERT: dict(o.get(OPT_INVERT) or {}),
            OPT_LIFETIME: list(o.get(OPT_LIFETIME) or []),
            **{k: list(o.get(k) or []) for k in EXTRA_LISTS},
        }
        return await self.async_step_power()

    async def _mapping_done(self) -> ConfigFlowResult:
        return self.async_create_entry(title="", data=self._clean())
