"""Tests for Phase 12A — Deterministic Entity-Driven Best-Practice Home Blueprint Auditor."""
from __future__ import annotations

import json
import random


def _sample_capability_map(extra_automations: list[dict] | None = None) -> dict:
    entities = [
        {"entity_id": "person.jamie", "domain": "person", "name": "Jamie", "state": "home"},
        {"entity_id": "light.kitchen_pendants", "domain": "light", "name": "Kitchen Pendants", "state": "off", "area_id": "kitchen"},
        {"entity_id": "light.front_porch_lantern", "domain": "light", "name": "Front Porch Lantern", "state": "off", "area_id": "entry"},
        {"entity_id": "binary_sensor.otis_presence_kitchen", "domain": "binary_sensor", "name": "Kitchen Presence", "state": "off", "area_id": "kitchen", "device_class": "occupancy"},
        {"entity_id": "binary_sensor.kitchen_smoke", "domain": "binary_sensor", "name": "Kitchen Smoke", "state": "off", "area_id": "kitchen", "device_class": "smoke"},
        {"entity_id": "binary_sensor.laundry_leak", "domain": "binary_sensor", "name": "Laundry Leak", "state": "off", "area_id": "laundry", "device_class": "moisture"},
        {"entity_id": "valve.main_water_shutoff", "domain": "valve", "name": "Main Water Shutoff", "state": "open", "area_id": "laundry"},
        {"entity_id": "lock.front_door", "domain": "lock", "name": "Front Door", "state": "locked", "area_id": "entry"},
        {"entity_id": "cover.garage_door", "domain": "cover", "name": "Garage Door", "state": "closed", "area_id": "garage", "device_class": "garage"},
        {"entity_id": "climate.main_thermostat", "domain": "climate", "name": "Main Thermostat", "state": "cool", "area_id": "living_room"},
        {"entity_id": "binary_sensor.patio_door", "domain": "binary_sensor", "name": "Patio Door", "state": "off", "area_id": "living_room", "device_class": "door"},
        {"entity_id": "sensor.laundry_dryer_machine_state", "domain": "sensor", "name": "Dryer Machine State", "state": "stop", "area_id": "laundry"},
        {"entity_id": "media_player.living_room_tv", "domain": "media_player", "name": "Living Room TV", "state": "idle", "area_id": "living_room"},
        {"entity_id": "sensor.whole_home_power", "domain": "sensor", "name": "Whole Home Power", "state": "1420", "device_class": "power"},
    ]
    if extra_automations:
        entities.extend(extra_automations)
    return {
        "areas": {
            "kitchen": {"name": "Kitchen"},
            "entry": {"name": "Entry"},
            "laundry": {"name": "Laundry"},
            "garage": {"name": "Garage"},
            "living_room": {"name": "Living Room"},
        },
        "entities": entities,
    }


def test_audit_home_blueprint_generates_all_7_packs_and_valid_ha_2026_yaml():
    from custom_components.otis_ai.home_blueprint_auditor import (
        BLUEPRINT_PACK_ORDER,
        audit_home_blueprint,
    )

    cap_map = _sample_capability_map()
    result = audit_home_blueprint(None, cap_map)

    assert result["total_blueprints"] >= 9
    assert result["covered_count"] == 0
    assert result["missing_count"] == result["total_blueprints"]
    assert result["readiness_score"] == 0

    for pack_key in BLUEPRINT_PACK_ORDER:
        assert pack_key in result["packs"]
        assert result["packs"][pack_key]["total"] >= 1

    bp_ids = {bp["blueprint_id"] for bp in result["blueprints"]}
    assert {
        "bp_house_modes_controller",
        "bp_lighting_kitchen",
        "bp_lighting_exterior_dusk_to_dawn",
        "bp_safety_hazard_alert",
        "bp_security_night_perimeter_lockup",
        "bp_climate_presence_setback",
        "bp_climate_open_window_guard",
        "bp_appliances_cycle_complete",
        "bp_media_away_and_quiet_hours",
        "bp_energy_high_load_alert",
    }.issubset(bp_ids)

    # Every generated blueprint must pass HA 2026 validation cleanly and avoid legacy notify.*
    for bp in result["blueprints"]:
        assert bp["validation_errors"] == [], f"{bp['blueprint_id']} errors: {bp['validation_errors']}"
        assert "triggers:" in bp["yaml"]
        assert "actions:" in bp["yaml"]
        assert "notify.mobile_app" not in bp["yaml"]

    # Leak + water valve should wire valve.close_valve in safety hazard response
    safety_bp = next(bp for bp in result["blueprints"] if bp["blueprint_id"] == "bp_safety_hazard_alert")
    assert "valve.close_valve" in safety_bp["yaml"]
    assert "otis_ai.notify" in safety_bp["yaml"]


