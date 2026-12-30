"""Deterministic Entity-Driven Best-Practice Home Blueprint Auditor (Phase 12A).

Given only Home Assistant's live entities and areas, this engine deterministically
synthesizes repeatable Home Assistant 2026 baseline automation packs across 7 core
smart-home domains:

1. ``house_modes``      — House Modes & Presence State Machine (Home/Away/Night/Guest)
2. ``lighting``         — Presence-Driven Room Lighting & Exterior Dusk-to-Dawn
3. ``safety_security``  — Hazard Alerts, Auto Water Shutoff & Night Perimeter Lockup
4. ``climate``          — Presence Climate Setback & Open-Window HVAC Guard
5. ``appliances``       — Smart Appliance Cycle-Complete Notifications
6. ``media``            — Away-Mode Media Shutdown & Bedtime Volume Normalization
7. ``energy``           — High-Load & Battery Advisory Guard

Stripping a Home Assistant instance down to its raw entities and running
``audit_home_blueprint()`` produces the exact same sorted packs, stable IDs, and
validated HA 2026 YAML byte-for-byte every time — never writing ``automations.yaml``
directly (strictly HACS compliant).
"""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar, entity_registry as er

from .automation_architect import (
    AutomationArchitect,
    dump_ha_2026_yaml,
    filter_room_lights,
    normalize_ha_2026_automation,
    validate_ha_2026_automation,
)

BLUEPRINT_PACK_ORDER: tuple[str, ...] = (
    "house_modes",
    "lighting",
    "safety_security",
    "climate",
    "appliances",
    "media",
    "energy",
)

PACK_META: dict[str, dict[str, str]] = {
    "house_modes": {
        "title": "House Modes & Presence State Machine",
        "icon": "mdi:home-account",
        "category": "automation",
    },
    "lighting": {
        "title": "Presence & Dusk-to-Dawn Lighting",
        "icon": "mdi:lightbulb-auto",
        "category": "lighting",
    },
    "safety_security": {
        "title": "Safety, Leak Shutoff & Perimeter Security",
        "icon": "mdi:shield-home",
        "category": "security",
    },
    "climate": {
        "title": "Adaptive Climate & Open-Window Guard",
        "icon": "mdi:thermostat-auto",
        "category": "climate",
    },
    "appliances": {
        "title": "Smart Appliance Cycle Alerts",
        "icon": "mdi:washing-machine-alert",
        "category": "appliances",
    },
    "media": {
        "title": "Media Away-Off & Quiet Hours",
        "icon": "mdi:speaker-wireless",
        "category": "media",
    },
    "energy": {
        "title": "Energy & Peak-Load Guard",
        "icon": "mdi:flash-alert",
        "category": "energy",
    },
}

_EXTERIOR_TOKENS: tuple[str, ...] = (
    "porch", "patio", "deck", "driveway", "yard", "exterior", "outdoor",
    "outside", "flood", "pathway", "walkway", "landscape", "garage_ext",
    "front_door", "back_door", "carriage", "soffit", "eave", "courtyard",
)
_HAZARD_CLASSES: frozenset[str] = frozenset({
    "smoke", "carbon_monoxide", "moisture", "gas", "safety",
})
_CONTACT_CLASSES: frozenset[str] = frozenset({"door", "window", "opening"})
_APPLIANCE_TOKENS: tuple[str, ...] = (
    "washer", "washing", "dryer", "dishwasher", "oven", "ev_charger", "wallbox",
)
_ENERGY_WHOLE_HOME_TOKENS: tuple[str, ...] = (
    "total_power", "whole_home", "home_power", "grid_power", "main_power",
    "mains_power", "house_power", "panel_power", "load_power", "power_consumption",
)


@dataclass(slots=True)
class BlueprintItem:
    """Single deterministic HA 2026 automation blueprint item."""

    blueprint_id: str
    pack: str
    alias: str
    description: str
    area_id: str | None
    entities_involved: list[str]
    config: dict[str, Any]
    yaml_text: str
    covered: bool = False
    matched_automation: str | None = None
    validation_errors: list[str] = field(default_factory=list)
    required_helpers: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        """Serialize blueprint item to a deterministic JSON-safe dictionary."""
        return {
            "blueprint_id": self.blueprint_id,
            "pack": self.pack,
            "alias": self.alias,
            "description": self.description,
            "area_id": self.area_id,
            "entities_involved": list(self.entities_involved),
            "yaml": self.yaml_text,
            "covered": self.covered,
            "matched_automation": self.matched_automation,
            "validation_errors": list(self.validation_errors),
            "required_helpers": list(self.required_helpers),
        }


def _slug(raw: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(raw or "").lower()).strip("_") or "item"


