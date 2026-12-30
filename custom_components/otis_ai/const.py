"""Constants for the Otis AI Companion integration."""
import ipaddress
from typing import Any
from urllib.parse import urlparse

try:
    from homeassistant.const import Platform
except ImportError:
    from enum import StrEnum

    class Platform(StrEnum):  # type: ignore[no-redef]
        SENSOR = "sensor"
        BINARY_SENSOR = "binary_sensor"
        SWITCH = "switch"

DOMAIN = "otis_ai"
INTEGRATION_VERSION = "0.7.0"

PLATFORMS: list[Platform] = [
    Platform.CONVERSATION,
    Platform.SENSOR,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
]

# Configuration Keys
CONF_CONVERSATION_AGENT = "conversation_agent"
CONF_SPATIAL_MAP_PATH = "spatial_map_path"
CONF_THEME_NAME = "theme_name"
CONF_REASONING_TIMEOUT = "reasoning_timeout"
CONF_LOCAL_LLM_ENABLED = "local_llm_enabled"
CONF_LOCAL_LLM_URL = "local_llm_url"
CONF_LOCAL_LLM_MODEL = "local_llm_model"
CONF_LOCAL_MAX_TOKENS = "local_max_tokens"
CONF_LOCAL_VISION_MODEL = "local_vision_model"
CONF_LOCAL_LLM_API_KEY = "local_llm_api_key"
# Deprecated legacy key (retained solely so existing entries scrub it cleanly; Otis never calls cloud Gemini directly)
CONF_GEMINI_API_KEY = "gemini_api_key"
CONF_CAMERA_STREAM_STRATEGY = "camera_stream_strategy"

# Camera Stream Strategy Options (Agnostic stream classification)
CAMERA_STRATEGY_MANAGED_PROXY = "managed_proxy"
CAMERA_STRATEGY_HIGH_EFFICIENCY = "high_efficiency"
CAMERA_STRATEGY_HIGH_DEFINITION = "high_definition"
DEFAULT_CAMERA_STREAM_STRATEGY = CAMERA_STRATEGY_MANAGED_PROXY

# Backward compatibility aliases for legacy strategy keys
CAMERA_STRATEGY_ALIASES = {
    "frigate": CAMERA_STRATEGY_MANAGED_PROXY,
    "fluent": CAMERA_STRATEGY_HIGH_EFFICIENCY,
    "clear": CAMERA_STRATEGY_HIGH_DEFINITION,
}

# Default Values
DEFAULT_THEME_NAME = "ha_native"
DEFAULT_SPATIAL_MAP_PATH = "otis_ai_spatial_map.json"
DEFAULT_REASONING_TIMEOUT = 60
DEFAULT_LOCAL_LLM_URL = "http://127.0.0.1:11434"
DEFAULT_LOCAL_LLM_MODEL = "qwen2.5:3b"
DEFAULT_LOCAL_MAX_TOKENS = 2048
DEFAULT_LOCAL_VISION_MODEL = "qwen2.5vl:3b"
DEFAULT_LOCAL_WHISPER_PORT = 11435
DEFAULT_PERIMETER_ANOMALY_CONFIDENCE = 0.65
DEFAULT_INTRUDER_TRACK_TIMEOUT = 180

