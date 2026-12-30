"""Unified Custom Room Canvas builder for Otis AI Companion dashboards.

Produces full-width ``type: panel`` views backed by a single
``custom:otis-companion-card`` (``mode: "room_view"``) carrying a structured
``room_data`` payload (lights, media/TVs + collapsed Matrix Amp DSP entities,
climate, security/locks/covers, cameras, composite appliances/safety devices,
controls, and sensors/telemetry) instead of HA Sections + stock tile cards.

Shared by both ``DashboardManager._build_room_subview`` and
``dashboard_restyler.restyle_dashboard_config`` so native room subviews and
restyled user dashboards render on the exact same custom canvas.
"""
from __future__ import annotations

import re
from typing import Any

from .appliance_cards import (
    build_composite_appliance_cards,
    build_room_badges,
    select_loose_telemetry,
)
from .const import COMMAND_CENTER_DASHBOARD_URL_PATH
from .vision_manager import get_canonical_camera_key, stream_priority

# ---------------------------------------------------------------------------
# Semantic classification & clutter-filtering keyword tables
# ---------------------------------------------------------------------------

CAMERA_CONFIG_KEYWORDS: tuple[str, ...] = (
    "detect", "recordings", "snapshots", "audio_detection", "infrared",
    "siren", "email_on_event", "ftp_upload", "push_notification", "review_alert",
    "auto_track", "night_vision", "record_audio", "ptz", "hdr", "doorbell_ring",
    "pir_", "smart_detection", "recording", "snapshot",
)
AMBIGUOUS_CAM_KEYWORDS: tuple[str, ...] = ("motion", "record", "push", "email", "ftp", "review")
CAMERA_PLATFORMS: frozenset[str] = frozenset({
    "reolink", "frigate", "unifiprotect", "amcrest", "hikvision", "dahua",
    "ring", "blink", "arlo", "eufy_security", "wyze", "onvif",
})

NETWORK_INFRA_KEYWORDS: tuple[str, ...] = (
    "snmp", "switch-", "switch_", "port_", "poe_", "nat_", "filter_rule",
    "service_", "firewall", "router", "gateway", "vlan", "poe", "ethernet",
    "managed_switch", "interface_", "nat_outbound", "filter_rules", "_igc",
    "_lo0", "_tun_", "_gi1_", "_vl", "amazon_kids", "customized_cleaning",
    "auto_dust_collecting", "cleaning_sequence",
    "no_command_mode", "fan_sleep_mode", "auto_off_enabled", "auto_update_enabled",
)

POOL_HVAC_KEYWORDS: tuple[str, ...] = (
    "pool", "_spa", "spa_", " spa", "spa ", "pump", "heater", "thermostat",
    "chlorinator", "bubbler", "waterfall", "blower", "cleaner", "filter_cycle",
    "heat_mode", "standby_mode", "hold_mode", "spa_temp", "pool_temp",
    "temperature_range", "spaclient",
)

LED_KEYWORDS: tuple[str, ...] = ("_led", "_ap_", "indicator", "keypad_light", "status_led")
FAN_SWITCH_KEYWORDS: tuple[str, ...] = ("_fan", "fan_", " fan", "fan ", "exhaust", "vent", "ventilat", "blower_fan")
LIGHT_SWITCH_KEYWORDS: tuple[str, ...] = (
    "_light", "light_", " light", "light ", "lamp", "flood", "sconce",
    "chandelier", "lantern", "vanity", "pendant", "recessed", "can_light",
    "porch", "deck_kitchen", "crawl_space", "pathway", "exterior_light",
)
WALL_SWITCH_MODELS: tuple[str, ...] = ("KS200", "KS205", "HS200", "HS210", "HS220", "KS220", "KS230")
OUTLET_APPLIANCE_KEYWORDS: tuple[str, ...] = (
    "outlet", "plug", "receptacle", "socket", "power_strip", "coffee",
    "melter", "tree", "fireplace", "processor_power", "amp_power", "cubed_ice",
    "fridge", "appliance", "charger",
)

