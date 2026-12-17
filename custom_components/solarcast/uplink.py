"""The sending loop: every few seconds, send what changed; at least once a minute; hold readings through an outage."""
from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .api import BadRequest, CannotConnect, KeyRefused, SolarCastClient, TooOften
from .const import BATCH_MAX, BIG_KW, BUFFER_MAX, CONF_EVERY, DEFAULT_EVERY, DOMAIN, HEARTBEAT, MIN_GAP
from .mapping import plan, snapshot, to_number

_LOGGER = logging.getLogger(__name__)

# connection states (the Connection sensor's options)
WAITING = "waiting"
CONNECTED = "connected"
CATCHING_UP = "catching_up"
OFFLINE = "offline"
KEY_REFUSED = "key_refused"


def _big(before: dict | None, now: dict) -> bool:
    """Whether a power has moved by BIG_KW or more since the last reading sent, or a flow (the grid, the battery) has turned
    round: in to out, or charging to giving. Anything new, or gone, counts too."""
    if not before:
        return True
    for k, v in now.items():
        if not k.endswith("power"):
            continue
        b = before.get(k)
        if b is None or abs(v - b) >= BIG_KW or (abs(v) >= 0.05 and abs(b) >= 0.05 and (v > 0) != (b > 0)):
            return True
    return any(k.endswith("power") and k not in now for k in before)


