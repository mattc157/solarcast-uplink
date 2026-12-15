"""The integration page's "Download diagnostics": exactly what is being sent, and what SolarCast says it has."""
from __future__ import annotations

from typing import Any

from homeassistant.core import HomeAssistant

from . import SolarCastConfigEntry
from .api import SolarCastError
from .const import CONF_KEY


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: SolarCastConfigEntry) -> dict[str, Any]:
    data = entry.runtime_data
    try:
        server = await data.client.status()
    except SolarCastError as err:
        server = {"error": str(err)}
    key = entry.data.get(CONF_KEY) or ""
    return {
        "setup": {**{k: v for k, v in entry.data.items() if k != CONF_KEY}, "key": f"…{key[-4:]}" if key else None},
        "choices": dict(entry.options),
        "this_home_assistant": data.uplink.diagnostics(),
        "solarcast_says": server,
    }
