"""Device-centric composite appliance card engine for Otis AI Companion dashboards.

Integrations such as SmartThings, Matter, and vendor clouds expose a single physical
appliance (washer, dryer, dishwasher, oven, EV charger, ...) as 10-20 separate entities
spread across ``select``, ``sensor``, ``binary_sensor``, ``switch``, ``number`` and
``button`` domains. Flat per-domain bucketing silently drops most of them.

This module groups a room's entities by ``device_id``, detects multi-entity appliances from
their *capability signature* (status / progress / ETA entities) and device name tokens rather
than hard-coded brands or entity IDs, and renders one complete device section with status,
progress, ETA, controls, settings, power/energy, and details. Every visible entity of an
eligible device is placed in exactly one card, so nothing is ever dropped.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

# Domains that already have dedicated, richer room sections; devices containing any of these are
# never rendered as composite appliances.
DEDICATED_SECTION_DOMAINS: frozenset[str] = frozenset({
    "camera",
    "media_player",
    "light",
    "climate",
    "lock",
    "cover",
    "fan",
    "humidifier",
    "vacuum",
    "lawn_mower",
    "alarm_control_panel",
    "water_heater",
    "siren",
    "remote",
    "valve",
})

# Integrations whose devices are camera/helper infrastructure rather than appliances.
_ALWAYS_NON_APPLIANCE_PLATFORMS: frozenset[str] = frozenset({
    "reolink",
    "frigate",
    "amcrest",
    "hikvision",
    "dahua",
    "ring",
    "blink",
    "arlo",
    "eufy_security",
    "wyze",
    "onvif",
    "otis_ai",
    "template",
    "group",
    "switch_as_x",
    "browser_mod",
    "mobile_app",
    "hass_agent",
    "person",
    "sun",
})

# Integrations whose devices are network/camera/helper infrastructure rather than room appliances.
NON_APPLIANCE_PLATFORMS: frozenset[str] = _ALWAYS_NON_APPLIANCE_PLATFORMS | frozenset({
    "snmp_switch_manager",
    "snmp_network_manager",
    "unifi",
    "unifiprotect",
    "pfsense",
    "ping",
    "bluetooth",
    "systemmonitor",
})

# Words/phrases (from device name / model / manufacturer) that identify a device archetype.
# Tuple: (kind, match tokens/phrases, mdi icon, emoji, default label, category)
APPLIANCE_KINDS: tuple[tuple[str, frozenset[str], str, str, str, str], ...] = (
    # Safety
    ("smoke_co", frozenset({"smoke", "xsense", "x_sense", "co_alarm", "smoke_co", "smoke_detector", "carbon_monoxide", "fire_alarm"}), "mdi:smoke-detector-variant", "🚨", "Smoke & CO", "safety"),
    ("leak_sensor", frozenset({"leak", "flood", "water_leak", "moisture"}), "mdi:water-alert", "💧", "Leak Sensor", "safety"),
    ("gas_detector", frozenset({"gas", "methane", "propane", "combustible"}), "mdi:gas-cylinder", "⚠️", "Gas Detector", "safety"),
    # Appliances
    ("dryer", frozenset({"dryer"}), "mdi:tumble-dryer", "🧺", "Dryer", "appliance"),
    ("washer", frozenset({"washer", "washing", "washtower"}), "mdi:washing-machine", "🧺", "Washer", "appliance"),
    ("dishwasher", frozenset({"dishwasher"}), "mdi:dishwasher", "🍽️", "Dishwasher", "appliance"),
    ("oven", frozenset({"oven", "cooktop", "stove", "stovetop"}), "mdi:stove", "🔥", "Oven", "appliance"),
    ("microwave", frozenset({"microwave"}), "mdi:microwave", "🍲", "Microwave", "appliance"),
    ("refrigerator", frozenset({"refrigerator", "fridge", "freezer"}), "mdi:fridge", "🧊", "Refrigerator", "appliance"),
    ("projector", frozenset({"projector"}), "mdi:projector", "📽️", "Projector", "appliance"),
    ("bed", frozenset({"sleepiq", "sleepnumber", "sleep_number", "eight_sleep", "bed", "mattress"}), "mdi:bed", "🛏️", "Smart Bed", "appliance"),
    ("diffuser", frozenset({"diffuser", "aroma"}), "mdi:scent", "🌸", "Diffuser", "appliance"),
    ("water_softener", frozenset({"softener"}), "mdi:water-opacity", "💧", "Water Softener", "appliance"),
    ("pet_device", frozenset({"litter", "pet_feeder", "cat_flap", "feeder"}), "mdi:paw", "🐾", "Pet Care", "appliance"),
    # Climate / Pool / Weather (generic category tokens only — device names come from HA device_registry)
    ("pool_monitor", frozenset({"pool_chemistry", "water_chemistry", "chemistry", "chlorine", "skimmer"}), "mdi:test-tube", "🧪", "Pool Monitor", "climate"),
    ("pool_cleaner", frozenset({"pool_cleaner", "pool_robot", "skimmer_robot"}), "mdi:robot-vacuum", "🤖", "Pool Cleaner", "climate"),
    ("spa_controller", frozenset({"hot_tub", "hottub", "spa"}), "mdi:hot-tub", "♨️", "Spa Controller", "climate"),
    ("pool_controller", frozenset({"chlorinator", "pool_pump", "pool_controller", "pool"}), "mdi:pool", "🏊", "Pool Controller", "climate"),
    ("irrigation", frozenset({"sprinkler", "irrigation"}), "mdi:sprinkler-variant", "🌱", "Irrigation", "climate"),
    ("weather_station", frozenset({"weather_station"}), "mdi:weather-partly-cloudy", "🌤️", "Weather Station", "climate"),
    ("thermostat", frozenset({"thermostat", "hvac", "heatpump", "minisplit"}), "mdi:thermostat", "🌡️", "Thermostat", "climate"),
    ("air_purifier", frozenset({"purifier", "air_purifier", "hepa", "levoit", "coway", "winix", "blueair"}), "mdi:air-purifier", "🌬️", "Air Purifier", "climate"),
    ("dehumidifier", frozenset({"dehumidifier"}), "mdi:water-percent", "💧", "Dehumidifier", "climate"),
    ("humidifier", frozenset({"humidifier"}), "mdi:air-humidifier", "💨", "Humidifier", "climate"),
    ("fan", frozenset({"fan", "ventilator", "exhaust"}), "mdi:fan", "🌀", "Fan", "climate"),
    # Security / Access
    ("lock", frozenset({"lock", "deadbolt", "smartlock", "schlage", "yale", "august", "kwikset"}), "mdi:lock", "🔒", "Smart Lock", "security"),
    ("garage", frozenset({"garage", "garage_door", "ratgdo", "myq", "tailwind"}), "mdi:garage", "🚗", "Garage Door", "security"),
    ("cover", frozenset({"blind", "blinds", "shade", "shades", "curtain", "curtains", "shutter", "shutters", "awning"}), "mdi:blinds", "🪟", "Shades", "security"),
    # Power / Energy
    ("solar_inverter", frozenset({"enphase", "solaredge", "powerwall", "fronius", "sma", "inverter", "solar", "battery_storage", "ecoflow", "bluetti", "anker_solix"}), "mdi:solar-power", "☀️", "Solar & Battery", "power"),
    ("energy_monitor", frozenset({"sense", "emporia", "vue", "iotawatt", "shelly_em", "energy_meter", "smart_meter", "circuit_monitor"}), "mdi:meter-electric", "📊", "Energy Monitor", "power"),
    ("ev_charger", frozenset({"charger", "wallbox", "evse", "chargepoint", "emporia"}), "mdi:ev-station", "🔌", "EV Charger", "power"),
    ("ups", frozenset({"ups", "cyberpower", "apc", "eaton", "nut"}), "mdi:power-plug-battery", "🔋", "UPS", "power"),
    ("smart_plug", frozenset({"plug", "smart_plug", "outlet", "socket", "powerstrip", "kasa", "tapo"}), "mdi:power-socket-us", "⚡", "Smart Plug", "power"),
    # Network / Infra
    ("access_point", frozenset({"access_point", "accesspoint", "uap", "u6", "u7", "wifi_ap", "eap"}), "mdi:access-point", "📡", "Access Point", "network"),
    ("network_switch", frozenset({"network_switch", "managed_switch", "poe_switch", "usw", "pro_max", "catalyst", "aruba"}), "mdi:switch", "🔀", "Network Switch", "network"),
    ("nas", frozenset({"nas", "synology", "truenas", "qnap", "unraid", "diskstation"}), "mdi:nas", "💾", "NAS", "network"),
    ("printer", frozenset({"printer", "laserjet", "officejet", "deskjet", "ecotank", "brother", "epson"}), "mdi:printer", "🖨️", "Printer", "network"),
)
GENERIC_KIND: tuple[str, str, str, str, str] = ("appliance", "mdi:devices", "⚙️", "Appliance", "appliance")
_PROFILE_BY_KIND: dict[str, tuple[str, str, str, str, str]] = {
    kind: (kind, icon, emoji, label, category)
    for kind, _tokens, icon, emoji, label, category in APPLIANCE_KINDS
}

# Label tokens (normalized entity name) used for role detection.
_STATUS_PRIORITY: tuple[str, ...] = (
    "machine_state",
    "operating_state",
    "operation_state",
    "controller_state",
    "job_state",
    "cycle_state",
    "status",
    "cycle",
    "phase",
    "program",
)
_ETA_TOKENS: tuple[str, ...] = (
    "completion_time",
    "finish_time",
    "end_time",
    "remaining_time",
    "time_remaining",
    "time_left",
    "eta",
)
_NOISE_TOKENS: tuple[str, ...] = (
    "connection",
    "cloud",
    "online",
    "wifi",
    "signal",
    "firmware",
    "update",
    "rssi",
    "ip_address",
    "mac_address",
    "uptime",
)
_ENERGY_DETAIL_TOKENS: tuple[str, ...] = ("difference", "saved", "power_energy", "delta")
_TELEMETRY_LABEL_TOKENS: tuple[str, ...] = (
    "free_chlorine",
    "chlorine",
    "salt_level",
    "alkalinity",
    "cyanuric",
    "hardness",
    "skimmer_flow",
    "current_gpm",
    "current_rpm",
    "current_watts",
    "cassette_remaining",
    "chlorinator",
    "battery_runtime",
    "ups_load",
    "load_percentage",
)
_TELEMETRY_CLASSES: frozenset[str] = frozenset({
    "battery",
    "voltage",
    "current",
    "temperature",
    "humidity",
    "apparent_power",
    "power_factor",
    "frequency",
    "pressure",
    "illuminance",
    "water",
    "gas",
    "duration",
    "distance",
    "carbon_monoxide",
    "carbon_dioxide",
    "pm25",
    "pm10",
    "aqi",
    "volatile_organic_compounds",
    "volatile_organic_compounds_parts",
    "nitrogen_dioxide",
    "data_rate",
    "data_size",
})
_RUNNING_BINARY_CLASSES: frozenset[str] = frozenset({"power", "running", "plug", "battery_charging"})
_SAFETY_BINARY_CLASSES: frozenset[str] = frozenset({
    "smoke",
    "carbon_monoxide",
    "moisture",
    "gas",
    "safety",
    "heat",
    "tamper",
    "problem",
})
_SAFETY_STATUS_PRIORITY: tuple[str, ...] = (
    "smoke",
    "carbon_monoxide",
    "gas",
    "moisture",
    "safety",
    "heat",
    "problem",
    "tamper",
)
_INDICATOR_SWITCH_WORDS: frozenset[str] = frozenset({"led", "indicator", "backlight"})
_INDICATOR_SWITCH_PHRASES: tuple[str, ...] = (
    "status_light",
    "night_light",
    "keypad_light",
    "indicator_light",
    "led_ring",
)

# Sensor device classes worth surfacing in a room-level "Sensors & Telemetry" catch-all.
LOOSE_TELEMETRY_CLASSES: frozenset[str] = frozenset({
    "battery",
    "power",
    "energy",
    "voltage",
    "current",
    "illuminance",
    "pressure",
    "water",
    "gas",
    "apparent_power",
    "power_factor",
})

MIN_DEVICE_ENTITIES = 3


@dataclass(frozen=True, slots=True)
class ApplianceProfile:
    """Resolved presentation profile for a composite appliance or universal device."""

    kind: str
    icon: str
    emoji: str
    label: str
    category: str = "appliance"


def _norm(text: Any) -> str:
    """Normalize text to lower snake_case tokens."""
    return re.sub(r"[^a-z0-9]+", "_", str(text or "").lower()).strip("_")


def _words(*texts: Any) -> set[str]:
    """Return the set of lowercase alphanumeric words found in the given texts."""
    found: set[str] = set()
    for text in texts:
        found.update(w for w in re.split(r"[^a-z0-9]+", str(text or "").lower()) if w)
    return found


def _domain(entity: dict[str, Any]) -> str:
    eid = str(entity.get("entity_id") or "")
    return str(entity.get("domain") or eid.split(".", 1)[0])


def _object_id(entity: dict[str, Any]) -> str:
    return str(entity.get("entity_id") or "").split(".", 1)[-1]


def _device_class(entity: dict[str, Any]) -> str:
    attrs = entity.get("attributes") or {}
    return str(entity.get("device_class") or (attrs.get("device_class") if isinstance(attrs, dict) else "") or "").lower()


def _label(entity: dict[str, Any]) -> str:
    """Normalized human label of the entity, falling back to its object_id."""
    return _norm(entity.get("name")) or _norm(_object_id(entity))


def _is_visible(entity: dict[str, Any]) -> bool:
    return bool(entity.get("entity_id")) and not entity.get("disabled_by") and not entity.get("hidden_by")


def _is_indicator_switch(entity: dict[str, Any]) -> bool:
    """Return True for LED/indicator/backlight switches that belong in the Details drawer."""
    label = _label(entity)
    obj_id = _norm(_object_id(entity))
    tokens = set(label.split("_")) | set(obj_id.split("_"))
    if tokens & _INDICATOR_SWITCH_WORDS:
        return True
    return any(phrase in label or phrase in obj_id for phrase in _INDICATOR_SWITCH_PHRASES)


def entity_role(entity: dict[str, Any]) -> str:
    """Classify an appliance entity into a presentation role (capability-based, brand-agnostic)."""
    domain = _domain(entity)
    label = _label(entity)
    dev_cls = _device_class(entity)
    category = str(entity.get("entity_category") or "").lower()
    is_config = category == "config"
    is_diagnostic = category == "diagnostic"

    if domain in (
        "switch", "input_boolean", "light", "vacuum", "lawn_mower",
        "water_heater", "valve", "remote", "humidifier", "siren",
    ):
        if is_config or is_diagnostic or (domain == "switch" and _is_indicator_switch(entity)):
            return "detail"
        return "control"
    if domain in ("select", "number", "input_select", "input_number", "button", "input_button"):
        if is_diagnostic:
            return "detail"
        return "setting" if is_config else "control"

    if domain == "sensor":
        if any(tok in label for tok in _NOISE_TOKENS):
            return "detail"
        if dev_cls == "timestamp" or any(tok in label for tok in _ETA_TOKENS):
            return "eta"
        if "progress" in label:
            return "progress"
        if dev_cls == "power":
            return "power"
        if dev_cls == "energy":
            return "detail" if any(tok in label for tok in _ENERGY_DETAIL_TOKENS) else "energy"
        if dev_cls in ("enum", "") and any(tok in label for tok in _STATUS_PRIORITY):
            return "status"
        if dev_cls in _TELEMETRY_CLASSES:
            return "telemetry"
        if not is_diagnostic and "alert" not in label and "alarm" not in label and (
            label == "ph" or label.endswith("_ph") or any(tok in label for tok in _TELEMETRY_LABEL_TOKENS)
        ):
            return "telemetry"
        return "detail"

    if domain == "binary_sensor":
        if is_diagnostic:
            return "detail"
        if dev_cls in _SAFETY_BINARY_CLASSES:
            return "status"
        return "running" if dev_cls in _RUNNING_BINARY_CLASSES else "detail"

    return "detail"


def _status_rank(entity: dict[str, Any]) -> int:
    if _domain(entity) == "binary_sensor":
        dev_cls = _device_class(entity)
        if dev_cls in _SAFETY_STATUS_PRIORITY:
            return _SAFETY_STATUS_PRIORITY.index(dev_cls)
    label = _label(entity)
    for idx, tok in enumerate(_STATUS_PRIORITY):
        if tok in label:
            return idx
    return len(_STATUS_PRIORITY)


def classify_roles(entities: list[dict[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Group a device's entities by presentation role in deterministic order."""
    roles: dict[str, list[dict[str, Any]]] = {}
    for ent in entities:
        roles.setdefault(entity_role(ent), []).append(ent)
    for role, items in roles.items():
        if role == "status":
            items.sort(key=lambda e: (_status_rank(e), e["entity_id"]))
        else:
            items.sort(key=lambda e: e["entity_id"])
    return roles