# Service Names
SERVICE_GET_CAPABILITY_MAP = "get_capability_map"
SERVICE_GET_SUGGESTIONS = "get_suggestions"
SERVICE_APPLY_SUGGESTION = "apply_suggestion"
SERVICE_CHAT = "chat"
SERVICE_GET_SPATIAL_MAP = "get_spatial_map"
SERVICE_UPDATE_SPATIAL_MAP = "update_spatial_map"
SERVICE_GENERATE_FLOORPLAN = "generate_floorplan"
SERVICE_RECALCULATE_FLOORPLAN = "recalculate_floorplan"
SERVICE_UPDATE_FLOORPLAN_LAYOUT = "update_floorplan_layout"
SERVICE_PIN_FLOORPLAN_ENTITY = "pin_floorplan_entity"
SERVICE_UNPIN_FLOORPLAN_ENTITY = "unpin_floorplan_entity"
SERVICE_GENERATE_THEME = "generate_theme"
SERVICE_APPLY_THEME = "apply_theme"
SERVICE_LIST_THEMES = "list_themes"
SERVICE_DELETE_THEME = "delete_theme"
SERVICE_RUN_SENTINEL_WATCHDOG = "run_sentinel_watchdog"
SERVICE_REMEDIATE_ANOMALY = "remediate_anomaly"
SERVICE_GET_SENTINEL_TELEMETRY = "get_sentinel_telemetry"
SERVICE_IGNORE_SENTINEL_ALERT = "ignore_sentinel_alert"
SERVICE_CREATE_COMMAND_CENTER = "create_command_center"
SERVICE_SYNC_DASHBOARDS = "sync_dashboards"
SERVICE_REGENERATE_DASHBOARDS = "regenerate_dashboards"
SERVICE_EXECUTE_MACRO = "execute_macro"
SERVICE_ROLLBACK_MACRO = "rollback_macro"
SERVICE_CANCEL_PRECONDITIONING = "cancel_preconditioning"
SERVICE_LIST_MACROS = "list_macros"
SERVICE_AUDIO_HANDOFF = "audio_handoff"
SERVICE_MEDIA_FOLLOW_ME = "media_follow_me"
SERVICE_RELEASE_IDLE_SOURCES = "release_idle_sources"
SERVICE_NOTIFY_VOICE = "notify_voice"
SERVICE_GET_ENERGY_SUMMARY = "get_energy_summary"
SERVICE_LOAD_SHED = "load_shed"
SERVICE_RESTORE_SHED_LOADS = "restore_shed_loads"
SERVICE_GET_PRESENCE_STATES = "get_presence_states"
SERVICE_FUSE_PRESENCE = "fuse_presence"
SERVICE_TRILATERATE_BLE = "trilaterate_ble"
SERVICE_ANALYZE_CAMERA = "analyze_camera"
SERVICE_AUDIT_PERIMETER = "audit_perimeter"
SERVICE_GET_INTRUDER_TRACKS = "get_intruder_tracks"
SERVICE_ANNOUNCE_VISUAL_ALERT = "announce_visual_alert"
SERVICE_TOGGLE_VOICE_ANNOUNCEMENTS = "toggle_voice_announcements"
SERVICE_CONFIRM_PERSON_IDENTITY = "confirm_person_identity"
SERVICE_UPDATE_PERSON_PROFILE = "update_person_profile"
SERVICE_REMOVE_PERSON_PROFILE = "remove_person_profile"
CONF_VOICE_ANNOUNCEMENTS_ENABLED = "voice_announcements_enabled"
CONF_VOICE_FILTER_PASSERSBY = "voice_filter_passersby"
ATTR_MEDIA_SESSION_OWNER = "session_owner"
ATTR_MEDIA_SESSION_USER = "session_user_id"
SERVICE_EVALUATE_CONTEXTUAL_ALERTS = "evaluate_contextual_alerts"
SERVICE_MINE_HABITS = "mine_habits"
SERVICE_GET_CIRCADIAN_CURVES = "get_circadian_curves"
SERVICE_AUDIT_HABIT_DEVIATIONS = "audit_habit_deviations"

# Autonomous Self-Healing Mesh Networking Services (Phase 6)
SERVICE_AUDIT_MESH_HEALTH = "audit_mesh_health"
SERVICE_HEAL_MESH_NODE = "heal_mesh_node"

# Autonomous Home Commissioning & Multi-Node Federation Services (Phase 10)
SERVICE_AUDIT_UNASSIGNED_ENTITIES = "audit_unassigned_entities"
SERVICE_AUTO_COMMISSION_ENTITIES = "auto_commission_entities"
SERVICE_REGISTER_FEDERATED_NODE = "register_federated_node"
SERVICE_REMOVE_FEDERATED_NODE = "remove_federated_node"
SERVICE_SYNC_FEDERATED_NODES = "sync_federated_nodes"
SERVICE_CALL_REMOTE_SERVICE = "call_remote_service"
SERVICE_GET_FEDERATION_STATUS = "get_federation_status"
SERVICE_BROADCAST_CLUSTER_MESSAGE = "broadcast_cluster_message"
SERVICE_FORWARD_REMOTE_COMMAND = "forward_remote_command"
SENSOR_FEDERATION_CLUSTER = "sensor.otis_federation_cluster"
SENSOR_FEDERATED_NODES = "sensor.otis_federated_nodes"
FEDERATION_ROLE_PRIMARY = "primary"
FEDERATION_ROLE_SATELLITE = "satellite"
FEDERATION_ROLE_OUTBUILDING = "outbuilding"
FEDERATION_ROLE_MOBILE = "mobile_marine"
CLUSTER_STATUS_HEALTHY = "healthy"
CLUSTER_STATUS_DEGRADED = "degraded"
CLUSTER_STATUS_OFFLINE = "offline"
CLUSTER_STATUS_IDLE = "idle"