VACUUM_MAP_KEYWORDS: tuple[str, ...] = (
    "map", "saved_map", "current_map", "cleaning_map", "vacuum", "floorplan",
)

INTERNAL_HELPER_SUFFIXES: tuple[str, ...] = (
    "_last", "_prev", "_previous", "_alert", "_lockout", "_debounce",
    "_cooldown", "_timestamp", "_cache", "_saved", "_backup", "_snapshot",
)
INTERNAL_HELPER_SUBSTRINGS: tuple[str, ...] = (
    "last_notified", "_bridge_", "_stream", "_lockout",
)


def is_internal_helper_entity(entity: dict[str, Any]) -> bool:
    """Return True if an entity is an internal automation scratchpad/state-memory helper."""
    eid = str(entity.get("entity_id") or "").lower()
    dom = str(entity.get("domain") or eid.split(".", 1)[0]).lower()
    if dom in ("input_text", "input_datetime"):
        return True
    if dom in ("input_number", "input_boolean", "counter"):
        if eid.endswith(INTERNAL_HELPER_SUFFIXES):
            return True
        if any(tok in eid for tok in INTERNAL_HELPER_SUBSTRINGS):
            return True
    return False

EXCLUDE_SENSOR_KEYWORDS: tuple[str, ...] = (
    "_count", "person_count", "dog_count", "all_count", "vehicle_count",
    "active_count", "object_count", "sound_level", "noise_level",
    "disconnected", "connection_status", "ping", "latency", "packet",
    "uptime", "shutdown_delay", "reboot_timer", "battery_runtime",
    "ap-", "load_reboot", "ups_shutdown",
)

# Matrix Amp / Pro Audio DSP keywords & platforms collapsed into the Media DSP drawer
MATRIX_DSP_KEYWORDS: tuple[str, ...] = (
    "treble", "bass", "balance", "loudness", "equalizer", "_eq", "eq_", "eq_band",
    "band_1", "band_2", "band_3", "band_4", "band_5", "band_6", "band_7",
    "60hz", "125hz", "250hz", "500hz", "1khz", "2khz", "4khz", "8khz", "16khz",
    "subwoofer", "crossover", "high_pass", "low_pass", "lip_sync", "lipsync",
    "audio_delay", "input_gain", "output_gain", "zone_gain", "dsp_", "_dsp",
    "mono_mode", "stereo_mode", "bridge_mode", "max_volume", "default_volume",
    "turn_on_volume", "startup_volume", "volume_limit", "tone_control",
    "night_mode_audio", "dialogue_enhancer", "dynamic_eq", "audyssey", "ypao",
)
MATRIX_AMP_PLATFORMS: frozenset[str] = frozenset({
    "control4", "c4_amp", "control4_amp", "monoprice", "htd", "russound",
    "anthem", "denonavr", "yamaha", "yamaha_musiccast", "onkyo", "sonos",
    "heos", "bluesound", "wiim",
})


_TV_MEDIA_KEYWORDS: tuple[str, ...] = (
    "tv", "display", "projector", "theater", "cinema", "shield",
    "apple_tv", "roku", "fire_tv", "chromecast", "webos", "samsungtv",
    "bravia", "vizio",
)


def _is_tv_media_player(entity_id: str, name: str = "", device_class: str = "") -> bool:
    """Return True if a media_player entity represents a TV / video display rather than an audio zone/amp."""
    if str(device_class or "").lower() == "tv":
        return True
    combined = f"{str(entity_id or '').lower()} {str(name or '').lower()}"
    return any(re.search(rf"(?:^|[^a-z0-9]){re.escape(k)}(?:$|[^a-z0-9])", combined) for k in _TV_MEDIA_KEYWORDS)