def _expand_area_words(area_words: set[str] | frozenset[str]) -> set[str]:
    """Expand area words to include collapsed alphanumeric forms and split sub-tokens."""
    expanded: set[str] = set()
    for aw in area_words:
        low = str(aw or "").lower()
        if not low:
            continue
        expanded.add(low)
        collapsed = re.sub(r"[^a-z0-9]+", "", low)
        if collapsed:
            expanded.add(collapsed)
        expanded.update(t for t in re.split(r"[^a-z0-9]+", low) if t)
    return expanded


def _match_kind_from_texts(words: set[str], norm_blob: str) -> ApplianceProfile | None:
    for kind, tokens, icon, emoji, label, category in APPLIANCE_KINDS:
        if words & tokens:
            return ApplianceProfile(kind, icon, emoji, label, category)
        if norm_blob and any("_" in tok and tok in norm_blob for tok in tokens):
            return ApplianceProfile(kind, icon, emoji, label, category)
    return None


def _profile_for_kind(kind: str) -> ApplianceProfile:
    k, icon, emoji, label, category = _PROFILE_BY_KIND.get(kind, GENERIC_KIND)
    return ApplianceProfile(k, icon, emoji, label, category)


def resolve_profile(
    device_meta: dict[str, str] | None,
    entities: list[dict[str, Any]],
    area_words: set[str] | frozenset[str] = frozenset(),
) -> ApplianceProfile:
    """Resolve device archetype, category, and icon from metadata and entity capabilities."""
    meta = device_meta or {}
    norm_area = _expand_area_words(area_words)

    # 1. Match device metadata (stripping area words from name so room names like "Garage"
    #    never hijack "Garage Freezer" or "Amy's Office Smoke").
    domains = {_domain(e) for e in entities}
    ent_oids_blob = _norm(" ".join(_object_id(e) for e in entities))
    if "switch" not in domains and any(tok in ent_oids_blob for tok in ("free_chlorine", "chlorine", "alkalinity", "cyanuric")):
        return _profile_for_kind("pool_monitor")

    name_words = _words(meta.get("name")) - norm_area
    model_mfg_words = _words(meta.get("model"), meta.get("manufacturer"))
    stripped_name = " ".join(w for w in str(meta.get("name") or "").split() if not _is_area_word(w, norm_area))
    norm_blob = _norm(f"{stripped_name} {meta.get('model') or ''} {meta.get('manufacturer') or ''}")
    matched = _match_kind_from_texts(name_words | model_mfg_words, norm_blob)
    if matched is not None:
        if matched.kind == "pool_controller" and "vacuum" in domains:
            return _profile_for_kind("pool_cleaner")
        return matched

    # 2. Match by entity device_classes (catches devices named only after their room, e.g. "Amy's Office").
    binary_classes = {_device_class(e) for e in entities if _domain(e) == "binary_sensor"}
    cover_classes = {_device_class(e) for e in entities if _domain(e) == "cover"}
    sensor_classes = {_device_class(e) for e in entities if _domain(e) == "sensor"}
    domains = {_domain(e) for e in entities}

    if binary_classes & {"smoke", "carbon_monoxide"}:
        return _profile_for_kind("smoke_co")
    if "moisture" in binary_classes:
        return _profile_for_kind("leak_sensor")
    if "gas" in binary_classes:
        return _profile_for_kind("gas_detector")
    if "garage" in cover_classes:
        return _profile_for_kind("garage")
    if "climate" in domains:
        return _profile_for_kind("thermostat")
    if "humidifier" in domains:
        return _profile_for_kind("humidifier")
    if "fan" in domains:
        return _profile_for_kind("fan")
    if "lock" in domains:
        return _profile_for_kind("lock")
    if "cover" in domains:
        return _profile_for_kind("cover")
    if "vacuum" in domains:
        if "pool" in norm_blob or "pool" in ent_oids_blob or "pool" in norm_area:
            return _profile_for_kind("pool_cleaner")
        return ApplianceProfile("vacuum_robot", "mdi:robot-vacuum", "🤖", "Robot Cleaner", "appliance")
    if "lawn_mower" in domains:
        return ApplianceProfile("lawn_mower", "mdi:robot-mower", "🌿", "Lawn Mower", "appliance")
    if "water_heater" in domains:
        return ApplianceProfile("water_heater", "mdi:water-boiler", "🚿", "Water Heater", "climate")

    # 3. Match entity object_ids minus area words.
    ent_words: set[str] = set()
    ent_blob_parts: list[str] = []
    for ent in entities:
        oid = _object_id(ent)
        ent_words |= _words(oid) - norm_area
        ent_blob_parts.append(oid)
    matched = _match_kind_from_texts(ent_words, _norm(" ".join(ent_blob_parts)))
    if matched is not None:
        return matched

    # 4. Fallback to unstripped device name (e.g. "Garage Door" inside area "Garage").
    full_name_words = _words(meta.get("name"))
    matched = _match_kind_from_texts(full_name_words, _norm(meta.get("name")))
    if matched is not None:
        return matched

    # 5. Capability signature fallback for power-monitoring smart plugs.
    if "switch" in domains and (sensor_classes & {"power", "energy"}):
        return _profile_for_kind("smart_plug")

    kind, icon, emoji, label, category = GENERIC_KIND
    return ApplianceProfile(kind, icon, emoji, label, category)


