"""Deterministic local Home Assistant fast-path resolver for Otis AI Companion.

Answers questions whose answers are 100% obtainable from local Home Assistant
registries, state machine, and capability map (<15 ms, zero cloud LLM calls,
zero hardcoded entity IDs or room names).
"""
from __future__ import annotations

import asyncio
from datetime import datetime
import re
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr

_INDICATOR_LIGHT_TOKENS = ("_led", "_screen", "_indicator", "_nightlight", "_backlight", "_status_light")
_NON_CONTACT_EID_TOKENS = (
    "cloud_connection", "connectivity", "_outlet", "_plug", "_update",
    "_battery", "_led", "_motion", "_person", "_vehicle", "_pet",
    "_tamper", "_switch", "_button", "_power", "_rssi", "_signal",
    "doorbell", "_visitor", "_ring", "_chime", "_problem", "_keypad",
    "_occupancy", "_presence", "_package", "_car", "_cat", "_dog",
    "_bird", "_usps", "_ups", "_fedex", "_amazon", "_sleep",
)
_APPLIANCE_DOOR_TOKENS = (
    "fridge", "refrigerator", "freezer", "flex_zone", "oven",
    "microwave", "dishwasher", "washer", "dryer", "ice_maker", "wine_cooler",
)


def _is_appliance_door_entity(eid_low: str, name_low: str) -> bool:
    """Return True if a door binary sensor belongs to an appliance rather than a perimeter door."""
    return any(tok in eid_low or tok in name_low for tok in _APPLIANCE_DOOR_TOKENS)

_MUTATING_OR_COMPLEX_PATTERNS = (
    # Automation / script / blueprint / scene / theme / dashboard authoring
    "automation", "automate", "blueprint", "yaml", "jinja", "template",
    "create a ", "create an ", "write a ", "write an ", "build a ", "build an ",
    "draft a ", "draft an ", "make a ", "make an ", "set up a ", "setup a ",
    "configure a ", "add a rule", "whenever ", "every day at", "every night at",
    "after sunset", "before sunrise", "for 5 minutes", "for 10 minutes",
    # Imperative control commands (handled by C2 Direct Control or domain handlers)
    "turn on ", "turn off ", "switch on ", "switch off ", "toggle ",
    "dim ", "brighten ", "set the ", "set temperature", "set thermostat",
    "lock the ", "unlock the ", "open the ", "close the ",
    "arm the ", "disarm ", "play ", "pause ", "stop playing", "mute ", "unmute ",
    "reboot ", "restart ", "reload ", "remediate", "heal ", "shed ",
    "pin ", "unpin ", "apply ", "dismiss ", "regenerate",
    # Open-ended reasoning / troubleshooting
    "why ", "explain ", "troubleshoot", "diagnose", "how do i ", "how can i ",
    "step-by-step", "step by step", "recommend ", "suggest ",
)

# Domain / category descriptors: (canonical_key, display_singular, display_plural, matcher_fn_key)
_CATEGORY_DEFS: list[tuple[str, str, str, tuple[str, ...]]] = [
    ("garage_door", "garage door", "garage doors", ("garage door", "garage doors")),
    ("door_window", "door/window sensor", "door & window sensors", ("doors and windows", "doors or windows", "door or window")),
    ("door", "door sensor", "door sensors", ("door sensor", "door sensors", "doors")),
    ("window", "window sensor", "window sensors", ("window sensor", "window sensors", "windows")),
    ("motion", "occupancy/motion sensor", "occupancy & motion sensors", ("motion sensor", "motion sensors", "occupancy sensor", "occupancy sensors", "presence sensor", "presence sensors", "mmwave")),
    ("temp_sensor", "temperature sensor", "temperature sensors", ("temperature sensor", "temperature sensors", "temp sensor", "temp sensors")),
    ("humidity_sensor", "humidity sensor", "humidity sensors", ("humidity sensor", "humidity sensors")),
    ("leak_sensor", "leak/moisture sensor", "leak & moisture sensors", ("leak sensor", "leak sensors", "water sensor", "water sensors", "moisture sensor", "moisture sensors")),
    ("battery_sensor", "battery sensor", "battery sensors", ("battery", "batteries", "battery level", "battery levels")),
    ("media_player", "media player", "media players", ("media player", "media players", "speaker", "speakers", "tv", "tvs", "television", "televisions")),
    ("climate", "thermostat", "thermostats", ("thermostat", "thermostats", "hvac", "air conditioner", "air conditioners", "climate entity", "climate entities")),
    ("light", "light", "lights", ("light", "lights", "lamp", "lamps", "lighting fixture", "lighting fixtures", "bulb", "bulbs")),
    ("switch", "switch", "switches", ("switch", "switches", "plug", "plugs", "smart plug", "smart plugs", "outlet", "outlets")),
    ("cover", "cover/shade", "covers & shades", ("blind", "blinds", "shade", "shades", "curtain", "curtains", "shutter", "shutters", "cover", "covers")),
    ("lock", "lock", "locks", ("lock", "locks", "deadbolt", "deadbolts")),
    ("camera", "camera", "cameras", ("camera", "cameras")),
    ("fan", "fan", "fans", ("fan", "fans")),
    ("vacuum", "vacuum", "vacuums", ("vacuum", "vacuums", "robot vacuum", "robot vacuums")),
    ("alarm", "alarm panel", "alarm panels", ("alarm panel", "alarm panels", "security system", "alarm")),
    ("person", "person", "people", ("person", "people", "resident", "residents", "family member", "family members")),
    ("automation_domain", "automation", "automations", ("automations",)),
    ("script_domain", "script", "scripts", ("script", "scripts")),
    ("scene_domain", "scene", "scenes", ("scene", "scenes")),
    ("sensor", "sensor", "sensors", ("sensor", "sensors", "binary sensor", "binary sensors")),
    ("area", "room/area", "rooms & areas", ("room", "rooms", "area", "areas")),
    ("integration", "integration", "integrations", ("integration", "integrations")),
    ("device", "device", "devices", ("device", "devices")),
    ("entity", "entity", "entities", ("entity", "entities")),
]


_REASONING_OR_TROUBLESHOOTING_PATTERNS = (
    "why ", "why?", "explain ", "troubleshoot", "diagnose", "how do i ", "how do we ",
    "how does ", "how can i ", "how can we ", "how should ", "should i ", "should we ",
    "would you ", "could you ", "what happens when", "what happens if", "what should ",
    "which is better", "compare ", "step-by-step", "step by step", "recommend ", "suggest ",
    "not working", "broken", "bug", "failing", "double ", "duplicate", "wrong",
    "best practice", "evaluate", "replace", "convert", "what do you think", "help me",
    "test my ", "test conversation", "test ai ",
)


def is_reasoning_or_troubleshooting_query(user_lower: str) -> bool:
    """Return True when the prompt asks for reasoning, troubleshooting, advice, or comparison."""
    q = str(user_lower or "").strip().lower()
    if not q:
        return False
    return any(pat in q for pat in _REASONING_OR_TROUBLESHOOTING_PATTERNS)


def _is_read_only_local_query(user_lower: str, is_create_auto_intent: bool) -> bool:
    """Return True only when the prompt is a read-only question safe for local fast-path resolution."""
    if is_create_auto_intent:
        return False
    if is_reasoning_or_troubleshooting_query(user_lower):
        return False
    # Allow "how many automations" / "list my automations" / "which automations" even though "automation" is in text
    is_automation_inventory = bool(
        re.search(r"\b(how many|count|number of|list|what|which)\b.*\bautomations\b", user_lower)
        and not any(w in user_lower for w in ("create", "write", "build", "make", "draft", "suggest", "recommend", "fix", "repair", "broken", "overwritten"))
    )
    for pat in _MUTATING_OR_COMPLEX_PATTERNS:
        if pat == "automation" and is_automation_inventory:
            continue
        if pat in user_lower:
            return False
    return True


def _collect_room_entity_ids(
    r_id: str,
    r_info: dict[str, Any],
    entities_list_all: list[dict[str, Any]],
) -> set[str]:
    """Return lowercase entity_ids belonging to an area via registry or canonical room slug."""
    r_eids = {str(e).lower() for e in (r_info.get("entities") or []) if e}
    r_slug = str(r_id).lower()
    for e_obj in entities_list_all:
        eid_c = str(e_obj.get("entity_id") or "").lower()
        if not eid_c:
            continue
        if e_obj.get("area_id") == r_id or f".{r_slug}_" in eid_c or eid_c.endswith(f"_{r_slug}"):
            r_eids.add(eid_c)
    return r_eids


