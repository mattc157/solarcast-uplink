"""SolarCast uplink: sends the sensors you choose to your SolarCast station. Nothing reaches in; you stay in control."""
from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import SolarCastClient
from .config_flow import RELOADS_ITSELF
from .const import CONF_KEY, CONF_URL
from .history import send_history
from .uplink import Uplink

PLATFORMS = [Platform.SENSOR]


@dataclass
class SolarCastData:
    client: SolarCastClient
    uplink: Uplink


type SolarCastConfigEntry = ConfigEntry[SolarCastData]


async def async_setup_entry(hass: HomeAssistant, entry: SolarCastConfigEntry) -> bool:
    client = SolarCastClient(async_get_clientsession(hass), entry.data[CONF_URL], entry.data[CONF_KEY])
    uplink = Uplink(hass, entry, client)
    await uplink.async_load()
    entry.runtime_data = SolarCastData(client, uplink)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    uplink.start()
    entry.async_on_unload(uplink.stop)
    if not RELOADS_ITSELF:
        entry.async_on_unload(entry.add_update_listener(_options_changed))
    entry.async_create_background_task(hass, send_history(hass, entry, client, uplink), "SolarCast past readings")
    return True


async def _options_changed(hass: HomeAssistant, entry: SolarCastConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: SolarCastConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