def _collect_inventory(
    hass: HomeAssistant | None,
    capability_map: dict[str, Any] | None = None,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Return deterministically sorted ``(areas_map, entities_list)``."""
    areas_map: dict[str, dict[str, Any]] = {}
    entities: list[dict[str, Any]] = []

    if isinstance(capability_map, dict) and (capability_map.get("entities") or capability_map.get("areas")):
        raw_areas = capability_map.get("areas") or {}
        for aid in sorted(raw_areas.keys()):
            info = raw_areas[aid] if isinstance(raw_areas[aid], dict) else {}
            areas_map[str(aid)] = {
                "id": str(aid),
                "name": str(info.get("name") or str(aid).replace("_", " ").title()),
            }
        for ent in capability_map.get("entities") or []:
            if not isinstance(ent, dict) or not ent.get("entity_id"):
                continue
            eid = str(ent["entity_id"])
            entities.append({
                "entity_id": eid,
                "domain": str(ent.get("domain") or eid.split(".", 1)[0]),
                "name": str(ent.get("name") or (ent.get("attributes") or {}).get("friendly_name") or eid.split(".", 1)[-1].replace("_", " ").title()),
                "state": str(ent.get("state") or "unknown"),
                "area_id": ent.get("area_id"),
                "device_id": ent.get("device_id"),
                "entity_category": ent.get("entity_category"),
                "device_class": str(ent.get("device_class") or (ent.get("attributes") or {}).get("device_class") or "").lower(),
                "attributes": dict(ent.get("attributes") or {}),
            })
    elif hass is not None and hasattr(hass, "states"):
        ent_reg = None
        try:
            area_reg = ar.async_get(hass)
            for a in sorted(area_reg.async_list_areas(), key=lambda x: str(getattr(x, "id", ""))):
                aid = str(getattr(a, "id", "") or "")
                if aid:
                    areas_map[aid] = {"id": aid, "name": str(getattr(a, "name", "") or aid.replace("_", " ").title())}
        except Exception:
            pass
        try:
            ent_reg = er.async_get(hass)
        except Exception:
            ent_reg = None

        for st in hass.states.async_all():
            eid = str(getattr(st, "entity_id", "") or "")
            if not eid:
                continue
            attrs = dict(getattr(st, "attributes", None) or {})
            reg_ent = ent_reg.async_get(eid) if ent_reg and hasattr(ent_reg, "async_get") else None
            entities.append({
                "entity_id": eid,
                "domain": eid.split(".", 1)[0],
                "name": str(attrs.get("friendly_name") or (getattr(reg_ent, "name", None) if reg_ent else None) or eid.split(".", 1)[-1].replace("_", " ").title()),
                "state": str(getattr(st, "state", "unknown")),
                "area_id": getattr(reg_ent, "area_id", None) if reg_ent else None,
                "device_id": str(getattr(reg_ent, "device_id", "") or "") or None if reg_ent else None,
                "entity_category": str(getattr(reg_ent, "entity_category", "") or "").lower() or None if reg_ent else None,
                "device_class": str(attrs.get("device_class") or (getattr(reg_ent, "device_class", None) if reg_ent else None) or "").lower(),
                "attributes": attrs,
            })

    # Always sort entities strictly by entity_id so every downstream loop is 100% deterministic
    entities.sort(key=lambda e: e["entity_id"])
    return areas_map, entities


def _match_existing_automation(
    blueprint_id: str,
    keywords: tuple[str, ...],
    existing_automations: list[dict[str, Any]],
) -> str | None:
    """Check if an existing HA automation already covers this deterministic blueprint."""
    bp_slug = _slug(blueprint_id)
    for auto in existing_automations:
        eid = auto["entity_id"].lower()
        name = str(auto.get("name") or "").lower()
        hay = f"{eid} {name}"
        if bp_slug in eid:
            return auto["entity_id"]
        if keywords and all(k in hay for k in keywords):
            return auto["entity_id"]
    return None


def _finalize_item(
    *,
    blueprint_id: str,
    pack: str,
    alias: str,
    description: str,
    area_id: str | None,
    entities_involved: list[str],
    raw_config: dict[str, Any],
    default_mode: str,
    existing_automations: list[dict[str, Any]],
    match_keywords: tuple[str, ...],
    required_helpers: list[str] | None = None,
) -> BlueprintItem:
    """Normalize to HA 2026 schema, dump deterministic YAML, validate, and check coverage."""
    merged_cfg = dict(raw_config)
    merged_cfg.setdefault("alias", alias)
    merged_cfg.setdefault("description", description)
    norm = normalize_ha_2026_automation(merged_cfg, default_mode=default_mode)
    yaml_text = dump_ha_2026_yaml(norm, default_mode=default_mode)
    errors = validate_ha_2026_automation(norm)
    matched = _match_existing_automation(blueprint_id, match_keywords, existing_automations)
    return BlueprintItem(
        blueprint_id=blueprint_id,
        pack=pack,
        alias=alias,
        description=description,
        area_id=area_id,
        entities_involved=sorted(set(entities_involved)),
        config=norm,
        yaml_text=yaml_text,
        covered=bool(matched),
        matched_automation=matched,
        validation_errors=errors,
        required_helpers=list(required_helpers or []),
    )


def _notify_action(title: str, message: str, severity: str = "info", tag: str = "") -> dict[str, Any]:
    data: dict[str, Any] = {
        "title": title,
        "message": message,
        "severity": severity,
    }
    if tag:
        data["tag"] = tag
    return {"action": "otis_ai.notify", "data": data}


def audit_home_blueprint(
    hass: HomeAssistant | None,
    capability_map: dict[str, Any] | None = None,
    *,
    packs: list[str] | None = None,
) -> dict[str, Any]:
    """Deterministically generate and audit the 7-pack HA 2026 Best-Practice Home Blueprint."""
    areas_map, entities = _collect_inventory(hass, capability_map)
    selected_packs = (
        [p for p in BLUEPRINT_PACK_ORDER if p in set(packs)]
        if packs
        else list(BLUEPRINT_PACK_ORDER)
    )

    by_domain: dict[str, list[dict[str, Any]]] = {}
    for ent in entities:
        by_domain.setdefault(ent["domain"], []).append(ent)

    existing_automations = by_domain.get("automation", [])
    all_eids = {e["entity_id"] for e in entities}

    persons = [e["entity_id"] for e in by_domain.get("person", [])]
    has_house_mode = "input_select.house_mode" in all_eids
    has_guest_mode = "input_boolean.guest_mode" in all_eids
    house_mode_entity = "input_select.house_mode"
    guest_mode_entity = "input_boolean.guest_mode"

    architect = AutomationArchitect(hass)
    items: list[BlueprintItem] = []

    # ------------------------------------------------------------------
    # 1. House Modes & Presence State Machine
    # ------------------------------------------------------------------
    if "house_modes" in selected_packs and (persons or entities):
        req_helpers: list[str] = []
        if not has_house_mode:
            req_helpers.append("input_select.house_mode (options: Home, Away, Night, Guest)")
        if not has_guest_mode:
            req_helpers.append("input_boolean.guest_mode")

        triggers: list[dict[str, Any]] = []
        choices: list[dict[str, Any]] = []
        involved: list[str] = []
        if persons:
            involved.extend(persons)
            triggers.append({
                "trigger": "state",
                "entity_id": persons,
                "to": "home",
                "id": "anyone_arrived",
            })
            triggers.append({
                "trigger": "state",
                "entity_id": persons,
                "from": "home",
                "for": {"minutes": 10},
                "id": "everyone_away",
            })
            choices.append({
                "conditions": [
                    {"condition": "trigger", "id": "anyone_arrived"},
                ],
                "sequence": [
                    {
                        "action": "input_select.select_option",
                        "target": {"entity_id": house_mode_entity},
                        "data": {"option": "Home"},
                    }
                ],
            })
            choices.append({
                "conditions": [
                    {"condition": "trigger", "id": "everyone_away"},
                    {
                        "condition": "state",
                        "entity_id": guest_mode_entity,
                        "state": "off",
                    },
                ],
                "sequence": [
                    {
                        "action": "input_select.select_option",
                        "target": {"entity_id": house_mode_entity},
                        "data": {"option": "Away"},
                    }
                ],
            })

        triggers.append({"trigger": "time", "at": "23:00:00", "id": "night_schedule"})
        triggers.append({"trigger": "time", "at": "06:30:00", "id": "morning_schedule"})
        choices.append({
            "conditions": [
                {"condition": "trigger", "id": "night_schedule"},
                {"condition": "state", "entity_id": house_mode_entity, "state": "Home"},
            ],
            "sequence": [
                {
                    "action": "input_select.select_option",
                    "target": {"entity_id": house_mode_entity},
                    "data": {"option": "Night"},
                }
            ],
        })
        choices.append({
            "conditions": [
                {"condition": "trigger", "id": "morning_schedule"},
                {"condition": "state", "entity_id": house_mode_entity, "state": "Night"},
            ],
            "sequence": [
                {
                    "action": "input_select.select_option",
                    "target": {"entity_id": house_mode_entity},
                    "data": {"option": "Home"},
                }
            ],
        })

        items.append(_finalize_item(
            blueprint_id="bp_house_modes_controller",
            pack="house_modes",
            alias="Otis Blueprint: House Modes Controller",
            description="Deterministic Home/Away/Night/Guest state machine with guest-mode away guard.",
            area_id=None,
            entities_involved=involved + [house_mode_entity, guest_mode_entity],
            raw_config={
                "triggers": triggers,
                "conditions": [],
                "actions": [{"choose": choices}],
            },
            default_mode="restart",
            existing_automations=existing_automations,
            match_keywords=("house", "mode"),
            required_helpers=req_helpers,
        ))

    # ------------------------------------------------------------------
    # 2. Presence-Driven Room Lighting & Exterior Dusk-to-Dawn
    # ------------------------------------------------------------------
    if "lighting" in selected_packs:
        lights_by_area: dict[str, list[dict[str, Any]]] = {}
        presence_by_area: dict[str, list[str]] = {}
        exterior_lights: list[str] = []

        for ent in by_domain.get("light", []):
            if ent.get("entity_category") in ("config", "diagnostic"):
                continue
            eid = ent["entity_id"]
            combined = f"{eid} {ent.get('name', '')}".lower()
            if any(tok in combined for tok in _EXTERIOR_TOKENS):
                exterior_lights.append(eid)
            aid = ent.get("area_id")
            if aid:
                lights_by_area.setdefault(str(aid), []).append(ent)

        for ent in by_domain.get("binary_sensor", []):
            eid = ent["entity_id"]
            aid = ent.get("area_id")
            dc = ent.get("device_class", "")
            if eid.startswith("binary_sensor.otis_presence_"):
                slug_aid = eid.removeprefix("binary_sensor.otis_presence_")
                target_aid = str(aid) if aid else slug_aid
                presence_by_area.setdefault(target_aid, []).insert(0, eid)
            elif aid and dc in ("occupancy", "presence", "motion"):
                if not any(tok in eid.lower() for tok in ("_vehicle", "_car_", "_package_", "_usps_", "_all_occupancy")):
                    presence_by_area.setdefault(str(aid), []).append(eid)

        for aid in sorted(lights_by_area.keys()):
            room_lights = filter_room_lights([e["entity_id"] for e in lights_by_area[aid]], hass=hass)
            room_presence = presence_by_area.get(aid) or []
            if not room_lights or not room_presence:
                continue
            area_name = (areas_map.get(aid) or {}).get("name") or aid.replace("_", " ").title()
            primary_sensor = room_presence[0]
            cfg = architect.build_presence_lighting_router(
                room_name=area_name,
                presence_entities=[primary_sensor],
                light_entities=room_lights,
                vacancy_minutes=5,
                sun_below_elevation=5.0,
                include_house_mode_guard=has_house_mode,
            )
            items.append(_finalize_item(
                blueprint_id=f"bp_lighting_{_slug(aid)}",
                pack="lighting",
                alias=f"Otis Blueprint: {area_name} Presence Lighting",
                description=f"Presence-driven lighting for {area_name} ({len(room_lights)} lights, {primary_sensor}).",
                area_id=aid,
                entities_involved=[primary_sensor, *room_lights],
                raw_config=cfg,
                default_mode="restart",
                existing_automations=existing_automations,
                match_keywords=(_slug(aid).replace("_", " "), "light"),
            ))

        exterior_lights = filter_room_lights(exterior_lights)
        if exterior_lights:
            items.append(_finalize_item(
                blueprint_id="bp_lighting_exterior_dusk_to_dawn",
                pack="lighting",
                alias="Otis Blueprint: Exterior Dusk-to-Dawn Lighting",
                description="Turns exterior & perimeter lights on at sunset and off at sunrise.",
                area_id=None,
                entities_involved=exterior_lights,
                raw_config={
                    "triggers": [
                        {"trigger": "sun", "event": "sunset", "offset": "-00:15:00", "id": "sunset"},
                        {"trigger": "sun", "event": "sunrise", "offset": "+00:15:00", "id": "sunrise"},
                    ],
                    "conditions": [],
                    "actions": [
                        {
                            "choose": [
                                {
                                    "conditions": [{"condition": "trigger", "id": "sunset"}],
                                    "sequence": [{"action": "light.turn_on", "target": {"entity_id": exterior_lights}}],
                                },
                                {
                                    "conditions": [{"condition": "trigger", "id": "sunrise"}],
                                    "sequence": [{"action": "light.turn_off", "target": {"entity_id": exterior_lights}}],
                                },
                            ]
                        }
                    ],
                },
                default_mode="single",
                existing_automations=existing_automations,
                match_keywords=("exterior", "sunset"),
            ))

        # Sun-elevation adaptive lighting via native Otis AmbientBroker (+ optional seasonal calendar)
        has_sun = "sun.sun" in all_eids
        adaptive_lights = filter_room_lights(
            sorted(e["entity_id"] for e in by_domain.get("light", []) if e.get("entity_category") not in ("config", "diagnostic")),
            hass=hass,
        )
        calendars = sorted(e["entity_id"] for e in by_domain.get("calendar", []))
        if has_sun and adaptive_lights:
            adaptive_actions: list[dict[str, Any]] = [
                {
                    "action": "otis_ai.ambient_lighting",
                    "data": {
                        "profile": "inside_adaptive",
                        "action": "{{ 'turn_on' if (state_attr('sun.sun', 'elevation') | float(0)) < 12 else 'turn_off' }}",
                        "target_lights": adaptive_lights[:16],
                        "source": "sun_elevation_adaptive_blueprint",
                    },
                    "response_variable": "ambient_decision",
                },
            ]
            if calendars:
                adaptive_actions.append({
                    "action": "calendar.get_events",
                    "target": {"entity_id": calendars[0]},
                    "data": {"duration": {"hours": 1}},
                    "response_variable": "seasonal_events",
                })
            adaptive_entities = sorted(set(["sun.sun", *adaptive_lights[:16], *(calendars[:1] if calendars else [])]))
            items.append(_finalize_item(
                blueprint_id="bp_lighting_sun_elevation_adaptive",
                pack="lighting",
                alias="Otis Blueprint: Sun-Elevation Adaptive Lighting",
                description=(
                    "Replaces complex sun-elevation lighting blueprints with native `otis_ai.ambient_lighting` "
                    "(cloudy-weather elevation offset, in-bed guard, quiet hours, manual-override respect)"
                    + (" and seasonal calendar awareness." if calendars else ".")
                ),
                area_id=None,
                entities_involved=adaptive_entities,
                raw_config={
                    "triggers": [
                        {"trigger": "numeric_state", "entity_id": "sun.sun", "attribute": "elevation", "below": 12, "id": "sun_low"},
                        {"trigger": "numeric_state", "entity_id": "sun.sun", "attribute": "elevation", "above": 15, "id": "sun_high"},
                    ],
                    "conditions": [],
                    "actions": adaptive_actions,
                },
                default_mode="restart",
                existing_automations=existing_automations,
                match_keywords=("sun", "elevation"),
            ))

    # ------------------------------------------------------------------
    # 3. Safety, Leak Shutoff & Night Perimeter Lockup
    # ------------------------------------------------------------------
    if "safety_security" in selected_packs:
        hazard_sensors = [
            e["entity_id"]
            for e in by_domain.get("binary_sensor", [])
            if e.get("device_class") in _HAZARD_CLASSES
        ]
        valves = [e["entity_id"] for e in by_domain.get("valve", [])]
        if hazard_sensors:
            leak_sensors = [
                e["entity_id"]
                for e in by_domain.get("binary_sensor", [])
                if e.get("device_class") == "moisture"
            ]
            actions: list[dict[str, Any]] = [
                _notify_action(
                    title="🚨 Critical Safety Hazard Detected",
                    message="{{ trigger.to_state.attributes.friendly_name | default(trigger.entity_id) }} triggered!",
                    severity="critical",
                    tag="otis_safety_hazard",
                )
            ]
            if leak_sensors and valves:
                actions.append({
                    "if": [{"condition": "state", "entity_id": leak_sensors, "state": "on"}],
                    "then": [{"action": "valve.close_valve", "target": {"entity_id": valves}}],
                })
            items.append(_finalize_item(
                blueprint_id="bp_safety_hazard_alert",
                pack="safety_security",
                alias="Otis Blueprint: Critical Safety & Leak Response",
                description="Immediate critical alerts for smoke/CO/gas/water leaks with automatic water valve shutoff.",
                area_id=None,
                entities_involved=hazard_sensors + valves,
                raw_config={
                    "triggers": [
                        {"trigger": "state", "entity_id": hazard_sensors, "to": "on", "id": "hazard_detected"}
                    ],
                    "conditions": [],
                    "actions": actions,
                },
                default_mode="parallel",
                existing_automations=existing_automations,
                match_keywords=("safety", "hazard"),
            ))

        locks = [e["entity_id"] for e in by_domain.get("lock", [])]
        garage_covers = [
            e["entity_id"]
            for e in by_domain.get("cover", [])
            if e.get("device_class") == "garage" or "garage" in e["entity_id"].lower()
        ]
        alarms = [e["entity_id"] for e in by_domain.get("alarm_control_panel", [])]
        if locks or garage_covers or alarms:
            lockup_actions: list[dict[str, Any]] = []
            if locks:
                lockup_actions.append({"action": "lock.lock", "target": {"entity_id": locks}})
            if garage_covers:
                lockup_actions.append({"action": "cover.close_cover", "target": {"entity_id": garage_covers}})
            if alarms:
                lockup_actions.append({"action": "alarm_control_panel.alarm_arm_home", "target": {"entity_id": alarms}})
            lockup_actions.append(
                _notify_action(
                    title="🔒 Night Perimeter Secured",
                    message="All smart locks, garage doors, and perimeter security have been verified for Night mode.",
                    severity="info",
                    tag="otis_night_lockup",
                )
            )
            items.append(_finalize_item(
                blueprint_id="bp_security_night_perimeter_lockup",
                pack="safety_security",
                alias="Otis Blueprint: Night Perimeter Lockup",
                description="Automatically secures locks, closes garage doors, and arms home perimeter at night.",
                area_id=None,
                entities_involved=locks + garage_covers + alarms,
                raw_config={
                    "triggers": [
                        {"trigger": "time", "at": "23:00:00", "id": "night_lockup"},
                    ],
                    "conditions": [],
                    "actions": lockup_actions,
                },
                default_mode="single",
                existing_automations=existing_automations,
                match_keywords=("night", "lock"),
            ))

        # Unified presence + bedtime + alarm notifications (ZERO plaintext alarm PINs stored in YAML)
        if alarms and persons:
            in_bed_sensors = sorted(
                e["entity_id"]
                for e in by_domain.get("binary_sensor", [])
                if any(tok in e["entity_id"].lower() for tok in ("in_bed", "bed_presence", "sleepnumber", "sleepiq"))
                and any(k in e["entity_id"].lower() for k in ("in_bed", "bed_presence", "occupied"))
            )
            interior_lights = filter_room_lights(
                sorted(
                    e["entity_id"]
                    for e in by_domain.get("light", [])
                    if e.get("entity_category") not in ("config", "diagnostic")
                    and not any(tok in f"{e['entity_id']} {e.get('name', '')}".lower() for tok in _EXTERIOR_TOKENS)
                ),
                hass=hass,
            )[:12]
            unified_triggers: list[dict[str, Any]] = [
                {"trigger": "state", "entity_id": persons, "from": "home", "for": {"minutes": 10}, "id": "everyone_away"},
                {"trigger": "state", "entity_id": alarms[0], "to": ["pending", "triggered"], "id": "alarm_alert"},
                {"trigger": "time", "at": "07:00:00", "id": "morning_wake"},
            ]
            if in_bed_sensors:
                unified_triggers.append({"trigger": "state", "entity_id": in_bed_sensors, "to": "on", "for": {"minutes": 2}, "id": "bedtime_arm"})
                unified_triggers.append({"trigger": "state", "entity_id": in_bed_sensors, "to": "off", "for": {"minutes": 2}, "id": "wake_disarm"})
            else:
                unified_triggers.append({"trigger": "time", "at": "23:15:00", "id": "bedtime_arm"})

            arm_away_seq: list[dict[str, Any]] = []
            arm_night_seq: list[dict[str, Any]] = []
            if interior_lights:
                light_guard_seq = {
                    "if": [
                        {
                            "condition": "template",
                            "value_template": (
                                "{{ (expand("
                                + str(interior_lights)
                                + ") | selectattr('state', 'equalto', 'on') | list | count) > 0 }}"
                            ),
                        }
                    ],
                    "then": [{"action": "light.turn_off", "target": {"entity_id": interior_lights}}],
                }
                arm_away_seq.append(light_guard_seq)
                arm_night_seq.append(light_guard_seq)
            arm_away_seq.append({"action": "alarm_control_panel.alarm_arm_away", "target": {"entity_id": alarms[0]}})
            arm_night_seq.append({"action": "alarm_control_panel.alarm_arm_night", "target": {"entity_id": alarms[0]}})

            unified_choices: list[dict[str, Any]] = [
                {
                    "conditions": [
                        {"condition": "trigger", "id": "everyone_away"},
                        {"condition": "state", "entity_id": guest_mode_entity, "state": "off"},
                        {"condition": "not", "conditions": [{"condition": "state", "entity_id": alarms[0], "state": "armed_away"}]},
                    ],
                    "sequence": arm_away_seq,
                },
                {
                    "conditions": [
                        {"condition": "trigger", "id": "bedtime_arm"},
                        {"condition": "state", "entity_id": alarms[0], "state": "disarmed"},
                    ],
                    "sequence": arm_night_seq,
                },
                {
                    "conditions": [
                        {"condition": "trigger", "id": ["morning_wake", "wake_disarm"]},
                        {"condition": "state", "entity_id": alarms[0], "state": "armed_night"},
                    ],
                    "sequence": [
                        _notify_action(
                            title="🌅 Good Morning — Alarm Ready to Disarm",
                            message="Residents awake while panel is armed night. Disarm via keypad or HA app.",
                            severity="info",
                            tag="otis_morning_disarm_prompt",
                        )
                    ],
                },
                {
                    "conditions": [{"condition": "trigger", "id": "alarm_alert"}],
                    "sequence": [
                        _notify_action(
                            title="🚨 Alarm {{ trigger.to_state.state | upper }}",
                            message="Open sensors: {{ state_attr('" + alarms[0] + "', 'open_sensors') | default('none') }}",
                            severity="critical",
                            tag="otis_unified_alarm_alert",
                        )
                    ],
                },
            ]
            items.append(_finalize_item(
                blueprint_id="bp_security_unified_presence_bedtime_alarm",
                pack="safety_security",
                alias="Otis Blueprint: Unified Presence & Bedtime Alarm",
                description=(
                    "Native HA 2026 replacement for monolithic alarm blueprints: arms Away/Night with `guest_mode` guard, "
                    "turns off active interior lights only, routes `pending`/`triggered` + `open_sensors` through `otis_ai.notify`, "
                    "and stores zero plaintext alarm PINs in YAML."
                ),
                area_id=None,
                entities_involved=sorted(set([alarms[0], *persons, *in_bed_sensors, *interior_lights, guest_mode_entity])),
                raw_config={
                    "triggers": unified_triggers,
                    "conditions": [],
                    "actions": [{"choose": unified_choices}],
                },
                default_mode="queued",
                existing_automations=existing_automations,
                match_keywords=("unified", "alarm"),
            ))

    # ------------------------------------------------------------------
    # 4. Adaptive Climate Setback & Open-Window Guard
    # ------------------------------------------------------------------
    if "climate" in selected_packs:
        climates = [e["entity_id"] for e in by_domain.get("climate", [])]
        contacts = [
            e["entity_id"]
            for e in by_domain.get("binary_sensor", [])
            if e.get("device_class") in _CONTACT_CLASSES
        ]
        if climates and persons:
            items.append(_finalize_item(
                blueprint_id="bp_climate_presence_setback",
                pack="climate",
                alias="Otis Blueprint: Presence Climate Eco Setback",
                description="Switches thermostats to eco/away setback when everyone leaves and restores comfort on arrival.",
                area_id=None,
                entities_involved=climates + persons,
                raw_config={
                    "triggers": [
                        {"trigger": "state", "entity_id": persons, "from": "home", "for": {"minutes": 15}, "id": "away"},
                        {"trigger": "state", "entity_id": persons, "to": "home", "id": "home"},
                    ],
                    "conditions": [],
                    "actions": [
                        {
                            "choose": [
                                {
                                    "conditions": [{"condition": "trigger", "id": "away"}],
                                    "sequence": [
                                        {
                                            "action": "climate.set_preset_mode",
                                            "target": {"entity_id": climates},
                                            "data": {"preset_mode": "away"},
                                        }
                                    ],
                                },
                                {
                                    "conditions": [{"condition": "trigger", "id": "home"}],
                                    "sequence": [
                                        {
                                            "action": "climate.set_preset_mode",
                                            "target": {"entity_id": climates},
                                            "data": {"preset_mode": "home"},
                                        }
                                    ],
                                },
                            ]
                        }
                    ],
                },
                default_mode="restart",
                existing_automations=existing_automations,
                match_keywords=("climate", "away"),
            ))

        if climates and contacts:
            items.append(_finalize_item(
                blueprint_id="bp_climate_open_window_guard",
                pack="climate",
                alias="Otis Blueprint: Open-Window HVAC Guard",
                description="Alerts via Otis Notify when an exterior door or window remains open for 5 minutes while HVAC is active.",
                area_id=None,
                entities_involved=climates + contacts[:8],
                raw_config={
                    "triggers": [
                        {"trigger": "state", "entity_id": contacts[:8], "to": "on", "for": {"minutes": 5}, "id": "window_open"}
                    ],
                    "conditions": [
                        {"condition": "not", "conditions": [{"condition": "state", "entity_id": climates[0], "state": "off"}]}
                    ],
                    "actions": [
                        _notify_action(
                            title="🪟 Open Door/Window While HVAC Active",
                            message="{{ trigger.to_state.attributes.friendly_name | default(trigger.entity_id) }} has been open for 5 minutes.",
                            severity="warning",
                            tag="otis_hvac_window_guard",
                        )
                    ],
                },
                default_mode="single",
                existing_automations=existing_automations,
                match_keywords=("window", "hvac"),
            ))

        # 5-band outdoor temperature climate schedule with Away (overrides Night) & Night offsets
        weathers = sorted(e["entity_id"] for e in by_domain.get("weather", []))
        outdoor_temps = sorted(
            e["entity_id"]
            for e in by_domain.get("sensor", [])
            if e.get("device_class") == "temperature"
            and any(tok in e["entity_id"].lower() for tok in ("outdoor", "outside", "exterior", "porch", "weather"))
        )
        if climates and (weathers or outdoor_temps):
            temp_src = weathers[0] if weathers else outdoor_temps[0]
            temp_unit = "°F"
            if hass is not None and getattr(getattr(hass, "config", None), "units", None) is not None:
                raw_unit = str(getattr(hass.config.units, "temperature_unit", "°F") or "°F")
                if "C" in raw_unit.upper():
                    temp_unit = "°C"
            if temp_unit == "°C":
                t_cold, t_cool, t_mild, t_warm = 10, 15.5, 21, 26.5
                away_h, away_c, night_h, night_c = -2.0, 2.0, -1.0, 1.0
                base_h_cold, base_h_mild, base_c_mild, base_c_hot = 20.5, 21.0, 24.5, 23.0
                temp_expr = f"{{{{ state_attr('{temp_src}', 'temperature') | float(20) }}}}" if temp_src.startswith("weather.") else f"{{{{ states('{temp_src}') | float(20) }}}}"
            else:
                t_cold, t_cool, t_mild, t_warm = 50, 60, 70, 80
                away_h, away_c, night_h, night_c = -4.0, 4.0, -2.0, 2.0
                base_h_cold, base_h_mild, base_c_mild, base_c_hot = 69.0, 70.0, 76.0, 73.0
                temp_expr = f"{{{{ state_attr('{temp_src}', 'temperature') | float(70) }}}}" if temp_src.startswith("weather.") else f"{{{{ states('{temp_src}') | float(70) }}}}"
            band_triggers: list[dict[str, Any]] = [
                {"trigger": "state", "entity_id": temp_src, "id": "outdoor_changed"},
                {"trigger": "time", "at": "06:30:00", "id": "day_shift"},
                {"trigger": "time", "at": "22:30:00", "id": "night_shift"},
            ]
            if persons:
                band_triggers.append({"trigger": "state", "entity_id": persons, "id": "occupancy_changed"})
            band_vars = {
                "outdoor_temp": temp_expr,
                "is_away": f"{{{{ is_state('{house_mode_entity}', 'Away') }}}}",
                "is_night": f"{{{{ is_state('{house_mode_entity}', 'Night') }}}}",
                "desired_mode": (
                    "{% set t = outdoor_temp | float %}"
                    f"{{% if t < {t_cool} %}}heat"
                    f"{{% elif t < {t_warm} %}}heat_cool"
                    "{% else %}cool{% endif %}"
                ),
                "heat_offset": f"{{{{ {away_h} if is_away else ({night_h} if is_night else 0) }}}}",
                "cool_offset": f"{{{{ {away_c} if is_away else ({night_c} if is_night else 0) }}}}",
                "target_heat": (
                    "{% set t = outdoor_temp | float %}"
                    f"{{% set base = {base_h_cold} if t < {t_cold} else {base_h_mild} %}}"
                    "{{ (base + (heat_offset | float)) | round(1) }}"
                ),
                "target_cool": (
                    "{% set t = outdoor_temp | float %}"
                    f"{{% set base = {base_c_hot} if t >= {t_warm} else ({base_c_mild} if t >= {t_mild} else {base_c_mild + (1.0 if temp_unit == '°C' else 2.0)}) %}}"
                    "{{ (base + (cool_offset | float)) | round(1) }}"
                ),
            }
            band_actions: list[dict[str, Any]] = [
                {"variables": band_vars},
                {
                    "if": [
                        {
                            "condition": "template",
                            "value_template": f"{{{{ states('{climates[0]}') != desired_mode }}}}",
                        }
                    ],
                    "then": [
                        {
                            "action": "climate.set_hvac_mode",
                            "target": {"entity_id": climates[0]},
                            "data": {"hvac_mode": "{{ desired_mode }}"},
                        }
                    ],
                },
                {
                    "choose": [
                        {
                            "conditions": [{"condition": "template", "value_template": "{{ desired_mode == 'heat' }}"}],
                            "sequence": [
                                {
                                    "action": "climate.set_temperature",
                                    "target": {"entity_id": climates[0]},
                                    "data": {"temperature": "{{ target_heat }}"},
                                }
                            ],
                        },
                        {
                            "conditions": [{"condition": "template", "value_template": "{{ desired_mode == 'cool' }}"}],
                            "sequence": [
                                {
                                    "action": "climate.set_temperature",
                                    "target": {"entity_id": climates[0]},
                                    "data": {"temperature": "{{ target_cool }}"},
                                }
                            ],
                        },
                        {
                            "conditions": [{"condition": "template", "value_template": "{{ desired_mode == 'heat_cool' }}"}],
                            "sequence": [
                                {
                                    "action": "climate.set_temperature",
                                    "target": {"entity_id": climates[0]},
                                    "data": {
                                        "target_temp_low": "{{ target_heat }}",
                                        "target_temp_high": "{{ target_cool }}",
                                    },
                                }
                            ],
                        },
                    ]
                },
            ]
            items.append(_finalize_item(
                blueprint_id="bp_climate_5band_outdoor_offsets",
                pack="climate",
                alias="Otis Blueprint: 5-Band Climate With Away/Night Offsets",
                description=(
                    f"Outdoor 5-band temperature schedule ({temp_unit}, Cold/Cool/Mild/Warm/Hot) with "
                    "Away (overrides Night) and Night offsets plus explicit HVAC mode transition guard."
                ),
                area_id=None,
                entities_involved=sorted(set([climates[0], temp_src, *persons, house_mode_entity])),
                raw_config={
                    "triggers": band_triggers,
                    "conditions": [],
                    "actions": band_actions,
                },
                default_mode="single",
                existing_automations=existing_automations,
                match_keywords=("5-band", "offset"),
            ))

        # Smart-bed phased Core Climate (High -> Medium -> Low) with 600-min timer refresh & pause/resume
        bed_sensors = sorted(
            e["entity_id"]
            for e in by_domain.get("binary_sensor", [])
            if any(tok in e["entity_id"].lower() for tok in ("in_bed", "sleepnumber", "sleepiq"))
        )
        core_selects = sorted(
            e["entity_id"]
            for e in by_domain.get("select", [])
            if "core_climate" in e["entity_id"].lower()
        )
        core_timers = sorted(
            e["entity_id"]
            for e in by_domain.get("number", [])
            if "core_climate_timer" in e["entity_id"].lower()
        )
        foot_warmers = sorted(
            e["entity_id"]
            for e in by_domain.get("select", [])
            if "foot_warmer" in e["entity_id"].lower()
        )
        if bed_sensors and core_selects:
            bed_eid = bed_sensors[0]
            core_eid = core_selects[0]
            timer_eid = core_timers[0] if core_timers else None
            fw_eid = foot_warmers[0] if foot_warmers else None
            bed_temp_src = weathers[0] if weathers else (outdoor_temps[0] if outdoor_temps else None)
            band_var = (
                (
                    f"{{% set t = state_attr('{bed_temp_src}', 'temperature') | float(70) %}}"
                    if bed_temp_src.startswith("weather.")
                    else f"{{% set t = states('{bed_temp_src}') | float(70) %}}"
                )
                + "{% if t >= 78 %}hot{% elif t >= 58 %}mild{% else %}cold{% endif %}"
                if bed_temp_src
                else "mild"
            )

            def _phase_seq(option_tpl: str, minutes: int) -> list[dict[str, Any]]:
                seq: list[dict[str, Any]] = [
                    {"action": "select.select_option", "target": {"entity_id": core_eid}, "data": {"option": option_tpl}}
                ]
                if timer_eid:
                    seq.append({"action": "number.set_value", "target": {"entity_id": timer_eid}, "data": {"value": 600}})
                seq.append({"delay": {"minutes": minutes}})
                return seq

            start_seq: list[dict[str, Any]] = [
                {"variables": {"active_band": band_var}},
                *_phase_seq("{{ 'High Cool' if active_band == 'hot' else ('High Heat' if active_band == 'cold' else 'Medium Cool') }}", 90),
                *_phase_seq("{{ 'Medium Cool' if active_band == 'hot' else ('Medium Heat' if active_band == 'cold' else 'Low Cool') }}", 180),
                *_phase_seq("{{ 'Low Cool' if active_band == 'hot' else 'Low Heat' }}", 180),
            ]
            if fw_eid:
                start_seq.insert(1, {
                    "if": [{"condition": "template", "value_template": "{{ active_band == 'cold' }}"}],
                    "then": [{"action": "select.select_option", "target": {"entity_id": fw_eid}, "data": {"option": "Medium"}}],
                })
            pause_seq: list[dict[str, Any]] = [
                {"wait_for_trigger": [{"trigger": "state", "entity_id": bed_eid, "to": "on"}], "timeout": {"minutes": 30}, "continue_on_timeout": True},
                {
                    "if": [{"condition": "template", "value_template": "{{ not wait.trigger }}"}],
                    "then": [{"action": "select.select_option", "target": {"entity_id": core_eid}, "data": {"option": "Off"}}],
                },
            ]
            bed_involved = sorted(set([bed_eid, core_eid, *([timer_eid] if timer_eid else []), *([fw_eid] if fw_eid else []), *([bed_temp_src] if bed_temp_src else [])]))
            items.append(_finalize_item(
                blueprint_id="bp_climate_smart_bed_phased_core",
                pack="climate",
                alias="Otis Blueprint: Smart-Bed Phased Core Climate",
                description=(
                    "Outdoor-temp-banded (Hot/Mild/Cold) 3-phase Core Climate program (High → Medium → Low) "
                    "with automatic 600-minute timer refresh, optional foot warmer, and out-of-bed pause/resume cutoff."
                ),
                area_id=None,
                entities_involved=bed_involved,
                raw_config={
                    "triggers": [
                        {"trigger": "state", "entity_id": bed_eid, "to": "on", "id": "got_in_bed"},
                        {"trigger": "state", "entity_id": bed_eid, "to": "off", "id": "got_out_of_bed"},
                    ],
                    "conditions": [],
                    "actions": [
                        {
                            "choose": [
                                {"conditions": [{"condition": "trigger", "id": "got_in_bed"}], "sequence": start_seq},
                                {"conditions": [{"condition": "trigger", "id": "got_out_of_bed"}], "sequence": pause_seq},
                            ]
                        }
                    ],
                },
                default_mode="restart",
                existing_automations=existing_automations,
                match_keywords=("core climate", "sleepiq"),
            ))

    # ------------------------------------------------------------------
    # 5. Smart Appliance Cycle-Complete Alerts
    # ------------------------------------------------------------------
    if "appliances" in selected_packs:
        appliance_state_sensors = [
            e["entity_id"]
            for e in by_domain.get("sensor", [])
            if any(tok in e["entity_id"].lower() for tok in _APPLIANCE_TOKENS)
            and any(k in e["entity_id"].lower() for k in ("machine_state", "operating_state", "job_state", "cycle_state", "status"))
        ]
        if appliance_state_sensors:
            items.append(_finalize_item(
                blueprint_id="bp_appliances_cycle_complete",
                pack="appliances",
                alias="Otis Blueprint: Appliance Cycle Complete Alerts",
                description="Sends a rich Otis notification when a washer, dryer, dishwasher, or EV charger finishes its cycle.",
                area_id=None,
                entities_involved=appliance_state_sensors,
                raw_config={
                    "triggers": [
                        {
                            "trigger": "state",
                            "entity_id": appliance_state_sensors,
                            "from": ["run", "running", "drying", "washing", "charging"],
                            "to": ["stop", "stopped", "idle", "finished", "complete", "none"],
                            "id": "cycle_done",
                        }
                    ],
                    "conditions": [],
                    "actions": [
                        _notify_action(
                            title="🧺 Appliance Cycle Complete",
                            message="{{ trigger.to_state.attributes.friendly_name | default(trigger.entity_id) }} has finished.",
                            severity="info",
                            tag="otis_appliance_complete",
                        )
                    ],
                },
                default_mode="parallel",
                existing_automations=existing_automations,
                match_keywords=("appliance", "cycle"),
            ))

    # ------------------------------------------------------------------
    # 6. Media Away-Off & Quiet Hours
    # ------------------------------------------------------------------
    if "media" in selected_packs:
        media_players = [e["entity_id"] for e in by_domain.get("media_player", [])]
        if media_players:
            media_triggers: list[dict[str, Any]] = [
                {"trigger": "time", "at": "22:30:00", "id": "quiet_hours"}
            ]
            media_choices: list[dict[str, Any]] = [
                {
                    "conditions": [{"condition": "trigger", "id": "quiet_hours"}],
                    "sequence": [
                        {
                            "action": "media_player.volume_set",
                            "target": {"entity_id": media_players[:12]},
                            "data": {"volume_level": 0.25},
                        }
                    ],
                }
            ]
            if persons:
                media_triggers.insert(0, {
                    "trigger": "state",
                    "entity_id": persons,
                    "from": "home",
                    "for": {"minutes": 10},
                    "id": "everyone_away",
                })
                media_choices.insert(0, {
                    "conditions": [{"condition": "trigger", "id": "everyone_away"}],
                    "sequence": [
                        {"action": "media_player.turn_off", "target": {"entity_id": media_players[:12]}}
                    ],
                })
            items.append(_finalize_item(
                blueprint_id="bp_media_away_and_quiet_hours",
                pack="media",
                alias="Otis Blueprint: Media Away-Off & Quiet Hours",
                description="Powers down active media zones when the home empties and normalizes volume for quiet hours.",
                area_id=None,
                entities_involved=media_players[:12] + persons,
                raw_config={
                    "triggers": media_triggers,
                    "conditions": [],
                    "actions": [{"choose": media_choices}],
                },
                default_mode="single",
                existing_automations=existing_automations,
                match_keywords=("media", "quiet"),
            ))

    # ------------------------------------------------------------------
    # 7. Energy & Peak-Load Guard
    # ------------------------------------------------------------------
    if "energy" in selected_packs:
        power_sensors = [
            e["entity_id"]
            for e in by_domain.get("sensor", [])
            if e.get("device_class") == "power"
            and any(tok in e["entity_id"].lower() for tok in _ENERGY_WHOLE_HOME_TOKENS)
        ]
        if not power_sensors:
            power_sensors = [
                e["entity_id"]
                for e in by_domain.get("sensor", [])
                if e.get("device_class") == "power"
            ][:1]
        if power_sensors:
            items.append(_finalize_item(
                blueprint_id="bp_energy_high_load_alert",
                pack="energy",
                alias="Otis Blueprint: High-Load Energy Guard",
                description="Notifies when sustained power draw exceeds 6000 W for 10 minutes to prevent peak-tariff spikes.",
                area_id=None,
                entities_involved=power_sensors[:2],
                raw_config={
                    "triggers": [
                        {
                            "trigger": "numeric_state",
                            "entity_id": power_sensors[0],
                            "above": 6000,
                            "for": {"minutes": 10},
                            "id": "high_load",
                        }
                    ],
                    "conditions": [],
                    "actions": [
                        _notify_action(
                            title="⚡ High Home Power Draw",
                            message="Sustained load exceeded 6 kW on {{ trigger.to_state.attributes.friendly_name | default(trigger.entity_id) }}.",
                            severity="warning",
                            tag="otis_energy_high_load",
                        )
                    ],
                },
                default_mode="single",
                existing_automations=existing_automations,
                match_keywords=("energy", "load"),
            ))

    # Aggregate deterministic pack summary & readiness score
    pack_summary: dict[str, dict[str, Any]] = {}
    for p_key in selected_packs:
        p_items = [it for it in items if it.pack == p_key]
        covered_cnt = sum(1 for it in p_items if it.covered)
        pack_summary[p_key] = {
            "title": PACK_META[p_key]["title"],
            "icon": PACK_META[p_key]["icon"],
            "total": len(p_items),
            "covered": covered_cnt,
            "missing": len(p_items) - covered_cnt,
        }

    total_items = len(items)
    covered_items = sum(1 for it in items if it.covered)
    readiness_score = 100 if total_items == 0 else round((covered_items / total_items) * 100)

    return {
        "total_blueprints": total_items,
        "covered_count": covered_items,
        "missing_count": total_items - covered_items,
        "readiness_score": readiness_score,
        "packs": pack_summary,
        "blueprints": [it.to_dict() for it in items],
    }


def blueprint_audit_to_proactive_suggestions(
    audit_result: dict[str, Any],
    *,
    limit: int = 5,
) -> list[dict[str, Any]]:
    """Convert missing deterministic blueprint items into Proactive Feed guided_yaml cards."""
    suggestions: list[dict[str, Any]] = []
    for bp in audit_result.get("blueprints") or []:
        if bp.get("covered"):
            continue
        pack_key = str(bp.get("pack") or "automation")
        meta = PACK_META.get(pack_key, {"category": "automation", "icon": "mdi:robot-outline"})
        helpers_note = ""
        if bp.get("required_helpers"):
            helpers_note = f" Required helpers: {', '.join(bp['required_helpers'])}."
        suggestions.append({
            "id": f"blueprint_{bp['blueprint_id']}",
            "title": f"Baseline Blueprint: {bp['alias'].removeprefix('Otis Blueprint: ')}",
            "category": meta["category"],
            "priority": "high" if pack_key in ("safety_security", "house_modes") else "medium",
            "icon": meta["icon"],
            "description": (
                f"{bp['description']}{helpers_note} "
                "Paste into Settings → Automations & Scenes → Edit in YAML to deploy."
            ),
            "action_type": "guided_yaml",
            "action_payload": {
                "blueprint_id": bp["blueprint_id"],
                "pack": pack_key,
                "alias": bp["alias"],
                "yaml": bp["yaml"],
                "entities_involved": bp["entities_involved"],
                "required_helpers": bp.get("required_helpers") or [],
            },
        })
        if len(suggestions) >= limit:
            break
    return suggestions


_BLUEPRINT_AUDIT_EXCLUDE_PHRASES: tuple[str, ...] = (
    "categoriz",
    "upgrade ",
    "convert ",
    "delete ",
    "remove ",
    "disable ",
    "enable ",
    "turn on",
    "turn off",
    "create an automation",
    "write an automation",
    "make an automation",
    "build an automation",
    "generate an automation",
)

_BLUEPRINT_PACK_QUERY_KEYWORDS: dict[str, tuple[str, ...]] = {
    "house_modes": ("house mode", "house modes", "presence"),
    "lighting": ("lighting", "lights", "light"),
    "safety_security": ("safety", "security", "leak", "smoke", "perimeter"),
    "climate": ("climate", "hvac", "thermostat", "heating", "cooling"),
    "appliances": ("appliance", "appliances", "washer", "dryer", "dishwasher"),
    "media": ("media", "audio", "speaker", "speakers", "tv"),
    "energy": ("energy", "power", "solar", "battery", "load"),
}


def is_blueprint_audit_query(text: str) -> tuple[bool, list[str] | None]:
    """Return ``(matched, requested_packs)`` if ``text`` asks for a Home Blueprint Audit."""
    q = str(text or "").strip().lower()
    if not q:
        return False, None
    if any(phrase in q for phrase in _BLUEPRINT_AUDIT_EXCLUDE_PHRASES):
        return False, None

    matched = False
    if "blueprint" in q and any(
        kw in q
        for kw in (
            "audit", "missing", "readiness", "check", "gap", "recommend",
            "baseline", "pack", "coverage", "score", "status", "report",
            "run", "what", "which", "show", "list",
        )
    ):
        matched = True
    elif "audit" in q and any(
        kw in q
        for kw in ("automation", "home", "smart home", "setup", "baseline", "coverage", "pack")
    ):
        matched = True
    elif re.search(r"\b(missing|lacking|recommended|baseline)\b.*\bautomations?\b", q):
        matched = True
    elif re.search(r"\bautomations?\b.*\b(missing|gaps?|readiness|coverage)\b", q):
        matched = True

    if not matched:
        return False, None

    requested: list[str] = []
    for pack_key in BLUEPRINT_PACK_ORDER:
        kws = _BLUEPRINT_PACK_QUERY_KEYWORDS.get(pack_key, ())
        if any(re.search(rf"\b{re.escape(kw)}\b", q) for kw in kws):
            requested.append(pack_key)

    return True, (requested or None)


def format_blueprint_audit_response(
    audit_result: dict[str, Any],
    *,
    requested_packs: list[str] | None = None,
    max_missing_items: int = 8,
) -> str:
    """Format an ``audit_home_blueprint()`` result into a concise Assist response."""
    total = int(audit_result.get("total_blueprints", 0))
    covered = int(audit_result.get("covered_count", 0))
    missing = int(audit_result.get("missing_count", 0))
    score = int(audit_result.get("readiness_score", 100))
    packs = audit_result.get("packs") or {}
    blueprints = audit_result.get("blueprints") or []

    scope_label = ""
    if requested_packs:
        titles = [PACK_META[p]["title"] for p in requested_packs if p in PACK_META]
        if titles:
            scope_label = f" ({', '.join(titles)})"

    lines: list[str] = [
        f"**Home Blueprint Readiness{scope_label}: {score}%** "
        f"({covered}/{total} baseline blueprints covered, {missing} missing)"
    ]

    pack_lines: list[str] = []
    for p_key in BLUEPRINT_PACK_ORDER:
        if p_key not in packs:
            continue
        p_info = packs[p_key]
        p_total = int(p_info.get("total", 0))
        if p_total == 0:
            continue
        p_cov = int(p_info.get("covered", 0))
        p_miss = int(p_info.get("missing", 0))
        icon = "✅" if p_miss == 0 else "⚠️"
        pack_lines.append(
            f"- {icon} **{p_info.get('title', p_key)}**: {p_cov}/{p_total} covered"
            + (f" ({p_miss} missing)" if p_miss else "")
        )

    if pack_lines:
        lines.append("")
        lines.append("**Pack Coverage:**")
        lines.extend(pack_lines)

    missing_items = [bp for bp in blueprints if not bp.get("covered")]
    if missing_items:
        lines.append("")
        lines.append("**Missing Baseline Blueprints:**")
        for bp in missing_items[:max_missing_items]:
            alias = str(bp.get("alias") or bp.get("blueprint_id") or "Blueprint").removeprefix(
                "Otis Blueprint: "
            )
            desc = str(bp.get("description") or "").strip()
            helpers = bp.get("required_helpers") or []
            helper_note = f" *(Helpers: {', '.join(helpers)})*" if helpers else ""
            lines.append(f"- **{alias}**: {desc}{helper_note}")
        remaining = len(missing_items) - max_missing_items
        if remaining > 0:
            lines.append(f"- *…and {remaining} more missing blueprint(s).*")
        lines.append("")
        lines.append(
            "Open the **Otis AI Companion** card → **Proactive Feed** (or call "
            "`otis_ai.audit_home_blueprint`) to copy any blueprint's validated HA 2026 YAML "
            "into **Settings → Automations & Scenes → Edit in YAML**."
        )
    elif total > 0:
        lines.append("")
        lines.append("All applicable HA 2026 baseline blueprints are covered!")
    else:
        lines.append("")
        lines.append("No eligible entities were found for the selected blueprint packs.")

    return "\n".join(lines)