_INTERACTIVE_NON_LIGHT_DOMAINS: frozenset[str] = frozenset({
    "switch",
    "select",
    "number",
    "button",
    "input_boolean",
    "input_select",
    "input_number",
    "input_button",
    "vacuum",
    "remote",
    "lawn_mower",
    "water_heater",
    "valve",
    "humidifier",
    "siren",
})


def _has_aux_light_capability(entities: list[dict[str, Any]]) -> bool:
    """Return True when a device's light entity is an auxiliary LED/indicator on a multi-control device."""
    non_light_controls = sum(1 for e in entities if _domain(e) in _INTERACTIVE_NON_LIGHT_DOMAINS)
    return non_light_controls >= 2


def _has_rich_vacuum_capability(entities: list[dict[str, Any]]) -> bool:
    """Return True when a vacuum device exposes 3+ additional controls/sensors worth consolidating."""
    non_vacuum = sum(1 for e in entities if _domain(e) != "vacuum")
    return non_vacuum >= MIN_DEVICE_ENTITIES


def _should_split_climate(entities: list[dict[str, Any]]) -> bool:
    """Return True when a device with a climate heater also has 3+ other entities including controls."""
    if not any(_domain(e) == "climate" for e in entities):
        return False
    non_climate = [e for e in entities if _domain(e) != "climate"]
    if len(non_climate) < MIN_DEVICE_ENTITIES:
        return False
    return any(_domain(e) in (_INTERACTIVE_NON_LIGHT_DOMAINS | {"light"}) for e in non_climate)


