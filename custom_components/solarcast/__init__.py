"""SolarCast uplink: sends the sensors you choose to your SolarCast station. Nothing reaches in; you stay in control."""
from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import SolarCastClient
from .config_flow import RELOADS_ITSELF
import asyncio
import logging

from .api import BadRequest, CannotConnect, KeyRefused, TooOften
from .const import CONF_KEY, CONF_SITE_SENT, CONF_URL
from .mapping import migrate, site_body, site_hash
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
    entry.async_create_background_task(hass, _send_site(hass, entry, client, uplink), "SolarCast installation details")
    return True


_LOGGER = logging.getLogger(__name__)


async def _send_site(hass: HomeAssistant, entry: SolarCastConfigEntry, client: SolarCastClient, uplink: Uplink) -> None:
    """Tell SolarCast about the installation (parts, panel sizes and directions, location), when it has changed."""
    body = site_body(migrate(hass, dict(entry.options)), hass)
    digest = site_hash(body)
    if entry.data.get(CONF_SITE_SENT) == digest:
        uplink.site_note = "up to date"
        return
    wait = 30
    while True:
        try:
            await client.site(body)
        except TooOften as err:
            await asyncio.sleep(err.retry_after)
            continue
        except CannotConnect as err:
            uplink.site_note = f"waiting to send ({err})"
            await asyncio.sleep(wait)
            wait = min(wait * 2, 3600)
            continue
        except (BadRequest, KeyRefused) as err:
            uplink.site_note = f"SolarCast refused the installation details: {err}"
            _LOGGER.warning("SolarCast refused the installation details: %s", err)
            return
        uplink.site_note = f"sent ({len(body['parts'])} parts)"
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_SITE_SENT: digest})
        return


async def _options_changed(hass: HomeAssistant, entry: SolarCastConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: SolarCastConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