def iso(t: datetime) -> str:
    return dt_util.as_utc(t).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class Uplink:
    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: SolarCastClient) -> None:
        self.hass = hass
        self.entry = entry
        self.client = client
        self.signal = f"{DOMAIN}_{entry.entry_id}"
        self.every = int(entry.data.get(CONF_EVERY) or DEFAULT_EVERY)
        self.items = plan(hass, dict(entry.options))
        self.buffer: deque[dict] = deque(maxlen=BUFFER_MAX)
        self.state = WAITING
        self.last_sent: datetime | None = None  # last reading SolarCast accepted
        self.last_values: dict[str, float] = {}
        self.last_texts: dict[str, str] = {}
        self.last_skipped: list[str] = []
        self.last_error: str | None = None
        self.dropped = 0
        self.history_note: str | None = None
        self.site_note: str | None = None
        self._last_capture: datetime | None = None
        self._captured: tuple[dict, dict] | None = None
        self._not_before: datetime | None = None
        self._busy = False
        self._unsub = None
        # lifetime counters: entity_id -> {"date": local date, "value": kWh at that midnight}
        self._store: Store = Store(hass, 1, f"{DOMAIN}.{entry.entry_id}.midnight")
        self.baselines: dict[str, dict] = {}
        self._running_since: str | None = None  # the local date the loop was started on

    async def async_load(self) -> None:
        self.baselines = (await self._store.async_load()) or {}
        await self._midnights()
        self._running_since = dt_util.now().date().isoformat()

    async def _midnights(self) -> None:
        """Make sure each lifetime counter has today's midnight value: from statistics if HA has them
        (the last hourly reading before midnight), else the counter's value now (today then starts from now)."""
        today = dt_util.now().date().isoformat()
        need = [i for i in self.items if i.get("lifetime") and (self.baselines.get(i["entity_id"]) or {}).get("date") != today]
        if not need:
            return
        midnight = dt_util.start_of_local_day()
        found: dict[str, float] = {}
        if self._running_since is not None and self._running_since != today:
            # we were running at midnight: the value now is (within a few seconds) the midnight value
            for item in need:
                v = to_number(self.hass.states.get(item["entity_id"]), "energy")
                if v is not None:
                    self.baselines[item["entity_id"]] = {"date": today, "value": v, "from": "midnight"}
            self._running_since = today
            self._store.async_delay_save(lambda: self.baselines, 5)
            return
        try:
            from homeassistant.components.recorder import get_instance
            from homeassistant.components.recorder.statistics import statistics_during_period
            stats = await get_instance(self.hass).async_add_executor_job(
                statistics_during_period, self.hass, midnight - timedelta(hours=3), midnight,
                {i["entity_id"] for i in need}, "hour", {"energy": "kWh"}, {"state"},
            )
            last_hour = (midnight - timedelta(hours=1)).timestamp()
            for eid, rows in stats.items():
                for r in rows:  # only the hour that ends exactly at midnight will do
                    start = r["start"] if isinstance(r["start"], (int, float)) else r["start"].timestamp()
                    if abs(start - last_hour) < 1 and r.get("state") is not None:
                        found[eid] = float(r["state"])
        except Exception as err:  # noqa: BLE001 - statistics are a nice-to-have here
            _LOGGER.debug("No statistics for midnight values: %s", err)
        for item in need:
            eid = item["entity_id"]
            if eid in found:
                self.baselines[eid] = {"date": today, "value": found[eid], "from": "statistics"}
            else:
                now_v = to_number(self.hass.states.get(eid), "energy")
                if now_v is not None:
                    self.baselines[eid] = {"date": today, "value": now_v, "from": "started mid-day"}
        self._store.async_delay_save(lambda: self.baselines, 5)

    def _check_meter_reset(self) -> None:
        for item in self.items:
            if not item.get("lifetime"):
                continue
            b = self.baselines.get(item["entity_id"])
            v = to_number(self.hass.states.get(item["entity_id"]), "energy")
            if b and v is not None and v < b["value"] - 0.001:  # a new or reset meter: today starts again from here
                b["value"] = v
                self._store.async_delay_save(lambda: self.baselines, 5)

    @callback
    def start(self) -> None:
        self._unsub = async_track_time_interval(self.hass, self._tick, timedelta(seconds=MIN_GAP),
                                                name="SolarCast uplink")

    @callback
    def stop(self) -> None:
        if self._unsub:
            self._unsub()
            self._unsub = None

    def _changed(self) -> None:
        async_dispatcher_send(self.hass, self.signal)

    def _set_state(self, state: str, error: str | None = None) -> None:
        self.state = state
        self.last_error = error

    async def _tick(self, now: datetime) -> None:
        if self._busy or self.state == KEY_REFUSED:
            return
        if self._not_before and now < self._not_before:
            return
        # take a reading when it's due: every `every` seconds if anything changed, or a heartbeat
        if any(i.get("lifetime") for i in self.items):
            await self._midnights()
            self._check_meter_reset()
        values, texts = snapshot(self.hass, self.items, self.baselines)
        age = (now - self._last_capture).total_seconds() if self._last_capture else 1e9
        changed = self._captured != (values, texts)
        # a big change goes at once (as often as SolarCast takes them); small ones wait for `every`, so little is sent
        big = changed and _big(self._captured[0] if self._captured else None, values)
        if (changed and (age >= self.every - 0.5 or (big and age >= MIN_GAP - 0.5))) or age >= HEARTBEAT - 0.5:
            if values or texts:
                self.buffer.append({"ts": iso(now), "values": values, "texts": texts})
                if len(self.buffer) == self.buffer.maxlen:
                    self.dropped += 1
            self._last_capture, self._captured = now, (values, texts)
        if not self.buffer:
            return
        self._busy = True
        try:
            await self._flush()
        finally:
            self._busy = False
            self._changed()

    async def _flush(self) -> None:
        try:
            if len(self.buffer) == 1:
                entry = self.buffer[0]
                res = await self.client.readings(entry["ts"], entry["values"], entry.get("texts") or {})
                self.buffer.popleft()
                self._accepted(entry, res)
                self._set_state(CONNECTED)
                return
            # catching up after an outage, oldest first, one batch per tick
            self._set_state(CATCHING_UP, self.last_error)
            chunk = [self.buffer[i] for i in range(min(BATCH_MAX, len(self.buffer)))]
            res = await self.client.batch([{k: v for k, v in e.items() if v or k == "ts"} for e in chunk])
            for _ in chunk:
                self.buffer.popleft()
            self._accepted(chunk[-1], res)
            self._set_state(CONNECTED if not self.buffer else CATCHING_UP)
        except TooOften as err:
            self._not_before = dt_util.utcnow() + timedelta(seconds=err.retry_after)
            _LOGGER.debug("SolarCast asked to wait %ss", err.retry_after)
        except BadRequest as err:
            # sending the same again won't help: drop it, say why
            bad = self.buffer.popleft()
            self.dropped += 1
            self._set_state(CONNECTED, f"SolarCast refused a reading: {err}")
            _LOGGER.warning("SolarCast refused a reading (%s): %s", err, bad)
        except KeyRefused as err:
            self._set_state(KEY_REFUSED, f"SolarCast no longer accepts this station's key: {err}")
            _LOGGER.error("SolarCast refused the key (%s); pair again from the integration's page", err)
            self.stop()
            self.entry.async_start_reauth(self.hass)
        except CannotConnect as err:
            if self.state != OFFLINE:
                _LOGGER.warning("SolarCast can't be reached (%s); holding readings until it's back", err)
            self._set_state(OFFLINE, str(err))
            self._not_before = dt_util.utcnow() + timedelta(seconds=30)

    def _accepted(self, entry: dict, res: dict) -> None:
        self.last_sent = dt_util.parse_datetime(entry["ts"]) or dt_util.utcnow()
        self.last_values = dict(entry["values"])
        self.last_texts = dict(entry.get("texts") or {})
        skipped = res.get("skipped") or []
        if skipped and skipped != self.last_skipped:
            _LOGGER.warning("SolarCast didn't take these readings: %s", ", ".join(map(str, skipped)))
        self.last_skipped = list(skipped)
        every = res.get("every_seconds")
        if isinstance(every, (int, float)) and MIN_GAP <= every <= 3600:
            self.every = int(every)

    def diagnostics(self) -> dict[str, Any]:
        return {
            "connection": self.state,
            "last_sent": self.last_sent.isoformat() if self.last_sent else None,
            "last_values": self.last_values,
            "last_texts": self.last_texts,
            "skipped_by_solarcast": self.last_skipped,
            "last_error": self.last_error,
            "readings_waiting": len(self.buffer),
            "readings_dropped": self.dropped,
            "every_seconds": self.every,
            "history": self.history_note,
            "installation_details": self.site_note,
            "midnight_values": self.baselines,
            "sending": [{"metric": i["metric"], "from": i["entity_id"] or f"typed in: {i.get('value')}", "inverted": i["invert"]}
                        for i in self.items],
        }