def is_composite_appliance(
    entities: list[dict[str, Any]],
    profile: ApplianceProfile,
    roles: dict[str, list[dict[str, Any]]],
    *,
    allow_infra: bool = False,
) -> bool:
    """Return True when a device's entities form a multi-entity appliance."""
    if len(entities) < MIN_DEVICE_ENTITIES:
        return False
    domains = {_domain(e) for e in entities}
    allowed_aux: set[str] = set()
    if "light" in domains and _has_aux_light_capability(entities):
        allowed_aux.add("light")
    if "vacuum" in domains and _has_rich_vacuum_capability(entities):
        allowed_aux.add("vacuum")
    for aux_dom in ("remote", "lawn_mower", "water_heater", "valve", "humidifier", "siren"):
        if aux_dom in domains and sum(1 for e in entities if _domain(e) in _INTERACTIVE_NON_LIGHT_DOMAINS) >= 2:
            allowed_aux.add(aux_dom)
    blocked_domains = DEDICATED_SECTION_DOMAINS - allowed_aux
    if domains & blocked_domains:
        return False
    platforms = {str(e.get("platform") or "").lower() for e in entities}
    blocked_platforms = _ALWAYS_NON_APPLIANCE_PLATFORMS if allow_infra else NON_APPLIANCE_PLATFORMS
    if platforms & blocked_platforms:
        return False
    has_signature = any(roles.get(r) for r in ("status", "progress", "eta"))
    has_rich_multi = len(entities) >= 4
    return profile.kind != GENERIC_KIND[0] or has_signature or has_rich_multi