# User Behavioral Rules & Onboarding Services (Roadmap Item 7)
SERVICE_GET_USER_RULES = "get_user_rules"
SERVICE_SET_USER_RULES = "set_user_rules"
SERVICE_DISMISS_RECOMMENDATION = "dismiss_recommendation"
SERVICE_HIDE_RECOMMENDATION = "hide_recommendation"
SERVICE_RESTORE_RECOMMENDATION = "restore_recommendation"
SERVICE_RESET_DISMISSED_RECOMMENDATIONS = "reset_dismissed_recommendations"

# Voice Assist & Spatial Audio Ducking Services (Roadmap Item 9)
SERVICE_DUCK_MEDIA = "duck_media"
SERVICE_RESTORE_MEDIA = "restore_media"
SERVICE_GET_VOICE_ASSIST_STATUS = "get_voice_assist_status"
SERVICE_TEST_LOCAL_LLM = "test_local_llm"
SERVICE_TEST_CONVERSATION_AGENTS = "test_conversation_agents"
SERVICE_BENCHMARK_LOCAL_LLM = "benchmark_local_llm"
SERVICE_PULL_LOCAL_LLM_MODEL = "pull_local_llm_model"
SERVICE_MANAGE_LOCAL_LLM_ADDON = "manage_local_llm_addon"
SERVICE_EXECUTE_TOOL_PLAN = "execute_tool_plan"

# Local LLM Embedding-Based RAG & Knowledge Store Services (Roadmap Item 1 / Phase 5 Step 3)
SERVICE_INDEX_DOCUMENT = "index_document"
SERVICE_QUERY_KNOWLEDGE = "query_knowledge_base"
SERVICE_INDEX_ENTITY_HISTORY = "index_entity_history"
SERVICE_CLEAR_KNOWLEDGE = "clear_knowledge_base"
SERVICE_SYNC_ENTITY_TELEMETRY = "sync_entity_telemetry"
SERVICE_INDEX_DEVICE_MANUAL = "index_device_manual"
SERVICE_TOGGLE_AUDIO_FOLLOW = "toggle_audio_follow"
CONF_AUDIO_FOLLOW_ENABLED = "audio_follow_enabled"

# Context-Aware Energy Arbitrage & Battery Scheduling (Phase 7)
SERVICE_OPTIMIZE_BATTERY_SCHEDULE = "optimize_battery_schedule"
SERVICE_GET_ENERGY_ARBITRAGE_PLAN = "get_energy_arbitrage_plan"
SERVICE_SCHEDULE_EV_CHARGING = "schedule_ev_charging"
SERVICE_EXECUTE_ENERGY_ARBITRAGE = "execute_energy_arbitrage"

# Spatial Audio Migration & Follow-Me (Phase 4 Step 3)
DEFAULT_AUDIO_MIGRATION_CONFIDENCE = 0.70
ATTR_AUDIO_FOLLOW_ACTIVE = "audio_follow_active"
ATTR_AUDIO_FOLLOW_SOURCE = "audio_follow_source"
ATTR_AUDIO_FOLLOW_TARGET = "audio_follow_target"
ATTR_AUDIO_FOLLOW_PLAYER = "audio_follow_player"
ATTR_AUDIO_FOLLOW_STATUS = "audio_follow_status"