def _extract_matrix_dsp_entities(
    entities: list[dict[str, Any]],
) -> tuple[list[str], dict[str, list[str]], set[str]]:
    """Identify Matrix Amp / Pro Audio DSP entities to collapse under non-TV audio Media players.

    Returns ``(dsp_entities, dsp_by_player, claimed_eids)``.
    """
    media_dev_to_player: dict[str, str] = {}
    audio_players: list[dict[str, Any]] = []
    for ent in entities:
        if ent.get("domain") != "media_player":
            continue
        eid = ent.get("entity_id") or ""
        if not eid:
            continue
        is_tv = _is_tv_media_player(
            eid,
            str(ent.get("name") or ""),
            str(ent.get("device_class") or ""),
        )
        if not is_tv:
            audio_players.append(ent)
            if ent.get("device_id"):
                dev_id = str(ent["device_id"])
                media_dev_to_player.setdefault(dev_id, eid)

    # Prefer a Control4/matrix/amp audio player as room-level fallback for unlinked matrix DSP entities
    fallback_audio_player: str | None = None
    for ap in audio_players:
        ap_plat = str(ap.get("platform") or "").lower()
        ap_eid_l = str(ap.get("entity_id") or "").lower()
        if ap_plat in MATRIX_AMP_PLATFORMS or any(
            tok in ap_eid_l for tok in ("matrix_amp", "c4_amp", "control4", "amp", "zone")
        ):
            fallback_audio_player = ap["entity_id"]
            break
    if not fallback_audio_player and audio_players:
        fallback_audio_player = audio_players[0]["entity_id"]

    dsp_entities: list[str] = []
    dsp_by_player: dict[str, list[str]] = {}
    claimed: set[str] = set()

    for ent in entities:
        dom = ent.get("domain") or ""
        if dom not in ("number", "select", "switch", "button", "sensor"):
            continue
        eid = ent.get("entity_id") or ""
        if not eid:
            continue
        eid_l = eid.lower()
        name_l = str(ent.get("name") or "").lower()
        combined = f"{eid_l} {name_l}"
        platform = str(ent.get("platform") or "").lower()
        dev_id = str(ent.get("device_id") or "")

        is_dsp_kw = any(k in combined for k in MATRIX_DSP_KEYWORDS)
        is_matrix_plat = platform in MATRIX_AMP_PLATFORMS or any(
            tok in eid_l for tok in ("matrix_amp", "c4_amp", "control4_")
        )
        same_media_dev = bool(dev_id and dev_id in media_dev_to_player)

        if (same_media_dev and (is_dsp_kw or (is_matrix_plat and dom in ("number", "select", "switch", "button")))) or (
            is_matrix_plat and is_dsp_kw
        ):
            dsp_entities.append(eid)
            claimed.add(eid)
            if same_media_dev:
                player_eid = media_dev_to_player[dev_id]
                dsp_by_player.setdefault(player_eid, []).append(eid)
            elif fallback_audio_player:
                dsp_by_player.setdefault(fallback_audio_player, []).append(eid)

    return dsp_entities, dsp_by_player, claimed