def _is_area_word(word: str, norm_area: set[str]) -> bool:
    """Return True if a display-name word (including possessives like "Amy's") belongs to the area name."""
    if not norm_area:
        return False
    low = word.lower().strip("-–—:|/()[]")
    if not low:
        return False
    if low in norm_area:
        return True
    clean = re.sub(r"[^a-z0-9]+", "", low)
    if clean and clean in norm_area:
        return True
    stem = re.sub(r"['’]s$", "", low)
    stem_clean = re.sub(r"[^a-z0-9]+", "", stem)
    if stem_clean and stem_clean in norm_area:
        return True
    parts = [t for t in re.split(r"[^a-z0-9]+", low) if t]
    return bool(parts) and all(p in norm_area for p in parts)


def _is_separator_token(word: str) -> bool:
    return not re.search(r"[a-zA-Z0-9]", word)


def _device_title(
    meta: dict[str, str] | None,
    profile: ApplianceProfile,
    area_words: set[str] | frozenset[str],
) -> str:
    """Pick a clean display name for the device section without truncating possessives."""
    name = str((meta or {}).get("name") or "").strip()
    if name:
        norm_area = _expand_area_words(area_words)
        tokens = name.split()
        # Strip leading area prefix tokens (and any separator immediately following them).
        while tokens and (_is_area_word(tokens[0], norm_area) or _is_separator_token(tokens[0])):
            tokens.pop(0)
        # Strip trailing area suffix tokens (and any separator immediately preceding them).
        while tokens and (_is_area_word(tokens[-1], norm_area) or _is_separator_token(tokens[-1])):
            tokens.pop()
        trimmed = " ".join(tokens).strip(" -–—:|/")
        if trimmed:
            return trimmed
        return profile.label if profile.kind != GENERIC_KIND[0] else name
    return profile.label