# Multi-Agent Conversational Orchestration & Voice Satellites (Phase 9)
SERVICE_ORCHESTRATE_MULTI_AGENT = "orchestrate_multi_agent"
SERVICE_CONFIGURE_VOICE_SATELLITE = "configure_voice_satellite"
SERVICE_ARBITRATE_SATELLITE_AUDIO = "arbitrate_satellite_audio"

# Assist Co-Pilot Self-Optimization Services
SERVICE_COPILOT_TUNE_RULE = "copilot_tune_rule"
SERVICE_COPILOT_SET_ALIAS = "copilot_set_alias"
SERVICE_COPILOT_SET_CONDITION_TEMPLATE = "copilot_set_condition_template"
SERVICE_COPILOT_MANAGE_FACT = "copilot_manage_fact"
SERVICE_NOTIFY = "notify"
SERVICE_AMBIENT_LIGHTING = "ambient_lighting"
SERVICE_AMBIENT_COVERS = "ambient_covers"
SERVICE_MANAGE_LOCK_CODE = "manage_lock_code"
SERVICE_SYNC_ALARMO_LOCK_CODES = "sync_alarmo_lock_codes"
SERVICE_RESTYLE_DASHBOARD = "restyle_dashboard"
SERVICE_RESTORE_DASHBOARD_BACKUP = "restore_dashboard_backup"
SERVICE_AUDIT_HOME_BLUEPRINT = "audit_home_blueprint"
SERVICE_AUDIT_HA_ARCHITECTURE = "audit_ha_architecture"
SERVICE_SNAPSHOT_RECOMMENDATION = "snapshot_recommendation"
SERVICE_MANAGE_GUEST_MODE = "manage_guest_mode"
SERVICE_GENERATE_LIGHTING_EFFECT = "generate_lighting_effect"
SERVICE_APPLY_LIGHTING_EFFECT = "apply_lighting_effect"
SERVICE_STOP_LIGHTING_EFFECT = "stop_lighting_effect"
SERVICE_LIST_LIGHTING_EFFECTS = "list_lighting_effects"
SERVICE_DELETE_LIGHTING_EFFECT = "delete_lighting_effect"
SERVICE_CATEGORIZE_AUTOMATIONS = "categorize_automations"
SERVICE_UPGRADE_AUTOMATION_BEST_PRACTICES = "upgrade_automation_best_practices"

# Dashboard Constants
COMMAND_CENTER_DASHBOARD_ID = "command-center"
COMMAND_CENTER_DASHBOARD_URL_PATH = "command-center"
COMMAND_CENTER_DASHBOARD_TITLE = "Command Center"
COMMAND_CENTER_DASHBOARD_ICON = "mdi:view-dashboard"
GUEST_DASHBOARD_ID = "otis_guest"
GUEST_DASHBOARD_URL_PATH = "otis-guest"
GUEST_DASHBOARD_TITLE = "Guest Home"
GUEST_DASHBOARD_ICON = "mdi:account-group-outline"

try:
    import yaml as _yaml

    class SafeNoAliasDumper(_yaml.SafeDumper):
        """YAML SafeDumper that suppresses &id001/*id001 aliases and anchors."""

        def ignore_aliases(self, data: object) -> bool:
            """Never emit YAML anchors or aliases."""
            return True
except ImportError:
    SafeNoAliasDumper = None  # type: ignore[assignment,misc]


NON_HUMAN_OCCUPANCY_TOKENS: tuple[str, ...] = (
    "_all_occupancy",
    "_dog_occupancy",
    "_cat_occupancy",
    "_bird_occupancy",
    "_car_occupancy",
    "_vehicle",
    "_truck_occupancy",
    "_bus_occupancy",
    "_motorcycle_occupancy",
    "_bicycle_occupancy",
    "_bike_occupancy",
    "_boat_occupancy",
    "_package_occupancy",
    "_amazon_occupancy",
    "_fedex_occupancy",
    "_ups_occupancy",
    "_usps_occupancy",
    "_dhl_occupancy",
    "_delivery_occupancy",
    "_deer_occupancy",
    "_bear_occupancy",
    "_raccoon_occupancy",
    "_squirrel_occupancy",
    "_wildlife",
    "_pet",
    "_animal",
)

