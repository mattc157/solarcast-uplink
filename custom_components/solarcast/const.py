"""Constants and the role table for the SolarCast uplink (contract v1, Ra docs/PUSH-PLAN.md)."""
from __future__ import annotations

DOMAIN = "solarcast"
CLIENT_VERSION = "0.2.4"
CLIENT_NAME = f"SolarCast uplink {CLIENT_VERSION}"
DEFAULT_URL = "https://solarcast-uplink.apollo-nz.net"
API_PATH = "/ingest/v1"

DEFAULT_EVERY = 15  # seconds between sends while something changes (the server may say otherwise)
MIN_GAP = 5  # the server refuses sends closer together than this
HEARTBEAT = 60  # send at least this often even when nothing changed
BIG_KW = 0.2  # a power that moves this much (kW), or a flow that turns round, is sent at once (every MIN_GAP), not at the next `every`
BUFFER_MAX = 6000  # snapshots kept through an outage (about a day at 15 s)
BATCH_MAX = 500
HISTORY_CHUNK = 5000
FIVE_MINUTE_DAYS = 10  # how far back to ask for 5-minute statistics (Home Assistant keeps them about this long)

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
     "words": ["grid", "meter", "net_power", "_net_"], "prefer_not": ["import"],
     "avoid": ["forecast", "today", "daily", "total", "export", "limit", "reactive", "apparent", "battery", "batt",
               "charge", "photovoltaic", "pv_", "load", "consum"]},
    # the second half of a grid power that comes as two positive sensors (import above, export here): sent as in - out
    {"metric": "grid_power_out", "step": "power", "kind": "power", "dc": ["power"], "abs": True, "pair_of": "grid_power",
     "words": ["export", "feed", "fed_in", "to_grid", "returned"], "must": [["grid", "export", "feed", "meter"]],
     "avoid": ["forecast", "today", "daily", "total", "limit", "reactive", "apparent"]},
    {"metric": "battery_power", "step": "power", "kind": "power", "dc": ["power"], "invert": True,
     "words": ["battery", "akku", "storage", "batt"], "prefer_not": ["charge"],
     "avoid": ["forecast", "today", "daily", "total", "limit", "max", "charge_rate", "discharge"]},
    # the second half of a battery power that comes as two positive sensors (charge above, discharge here)
    {"metric": "battery_power_out", "step": "power", "kind": "power", "dc": ["power"], "abs": True, "pair_of": "battery_power",
     "words": ["discharge", "discharging"], "must": [["battery", "akku", "storage", "batt"]],
     "avoid": ["forecast", "today", "daily", "total", "limit", "max", "rate"]},
    {"metric": "battery_soc", "step": "power", "kind": "percent", "dc": ["battery"],
     "words": ["soc", "state_of_charge", "battery", "akku", "batt"],
     "avoid": ["reserve", "min", "max", "limit", "phone", "tablet", "watch", "remote", "sensor_battery", "_battery_level"]},
    # step "totals" (a daily counter, or a lifetime one: the integration then works out today itself)
    {"metric": "today_pv", "step": "totals", "kind": "energy", "dc": ["energy"],
     "words": ["pv", "solar", "generation", "production", "yield", "photovoltaic", "total_energy", "energy_total",
               "inverter"],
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
     "words": ["battery", "stored", "remaining", "energy_left", "akku"],
     "avoid": ["today", "daily", "designed", "design", "maximum", "max_", "nominal", "capacity"]},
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

# ---- 0.2: detail level, parts (Ra's ComponentKinds), installation details ----
OPT_DETAIL = "detail"  # "simple" | "advanced"
OPT_PARTS = "parts"  # [{kind, key, name, sensors{field: entity}, invert{field: bool}, meta{...}, type?}]
OPT_SYSTEM = "system"  # simple mode: {kwp, facing, tilt, inverter_kw, battery_kwh}
OPT_LOCATION = "location"  # {lat, lon} rounded to 2 places, or None
OPT_FORECAST = "forecast"  # {solcast_today|solcast_tomorrow|solcast_now: entity}
CONF_SITE_SENT = "site_sent"  # hash of the last installation details SolarCast accepted

UNITS = {
    "power": {"W": 0.001, "kW": 1.0, "MW": 1000.0},
    "energy": {"Wh": 0.001, "kWh": 1.0, "MWh": 1000.0},
    "percent": {"%": 1.0},
    "voltage": {"V": 1.0, "kV": 1000.0, "mV": 0.001},
    "current": {"A": 1.0, "mA": 0.001},
    "frequency": {"Hz": 1.0},
    "temp": {"°C": 1.0, "°F": "F", "K": "K"},
}
SHOW_UNIT = {"power": "kW", "energy": "kWh", "percent": "%", "voltage": "V", "current": "A", "frequency": "Hz", "temp": "°C"}