def _tile(eid: str, *, full: bool = False, **extra: Any) -> dict[str, Any]:
    card: dict[str, Any] = {"type": "tile", "entity": eid}
    card.update(extra)
    if full:
        card["grid_options"] = {"columns": 12}
    return card


def _control_tile(entity: dict[str, Any], *, full_width_controls: bool = True) -> dict[str, Any]:
    """Render a control/setting entity as a tile with the right interactive feature."""
    eid = entity["entity_id"]
    domain = _domain(entity)
    if domain in ("select", "input_select"):
        return _tile(eid, full=full_width_controls, features=[{"type": "select-options"}])
    if domain in ("number", "input_number"):
        return _tile(eid, full=full_width_controls, features=[{"type": "numeric-input", "style": "slider"}])
    return _tile(eid)


def build_appliance_card(
    entities: list[dict[str, Any]],
    roles: dict[str, list[dict[str, Any]]],
    profile: ApplianceProfile,
    title: str,
    *,
    is_sections: bool,
) -> dict[str, Any]:
    """Build one complete device section placing every entity exactly once."""
    cards: list[dict[str, Any]] = []
    placed: set[str] = set()

    def place(entity: dict[str, Any]) -> str:
        placed.add(entity["entity_id"])
        return entity["entity_id"]

    def heading(text: str) -> None:
        if is_sections:
            cards.append({"type": "heading", "heading": text, "heading_style": "subtitle"})

    status = roles.get("status", [])
    if status:
        cards.append(_tile(place(status[0]), full=True, icon=profile.icon, vertical=False))
        for extra_status in status[1:]:
            cards.append(_tile(place(extra_status)))
    for ent in roles.get("progress", [])[:1]:
        cards.append(_tile(place(ent), icon="mdi:progress-clock"))
    for ent in roles.get("eta", [])[:1]:
        cards.append(_tile(place(ent), icon="mdi:clock-end"))
    for ent in roles.get("running", [])[:1]:
        cards.append(_tile(place(ent)))

    controls = roles.get("control", [])
    if controls:
        heading("Controls")
        for ent in controls:
            cards.append(_control_tile(ent))
            placed.add(ent["entity_id"])

    settings = roles.get("setting", [])
    if settings:
        heading("Settings")
        for ent in settings:
            cards.append(_control_tile(ent))
            placed.add(ent["entity_id"])

    power_energy = roles.get("power", [])[:1] + roles.get("energy", [])[:1] + roles.get("telemetry", [])[:6]
    if power_energy:
        heading("Power & Telemetry")
        for ent in power_energy:
            cards.append(_tile(place(ent)))

    detail_ids = [e["entity_id"] for e in entities if e["entity_id"] not in placed]
    if detail_ids:
        details_card: dict[str, Any] = {
            "type": "entities",
            "entities": detail_ids,
            "state_color": True,
            "show_header_toggle": False,
            "grid_options": {"columns": 12},
        }
        if is_sections:
            heading("Details")
        else:
            details_card["title"] = "Details"
        cards.append(details_card)

    return {
        "type": "grid",
        "title": f"{profile.emoji} {title}",
        "columns": 2,
        "square": False,
        "cards": cards,
    }