# Strictly excluded object classes that may NEVER trigger presence (vehicles, deliveries, wildlife, aggregate)
EXCLUDED_PRESENCE_OBJECT_TOKENS: tuple[str, ...] = (
    "_all_occupancy",
    "_vehicle",
    "_car_occupancy",
    "_car_motion",
    "_truck",
    "_bus_occupancy",
    "_motorcycle",
    "_bicycle",
    "_bike_occupancy",
    "_boat_occupancy",
    "_package",
    "_amazon_occupancy",
    "_fedex_occupancy",
    "_ups_occupancy",
    "_usps_occupancy",
    "_usps",
    "_dhl_occupancy",
    "_delivery",
    "_bird",
    "_deer",
    "_bear",
    "_raccoon",
    "_squirrel",
    "_fox",
    "_coyote",
    "_wildlife",
)

HOUSEHOLD_PET_SENSOR_TOKENS: tuple[str, ...] = (
    "_dog_occupancy",
    "_cat_occupancy",
    "_dog",
    "_cat",
    "_pet",
    "_animal",
)

CAMERA_PRESENCE_PLATFORMS: frozenset[str] = frozenset({
    "reolink",
    "frigate",
    "unifiprotect",
    "onvif",
    "hikvision",
    "dahua",
    "amcrest",
    "ring",
    "blink",
    "arlo",
    "wyze",
    "eufy_security",
})


def is_non_human_occupancy_entity(entity_id: str) -> bool:
    """Return True if a binary_sensor is a non-human/aggregate camera occupancy sensor."""
    eid_l = entity_id.lower()
    return any(tok in eid_l for tok in NON_HUMAN_OCCUPANCY_TOKENS)


def is_household_pet_sensor(entity_id: str) -> bool:
    """Return True if a binary_sensor explicitly detects household pets (dog/cat/pet/animal)."""
    eid_l = entity_id.lower()
    if any(tok in eid_l for tok in EXCLUDED_PRESENCE_OBJECT_TOKENS):
        return False
    return any(tok in eid_l for tok in HOUSEHOLD_PET_SENSOR_TOKENS)


def classify_presence_binary_sensor(
    entity_id: str,
    *,
    device_class: str = "",
    platform: str = "",
    is_outdoor: bool = False,
) -> str:
    """Classify a binary_sensor for Presence using a strict positive People & Pets allowlist.

    Returns one of:
    - ``"excluded"``: vehicles, couriers/packages, wildlife, aggregate ``_all_occupancy``,
      Otis's own output sensors, or raw outdoor camera pixel motion.
    - ``"pet"``: household pet detection (tracked distinctly as ``pet_present``).
    - ``"person_camera"``: explicit camera person detection (``_person``, ``_person_occupancy``).
    - ``"mmwave"``: indoor mmWave / human presence radar or dedicated occupancy sensor.
    - ``"pir"``: dedicated PIR motion sensor or slow thermostat occupancy.
    - ``"ignore"``: unrelated binary sensor (door, lock, battery, etc.).
    """
    eid_l = str(entity_id or "").lower()
    if not eid_l.startswith("binary_sensor.") or eid_l.startswith("binary_sensor.otis_"):
        return "excluded"
    if any(tok in eid_l for tok in EXCLUDED_PRESENCE_OBJECT_TOKENS):
        return "excluded"
    if is_household_pet_sensor(eid_l):
        return "pet"

    plat_l = str(platform or "").lower()
    dc_l = str(device_class or "").lower()
    is_cam_plat = plat_l in CAMERA_PRESENCE_PLATFORMS

    if "_person_occupancy" in eid_l or "_person" in eid_l:
        return "person_camera"

    # Never allow raw camera pixel motion (_motion / _motion_2) in outdoor spaces
    # (trees, headlights, rain, passing cars) to trigger presence.
    if is_outdoor and is_cam_plat and (dc_l == "motion" or "motion" in eid_l):
        return "excluded"

    if is_slow_thermostat_occupancy_entity(eid_l):
        return "pir"

    if (
        any(k in eid_l for k in ("mmwave", "radar", "ld2410", "fp1", "fp2", "screek"))
        or (dc_l in ("occupancy", "presence") and not is_cam_plat)
        or ("presence" in eid_l and not is_cam_plat)
    ):
        return "mmwave"

    if dc_l == "motion" or any(k in eid_l for k in ("pir", "motion")):
        return "pir"

    return "ignore"