def build_unified_room_payload(
    area_id: str,
    area_name: str,
    active_entities: list[dict[str, Any]],
    device_meta: dict[str, dict[str, str]],
    *,
    controllable_domains: set[str] | frozenset[str] = frozenset(),
    camera_strategy: str = "balanced",
    all_camera_states: list[Any] | None = None,
    include_leftover_status: bool = False,
    allow_infra_appliances: bool = False,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Classify room entities into a structured ``room_data`` payload and room badges.

    Returns ``(room_data, room_badges)``.
    """
    all_visible = list(active_entities)
    working = list(active_entities)

    # 0. Device-centric composite appliances & safety devices (Phase 9 universal SVG cards)
    area_words = {w for w in re.split(r"[^a-z0-9]+", f"{area_name} {area_id}".lower()) if w}
    appliance_cards, appliance_eids = build_composite_appliance_cards(
        working,
        device_meta,
        is_sections=False,
        area_words=area_words,
        use_custom_card=True,
        allow_infra=allow_infra_appliances,
    )
    if appliance_eids:
        working = [e for e in working if e.get("entity_id") not in appliance_eids]

    # 1. Media/TVs + collapsed Matrix Amp DSP entities (extracted before switches/extra)
    dsp_entities, dsp_by_player, dsp_eids = _extract_matrix_dsp_entities(working)
    if dsp_eids:
        working = [e for e in working if e.get("entity_id") not in dsp_eids]

    media_players = [e["entity_id"] for e in working if e.get("domain") == "media_player"]
    primary_player: str | None = None
    secondary_players: list[str] = []
    ordered_players: list[str] = []
    if media_players:
        for eid in media_players:
            ent = next((x for x in working if x["entity_id"] == eid), None)
            if ent and ent.get("state") in ("playing", "paused"):
                primary_player = eid
                break
        if not primary_player:
            for eid in media_players:
                if any(
                    k in eid.lower()
                    for k in ("tv", "display", "projector", "receiver", "avr", "amplifier", "soundbar", "theater", "cinema")
                ):
                    primary_player = eid
                    break
        if not primary_player:
            primary_player = media_players[0]
        secondary_players = [m for m in media_players if m != primary_player][:8]
        ordered_players = [primary_player, *secondary_players]

    media_remotes = [
        e["entity_id"]
        for e in working
        if e.get("domain") == "remote" and e.get("entity_category") not in ("config", "diagnostic")
    ]

    # 2. Lighting & Semantic Switch Classification
    lights: list[str] = []
    for e in working:
        if e.get("domain") != "light":
            continue
        if e.get("entity_category") in ("config", "diagnostic"):
            continue
        eid = e.get("entity_id", "").lower()
        name = str(e.get("name") or "").lower()
        if (
            any(k in eid for k in ("_led", "_ap_", "status_led", "indicator", "keypad_light", "button_light"))
            or eid.startswith("light.ap_")
            or any(k in name for k in ("led", "indicator"))
        ):
            if (
                eid.startswith("light.ap_")
                or any(x in eid for x in ("_ap_", "indicator", "status_led", "keypad"))
                or any(x in name for x in ("ap ", "indicator"))
            ):
                continue
        if "fan speed" in name or (name == "fan" and "light" not in name):
            continue
        lights.append(e["entity_id"])

    switches: list[str] = []
    pool_switches: list[str] = []
    fan_switches: list[str] = []
    for e in working:
        if e.get("domain") != "switch":
            continue
        if e.get("entity_category") in ("config", "diagnostic"):
            continue
        eid = e.get("entity_id", "").lower()
        name = str(e.get("name") or "").lower()
        dev_model = str(
            e.get("device_model") or (device_meta.get(str(e.get("device_id"))) or {}).get("model") or ""
        ).upper()
        combined = f"{eid} {name}"

        combined_pool_check = combined.replace("crawl_space", "").replace("workspace", "").replace("space", "")
        if any(k in combined_pool_check for k in POOL_HVAC_KEYWORDS) and not any(k in combined for k in NETWORK_INFRA_KEYWORDS):
            pool_switches.append(e["entity_id"])
            continue

        is_camera_dev = str(e.get("platform") or "").lower() in CAMERA_PLATFORMS or any(
            c in combined for c in ("camera", "doorbell", "nvr", "ptz", "rtsp")
        )
        if any(k in combined for k in CAMERA_CONFIG_KEYWORDS) or (
            is_camera_dev and any(k in combined for k in AMBIGUOUS_CAM_KEYWORDS)
        ):
            continue
        if any(k in combined for k in NETWORK_INFRA_KEYWORDS):
            continue
        if eid.startswith("switch.ap_") or any(k in combined for k in LED_KEYWORDS):
            continue

        if any(k in combined for k in FAN_SWITCH_KEYWORDS):
            fan_switches.append(e["entity_id"])
            continue

        is_light_switch = any(k in combined for k in LIGHT_SWITCH_KEYWORDS) or (
            any(dev_model.startswith(m) for m in WALL_SWITCH_MODELS)
            and not any(k in combined for k in OUTLET_APPLIANCE_KEYWORDS)
        )
        if is_light_switch and not any(k in combined for k in ("outlet", "plug", "receptacle")):
            if e["entity_id"] not in lights:
                lights.append(e["entity_id"])
            continue

        switches.append(e["entity_id"])

    # 3. Climate & Comfort
    climates = [e["entity_id"] for e in working if e.get("domain") == "climate"]
    fans = [e["entity_id"] for e in working if e.get("domain") in ("fan", "humidifier")]
    for f_sw in fan_switches:
        if f_sw not in fans:
            fans.append(f_sw)
    climate_sensors = [
        e["entity_id"]
        for e in working
        if e.get("domain") in ("sensor", "binary_sensor")
        and (
            str(e.get("device_class") or (e.get("attributes") or {}).get("device_class") or "").lower()
            in ("temperature", "humidity", "carbon_monoxide", "carbon_dioxide", "pm25", "aqi", "moisture")
            or any(
                k in e.get("entity_id", "").lower()
                for k in ("temp", "humidity", "climate", "air_quality", "co2", "aqi")
            )
        )
    ]

    # 4. Security, Access & Covers
    locks = [e["entity_id"] for e in working if e.get("domain") == "lock"]
    covers = [e["entity_id"] for e in working if e.get("domain") == "cover"]
    alarms = [
        e["entity_id"]
        for e in working
        if e.get("domain") in ("alarm_control_panel", "siren")
        and e.get("entity_category") not in ("config", "diagnostic")
    ]
    valves = [
        e["entity_id"]
        for e in working
        if e.get("domain") == "valve" and e.get("entity_category") not in ("config", "diagnostic")
    ]

    # 5. Other Appliances, Presets & Dynamic Catch-All Controls
    misc_appliance_domains = ("vacuum", "lawn_mower", "water_heater")
    appliances_misc = [
        e["entity_id"]
        for e in working
        if e.get("domain") in misc_appliance_domains
        and e.get("entity_category") not in ("config", "diagnostic")
    ]
    preset_controls = [
        e["entity_id"]
        for e in working
        if e.get("domain") in ("scene", "script", "input_boolean")
        and e.get("entity_category") not in ("config", "diagnostic")
        and not is_internal_helper_entity(e)
        and not any(k in e.get("entity_id", "").lower() for k in NETWORK_INFRA_KEYWORDS)
    ]

    handled_domains = {
        "light", "switch", "media_player", "climate", "fan", "humidifier",
        "lock", "cover", "alarm_control_panel", "siren", "valve", "remote",
        "camera", "sensor", "binary_sensor",
        "person", "weather", "calendar", "zone", "sun", "device_tracker",
        "update", "automation", "tts", "stt", "conversation", "notify",
        "event", "image", "geo_location", "input_text", "input_datetime",
        *misc_appliance_domains, "scene", "script", "input_boolean",
    }
    dynamic_domains = set(controllable_domains) - handled_domains
    extra_controls = [
        e["entity_id"]
        for e in working
        if e.get("domain") in dynamic_domains
        and e.get("entity_category") not in ("config", "diagnostic")
        and not is_internal_helper_entity(e)
        and not any(k in e.get("entity_id", "").lower() for k in NETWORK_INFRA_KEYWORDS)
        and not any(k in e.get("entity_id", "").lower() for k in LED_KEYWORDS)
    ]

    # 6. Cameras (Filter vacuum maps & deduplicate multi-stream RTSP cameras)
    raw_cameras = [e for e in working if e.get("domain") == "camera"]
    camera_groups: dict[str, list[dict[str, Any]]] = {}
    for c in raw_cameras:
        eid = c.get("entity_id", "").lower()
        name = str(c.get("name") or "").lower()
        combined = f"{eid} {name}"
        if any(k in combined for k in VACUUM_MAP_KEYWORDS):
            continue
        if c.get("device_class") == "map":
            continue
        group_key = get_canonical_camera_key(eid)
        camera_groups.setdefault(group_key, []).append(c)

    if camera_groups and all_camera_states:
        for st in all_camera_states:
            cam_eid = getattr(st, "entity_id", "") or ""
            cam_eid_lower = cam_eid.lower()
            if not cam_eid_lower or any(k in cam_eid_lower for k in VACUUM_MAP_KEYWORDS):
                continue
            ckey = get_canonical_camera_key(cam_eid_lower)
            if ckey in camera_groups:
                if not any(c.get("entity_id", "").lower() == cam_eid_lower for c in camera_groups[ckey]):
                    attrs = getattr(st, "attributes", None) or {}
                    camera_groups[ckey].append({
                        "entity_id": cam_eid,
                        "name": attrs.get("friendly_name", ""),
                        "domain": "camera",
                    })

    deduped_cameras: list[str] = []
    for _gkey, cams in camera_groups.items():
        cams.sort(
            key=lambda x: stream_priority(
                x.get("entity_id", ""),
                str(x.get("name") or ""),
                strategy=camera_strategy,
                platform=x.get("platform"),
            )
        )
        deduped_cameras.append(cams[0]["entity_id"])

    # 7. Occupancy & Perimeter Sensors
    sec_sensors: list[str] = []
    for e in working:
        if e["entity_id"] in climate_sensors:
            continue
        if e.get("entity_category") in ("config", "diagnostic"):
            continue
        if e.get("domain") not in ("binary_sensor", "sensor"):
            continue
        eid = e.get("entity_id", "").lower()
        name = str(e.get("name") or "").lower()
        combined = f"{eid} {name}"
        if any(k in combined for k in EXCLUDE_SENSOR_KEYWORDS):
            continue

        dev_cls = str(e.get("device_class") or (e.get("attributes") or {}).get("device_class") or "").lower()
        is_occupancy_or_perimeter = e.get("domain") == "binary_sensor" and (
            dev_cls in (
                "motion", "occupancy", "presence", "door", "window", "opening",
                "garage_door", "lock", "vibration", "tamper", "smoke", "gas", "moisture",
            )
            or any(
                k in combined
                for k in ("motion", "occupancy", "presence", "door", "window", "opening", "contact", "vibration", "front_door")
            )
        )
        if is_occupancy_or_perimeter:
            sec_sensors.append(e["entity_id"])
        elif e.get("domain") == "binary_sensor" and not dev_cls:
            if not any(k in combined for k in ("status", "update", "state")):
                sec_sensors.append(e["entity_id"])

    # 8. Zero-orphan telemetry catch-all
    shown_eids = set(climate_sensors) | set(sec_sensors) | appliance_eids | dsp_eids
    loose_telemetry = select_loose_telemetry(
        working,
        shown_eids,
        exclude_keywords=NETWORK_INFRA_KEYWORDS + EXCLUDE_SENSOR_KEYWORDS,
    )
    shown_eids.update(loose_telemetry)

    leftover_status: list[str] = []
    if include_leftover_status:
        already_placed = (
            shown_eids
            | set(lights)
            | set(switches)
            | set(pool_switches)
            | set(ordered_players)
            | set(media_remotes)
            | set(climates)
            | set(fans)
            | set(locks)
            | set(covers)
            | set(alarms)
            | set(valves)
            | set(appliances_misc)
            | set(preset_controls)
            | set(extra_controls)
            | set(deduped_cameras)
        )
        leftover_status = [
            e["entity_id"]
            for e in working
            if e["entity_id"] not in already_placed
            and e.get("domain") in ("sensor", "binary_sensor")
        ][:16]

    weather_eids = [e["entity_id"] for e in working if e.get("domain") == "weather"][:2]
    calendar_eids = [e["entity_id"] for e in working if e.get("domain") == "calendar"][:4]
    people_eids = [e["entity_id"] for e in working if e.get("domain") == "person"][:10]

    room_data: dict[str, Any] = {
        "lights": lights,
        "media": {
            "primary": primary_player,
            "players": ordered_players,
            "secondary": secondary_players,
            "remotes": media_remotes[:8],
            "dsp_entities": dsp_entities,
            "dsp_by_player": dsp_by_player,
        },
        "climate": {
            "thermostats": climates,
            "fans": fans,
            "sensors": climate_sensors[:12],
        },
        "security": {
            "locks": locks,
            "covers": covers,
            "alarms": alarms,
            "valves": valves,
            "sensors": sec_sensors[:12],
        },
        "cameras": deduped_cameras[:6],
        "appliances": appliance_cards,
        "controls": {
            "switches": switches[:48],
            "pool_spa": pool_switches[:32],
            "appliances_misc": appliances_misc[:32],
            "presets": preset_controls[:48],
            "extra": extra_controls[:64],
        },
        "sensors": {
            "telemetry": loose_telemetry,
            "status": leftover_status,
        },
        **({"weather": weather_eids} if weather_eids else {}),
        **({"calendars": calendar_eids} if calendar_eids else {}),
        **({"people": people_eids} if people_eids else {}),
    }
    room_badges = build_room_badges(all_visible, appliance_cards)
    return room_data, room_badges


def build_unified_room_view(
    area_id: str,
    area_name: str,
    slug: str,
    icon: str,
    active_entities: list[dict[str, Any]],
    device_meta: dict[str, dict[str, str]],
    *,
    path: str | None = None,
    subview: bool = True,
    dashboard_url_path: str = COMMAND_CENTER_DASHBOARD_URL_PATH,
    back_path: str | None = None,
    nav_shortcuts: list[dict[str, str]] | None = None,
    nav_style: str = "sleek_buttons",
    explicit_theme: str = "",
    controllable_domains: set[str] | frozenset[str] = frozenset(),
    camera_strategy: str = "balanced",
    all_camera_states: list[Any] | None = None,
    include_leftover_status: bool = False,
    allow_infra_appliances: bool = False,
    preserved_cards: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a full-width ``type: panel`` Lovelace view powered by ``mode: room_view``."""
    room_data, room_badges = build_unified_room_payload(
        area_id,
        area_name,
        active_entities,
        device_meta,
        controllable_domains=controllable_domains,
        camera_strategy=camera_strategy,
        all_camera_states=all_camera_states,
        include_leftover_status=include_leftover_status,
        allow_infra_appliances=allow_infra_appliances,
    )
    if nav_shortcuts:
        room_data["nav_shortcuts"] = nav_shortcuts

    room_card: dict[str, Any] = {
        "type": "custom:otis-companion-card",
        "mode": "room_view",
        "area_id": area_id,
        "slug": slug,
        "title": f"📍 {area_name}",
        "area_name": area_name,
        "icon": icon,
        "dashboard_url_path": dashboard_url_path,
        "show_back": bool(subview),
        **({"back_path": back_path} if back_path else {}),
        "nav_style": nav_style,
        "show_studio_nav": str(nav_style or "").lower() == "standard_grid",
        "badges": room_badges,
        "room_data": room_data,
    }

    if preserved_cards:
        # Lovelace panel views render cards[0] full-width; stack preserved third-party
        # custom cards cleanly underneath the unified Otis canvas so none are hidden.
        view_cards: list[dict[str, Any]] = [
            {"type": "vertical-stack", "cards": [room_card, *preserved_cards]}
        ]
    else:
        view_cards = [room_card]

    room_view: dict[str, Any] = {
        "title": area_name,
        "path": path or f"area_{slug}",
        "icon": icon,
        "type": "panel",
        **({"subview": True} if subview else {}),
        **({"theme": explicit_theme} if explicit_theme else {}),
        "badges": room_badges,
        "cards": view_cards,
    }
    return room_view