def build_custom_appliance_card(
    entities: list[dict[str, Any]],
    roles: dict[str, list[dict[str, Any]]],
    profile: ApplianceProfile,
    title: str,
) -> dict[str, Any]:
    """Build a rich custom Otis appliance card config mapping every entity exactly once."""
    placed: set[str] = set()

    def take_one(role_key: str) -> str | None:
        items = roles.get(role_key, [])
        if not items:
            return None
        eid = items[0]["entity_id"]
        placed.add(eid)
        return eid

    def take_many(role_key: str, *, start: int = 0, limit: int | None = None) -> list[str]:
        items = roles.get(role_key, [])[start:]
        if limit is not None:
            items = items[:limit]
        eids = [e["entity_id"] for e in items]
        placed.update(eids)
        return eids

    status_eid = take_one("status")
    extra_status = take_many("status", start=1)
    progress_eid = take_one("progress")
    eta_eid = take_one("eta")
    running_eid = take_one("running")
    power_eid = take_one("power")
    energy_eid = take_one("energy")
    controls = take_many("control")
    settings = take_many("setting")
    telemetry = take_many("telemetry", limit=6)
    details = [e["entity_id"] for e in entities if e["entity_id"] not in placed]

    entity_map: dict[str, Any] = {
        "status": status_eid,
        "extra_status": extra_status,
        "progress": progress_eid,
        "eta": eta_eid,
        "running": running_eid,
        "power": power_eid,
        "energy": energy_eid,
        "controls": controls,
        "settings": settings,
        "telemetry": telemetry,
        "details": details,
    }
    return {
        "type": "custom:otis-companion-card",
        "mode": "appliance",
        "title": f"{profile.emoji} {title}",
        "appliance_kind": profile.kind,
        "device_category": profile.category,
        "icon": profile.icon,
        "emoji": profile.emoji,
        "entities": entity_map,
        "grid_options": {"columns": 12},
    }