# fields per part kind: (field, kind, words that make a sensor a likely match)
PART_FIELDS: dict[str, list[tuple[str, str, list[str]]]] = {
    "inverter": [
        ("power", "power", ["ac", "output", "inverter", "active_power"]),
        ("pv_power", "power", ["pv", "dc", "solar", "photovoltaic", "input"]),
        ("today", "energy", ["today", "day", "daily", "generation", "yield"]),
        ("total", "energy", ["total", "lifetime", "generation", "yield"]),
        ("temperature", "temp", ["inverter", "temperature", "heatsink", "internal"]),
        ("status", "text", ["status_message", "status", "state", "mode"]),
        ("voltage", "voltage", ["ac", "grid", "voltage"]),
        ("current", "current", ["ac", "grid", "current"]),
        ("frequency", "frequency", ["frequency", "ac", "grid"]),
    ],
    "array": [
        ("power", "power", ["pv", "string", "mppt", "array", "solar"]),
        ("today", "energy", ["pv", "string", "mppt", "today", "day"]),
        ("voltage", "voltage", ["pv", "string", "mppt", "dc"]),
        ("current", "current", ["pv", "string", "mppt", "dc"]),
    ],
    "battery": [
        ("soc", "percent", ["soc", "state_of_charge", "battery", "charge"]),
        ("power", "power", ["battery", "batt", "storage", "akku"]),
        ("kwh", "energy", ["stored", "remaining", "energy_left", "battery"]),
        ("today_charge", "energy", ["charge", "today", "battery"]),
        ("today_discharge", "energy", ["discharge", "today", "battery"]),
        ("temperature", "temp", ["battery", "temperature", "cell"]),
        ("status", "text", ["battery", "status", "state", "mode"]),
        ("voltage", "voltage", ["battery", "voltage", "pack"]),
        ("capacity", "energy", ["maximum_capacity", "max_capacity", "full", "capacity"]),
        ("new_capacity", "energy", ["designed", "design", "nominal", "capacity"]),
        ("soh", "percent", ["health", "soh"]),
    ],
    "device": [
        ("power", "power", ["power", "charger", "ev", "load"]),
        ("today", "energy", ["today", "day", "daily", "energy"]),
        ("session", "energy", ["session", "added", "charge"]),
        ("state", "text", ["state", "status", "mode"]),
    ],
}
PART_MAX = {"inverter": 3, "array": 8, "battery": 3, "device": 8}
# signed power fields (everything else power is sent as a positive number)
PART_SIGNED = {("battery", "power")}
# part fields that aren't readings: their sensor fills one of the part's details instead (sent with PUT /site)
# counters (they add up energy over time): a battery's capacity (device class energy_storage) is never one
COUNTER_FIELDS = {"today", "total", "today_charge", "today_discharge", "session", "total_charge", "total_discharge"}
NOT_A_KIND_DEVICE = ["phone", "tablet", "watch", "pixel", "iphone", "ipad", "galaxy", "laptop", "remote", "headphone"]
PART_META_SENSOR = {("battery", "new_capacity"): "new_kwh"}
# power readings sent as 0 while their sensor is unknown (a Fronius reports nothing for solar at night),
# so SolarCast doesn't keep showing the last value
ZERO_WHEN_UNKNOWN = {"pv_power", "battery_power"}
PART_ZERO_WHEN_UNKNOWN = {("inverter", "power"), ("inverter", "pv_power"), ("array", "power"), ("battery", "power")}
DEVICE_TYPES = ["ev_charger", "hot_water", "spa", "pool", "heat_pump", "other"]
DEVICE_ICON = {"ev_charger": "mdi:ev-station", "hot_water": "mdi:water-boiler", "spa": "mdi:hot-tub",
               "pool": "mdi:pool", "heat_pump": "mdi:heat-pump", "other": "mdi:flash"}
FACING = {"n": 0, "ne": 45, "e": 90, "se": 135, "s": 180, "sw": 225, "w": 270, "nw": 315}

FORECAST_ROLES = {
    "solcast_today": ("energy", ["solcast", "forecast_today", "forecast"], ["tomorrow", "remaining", "peak", "api"]),
    "solcast_tomorrow": ("energy", ["solcast", "forecast_tomorrow", "tomorrow"], ["remaining", "peak", "api"]),
    "solcast_now": ("power", ["solcast", "power_now", "forecast_now"], ["30", "hour", "peak", "api"]),
}