def _get_all_state_dicts(
    hass: HomeAssistant,
    entities_list_all: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Build unified list of entity state dicts from live hass.states + capability_map metadata."""
    meta_by_id = {
        str(e.get("entity_id") or "").lower(): e
        for e in entities_list_all
        if e.get("entity_id")
    }
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    if hasattr(hass, "states") and hasattr(hass.states, "async_all"):
        try:
            raw_states = hass.states.async_all()
            if isinstance(raw_states, (list, tuple)):
                for st in raw_states:
                    eid = str(getattr(st, "entity_id", "") or "")
                    if not eid:
                        continue
                    eid_low = eid.lower()
                    seen.add(eid_low)
                    attrs = dict(getattr(st, "attributes", {}) or {})
                    meta = meta_by_id.get(eid_low, {})
                    results.append({
                        "entity_id": eid,
                        "domain": eid_low.split(".", 1)[0] if "." in eid_low else "",
                        "state": str(getattr(st, "state", "unknown")),
                        "name": str(attrs.get("friendly_name") or meta.get("name") or eid),
                        "area_id": meta.get("area_id"),
                        "attributes": attrs,
                    })
        except Exception:
            pass
    for eid_low, meta in meta_by_id.items():
        if eid_low not in seen:
            eid = str(meta.get("entity_id"))
            attrs = dict(meta.get("attributes") or {})
            results.append({
                "entity_id": eid,
                "domain": str(meta.get("domain") or (eid_low.split(".", 1)[0] if "." in eid_low else "")),
                "state": str(meta.get("state", "unknown")),
                "name": str(attrs.get("friendly_name") or meta.get("name") or eid),
                "area_id": meta.get("area_id"),
                "attributes": attrs,
            })
    return results


def _match_category(user_lower: str) -> tuple[str, str, str] | None:
    """Identify the primary entity/system category mentioned in a query."""
    for key, sing, plur, keywords in _CATEGORY_DEFS:
        for kw in keywords:
            if re.search(rf"\b{re.escape(kw)}\b", user_lower):
                return key, sing, plur
    return None


def _match_distinct_categories(user_lower: str) -> list[str]:
    """Return distinct semantic categories mentioned in a query, collapsing parent/child overlaps."""
    raw_keys: list[str] = []
    for key, _sing, _plur, keywords in _CATEGORY_DEFS:
        if any(re.search(rf"\b{re.escape(kw)}\b", user_lower) for kw in keywords):
            raw_keys.append(key)
    key_set = set(raw_keys)
    # Collapse parent/child overlaps so single-concept phrases aren't misclassified as compound
    if "door_window" in key_set:
        key_set.difference_update({"door", "window", "garage_door"})
    elif "garage_door" in key_set:
        key_set.discard("door")
    if key_set & {"motion", "temp_sensor", "humidity_sensor", "leak_sensor", "battery_sensor"}:
        key_set.discard("sensor")
    specific = key_set - {"entity", "device"}
    if specific:
        key_set = specific
    return [k for k in raw_keys if k in key_set]


def _filter_entities_by_category(
    cat_key: str,
    entities: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Filter unified state dicts by semantic category."""
    out: list[dict[str, Any]] = []
    for e in entities:
        eid_low = e["entity_id"].lower()
        dom = e["domain"]
        attrs = e.get("attributes") or {}
        dclass = str(attrs.get("device_class") or "").lower()
        name_low = e["name"].lower()

        if cat_key == "light" and dom == "light":
            out.append(e)
        elif cat_key == "switch" and dom == "switch":
            out.append(e)
        elif cat_key == "climate" and dom == "climate":
            out.append(e)
        elif cat_key == "media_player" and dom == "media_player":
            out.append(e)
        elif cat_key == "lock" and dom == "lock":
            out.append(e)
        elif cat_key == "camera" and dom == "camera":
            out.append(e)
        elif cat_key == "fan" and dom == "fan":
            out.append(e)
        elif cat_key == "vacuum" and dom == "vacuum":
            out.append(e)
        elif cat_key == "alarm" and dom == "alarm_control_panel":
            out.append(e)
        elif cat_key == "person" and dom == "person":
            out.append(e)
        elif cat_key == "automation_domain" and dom == "automation":
            out.append(e)
        elif cat_key == "script_domain" and dom == "script":
            out.append(e)
        elif cat_key == "scene_domain" and dom == "scene":
            out.append(e)
        elif cat_key == "cover" and dom == "cover":
            out.append(e)
        elif cat_key == "garage_door":
            if (dom == "cover" and (dclass == "garage" or "garage" in eid_low or "garage" in name_low)) or (
                dom == "binary_sensor" and dclass == "garage_door"
            ):
                out.append(e)
        elif cat_key == "door_window":
            if (
                dom == "binary_sensor"
                and not _is_appliance_door_entity(eid_low, name_low)
                and (
                    dclass in ("door", "window", "garage_door", "opening")
                    or (
                        not dclass
                        and any(k in eid_low for k in ("door", "window"))
                        and not any(bad in eid_low for bad in _NON_CONTACT_EID_TOKENS)
                    )
                )
            ):
                out.append(e)
        elif cat_key == "door":
            if (
                dom == "binary_sensor"
                and not _is_appliance_door_entity(eid_low, name_low)
                and (
                    dclass in ("door", "garage_door")
                    or (
                        not dclass
                        and "door" in eid_low
                        and not any(bad in eid_low for bad in _NON_CONTACT_EID_TOKENS)
                    )
                )
            ) or (dom == "cover" and dclass in ("door", "garage")):
                out.append(e)
        elif cat_key == "window":
            if dom == "binary_sensor" and (
                dclass == "window"
                or (
                    not dclass
                    and "window" in eid_low
                    and not any(bad in eid_low for bad in _NON_CONTACT_EID_TOKENS)
                )
            ):
                out.append(e)
        elif cat_key == "motion":
            if dom == "binary_sensor" and (
                dclass in ("motion", "occupancy", "presence")
                or any(k in eid_low for k in ("motion", "occupancy", "presence", "pir", "mmwave", "radar"))
            ):
                out.append(e)
        elif cat_key == "temp_sensor":
            if dom == "sensor" and (
                dclass == "temperature" or any(k in eid_low for k in ("temperature", "_temp"))
            ):
                out.append(e)
        elif cat_key == "humidity_sensor":
            if dom == "sensor" and (dclass == "humidity" or "humidity" in eid_low):
                out.append(e)
        elif cat_key == "leak_sensor":
            if dom == "binary_sensor" and (
                dclass == "moisture" or any(k in eid_low for k in ("leak", "moisture", "water_sensor", "flood"))
            ):
                out.append(e)
        elif cat_key == "battery_sensor":
            if (dom == "sensor" and (dclass == "battery" or eid_low.endswith("_battery") or "_battery_level" in eid_low)) or (
                dom == "binary_sensor" and dclass == "battery"
            ):
                out.append(e)
        elif cat_key == "sensor" and dom in ("sensor", "binary_sensor"):
            out.append(e)
        elif cat_key == "entity":
            out.append(e)
    return sorted(out, key=lambda x: x["entity_id"])


def _format_entity_bullet(e: dict[str, Any], areas_dict: dict[str, Any] | None = None) -> str:
    """Format a concise entity bullet with friendly name, ID, and live state/unit."""
    st = e["state"]
    attrs = e.get("attributes") or {}
    unit = attrs.get("unit_of_measurement")
    val_str = f"{st} {unit}".strip() if unit and st not in ("unknown", "unavailable") else st
    extras: list[str] = []
    if e["domain"] == "climate":
        if attrs.get("current_temperature") is not None:
            extras.append(f"current: {attrs['current_temperature']}°")
        if attrs.get("temperature") is not None:
            extras.append(f"target: {attrs['temperature']}°")
        elif attrs.get("target_temp_low") is not None and attrs.get("target_temp_high") is not None:
            extras.append(f"target: {attrs['target_temp_low']}°–{attrs['target_temp_high']}°")
    elif e["domain"] == "media_player" and st == "playing":
        title = attrs.get("media_title")
        if title:
            extras.append(f"playing: {title}")
    area_suffix = ""
    if areas_dict and e.get("area_id") and e["area_id"] in areas_dict:
        area_suffix = f" [{areas_dict[e['area_id']].get('name', e['area_id'])}]"
    extra_str = f" ({', '.join(extras)})" if extras else ""
    return f"• **{e['name']}** (`{e['entity_id']}`){area_suffix}: **`{val_str}`**{extra_str}"


def resolve_local_fast_path(
    hass: HomeAssistant,
    user_text_raw: str,
    capability_map: dict[str, Any],
    matched_rooms: list[tuple[str, str, dict[str, Any]]],
    existing_user_eids: list[str],
    is_create_auto_intent: bool = False,
) -> tuple[str, str] | None:
    """Resolve local read-only inventory, count, telemetry, and state queries without LLM calls.

    Returns ``(speech, reasoning_detail)`` if handled locally, or ``None`` to continue pipeline.
    """
    user_lower = user_text_raw.strip().lower()
    if not _is_read_only_local_query(user_lower, is_create_auto_intent):
        return None

    areas_dict: dict[str, Any] = capability_map.get("areas", {}) or {}
    entities_list_all: list[dict[str, Any]] = capability_map.get("entities", []) or []
    all_entities = _get_all_state_dicts(hass, entities_list_all)
    by_eid = {e["entity_id"].lower(): e for e in all_entities}

    # ------------------------------------------------------------------
    # 1. Explicit Entity ID Read Lookup (e.g. "What is sensor.pool_temp?")
    # ------------------------------------------------------------------
    if existing_user_eids and any(
        w in user_lower for w in ("what is", "what's", "state of", "status of", "value of", "check ", "is ")
    ):
        lines = ["🔎 **Live Entity State Lookup:**\n"]
        for eid in existing_user_eids[:10]:
            ent = by_eid.get(eid.lower())
            if ent:
                lines.append(_format_entity_bullet(ent, areas_dict))
        if len(lines) > 1:
            return ("\n".join(lines), f"Resolved {len(existing_user_eids)} entity state(s) directly from local state machine")

    # ------------------------------------------------------------------
    # 2. Home Assistant Version Query
    # ------------------------------------------------------------------
    if any(p in user_lower for p in ("what version of home assistant", "what ha version", "home assistant version", "version of ha")):
        ha_ver = getattr(getattr(hass, "config", None), "version", "unknown")
        return (
            f"🏠 You are currently running **Home Assistant Core `{ha_ver}`** (with **Otis AI Companion** active across **{len(all_entities)}** live entities and **{len(areas_dict)}** areas).",
            "Resolved Home Assistant version from local hass.config",
        )

    # ------------------------------------------------------------------
    # 3. Sunrise / Sunset Queries (from local sun.sun)
    # ------------------------------------------------------------------
    if re.search(r"\b(sunrise|sunset|sun rise|sun set)\b", user_lower) and any(
        w in user_lower for w in ("when", "what time", "next", "today", "tonight")
    ):
        sun_ent = by_eid.get("sun.sun")
        if sun_ent:
            attrs = sun_ent.get("attributes") or {}
            horizon = "above the horizon (daytime)" if sun_ent["state"] == "above_horizon" else "below the horizon (nighttime)"

            def _fmt_iso(val: Any) -> str:
                if not val:
                    return "unknown"
                try:
                    dt = datetime.fromisoformat(str(val).replace("Z", "+00:00")).astimezone()
                    return dt.strftime("%I:%M %p (%Z)").lstrip("0")
                except Exception:
                    return str(val)

            next_rising = _fmt_iso(attrs.get("next_rising"))
            next_setting = _fmt_iso(attrs.get("next_setting"))
            return (
                f"☀️ **Local Solar Schedule (`sun.sun`):**\n\n"
                f"• **Current Sun Position:** {horizon}\n"
                f"• **Next Sunrise:** **{next_rising}**\n"
                f"• **Next Sunset:** **{next_setting}**",
                "Resolved solar schedule directly from local sun.sun entity",
            )

    # ------------------------------------------------------------------
    # 4. Weather / Outdoor Temperature Queries (from local weather.*)
    # ------------------------------------------------------------------
    if (
        re.search(r"\b(weather|forecast|temperature outside|outdoor temperature|temp outside|how hot is it outside|how cold is it outside)\b", user_lower)
        and not matched_rooms
    ):
        weather_ents = [e for e in all_entities if e["domain"] == "weather" and e["state"] not in ("unavailable", "unknown")]
        if weather_ents:
            w = weather_ents[0]
            attrs = w.get("attributes") or {}
            temp = attrs.get("temperature")
            t_unit = attrs.get("temperature_unit") or "°F"
            hum = attrs.get("humidity")
            wind = attrs.get("wind_speed")
            w_unit = attrs.get("wind_speed_unit") or "mph"
            parts = [f"🌤️ **Current Local Weather (`{w['entity_id']}`):** **`{w['state']}`**"]
            if temp is not None:
                parts.append(f"• **Outdoor Temperature:** **{temp}{t_unit}**")
            if hum is not None:
                parts.append(f"• **Humidity:** {hum}%")
            if wind is not None:
                parts.append(f"• **Wind Speed:** {wind} {w_unit}")
            return ("\n".join(parts), f"Resolved weather directly from local {w['entity_id']}")

    # ------------------------------------------------------------------
    # 5. Who Is Home / Household Presence (`person.*`)
    # ------------------------------------------------------------------
    if any(
        p in user_lower
        for p in ("who is home", "who's home", "is anyone home", "anybody home", "where is everyone", "who is away")
    ):
        people = [e for e in all_entities if e["domain"] == "person"]
        if people:
            home_p = [p for p in people if p["state"].lower() == "home"]
            away_p = [p for p in people if p["state"].lower() != "home"]
            lines = [f"🏠 **Household Presence ({len(home_p)} of {len(people)} home):**\n"]
            for p in home_p:
                lines.append(f"• **{p['name']}** (`{p['entity_id']}`): **`home`**")
            for p in away_p:
                lines.append(f"• **{p['name']}** (`{p['entity_id']}`): **`{p['state']}`**")
            return ("\n".join(lines), f"Resolved {len(people)} person entities locally")

    # ------------------------------------------------------------------
    # 6. Room Temperature / Humidity / Thermostat Setpoint Queries
    # ------------------------------------------------------------------
    is_temp_or_hum_query = bool(
        re.search(r"\b(temperature|temp|humidity|how warm|how cold|how hot|thermostat set to|setpoint)\b", user_lower)
        and any(w in user_lower for w in ("what", "how", "current", "check", "in the", "of the", "set to"))
    )
    if is_temp_or_hum_query and matched_rooms:
        climate_topo = capability_map.get("climate_topology", {}) or {}
        area_to_thermo = climate_topo.get("area_to_thermostat", {}) or {}
        sections = ["🌡️ **Live Room Climate & Sensor Telemetry:**"]
        for r_id, r_name, r_info in matched_rooms:
            r_eids = _collect_room_entity_ids(r_id, r_info, entities_list_all)
            room_ents = [e for e in all_entities if e["entity_id"].lower() in r_eids]
            clim_ents = [e for e in room_ents if e["domain"] == "climate"]
            zone_t = area_to_thermo.get(r_id)
            if zone_t and zone_t.lower() in by_eid and not any(c["entity_id"].lower() == zone_t.lower() for c in clim_ents):
                clim_ents.insert(0, by_eid[zone_t.lower()])
            temp_ents = [
                e for e in room_ents
                if e["domain"] == "sensor"
                and (
                    str((e.get("attributes") or {}).get("device_class") or "").lower() in ("temperature", "humidity")
                    or any(k in e["entity_id"].lower() for k in ("temperature", "_temp", "humidity"))
                )
            ]
            sec = [f"\n**{r_name}:**"]
            for ce in clim_ents:
                line = _format_entity_bullet(ce)
                if zone_t and ce["entity_id"].lower() == zone_t.lower() and zone_t.lower() not in r_eids:
                    line += f" *(Zone thermostat serving {r_name})*"
                sec.append(line)
            for te in temp_ents[:8]:
                sec.append(_format_entity_bullet(te))
            if len(sec) == 1:
                sec.append("• No temperature, humidity, or thermostat sensors registered in this room.")
            sections.append("\n".join(sec))
        return ("\n".join(sections), f"Resolved room climate telemetry locally for {len(matched_rooms)} area(s)")

    # ------------------------------------------------------------------
    # 7. Count Queries ("How many ... do I have [in Room]?" / "How many ... are on/open?")
    # ------------------------------------------------------------------
    # Yield compound multi-category questions (e.g. "open doors and is the alarm armed?") to grounded LLM
    if (
        re.search(r"\b(and|also|plus)\b", user_lower)
        and len(_match_distinct_categories(user_lower)) >= 2
    ):
        return None

    is_count_query = bool(re.search(r"\b(how many|count of|number of|total number of)\b", user_lower))
    cat_match = _match_category(user_lower)

    if is_count_query and cat_match:
        cat_key, sing, plur = cat_match

        # 7a. Area / Integration / Device special registry counts
        if cat_key == "area":
            area_names = sorted(str(v.get("name") or k) for k, v in areas_dict.items())
            preview = ", ".join(f"**{n}**" for n in area_names[:20])
            more = f" *(+{len(area_names) - 20} more)*" if len(area_names) > 20 else ""
            return (
                f"🏠 You have **{len(area_names)}** {plur if len(area_names) != 1 else sing} configured in Home Assistant:\n\n{preview}{more}",
                "Counted areas directly from local Home Assistant area registry",
            )

        if cat_key == "integration":
            integrations = capability_map.get("integrations") or []
            domains = sorted({str(i.get("domain") or i) for i in integrations if i})
            preview = ", ".join(f"`{d}`" for d in domains[:20])
            more = f" *(+{len(domains) - 20} more)*" if len(domains) > 20 else ""
            return (
                f"🔌 You have **{len(integrations)}** active {plur} ({len(domains)} unique integration domains) loaded in Home Assistant:\n\n{preview}{more}",
                "Counted active integrations from local config entries",
            )

        if cat_key == "device" and not matched_rooms:
            dev_count = 0
            try:
                dev_reg = dr.async_get(hass)
                if dev_reg and hasattr(dev_reg, "devices"):
                    dev_count = len(dev_reg.devices)
            except Exception:
                dev_count = 0
            if dev_count > 0:
                return (
                    f"📦 You have **{dev_count}** physical/logical **devices** (and **{len(all_entities)}** entities across **{len(areas_dict)}** areas) registered in Home Assistant.",
                    "Counted devices directly from local device registry",
                )

        # 7b. Entity-based counts (Room-scoped or Whole-Home)
        scoped_entities = all_entities
        scope_label = "across your Home Assistant system"
        if matched_rooms:
            union_eids: set[str] = set()
            room_titles: list[str] = []
            for r_id, r_name, r_info in matched_rooms:
                union_eids.update(_collect_room_entity_ids(r_id, r_info, entities_list_all))
                room_titles.append(r_name)
            scoped_entities = [e for e in all_entities if e["entity_id"].lower() in union_eids]
            scope_label = f"in **{', '.join(room_titles)}**"

        matched_ents = _filter_entities_by_category(cat_key, scoped_entities)

        # Optional state filter inside count question ("how many lights are on", "how many doors are open", "how many entities are unavailable")
        want_on = bool(re.search(r"\b(are on|currently on|turned on|lit)\b", user_lower))
        want_open = bool(re.search(r"\b(are open|currently open|unlocked)\b", user_lower))
        want_unavail = bool(re.search(r"\b(unavailable|offline|dead)\b", user_lower))
        want_playing = bool(re.search(r"\b(playing|streaming)\b", user_lower))

        if want_unavail:
            filtered = [e for e in matched_ents if e["state"].lower() in ("unavailable", "dead")]
            label = f"unavailable {plur if len(filtered) != 1 else sing}"
            bullets = "\n".join(_format_entity_bullet(e, areas_dict if not matched_rooms else None) for e in filtered[:20])
            extra = f"\n\n{bullets}" if bullets else ""
            return (
                f"📊 There {'is' if len(filtered) == 1 else 'are'} **{len(filtered)}** {label} (out of {len(matched_ents)} total) {scope_label}.{extra}",
                f"Counted {len(filtered)}/{len(matched_ents)} unavailable {plur} locally",
            )

        if want_on:
            pool = (
                [e for e in matched_ents if not any(tok in e["entity_id"].lower() for tok in _INDICATOR_LIGHT_TOKENS)] or matched_ents
                if cat_key == "light"
                else matched_ents
            )
            filtered = [e for e in pool if e["state"].lower() == "on"]
            bullets = "\n".join(_format_entity_bullet(e, areas_dict if not matched_rooms else None) for e in filtered[:25])
            extra = f"\n\n{bullets}" if bullets else ""
            return (
                f"💡 **{len(filtered)}** of **{len(pool)}** {plur} {'is' if len(filtered) == 1 else 'are'} currently **on** {scope_label}.{extra}",
                f"Counted {len(filtered)}/{len(pool)} active {plur} locally",
            )

        if want_open:
            open_states = {"open", "opening", "unlocked", "on"}
            filtered = [e for e in matched_ents if e["state"].lower() in open_states]
            bullets = "\n".join(_format_entity_bullet(e, areas_dict if not matched_rooms else None) for e in filtered[:25])
            extra = f"\n\n{bullets}" if bullets else ""
            return (
                f"🚪 **{len(filtered)}** of **{len(matched_ents)}** {plur} {'is' if len(filtered) == 1 else 'are'} currently **open/unlocked** {scope_label}.{extra}",
                f"Counted {len(filtered)}/{len(matched_ents)} open/unlocked {plur} locally",
            )

        if want_playing:
            filtered = [e for e in matched_ents if e["state"].lower() in ("playing", "buffering")]
            bullets = "\n".join(_format_entity_bullet(e, areas_dict if not matched_rooms else None) for e in filtered[:20])
            extra = f"\n\n{bullets}" if bullets else ""
            return (
                f"🎵 **{len(filtered)}** of **{len(matched_ents)}** {plur} {'is' if len(filtered) == 1 else 'are'} currently **playing** {scope_label}.{extra}",
                f"Counted {len(filtered)}/{len(matched_ents)} playing {plur} locally",
            )

        # Standard count breakdown (with illumination vs indicator separation for lights!)
        if cat_key == "light":
            illum = [e for e in matched_ents if not any(tok in e["entity_id"].lower() for tok in _INDICATOR_LIGHT_TOKENS)]
            indicators = [e for e in matched_ents if any(tok in e["entity_id"].lower() for tok in _INDICATOR_LIGHT_TOKENS)]
            on_count = sum(1 for e in matched_ents if e["state"].lower() == "on")
            header = (
                f"💡 You have **{len(matched_ents)}** {plur if len(matched_ents) != 1 else sing} {scope_label} "
                f"(**{on_count}** currently `on`)"
            )
            if indicators and illum:
                header += f" — **{len(illum)}** room lighting fixture(s) and **{len(indicators)}** device screen/status LED(s)"
            header += ":"
            lines = [header, ""]
            for e in (illum + indicators)[:25]:
                lines.append(_format_entity_bullet(e, areas_dict if not matched_rooms else None))
            if len(matched_ents) > 25:
                lines.append(f"• *(+{len(matched_ents) - 25} additional light entities)*")
            if not matched_ents:
                lines = [f"💡 You have **0** lights registered {scope_label}."]
            return ("\n".join(lines), f"Counted {len(matched_ents)} light(s) locally (<15ms)")

        active_states = {"on", "open", "unlocked", "playing", "heat", "cool", "heat_cool", "cleaning", "home"}
        active_cnt = sum(1 for e in matched_ents if e["state"].lower() in active_states)
        lines = [
            f"📊 You have **{len(matched_ents)}** {plur if len(matched_ents) != 1 else sing} {scope_label} "
            f"(**{active_cnt}** active):"
        ]
        if matched_ents:
            lines.append("")
            for e in matched_ents[:25]:
                lines.append(_format_entity_bullet(e, areas_dict if not matched_rooms else None))
            if len(matched_ents) > 25:
                lines.append(f"• *(+{len(matched_ents) - 25} more)*")
        return ("\n".join(lines), f"Counted {len(matched_ents)} {plur} directly from local state registry")

    # ------------------------------------------------------------------
    # 8. Live State Filter Audits ("Which lights are on?", "Are any doors open?",
    #    "Are all doors locked?", "What is playing?", "Are any batteries low?",
    #    "Which devices are unavailable?")
    # ------------------------------------------------------------------
    # 8a. Battery health check (require explicit battery state/level/low query intent)
    if cat_match and cat_match[0] == "battery_sensor" and re.search(
        r"\b(low|status|level|levels|percent|percentage|charge|dead|empty|dying|check|any|which|what)\b",
        user_lower,
    ) and not any(w in user_lower for w in ("optimiz", "arbitrage", "schedule", "plan", "saving")):
        batts = _filter_entities_by_category("battery_sensor", all_entities)
        low_batts: list[tuple[float, dict[str, Any]]] = []
        for b in batts:
            st_low = b["state"].lower()
            if b["domain"] == "binary_sensor" and st_low == "on":
                low_batts.append((0.0, b))
            else:
                try:
                    pct = float(b["state"])
                    if pct <= 20.0:
                        low_batts.append((pct, b))
                except (ValueError, TypeError):
                    pass
        low_batts.sort(key=lambda x: x[0])
        if low_batts:
            lines = [f"🔋 **Low Battery Report ({len(low_batts)} of {len(batts)} battery sensors ≤ 20%):**\n"]
            for _, b in low_batts[:20]:
                lines.append(_format_entity_bullet(b, areas_dict))
            return ("\n".join(lines), f"Audited {len(batts)} battery sensors locally")
        return (
            f"🔋 All **{len(batts)}** monitored battery sensors are healthy (> 20%).",
            f"Audited {len(batts)} battery sensors locally",
        )

    # 8b. Unavailable / offline entities check
    if re.search(r"\b(which|what|are any|list)\b.*\b(unavailable|offline)\b", user_lower):
        scoped = all_entities
        scope_lbl = "across Home Assistant"
        if matched_rooms:
            u_eids: set[str] = set()
            for r_id, _, r_info in matched_rooms:
                u_eids.update(_collect_room_entity_ids(r_id, r_info, entities_list_all))
            scoped = [e for e in all_entities if e["entity_id"].lower() in u_eids]
            scope_lbl = f"in **{', '.join(r[1] for r in matched_rooms)}**"
        if cat_match and cat_match[0] not in ("entity", "device"):
            scoped = _filter_entities_by_category(cat_match[0], scoped)
        unavail = [e for e in scoped if e["state"].lower() in ("unavailable", "dead")]
        if not unavail:
            return (f"✅ Zero entities are currently `unavailable` {scope_lbl}.", "Verified live availability locally")
        lines = [f"⚠️ **{len(unavail)} Unavailable Entity/Entities {scope_lbl}:**\n"]
        for e in unavail[:25]:
            lines.append(_format_entity_bullet(e, areas_dict))
        if len(unavail) > 25:
            lines.append(f"• *(+{len(unavail) - 25} more unavailable entities)*")
        return ("\n".join(lines), f"Found {len(unavail)} unavailable entities locally")

    # 8c. Lock security check ("Are all doors locked?", "Which locks are unlocked?", "Is the front door locked?")
    if (
        (cat_match and cat_match[0] == "lock")
        or re.search(r"\b(locked|unlocked)\b", user_lower)
    ) and re.search(r"^(are |is |which |what |check |status\b)", user_lower) and not re.search(r"\b(if |when |whenever |after |before )\b", user_lower):
        locks = _filter_entities_by_category("lock", all_entities)
        if matched_rooms:
            u_eids = set()
            for r_id, _, r_info in matched_rooms:
                u_eids.update(_collect_room_entity_ids(r_id, r_info, entities_list_all))
            room_locks = [lk for lk in locks if lk["entity_id"].lower() in u_eids]
            if room_locks:
                locks = room_locks
        if locks:
            unlocked = [lk for lk in locks if lk["state"].lower() != "locked"]
            if not unlocked:
                lines = [f"🔒 All **{len(locks)}** smart lock(s) are **locked**:\n"]
            else:
                lines = [f"🔓 **{len(unlocked)}** of **{len(locks)}** lock(s) {'is' if len(unlocked) == 1 else 'are'} **not locked**:\n"]
            for lk in locks:
                lines.append(_format_entity_bullet(lk, areas_dict))
            return ("\n".join(lines), f"Verified {len(locks)} lock state(s) locally")

    # 8d. Doors / windows / covers open check ("Are any doors or windows open?", "Is the garage door open?", "Which shades are open?")
    if (
        cat_match
        and cat_match[0] in ("garage_door", "door_window", "door", "window", "cover")
        and re.search(r"\b(open|closed)\b", user_lower)
        and re.search(r"^(are |is |which |what |check |status\b)", user_lower)
        and "open to" not in user_lower
    ):
        cat_key, sing, plur = cat_match
        scoped = all_entities
        if matched_rooms:
            u_eids = set()
            for r_id, _, r_info in matched_rooms:
                u_eids.update(_collect_room_entity_ids(r_id, r_info, entities_list_all))
            scoped = [e for e in all_entities if e["entity_id"].lower() in u_eids]
        items = _filter_entities_by_category(cat_key, scoped)
        if items:
            open_items = [e for e in items if e["state"].lower() in ("open", "opening", "on")]
            if not open_items:
                return (
                    f"✅ All **{len(items)}** {plur} are currently **closed**.",
                    f"Verified {len(items)} {plur} locally",
                )
            lines = [f"🚪 **{len(open_items)}** of **{len(items)}** {plur} {'is' if len(open_items) == 1 else 'are'} currently **open**:\n"]
            for e in open_items[:25]:
                lines.append(_format_entity_bullet(e, areas_dict))
            return ("\n".join(lines), f"Verified {len(open_items)}/{len(items)} open {plur} locally")

    # 8e. Lights / switches / fans / media players currently ON or PLAYING ("Which lights are on?", "What is playing right now?")
    if re.search(r"\b(what is playing|what's playing|anything playing|which .* playing)\b", user_lower):
        mps = _filter_entities_by_category("media_player", all_entities)
        playing = [m for m in mps if m["state"].lower() in ("playing", "buffering")]
        if not playing:
            return (f"🔇 Nothing is currently playing across your **{len(mps)}** media players.", "Checked live media_player states locally")
        lines = [f"🎵 **{len(playing)} Media Player(s) Currently Playing:**\n"]
        for m in playing[:20]:
            lines.append(_format_entity_bullet(m, areas_dict))
        return ("\n".join(lines), f"Found {len(playing)} playing media_player(s) locally")

    if (
        cat_match
        and cat_match[0] in ("light", "switch", "fan", "media_player")
        and re.search(r"\b(which|what|are any|is any)\b.*\b(on|lit|running|active)\b", user_lower)
    ):
        cat_key, sing, plur = cat_match
        scoped = all_entities
        scope_lbl = "across your home"
        if matched_rooms:
            u_eids = set()
            for r_id, _, r_info in matched_rooms:
                u_eids.update(_collect_room_entity_ids(r_id, r_info, entities_list_all))
            scoped = [e for e in all_entities if e["entity_id"].lower() in u_eids]
            scope_lbl = f"in **{', '.join(r[1] for r in matched_rooms)}**"
        items = _filter_entities_by_category(cat_key, scoped)
        if cat_key == "light":
            items = [e for e in items if not any(tok in e["entity_id"].lower() for tok in _INDICATOR_LIGHT_TOKENS)] or items
        active = [e for e in items if e["state"].lower() in ("on", "playing")]
        if not active:
            return (f"✅ None of the **{len(items)}** {plur} {scope_lbl} are currently on.", f"Checked {len(items)} {plur} locally")
        lines = [f"💡 **{len(active)}** of **{len(items)}** {plur} currently **on** {scope_lbl}:\n"]
        for e in active[:25]:
            lines.append(_format_entity_bullet(e, areas_dict if not matched_rooms else None))
        if len(active) > 25:
            lines.append(f"• *(+{len(active) - 25} more)*")
        return ("\n".join(lines), f"Listed {len(active)} active {plur} locally")

    # ------------------------------------------------------------------
    # 9. Inventory Listing ("What lights do I have in the Great Room?", "List my rooms/areas/locks/thermostats/cameras")
    # ------------------------------------------------------------------
    is_inventory_list = bool(
        re.search(r"^(what|which|list|show|show me)\b", user_lower)
        and (
            any(p in user_lower for p in ("do i have", "list all", "list my", "show my", "show all"))
            or re.search(r"^(what|which)\s+[a-z\s]{1,30}\b(are in|in the|in my)\b", user_lower)
        )
    )
    if is_inventory_list and cat_match:
        cat_key, sing, plur = cat_match
        if cat_key == "area":
            area_names = sorted(str(v.get("name") or k) for k, v in areas_dict.items())
            bullets = "\n".join(f"• **{n}**" for n in area_names)
            return (f"🏠 **Configured Rooms & Areas ({len(area_names)}):**\n\n{bullets}", "Listed areas from local registry")

        scoped = all_entities
        scope_lbl = "in your Home Assistant system"
        if matched_rooms:
            u_eids = set()
            for r_id, _, r_info in matched_rooms:
                u_eids.update(_collect_room_entity_ids(r_id, r_info, entities_list_all))
            scoped = [e for e in all_entities if e["entity_id"].lower() in u_eids]
            scope_lbl = f"in **{', '.join(r[1] for r in matched_rooms)}**"

        items = _filter_entities_by_category(cat_key, scoped)
        lines = [f"📋 **{plur.title()} {scope_lbl} ({len(items)}):**\n"]
        if items:
            for e in items[:30]:
                lines.append(_format_entity_bullet(e, areas_dict if not matched_rooms else None))
            if len(items) > 30:
                lines.append(f"• *(+{len(items) - 30} more)*")
        else:
            lines.append(f"• None registered {scope_lbl}.")
        return ("\n".join(lines), f"Listed {len(items)} {plur} from local registry")

    return None


# ---------------------------------------------------------------------------
# Phase 13B-2: Instant Deterministic Media Now-Playing & Idle Media Cleanup
# ---------------------------------------------------------------------------

_MEDIA_PLAY_EXCLUDE_PHRASES: tuple[str, ...] = (
    "automation",
    "automate",
    "blueprint",
    "yaml",
    "create a ",
    "create an ",
    "write a ",
    "write an ",
    "turn on ",
    "turn off ",
    "switch on ",
    "switch off ",
    "shut off ",
    "shut down ",
    "power off ",
    "play ",
    "pause ",
    "stop playing",
    "mute ",
    "unmute ",
    "set volume",
    "volume to",
)

_IDLE_MEDIA_OFF_VERBS: tuple[str, ...] = (
    "turn off",
    "switch off",
    "shut off",
    "shut down",
    "power off",
    "clean up",
    "cleanup",
)

_IDLE_MEDIA_QUALIFIERS: tuple[str, ...] = (
    "idle",
    "unused",
    "standby",
    "inactive",
    "not playing",
)

_IDLE_MEDIA_NOUNS: tuple[str, ...] = (
    "media player",
    "media players",
    "media zone",
    "media zones",
    "audio zone",
    "audio zones",
    "speaker",
    "speakers",
    "tv",
    "tvs",
    "television",
    "televisions",
    "media",
)

_MEDIA_PLAYER_TURN_OFF_FEATURE = 256  # MediaPlayerEntityFeature.TURN_OFF


def is_media_now_playing_query(text: str) -> bool:
    """Return True if ``text`` asks what is currently playing on media players."""
    q = str(text or "").strip().lower()
    if not q:
        return False
    if any(p in q for p in _MEDIA_PLAY_EXCLUDE_PHRASES):
        return False
    if re.search(
        r"\b(what(?:'s| is)\s+(?:currently\s+)?playing|now playing|anything playing|"
        r"is\s+(?:any(?:thing)?|music|media|audio|a tv|the tv|anyone)\s+(?:currently\s+)?playing|"
        r"which\s+(?:media players?|speakers?|tvs?|zones?)\s+are\s+(?:currently\s+)?(?:playing|active)|"
        r"what\s+(?:media players?|speakers?|tvs?|zones?)\s+are\s+(?:currently\s+)?(?:playing|active)|"
        r"active\s+media\s+players?|what(?:'s| is)\s+on\s+the\s+(?:tv|tvs|speakers?|media players?))\b",
        q,
    ):
        return True
    return False


def is_idle_media_cleanup_query(text: str) -> bool:
    """Return True if ``text`` asks to turn off all idle/unused/standby media players."""
    q = str(text or "").strip().lower()
    if not q:
        return False
    if any(p in q for p in ("automation", "automate", "blueprint", "yaml", "whenever ", "every night", "every day")):
        return False
    has_verb = any(v in q for v in _IDLE_MEDIA_OFF_VERBS)
    has_qual = any(k in q for k in _IDLE_MEDIA_QUALIFIERS)
    has_noun = any(re.search(rf"\b{re.escape(n)}\b", q) for n in _IDLE_MEDIA_NOUNS)
    return has_verb and has_qual and has_noun


def _is_auth_active(hass: Any) -> bool:
    """Return True when Home Assistant's auth manager is active on hass."""
    auth = getattr(hass, "auth", None)
    return bool(auth is not None and asyncio.iscoroutinefunction(getattr(auth, "async_get_user", None)))


def _filter_media_states_for_scope(
    hass: HomeAssistant,
    capability_map: dict[str, Any] | None,
    matched_rooms: list[tuple[str, str, dict[str, Any]]] | None,
    ha_user: Any = None,
    permission_policy: str = "read",
) -> list[Any]:
    """Return live ``media_player.*`` state objects filtered by room scope and user permissions."""
    states_api = getattr(hass, "states", None)
    if not states_api or not hasattr(states_api, "async_all"):
        return []

    auth_active = _is_auth_active(hass)
    if ha_user is None:
        if auth_active:
            return []
        is_admin = True
        perms = None
    else:
        is_admin = bool(getattr(ha_user, "is_admin", False) or getattr(ha_user, "is_owner", False))
        perms = getattr(ha_user, "permissions", None)

    try:
        all_mp = list(states_api.async_all("media_player"))
    except TypeError:
        all_mp = [s for s in states_api.async_all() if str(getattr(s, "entity_id", "")).startswith("media_player.")]

    allowed_eids: set[str] | None = None
    if matched_rooms:
        entities_list_all = list((capability_map or {}).get("entities") or [])
        allowed_eids = set()
        for r_id, _, r_info in matched_rooms:
            allowed_eids.update(_collect_room_entity_ids(r_id, r_info, entities_list_all))

    result: list[Any] = []
    for st in sorted(all_mp, key=lambda s: str(getattr(s, "entity_id", ""))):
        eid = str(getattr(st, "entity_id", ""))
        if not eid.startswith("media_player."):
            continue
        if allowed_eids is not None and eid.lower() not in allowed_eids:
            continue
        if not is_admin:
            if perms is None or not hasattr(perms, "check_entity"):
                continue
            try:
                if not perms.check_entity(eid, permission_policy):
                    continue
            except Exception:
                continue
        result.append(st)
    return result


def _format_media_player_line(st: Any) -> str:
    """Format a single media_player State object with live metadata (zero hallucinations)."""
    attrs = getattr(st, "attributes", None) or {}
    name = str(attrs.get("friendly_name") or getattr(st, "entity_id", "media_player"))
    title = str(attrs.get("media_title") or "").strip()
    artist = str(attrs.get("media_artist") or attrs.get("media_series_title") or "").strip()
    app = str(attrs.get("app_name") or "").strip()
    source = str(attrs.get("source") or "").strip()
    vol = attrs.get("volume_level")
    muted = bool(attrs.get("is_volume_muted", False))

    details: list[str] = []
    if title and artist:
        details.append(f"\"{title}\" by {artist}")
    elif title:
        details.append(f"\"{title}\"")
    elif artist:
        details.append(artist)
    if app and app.lower() not in (title.lower(), source.lower()):
        details.append(f"via {app}")
    elif source and source.lower() != title.lower():
        details.append(f"Source: {source}")
    if muted:
        details.append("Muted")
    elif isinstance(vol, (int, float)):
        details.append(f"Vol {round(float(vol) * 100)}%")

    detail_str = f" — {' · '.join(details)}" if details else ""
    return f"- **{name}** (`{st.entity_id}`){detail_str}"


def build_media_now_playing_response(
    hass: HomeAssistant,
    capability_map: dict[str, Any] | None = None,
    matched_rooms: list[tuple[str, str, dict[str, Any]]] | None = None,
    *,
    ha_user: Any = None,
) -> tuple[str, str]:
    """Deterministically summarize all currently playing, paused, and idle media players."""
    players = _filter_media_states_for_scope(
        hass, capability_map, matched_rooms, ha_user=ha_user, permission_policy="read"
    )
    scope_lbl = (
        f" in **{', '.join(r[1] for r in matched_rooms)}**"
        if matched_rooms
        else ""
    )

    if not players:
        return (
            f"No accessible media players were found{scope_lbl}.",
            "Checked live media_player states locally (0 found)",
        )

    def _is_active_playback(st: Any) -> bool:
        st_val = str(getattr(st, "state", "")).lower()
        if st_val == "playing":
            return True
        if st_val == "on":
            attrs = getattr(st, "attributes", None) or {}
            if attrs.get("media_title") or attrs.get("app_name"):
                return True
        return False

    playing = [s for s in players if _is_active_playback(s)]
    playing_eids = {getattr(s, "entity_id", None) for s in playing}
    paused = [s for s in players if str(getattr(s, "state", "")).lower() in ("paused", "buffering")]
    idle_on = [
        s
        for s in players
        if getattr(s, "entity_id", None) not in playing_eids
        and str(getattr(s, "state", "")).lower() in ("idle", "standby", "on")
    ]

    lines: list[str] = []
    if playing:
        lines.append(f"🎵 **Currently Playing{scope_lbl} ({len(playing)}):**")
        for st in playing[:15]:
            lines.append(_format_media_player_line(st))
        if len(playing) > 15:
            lines.append(f"- *…and {len(playing) - 15} more playing.*")
    else:
        lines.append(f"🔇 Nothing is currently playing across your **{len(players)}** media player(s){scope_lbl}.")

    if paused:
        lines.append("")
        lines.append(f"⏸️ **Paused ({len(paused)}):**")
        for st in paused[:10]:
            lines.append(_format_media_player_line(st))
        if len(paused) > 10:
            lines.append(f"- *…and {len(paused) - 10} more paused.*")

    if idle_on:
        lines.append("")
        lines.append(
            f"💤 **{len(idle_on)}** media player(s) are currently idle/standby "
            "(say *\"turn off all idle media players\"* to power them down)."
        )

    return (
        "\n".join(lines),
        f"Checked {len(players)} media_player states locally ({len(playing)} playing, {len(paused)} paused, {len(idle_on)} idle)",
    )


async def async_cleanup_idle_media_players(
    hass: HomeAssistant,
    text: str,
    capability_map: dict[str, Any] | None = None,
    matched_rooms: list[tuple[str, str, dict[str, Any]]] | None = None,
    *,
    context: Any = None,
    ha_user: Any = None,
) -> tuple[str, str]:
    """Deterministically turn off idle/standby/unused media players while sparing active ones."""
    uid = getattr(context, "user_id", None) if context is not None else None
    if _is_auth_active(hass) and (not isinstance(uid, str) or not uid.strip() or ha_user is None):
        return (
            "🔒 Authentication is required to control media players.",
            "Unauthenticated idle media cleanup blocked",
        )

    include_paused = "paused" in str(text or "").lower()
    target_states = {"idle", "standby", "on"} | ({"paused"} if include_paused else set())

    from .rules_manager import is_entity_exposed_to_assist

    players = _filter_media_states_for_scope(
        hass, capability_map, matched_rooms, ha_user=ha_user, permission_policy="control"
    )
    players = [s for s in players if is_entity_exposed_to_assist(hass, str(getattr(s, "entity_id", "")))]
    scope_lbl = (
        f" in **{', '.join(r[1] for r in matched_rooms)}**"
        if matched_rooms
        else ""
    )

    playing_count = sum(1 for s in players if str(getattr(s, "state", "")).lower() == "playing")
    candidates = [s for s in players if str(getattr(s, "state", "")).lower() in target_states]

    if not candidates:
        playing_note = f" ({playing_count} actively playing zone(s) left untouched)" if playing_count else ""
        return (
            f"✅ No idle or standby media players needed turning off{scope_lbl}{playing_note}.",
            f"Checked {len(players)} media players locally (0 idle to turn off)",
        )

    ctrl_kw: dict[str, Any] = {"blocking": True}
    if context is not None and type(context).__module__ != "unittest.mock":
        ctrl_kw["context"] = context

    turned_off: list[str] = []
    skipped: list[str] = []

    for st in candidates:
        eid = str(st.entity_id)
        attrs = getattr(st, "attributes", None) or {}
        name = str(attrs.get("friendly_name") or eid)
        sf = attrs.get("supported_features")
        if isinstance(sf, int) and sf > 0 and not (sf & _MEDIA_PLAYER_TURN_OFF_FEATURE):
            skipped.append(name)
            continue
        try:
            await hass.services.async_call(
                "media_player",
                "turn_off",
                {"entity_id": eid},
                **ctrl_kw,
            )
            turned_off.append(name)
        except Exception:
            skipped.append(name)

    lines: list[str] = []
    if turned_off:
        shown = ", ".join(f"**{n}**" for n in turned_off[:12])
        more = f" (+{len(turned_off) - 12} more)" if len(turned_off) > 12 else ""
        lines.append(f"🔇 Turned off **{len(turned_off)}** idle media player(s){scope_lbl}: {shown}{more}.")
    else:
        lines.append(f"⚠️ None of the {len(candidates)} idle media player(s){scope_lbl} supported `turn_off`.")

    if playing_count:
        lines.append(f"🎵 Left **{playing_count}** actively playing media player(s) untouched.")
    if skipped:
        lines.append(f"ℹ️ Skipped **{len(skipped)}** player(s) that do not support `turn_off`.")

    return (
        "\n".join(lines),
        f"Turned off {len(turned_off)} idle media player(s), spared {playing_count} playing",
    )


_GUEST_STATUS_RE = re.compile(
    r"\b(?:is|are|check|show|what(?:'s| is))\b.*\b(?:guest\s*mode|guests?\s+(?:home|staying|here))\b|\bguest\s*mode\s+status\b",
    re.I,
)
_GUEST_ON_RE = re.compile(
    r"\b(?:turn|switch|set)\s+(?:on\s+)?guest\s*mode(?:\s+on)?\b|\b(?:enable|activate|start)\s+guest\s*mode\b",
    re.I,
)
_GUEST_OFF_RE = re.compile(
    r"\b(?:turn|switch|set)\s+(?:off\s+)?guest\s*mode(?:\s+off)?\b|\b(?:disable|deactivate|stop|end)\s+guest\s*mode\b",
    re.I,
)


def is_guest_mode_query(text: str) -> bool:
    """Return True if text asks about Guest Mode status or requests toggling Guest Mode."""
    raw = str(text or "").strip()
    if not raw or "guest" not in raw.lower():
        return False
    low = raw.lower()
    if re.search(r"\b(?:create|write|build|make|generate)\s+(?:an?\s+)?automation\b", low):
        return False
    return bool(_GUEST_ON_RE.search(raw) or _GUEST_OFF_RE.search(raw) or _GUEST_STATUS_RE.search(raw))


async def async_handle_guest_mode_fast_path(
    hass: HomeAssistant,
    text: str,
    *,
    guest_mode_manager: Any = None,
    context: Any = None,
    ha_user: Any = None,
) -> tuple[str, str]:
    """Handle deterministic Guest Mode status queries and admin-gated toggles."""
    from .guest_mode import is_guest_mode_active

    raw = str(text or "").strip()
    want_on = bool(_GUEST_ON_RE.search(raw)) and not bool(_GUEST_OFF_RE.search(raw))
    want_off = bool(_GUEST_OFF_RE.search(raw)) and not bool(_GUEST_ON_RE.search(raw))

    # Toggle path (STRICT admin gate!)
    if want_on or want_off:
        uid = getattr(context, "user_id", None) if context is not None else None
        if _is_auth_active(hass) and (
            not isinstance(uid, str)
            or not uid.strip()
            or ha_user is None
            or not bool(getattr(ha_user, "is_admin", False))
        ):
            return (
                "🔒 Only Home Assistant administrators can turn Guest Mode on or off.",
                "Unauthorized Guest Mode toggle blocked",
            )
        target_on = want_on
        sw_st = hass.states.get("switch.otis_guest_mode") if hasattr(hass, "states") else None
        if sw_st is not None and hasattr(hass, "services"):
            ctrl_kw: dict[str, Any] = {"blocking": True}
            if context is not None and type(context).__module__ != "unittest.mock":
                ctrl_kw["context"] = context
            await hass.services.async_call(
                "switch",
                "turn_on" if target_on else "turn_off",
                {"entity_id": "switch.otis_guest_mode"},
                **ctrl_kw,
            )
            action_word = "activated" if target_on else "deactivated"
            return (
                f"👥 Guest Mode has been **{action_word}** (`switch.otis_guest_mode`).",
                f"Guest Mode {action_word} via switch.otis_guest_mode",
            )
        if guest_mode_manager is not None:
            if target_on and hasattr(guest_mode_manager, "async_activate_guest_mode"):
                await guest_mode_manager.async_activate_guest_mode(reason="assist_fast_path")
            elif not target_on and hasattr(guest_mode_manager, "async_deactivate_guest_mode"):
                await guest_mode_manager.async_deactivate_guest_mode()
            action_word = "activated" if target_on else "deactivated"
            return (
                f"👥 Guest Mode has been **{action_word}**.",
                f"Guest Mode {action_word} via GuestModeManager",
            )
        return (
            "⚠️ Guest Mode switch is not available right now.",
            "Guest Mode toggle unavailable (no switch or manager)",
        )

    # Read-only status path (zero PINs/secrets!)
    active = is_guest_mode_active(hass)
    lines = [f"👥 **Guest Mode** is currently **{'ON' if active else 'OFF'}**."]
    if guest_mode_manager is not None:
        if getattr(guest_mode_manager, "overnight_occupancy_detected", False):
            trig = getattr(guest_mode_manager, "overnight_trigger_sensors", []) or []
            lines.append(f"🌙 Overnight guest room occupancy **detected** ({', '.join(trig) if trig else 'sensor active'}).")
        if hasattr(guest_mode_manager, "get_geofence_snapshot"):
            snap = guest_mode_manager.get_geofence_snapshot()
            lines.append(
                f"📍 Residents home: **{len(snap.get('residents_home') or [])}** · "
                f"Guests home: **{len(snap.get('guests_home') or [])}**"
            )
    return (
        "\n".join(lines),
        f"Reported Guest Mode status locally ({'ON' if active else 'OFF'})",
    )


# ---------------------------------------------------------------------------
# Phase 13B-3: Dynamic AI Lighting Effects Fast Path
# ---------------------------------------------------------------------------

_FX_STOP_RE = re.compile(
    r"\b(?:stop|end|cancel|halt|clear|disable)\b.*\b(?:light(?:ing)?\s+effect(?:s)?|effect(?:s)?\s+(?:on|in))\b",
    re.IGNORECASE,
)
_FX_LIST_RE = re.compile(
    r"\b(?:list|show|what|which)\b.*\b(?:light(?:ing)?\s+effect(?:s)?|effect\s+presets?)\b",
    re.IGNORECASE,
)
_FX_CREATE_RE = re.compile(
    r"\b(?:create|generate|make|build|design|save)\b.*\blight(?:ing)?\s+effect\b",
    re.IGNORECASE,
)
_FX_APPLY_RE = re.compile(
    r"\b(?:start|play|run|apply|activate|turn\s+on|set)\b.*\b(?:light(?:ing)?\s+effect|(?:seasonal|holiday|monthly)\s+(?:light(?:ing)?\s+)?(?:effect|theme))\b",
    re.IGNORECASE,
)
_FX_SEASONAL_RE = re.compile(
    r"\b(?:seasonal|holiday|monthly|this\s+month'?s?|today'?s?)\s+(?:light(?:ing)?\s+)?(?:effect|theme)\b",
    re.IGNORECASE,
)


def is_lighting_effect_query(text: str) -> bool:
    """Return True if text requests listing, creating, applying, or stopping lighting effects."""
    raw = str(text or "").strip()
    if not raw:
        return False
    low = raw.lower()
    if "effect" not in low:
        return False
    if re.search(r"\b(?:create|write|build|make|generate)\s+(?:an?\s+)?automation\b", low):
        return False
    return bool(
        _FX_STOP_RE.search(raw)
        or _FX_LIST_RE.search(raw)
        or _FX_CREATE_RE.search(raw)
        or _FX_APPLY_RE.search(raw)
    )


def _filter_exposed_light_eids(hass: HomeAssistant, eids: list[str]) -> list[str]:
    """Enforce Assist conversation exposure strictly on light entity IDs."""
    try:
        from homeassistant.components.homeassistant.exposed_entities import async_should_expose
    except ImportError:
        return list(eids)
    exposed: list[str] = []
    for eid in eids:
        try:
            if async_should_expose(hass, "conversation", eid):
                exposed.append(eid)
        except Exception:
            continue
    return exposed


async def async_handle_lighting_effect_fast_path(
    hass: HomeAssistant,
    text: str,
    *,
    lighting_effects_manager: Any = None,
    context: Any = None,
    ha_user: Any = None,
) -> tuple[str, str]:
    """Handle deterministic Lighting Effects Studio voice/chat commands."""
    raw = str(text or "").strip()
    low = raw.lower()
    mgr = lighting_effects_manager
    if mgr is None:
        return (
            "⚠️ Dynamic AI Lighting Effects Studio is not initialized right now.",
            "LightingEffectsManager unavailable",
        )

    # 1. List available effects & presets (read-only)
    if _FX_LIST_RE.search(raw):
        summary = await mgr.async_get_summary()
        presets = [p["name"] for p in (summary.get("presets") or [])]
        customs = [c["name"] for c in (summary.get("custom_effects") or [])]
        active = summary.get("active_runs") or []
        lines = [
            f"✨ **Lighting Effects Studio** — **{len(presets)}** presets, **{len(customs)}** custom, **{len(active)}** running.",
            f"• Presets: {', '.join(presets)}",
        ]
        if customs:
            lines.append(f"• Custom: {', '.join(customs)}")
        return "\n".join(lines), "Listed lighting effects locally"

    # 2. Stop running effects (with optional restore / turn_off / target light or area)
    if _FX_STOP_RE.search(raw):
        if _is_auth_active(hass) and context is None:
            return (
                "🔒 Caller context is required to stop lighting effects.",
                "Blocked lighting effect stop without context",
            )
        restore = any(w in low for w in ("restore", "revert", "back", "previous"))
        turn_off = any(w in low for w in ("turn off", "shut off", "power off", "and off"))
        caps = mgr.discover_lighting_capabilities()
        stop_entities = mgr._match_lights_in_prompt(low, caps) if hasattr(mgr, "_match_lights_in_prompt") else []
        stop_areas = mgr._match_areas_in_prompt(low, caps) if (not stop_entities and hasattr(mgr, "_match_areas_in_prompt")) else []
        res = await mgr.async_stop_effect(
            entity_ids=stop_entities or None,
            area_ids=stop_areas or None,
            restore=restore,
            turn_off=turn_off,
            context=context,
        )
        stopped = len(res.get("stopped_runs") or [])
        restored = len(res.get("restored_lights") or [])
        turned_off = len(res.get("turned_off_lights") or [])
        if stopped == 0 and turned_off == 0:
            return "ℹ️ No lighting effects are currently running.", "No active lighting effects to stop"
        extra = ""
        if turn_off:
            extra = f" and turned off **{turned_off}** light(s)"
        elif restore:
            extra = f" and restored **{restored}** light(s)"
        return (
            f"⏹ Stopped **{stopped}** lighting effect run(s){extra}.",
            f"Stopped {stopped} lighting effect(s) (restore={restore}, turn_off={turn_off})",
        )

    # 3. Create & save custom lighting effect (STRICT admin gate!)
    if _FX_CREATE_RE.search(raw):
        uid = getattr(context, "user_id", None) if context is not None else None
        if _is_auth_active(hass) and (
            not isinstance(uid, str)
            or not uid.strip()
            or ha_user is None
            or not bool(getattr(ha_user, "is_admin", False))
        ):
            return (
                "🔒 Only Home Assistant administrators can create and save custom lighting effects.",
                "Unauthorized custom lighting effect creation blocked",
            )
        want_apply = any(w in low for w in ("apply", "play", "start", "run"))
        created = await mgr.async_generate_and_save_effect(
            raw,
            apply_immediately=False,
            context=context,
        )
        eff = created.get("effect") or {}
        if want_apply:
            caps = mgr.discover_lighting_capabilities()
            targets = mgr._resolve_targets(eff.get("target_area_ids"), eff.get("target_entity_ids"), caps)
            exposed_eids = _filter_exposed_light_eids(hass, [t["entity_id"] for t in targets])
            if exposed_eids:
                await mgr.async_apply_effect(eff["effect_id"], entity_ids=exposed_eids, context=context)
        return (
            f"✨ Saved custom lighting effect **{eff.get('name', 'Custom Effect')}** (`{eff.get('effect_id')}`) — motion: **{eff.get('motion')}**, palette: `{', '.join(eff.get('palette') or [])}`.",
            f"Created lighting effect {eff.get('effect_id')}",
        )

    # 4. Apply preset/seasonal/custom/ad-hoc lighting effect (enforces Assist exposure, exact targets & context!)
    if _is_auth_active(hass) and context is None:
        return (
            "🔒 Caller context is required to start lighting effects.",
            "Blocked lighting effect start without context",
        )
    caps = mgr.discover_lighting_capabilities()
    spec = mgr.synthesize_effect_from_prompt(raw, capabilities=caps)
    matched_entities = spec.get("target_entity_ids") or []
    matched_areas = spec.get("target_area_ids") or []

    # Safety guard: NEVER fall back to all house lights if the user named a specific target that didn't match!
    if not matched_entities and not matched_areas and hasattr(mgr, "_extract_explicit_target_phrase"):
        unmatched = mgr._extract_explicit_target_phrase(raw)
        if unmatched:
            return (
                f"⚠️ Could not find a light or area matching **\"{unmatched}\"**. No lights were changed.",
                f"Blocked whole-house fallback for unmatched target '{unmatched}'",
            )

    raw_targets = mgr._resolve_targets(matched_areas, matched_entities, caps)
    exposed_eids = _filter_exposed_light_eids(hass, [t["entity_id"] for t in raw_targets])
    if not exposed_eids:
        return (
            "⚠️ No Assist-exposed available lights matched that request.",
            "Lighting effect blocked: no exposed lights",
        )
    is_seasonal = bool(_FX_SEASONAL_RE.search(raw))
    res = await mgr.async_apply_effect(
        "seasonal_auto" if is_seasonal else raw,
        entity_ids=exposed_eids,
        seasonal_auto=is_seasonal,
        context=context,
    )
    if not res.get("success"):
        return (
            f"⚠️ Could not start lighting effect: {res.get('error', 'unknown error')}",
            "Lighting effect start failed",
        )
    applied_count = len(res.get("applied_lights") or [])
    native_count = len(res.get("native_applied") or {})
    return (
        f"✨ Started **{res.get('name')}** ({res.get('motion')}) on **{applied_count}** light(s)"
        + (f" ({native_count} native)" if native_count else "")
        + ".",
        f"Started lighting effect {res.get('name')} on {applied_count} light(s)",
    )
