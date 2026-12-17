"""Sends past readings once, from Home Assistant's statistics: 5-minute ones where it still keeps them (its short-term
statistics, about the last 10 days), hourly ones before that."""
from __future__ import annotations

import asyncio
from datetime import timedelta
import logging

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.statistics import statistics_during_period
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .api import BadRequest, CannotConnect, KeyRefused, SolarCastClient, TooOften
from .const import CONF_HISTORY_DAYS, CONF_HISTORY_DONE, FIVE_MINUTE_DAYS, HISTORY_ALL_DAYS, HISTORY_CHUNK
from .mapping import shape
from .uplink import Uplink, iso

_LOGGER = logging.getLogger(__name__)

# counters (kWh today, kWh stored) are sent as the period's last value, stamped one second before the period ends,
# so a daily counter's last period stays on its own day; power, %, V and Hz as the period's mean at its start
LAST_VALUE_KINDS = {"energy"}
HOUR, FIVE = timedelta(hours=1), timedelta(minutes=5)
UNITS = {"power": "kW", "energy": "kWh", "voltage": "V", "current": "A", "temperature": "°C"}


def _start(s: dict):
    t0 = s["start"]
    return dt_util.utc_from_timestamp(t0) if isinstance(t0, (int, float)) else t0


def _joined(hourly: list[dict], five: list[dict]) -> list[tuple]:
    """One sensor's statistics as (start, length, stat): hourly up to the first whole hour its 5-minute ones cover,
    5-minute from there on."""
    if not five:
        return [(_start(s), HOUR, s) for s in hourly]
    first = _start(five[0])
    edge = first if first.minute == 0 else first.replace(minute=0, second=0, microsecond=0) + HOUR
    return ([(_start(s), HOUR, s) for s in hourly if _start(s) < edge]
            + [(_start(s), FIVE, s) for s in five if _start(s) >= edge])


def _lifetime_rows(item: dict, stats: list[tuple]) -> list[dict]:
    """A counter that counts forever -> "today so far" at each period's end: its value less its value at the
    midnight that started that day. The first day is left out (no midnight value for it)."""
    out: list[dict] = []
    midnight_value: dict = {}  # local date -> counter at the start of that day
    prev_end_value = None
    for t0, length, s in stats:
        v = s.get("state")
        if v is None:
            continue
        local = dt_util.as_local(t0)
        day = local.date()
        if day not in midnight_value and local.hour == 0 and local.minute == 0 and prev_end_value is not None:
            midnight_value[day] = prev_end_value
        prev_end_value = float(v)
        base = midnight_value.get(day)
        if base is None:
            continue
        out.append({"metric": item["metric"], "ts": iso(t0 + length - timedelta(seconds=1)),
                    "value": shape(item, max(float(v) - base, 0.0))})
    return out


async def send_history(hass: HomeAssistant, entry: ConfigEntry, client: SolarCastClient, uplink: Uplink) -> None:
    days_opt = str(entry.data.get(CONF_HISTORY_DAYS, "0"))
    if entry.data.get(CONF_HISTORY_DONE) or days_opt in ("0", ""):
        return
    days = HISTORY_ALL_DAYS if days_opt == "all" else int(days_opt)
    items = [i for i in uplink.items if i["kind"] not in ("text", "fixed", "attr")]
    if not items:
        return
    start = dt_util.utcnow() - timedelta(days=days)
    ids = {i["entity_id"] for i in items} | {i["minus"] for i in items if i.get("minus")}
    uplink.history_note = "reading Home Assistant's history"
    rec = get_instance(hass)
    hourly = await rec.async_add_executor_job(
        statistics_during_period, hass, start, None, ids, "hour", UNITS, {"mean", "state"})
    # the last days in more detail, where Home Assistant still has them (it keeps 5-minute statistics about 10 days)
    try:
        five = await rec.async_add_executor_job(
            statistics_during_period, hass, max(start, dt_util.utcnow() - timedelta(days=FIVE_MINUTE_DAYS)), None, ids,
            "5minute", UNITS, {"mean", "state"})
    except Exception as err:  # noqa: BLE001 - an older Home Assistant: hourly alone is still worth sending
        _LOGGER.debug("SolarCast: no 5-minute statistics (%s)", err)
        five = {}
    stats = {e: _joined(hourly.get(e, []), five.get(e, [])) for e in ids}
    rows: list[dict] = []
    for item in items:
        if item.get("lifetime"):
            rows.extend(_lifetime_rows(item, stats.get(item["entity_id"], [])))
            continue
        minus = {t0: s.get("mean") for t0, _, s in stats.get(item.get("minus") or "", [])}
        for t0, length, s in stats.get(item["entity_id"], []):
            if item["kind"] in LAST_VALUE_KINDS:
                v, ts = s.get("state"), t0 + length - timedelta(seconds=1)
                if v is None:
                    v, ts = s.get("mean"), t0
            else:
                v, ts = s.get("mean"), t0
                if v is None:
                    v = s.get("state")
            if v is None:
                continue
            if item.get("minus"):  # two positive sensors: in - out, period by period
                m = minus.get(t0)
                v = abs(float(v)) - abs(float(m or 0.0))
            rows.append({"metric": item["metric"], "ts": iso(ts), "value": shape(item, float(v))})
    rows.sort(key=lambda r: r["ts"])
    if not rows:
        uplink.history_note = "no past readings found (only sensors with long-term statistics have them)"
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_HISTORY_DONE: True})
        return
    added, sent = 0, 0
    while sent < len(rows):
        chunk = rows[sent:sent + HISTORY_CHUNK]
        uplink.history_note = f"sending past readings: {sent} of {len(rows)}"
        try:
            res = await client.history(chunk)
        except TooOften as err:
            await asyncio.sleep(err.retry_after)
            continue
        except CannotConnect as err:
            uplink.history_note = f"waiting for SolarCast to send past readings ({err})"
            await asyncio.sleep(120)
            continue
        except (BadRequest, KeyRefused) as err:
            uplink.history_note = f"SolarCast refused the past readings: {err}"
            _LOGGER.warning("SolarCast refused past readings: %s", err)
            return
        added += int(res.get("added") or 0)
        sent += len(chunk)
    uplink.history_note = f"past readings sent: {len(rows)} readings (5-minute for the last days, hourly before), {added} new to SolarCast"
    _LOGGER.info("SolarCast: %s", uplink.history_note)
    hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_HISTORY_DONE: True})