def is_slow_thermostat_occupancy_entity(entity_id: str) -> bool:
    """Return True if a binary_sensor is a slow-cooldown thermostat occupancy sensor (e.g. Ecobee)."""
    eid_l = entity_id.lower()
    return (
        "temp_occupancy" in eid_l
        or eid_l.endswith("downstairs_occupancy")
        or eid_l.endswith("upstairs_occupancy")
    )


def is_otis_entity_id(entity_id: str | None, domain: str, key: str) -> bool:
    """Return True if entity_id matches the canonical Otis entity or a suffixed variant (e.g. _2)."""
    if not entity_id:
        return False
    base = f"{domain}.otis_{key}"
    return entity_id == base or entity_id.startswith(f"{base}_")


def resolve_otis_entity_id(hass: Any, domain: str, key: str) -> str:
    """Resolve the actual registered entity_id for an Otis platform entity (handles _2 suffixes)."""
    default_eid = f"{domain}.otis_{key}"
    if not hass:
        return default_eid
    states = getattr(hass, "states", None)
    if states and hasattr(states, "get") and states.get(default_eid) is not None:
        return default_eid
    hass_data = getattr(hass, "data", None)
    if isinstance(hass_data, dict):
        otis_data = hass_data.get(DOMAIN, {})
        if isinstance(otis_data, dict):
            for entry_data in otis_data.values():
                if isinstance(entry_data, dict):
                    for eid, ent in (entry_data.get("entities") or {}).items():
                        actual_eid = getattr(ent, "entity_id", eid)
                        if isinstance(actual_eid, str) and is_otis_entity_id(actual_eid, domain, key):
                            return actual_eid
    if states and hasattr(states, "async_all"):
        try:
            for st in states.async_all(domain):
                if is_otis_entity_id(getattr(st, "entity_id", None), domain, key):
                    return st.entity_id
        except Exception:
            pass
    return default_eid


_BLOCKED_METADATA_HOSTS = frozenset({
    "metadata.google.internal",
    "metadata",
    "0.0.0.0",
})


def validate_outbound_endpoint(
    value: str,
    *,
    is_url: bool = True,
    port: int | None = None,
) -> str:
    """Validate an outbound HTTP(S) URL or hostname/IP and block metadata/SSRF targets."""
    cleaned = str(value or "").strip()
    if not cleaned:
        raise ValueError("Outbound endpoint cannot be empty")

    if is_url:
        parsed = urlparse(cleaned)
        if parsed.scheme not in ("http", "https"):
            raise ValueError(f"Unsupported URL scheme '{parsed.scheme}'; only http/https allowed")
        if parsed.username is not None or parsed.password is not None:
            raise ValueError("Embedded URL credentials are not allowed")
        hostname = parsed.hostname
        if not hostname:
            raise ValueError("URL must include a valid hostname or IP address")
        try:
            parsed_port = parsed.port
        except ValueError as err:
            raise ValueError(f"Invalid URL port: {err}") from err
        if parsed_port is not None and not (1 <= parsed_port <= 65535):
            raise ValueError(f"Port {parsed_port} out of valid range (1-65535)")
    else:
        if "://" in cleaned or any(ch in cleaned for ch in ("/", "?", "#", "@", " ")):
            raise ValueError(f"Invalid host '{cleaned}'")
        hostname = cleaned.strip("[]")
        if port is not None and not (1 <= int(port) <= 65535):
            raise ValueError(f"Port {port} out of valid range (1-65535)")

    if hostname.lower() in _BLOCKED_METADATA_HOSTS:
        raise ValueError(f"Blocked outbound endpoint host '{hostname}'")

    try:
        ip_obj = ipaddress.ip_address(hostname)
    except ValueError:
        ip_obj = None

    if ip_obj is not None and (
        ip_obj.is_link_local or ip_obj.is_multicast or ip_obj.is_unspecified
    ):
        raise ValueError(f"Blocked link-local/multicast/unspecified IP target '{hostname}'")

    return cleaned.rstrip("/") if is_url else cleaned


