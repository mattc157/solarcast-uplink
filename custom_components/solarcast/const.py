"""Constants and the role table for the SolarCast uplink (contract v1, Ra docs/PUSH-PLAN.md)."""
from __future__ import annotations

DOMAIN = "solarcast"
CLIENT_VERSION = "0.1.1"
CLIENT_NAME = f"SolarCast uplink {CLIENT_VERSION}"
DEFAULT_URL = "https://solarcast-uplink.apollo-nz.net"
API_PATH = "/ingest/v1"

DEFAULT_EVERY = 15  # seconds between sends while something changes (the server may say otherwise)
MIN_GAP = 5  # the server refuses sends closer together than this
HEARTBEAT = 60  # send at least this often even when nothing changed
BUFFER_MAX = 6000  # snapshots kept through an outage (about a day at 15 s)
BATCH_MAX = 500
HISTORY_CHUNK = 5000

CONF_URL = "url"
CONF_CODE = "code"
CONF_KEY = "key"
CONF_STATION = "station"
CONF_EVERY = "every_seconds"
CONF_HISTORY_DAYS = "history_days"
CONF_HISTORY_DONE = "history_done"

# options
OPT_MAP = "map"  # metric -> entity_id
OPT_INVERT = "invert"  # metric -> bool
OPT_ARRAYS = "arrays"
OPT_INVERTERS = "inverters"
OPT_INVERTER_STATUS = "inverter_status"
OPT_BATTERY_STATUS = "battery_status"
OPT_RESERVE_FIXED = "battery_reserve_fixed"  # a typed reserve % (0-100), used when no reserve sensor is picked
OPT_LIFETIME = "lifetime"  # today_* metrics whose sensor counts forever (the integration works out today)
DAILY_WORDS = ["today", "daily", "_day", "day_"]

POWER_UNITS = {"W": 0.001, "kW": 1.0, "MW": 1000.0}
ENERGY_UNITS = {"Wh": 0.001, "kWh": 1.0, "MWh": 1000.0}

# kind: power | energy | percent | voltage | frequency
# words: any of these in the entity id / name makes it a likely match; must: all of these groups need a hit;
# daily words (DAILY_WORDS) score extra on the totals step: a counter without them is taken as one that counts forever;
# avoid: words that rule it out. abs: always sent as a positive number. invert: the setup offers an "invert" tick box.
ROLES: list[dict] = [
    # step "power"
    {"metric": "pv_power", "step": "power", "kind": "power", "dc": ["power"], "abs": True,
     "words": ["pv", "solar", "photovoltaic", "generation", "production"],
     "avoid": ["forecast", "today", "daily", "total", "string", "mppt", "array", "estimate"]},
    {"metric": "load_power", "step": "power", "kind": "power", "dc": ["power"], "abs": True,
     "words": ["load", "house", "home", "consumption"],
     "avoid": ["forecast", "today", "daily", "total", "backup", "estimate"]},
    {"metric": "grid_power", "step": "power", "kind": "power", "dc": ["power"], "invert": True,
     "words": ["grid", "meter", "net"],
     "avoid": ["forecast", "today", "daily", "total", "import", "export", "limit", "reactive", "apparent"]},
    {"metric": "battery_power", "step": "power", "kind": "power", "dc": ["power"], "invert": True,
     "words": ["battery", "akku", "storage", "batt"],
     "avoid": ["forecast", "today", "daily", "total", "limit", "max", "charge_rate"]},
    {"metric": "battery_soc", "step": "power", "kind": "percent", "dc": ["battery"],
     "words": ["soc", "state_of_charge", "battery", "akku", "batt"],
     "avoid": ["reserve", "min", "max", "limit", "phone", "tablet", "watch", "remote", "sensor_battery", "_battery_level"]},
    # step "totals" (a daily counter, or a lifetime one: the integration then works out today itself)
    {"metric": "today_pv", "step": "totals", "kind": "energy", "dc": ["energy"],
     "words": ["pv", "solar", "generation", "production", "yield", "photovoltaic"],
     "avoid": ["forecast", "tomorrow", "estimate", "meter", "grid", "battery"]},
    {"metric": "today_load", "step": "totals", "kind": "energy", "dc": ["energy"],
     "words": ["load", "house", "home", "consumption"],
     "avoid": ["forecast", "grid", "import", "meter", "battery"]},
    {"metric": "today_import", "step": "totals", "kind": "energy", "dc": ["energy"],
     "words": ["import", "bought", "purchased", "from_grid", "grid_consumption", "consumed_from", "meter_real_energy_consumed",
               "energy_consumed"],
     "avoid": ["export", "forecast", "cost", "produced", "load", "battery", "pv", "solar"]},
    {"metric": "today_export", "step": "totals", "kind": "energy", "dc": ["energy"],
     "words": ["export", "sold", "feed", "to_grid", "fed_in", "returned", "meter_real_energy_produced"],
     "avoid": ["import", "forecast", "compensation", "consumed", "battery"]},
    {"metric": "today_charge", "step": "totals", "kind": "energy", "dc": ["energy"],
     "words": ["charge", "charged", "into_battery"],
     "avoid": ["discharge", "forecast", "ev", "car"], "must": [["battery", "charge", "batt", "akku"]]},
    {"metric": "today_discharge", "step": "totals", "kind": "energy", "dc": ["energy"],
     "words": ["discharge", "discharged", "from_battery"], "avoid": ["forecast"]},
    # step "extras"
    {"metric": "battery_kwh", "step": "extras", "kind": "energy", "dc": ["energy_storage"],
     "words": ["battery", "stored", "remaining", "capacity", "akku"], "avoid": ["today", "daily"]},
    {"metric": "battery_reserve", "step": "extras", "kind": "percent", "dc": [],
     "words": ["reserve", "min_soc", "minimum_soc", "floor", "backup_reserve"], "avoid": []},
    {"metric": "grid.grid.voltage", "step": "extras", "kind": "voltage", "dc": ["voltage"],
     "words": ["grid", "ac", "mains", "phase"], "avoid": ["battery", "pv", "dc", "string", "mppt"]},
    {"metric": "grid.grid.frequency", "step": "extras", "kind": "frequency", "dc": ["frequency"],
     "words": ["grid", "ac", "mains", "frequency"], "avoid": []},
]
ROLE_BY_METRIC = {r["metric"]: r for r in ROLES}

# config-flow field names can't hold dots; these are the form keys for the metrics that have them
FIELD = {r["metric"]: r["metric"].replace("grid.grid.", "grid_") for r in ROLES}
METRIC_OF_FIELD = {v: k for k, v in FIELD.items()}

HISTORY_CHOICES = ["0", "7", "30", "90", "365", "all"]
HISTORY_ALL_DAYS = 3650
