"""Two sensors: when SolarCast last took a reading (with what was sent), and the connection's state."""
from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import SolarCastConfigEntry
from .const import CLIENT_VERSION, CONF_STATION, DOMAIN
from .uplink import CATCHING_UP, CONNECTED, KEY_REFUSED, OFFLINE, WAITING


async def async_setup_entry(hass: HomeAssistant, entry: SolarCastConfigEntry,
                            async_add_entities: AddEntitiesCallback) -> None:
    async_add_entities([LastSent(entry), Connection(entry)])


class _Base(SensorEntity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, entry: SolarCastConfigEntry) -> None:
        self.uplink = entry.runtime_data.uplink
        station = entry.data[CONF_STATION]
        self._attr_unique_id = f"{entry.entry_id}_{self._attr_translation_key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=f"SolarCast {station.get('name') or ''}".strip(),
            manufacturer="SolarCast",
            model="Uplink",
            sw_version=CLIENT_VERSION,
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(async_dispatcher_connect(self.hass, self.uplink.signal, self._update))

    @callback
    def _update(self) -> None:
        self.async_write_ha_state()


class LastSent(_Base):
    _attr_translation_key = "last_sent"
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self):
        return self.uplink.last_sent

    @property
    def extra_state_attributes(self):
        u = self.uplink
        return {**u.last_values, **u.last_texts, "readings_waiting": len(u.buffer)}


class Connection(_Base):
    _attr_translation_key = "connection"
    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = [WAITING, CONNECTED, CATCHING_UP, OFFLINE, KEY_REFUSED]

    @property
    def native_value(self):
        return self.uplink.state

    @property
    def extra_state_attributes(self):
        u = self.uplink
        return {"last_problem": u.last_error, "readings_waiting": len(u.buffer),
                "readings_dropped": u.dropped, "past_readings": u.history_note,
                "system_details": u.site_note}