def build_composite_appliance_cards(
    entities: list[dict[str, Any]],
    device_meta: dict[str, dict[str, str]] | None,
    *,
    is_sections: bool,
    area_words: set[str] | frozenset[str] = frozenset(),
    use_custom_card: bool = False,
    allow_infra: bool = False,
) -> tuple[list[dict[str, Any]], set[str]]:
    """Return (appliance cards, claimed entity_ids) for all composite appliances in a room."""
    meta_map = device_meta or {}
    by_device: dict[str, list[dict[str, Any]]] = {}
    for ent in entities:
        dev_id = ent.get("device_id")
        if dev_id and _is_visible(ent):
            by_device.setdefault(str(dev_id), []).append(ent)

    built: list[tuple[str, dict[str, Any], set[str]]] = []
    title_counts: dict[str, int] = {}
    for dev_id, dev_entities in by_device.items():
        meta = meta_map.get(dev_id)
        eff_entities = (
            [e for e in dev_entities if _domain(e) != "climate"]
            if _should_split_climate(dev_entities)
            else dev_entities
        )
        profile = resolve_profile(meta, eff_entities, area_words)
        roles = classify_roles(eff_entities)
        if not is_composite_appliance(eff_entities, profile, roles, allow_infra=allow_infra):
            continue
        title = _device_title(meta, profile, area_words)
        title_counts[title] = title_counts.get(title, 0) + 1
        if title_counts[title] > 1:
            title = f"{title} ({title_counts[title]})"
        if use_custom_card:
            card = build_custom_appliance_card(eff_entities, roles, profile, title)
        else:
            card = build_appliance_card(eff_entities, roles, profile, title, is_sections=is_sections)
        built.append((title.lower(), card, {e["entity_id"] for e in eff_entities}))

    built.sort(key=lambda item: item[0])
    claimed: set[str] = set()
    cards: list[dict[str, Any]] = []
    for _title, card, eids in built:
        cards.append(card)
        claimed |= eids
    return cards, claimed


def build_room_badges(
    entities: list[dict[str, Any]],
    appliance_cards: list[dict[str, Any]] | None = None,
    *,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Build native Lovelace view badges for room occupancy, climate, appliance status, and power."""
    badges: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add_badge(eid: str | None) -> None:
        if not eid or eid in seen or len(badges) >= limit:
            return
        seen.add(eid)
        badges.append({"type": "entity", "entity": eid})

    visible = [e for e in entities if _is_visible(e) and str(e.get("entity_category") or "").lower() not in ("config", "diagnostic")]

    # 1. Primary occupancy/presence sensor
    for ent in visible:
        if _domain(ent) == "binary_sensor" and _device_class(ent) in ("occupancy", "presence", "motion"):
            eid = ent["entity_id"]
            if not any(tok in eid.lower() for tok in ("_vehicle", "_car_", "_usps_", "_package_", "_all_occupancy", "_ups_", "_fedex_")):
                add_badge(eid)
                break

    # 2. Temperature & Humidity
    for dc in ("temperature", "humidity"):
        for ent in visible:
            if _domain(ent) == "sensor" and _device_class(ent) == dc:
                add_badge(ent["entity_id"])
                break

    # 3. Primary composite appliance status & live power
    for card in appliance_cards or []:
        emap = card.get("entities") if isinstance(card, dict) else None
        if isinstance(emap, dict):
            add_badge(emap.get("status"))
            add_badge(emap.get("power"))
        elif isinstance(card, dict) and isinstance(card.get("cards"), list) and card["cards"]:
            add_badge(card["cards"][0].get("entity"))

    # 4. Fallback live room power if room has a power sensor and room for another badge
    for ent in visible:
        if _domain(ent) == "sensor" and _device_class(ent) == "power":
            add_badge(ent["entity_id"])
            break

    return badges[:limit]


def select_loose_telemetry(
    entities: list[dict[str, Any]],
    already_shown: set[str],
    exclude_keywords: tuple[str, ...] = (),
    limit: int = 12,
) -> list[str]:
    """Pick useful room sensors (battery, power, energy, ...) not already rendered elsewhere."""
    picked: list[str] = []
    for ent in entities:
        eid = ent.get("entity_id") or ""
        if not eid or eid in already_shown or not _is_visible(ent) or _domain(ent) != "sensor":
            continue
        if str(ent.get("entity_category") or "").lower() in ("config", "diagnostic"):
            if _device_class(ent) != "battery":
                continue
        if _device_class(ent) not in LOOSE_TELEMETRY_CLASSES:
            continue
        combined = f"{eid} {ent.get('name') or ''}".lower()
        if any(k in combined for k in exclude_keywords) or eid.startswith("sensor.otis_"):
            continue
        picked.append(eid)
        if len(picked) >= limit:
            break
    return picked