def test_audit_home_blueprint_is_byte_for_byte_deterministic_under_shuffled_inputs():
    from custom_components.otis_ai.home_blueprint_auditor import audit_home_blueprint

    cap_a = _sample_capability_map()
    cap_b = _sample_capability_map()
    rng = random.Random(42)
    rng.shuffle(cap_b["entities"])
    cap_b["areas"] = dict(reversed(list(cap_b["areas"].items())))

    res_a = audit_home_blueprint(None, cap_a)
    res_b = audit_home_blueprint(None, cap_b)
    assert json.dumps(res_a, sort_keys=True) == json.dumps(res_b, sort_keys=True)


def test_audit_home_blueprint_coverage_detection_and_proactive_suggestions():
    from custom_components.otis_ai.home_blueprint_auditor import (
        audit_home_blueprint,
        blueprint_audit_to_proactive_suggestions,
    )

    existing = [
        {"entity_id": "automation.bp_house_modes_controller", "domain": "automation", "name": "House Modes Controller", "state": "on"},
        {"entity_id": "automation.night_perimeter_lock", "domain": "automation", "name": "Night Perimeter Lockup", "state": "on"},
    ]
    result = audit_home_blueprint(None, _sample_capability_map(existing))
    assert result["covered_count"] >= 2
    assert result["readiness_score"] > 0

    by_id = {bp["blueprint_id"]: bp for bp in result["blueprints"]}
    assert by_id["bp_house_modes_controller"]["covered"] is True
    assert by_id["bp_security_night_perimeter_lockup"]["covered"] is True
    assert by_id["bp_safety_hazard_alert"]["covered"] is False

    suggestions = blueprint_audit_to_proactive_suggestions(result, limit=4)
    assert len(suggestions) == 4
    sugg_bp_ids = {s["action_payload"]["blueprint_id"] for s in suggestions}
    assert "bp_house_modes_controller" not in sugg_bp_ids
    assert all(s["action_type"] == "guided_yaml" and s["action_payload"]["yaml"] for s in suggestions)


def test_audit_home_blueprint_pack_filter():
    from custom_components.otis_ai.home_blueprint_auditor import audit_home_blueprint

    result = audit_home_blueprint(None, _sample_capability_map(), packs=["lighting", "energy"])
    assert set(result["packs"].keys()) == {"lighting", "energy"}
    assert all(bp["pack"] in ("lighting", "energy") for bp in result["blueprints"])


def test_is_blueprint_audit_query_matching_and_exclusions():
    from custom_components.otis_ai.home_blueprint_auditor import is_blueprint_audit_query

    matched, packs = is_blueprint_audit_query("Audit my home automations")
    assert matched is True
    assert packs is None

    matched, packs = is_blueprint_audit_query("What missing blueprints do I have for lighting and security?")
    assert matched is True
    assert packs == ["lighting", "safety_security"]

    matched, packs = is_blueprint_audit_query("Check my blueprint readiness score")
    assert matched is True
    assert packs is None

    # Exclusions must not false-positive
    for non_audit in (
        "Create an automation to turn on the kitchen light",
        "Categorize my automations",
        "Upgrade my automations to HA 2026 best practices",
        "Turn off the living room light",
        "What is the temperature in the bedroom?",
    ):
        m, _ = is_blueprint_audit_query(non_audit)
        assert m is False, f"Unexpected match for: {non_audit}"


def test_format_blueprint_audit_response_summary():
    from custom_components.otis_ai.home_blueprint_auditor import format_blueprint_audit_response

    sample = {
        "total_blueprints": 3,
        "covered_count": 1,
        "missing_count": 2,
        "readiness_score": 33,
        "packs": {
            "lighting": {"title": "Presence & Dusk-to-Dawn Lighting", "total": 2, "covered": 1, "missing": 1},
            "safety_security": {"title": "Safety, Leak Shutoff & Perimeter Security", "total": 1, "covered": 0, "missing": 1},
        },
        "blueprints": [
            {"blueprint_id": "bp_1", "pack": "lighting", "alias": "Otis Blueprint: Kitchen Motion", "description": "Motion light.", "covered": True},
            {"blueprint_id": "bp_2", "pack": "lighting", "alias": "Otis Blueprint: Exterior Dusk-to-Dawn", "description": "Porch lights at dusk.", "covered": False, "required_helpers": []},
            {"blueprint_id": "bp_3", "pack": "safety_security", "alias": "Otis Blueprint: Auto Water Shutoff", "description": "Close valve on leak.", "covered": False, "required_helpers": ["input_boolean.water_override"]},
        ],
    }
    text = format_blueprint_audit_response(sample)
    assert "33%" in text
    assert "1/3 baseline blueprints covered, 2 missing" in text
    assert "Exterior Dusk-to-Dawn" in text
    assert "Auto Water Shutoff" in text
    assert "input_boolean.water_override" in text
    assert "Settings → Automations & Scenes → Edit in YAML" in text
