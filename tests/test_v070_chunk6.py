"""Unit tests for Otis AI Companion v0.7.0 Chunk 6: Best Practices Architecture, Blueprint Intelligence & Snapshots."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
import random
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock


REPO_ROOT = Path(__file__).resolve().parent.parent
COMPONENT_DIR = REPO_ROOT / "custom_components" / "otis_ai"
FRONTEND_DIR = COMPONENT_DIR / "frontend"


def test_classify_ha_host_profile_and_decision_matrix():
    """Host hardware classifier accurately separates constrained / standard / high_performance tiers."""
    from custom_components.otis_ai.best_practices_advisor import (
        build_ha_architecture_guide,
        classify_ha_host_profile,
        format_architecture_prompt_guidance,
    )

    low = classify_ha_host_profile(cpu_cores=2, ram_total_gb=3.8, disk_free_gb=20.0)
    assert low["tier"] == "constrained"
    assert low["recorder_commit_interval_s"] == 60
    assert low["max_recommended_parallel"] == 4

    mid = classify_ha_host_profile(cpu_cores=4, ram_total_gb=8.0)
    assert mid["tier"] == "constrained"  # <= 4 cores

    std = classify_ha_host_profile(cpu_cores=6, ram_total_gb=8.0)
    assert std["tier"] == "standard"
    assert std["recorder_commit_interval_s"] == 30

    high = classify_ha_host_profile(cpu_cores=16, ram_total_gb=15.4, disk_free_gb=1200.0)
    assert high["tier"] == "high_performance"
    assert high["max_recommended_parallel"] == 16

    guide = build_ha_architecture_guide(high)
    assert "small_vs_complex" in guide
    assert "scripts_vs_scenes_vs_helpers" in guide
    assert "blueprints_vs_native" in guide

    prompt = format_architecture_prompt_guidance({"cpu_cores": 16, "ram_total_gb": 15.4})
    assert "High Performance" in prompt
    assert "plaintext alarm PINs" in prompt


def test_audit_ha_architecture_detects_blueprints_legacy_routers_and_split_pairs():
    """Architecture auditor flags 1-2 instance blueprint conversions, legacy router scripts, and split ON/OFF pairs."""
    from custom_components.otis_ai.best_practices_advisor import audit_ha_architecture

    autos_raw = [
        {"alias": "Alarm System", "use_blueprint": {"path": "alarm/alarm_system.yaml", "input": {}}},
        {"alias": "SleepIQ Bed", "use_blueprint": {"path": "sleepiq/sleepiq_climate.yaml", "input": {}}},
        {"alias": "Porch Light On", "platform": "sun", "action": [{"service": "script.lighting_router"}]},
        {"alias": "Porch Light Off", "trigger": [], "action": [{"action": "light.turn_off"}]},
        {"alias": "Old Notify", "action": [{"action": "script.notify_router"}]},
    ]
    cap_map = {
        "local_llm": {"cpu_cores": 16, "ram_total_gb": 15.4},
        "entities": [
            {"entity_id": "automation.alarm_system", "domain": "automation"},
            {"entity_id": "automation.porch_on", "domain": "automation"},
            {"entity_id": "script.notify_router", "domain": "script"},
            {"entity_id": "scene.movie_night", "domain": "scene"},
            {"entity_id": "input_select.house_mode", "domain": "input_select"},
        ],
    }
    res = audit_ha_architecture(None, cap_map, automations_raw=autos_raw)
    assert res["host_profile"]["tier"] == "high_performance"
    assert res["counts"]["blueprints_used"] == 2
    assert res["counts"]["helpers"] == 1
    assert res["counts"]["scenes"] == 1
    assert "lighting_router" in res["legacy_router_refs"]
    assert "notify_router" in res["legacy_router_refs"]
    assert len(res["split_on_off_pairs"]) == 1
    bp_paths = {c["blueprint_path"] for c in res["blueprint_conversion_candidates"]}
    assert bp_paths == {"alarm/alarm_system.yaml", "sleepiq/sleepiq_climate.yaml"}
    assert all(c["recommendation"] == "convert_to_native" for c in res["blueprint_conversion_candidates"])


def test_extracted_blueprint_intelligence_generators_and_determinism():
    """All 4 extracted blueprint patterns synthesize valid HA 2026 YAML, respect units, strip PINs, and stay deterministic."""
    from custom_components.otis_ai.home_blueprint_auditor import audit_home_blueprint

    entities = [
        {"entity_id": "person.jamie", "domain": "person", "name": "Jamie", "state": "home"},
        {"entity_id": "sun.sun", "domain": "sun", "name": "Sun", "state": "below_horizon"},
        {"entity_id": "calendar.seasons", "domain": "calendar", "name": "Seasons", "state": "off"},
        {"entity_id": "weather.home", "domain": "weather", "name": "Home Weather", "state": "cloudy"},
        {"entity_id": "climate.downstairs", "domain": "climate", "name": "Downstairs", "state": "heat_cool"},
        {"entity_id": "light.great_room", "domain": "light", "name": "Great Room", "state": "off", "area_id": "great_room"},
        {"entity_id": "alarm_control_panel.alarmo", "domain": "alarm_control_panel", "name": "Alarmo", "state": "disarmed"},
        {"entity_id": "binary_sensor.sleepnumber_side_a_in_bed", "domain": "binary_sensor", "name": "Side A In Bed", "state": "off"},
        {"entity_id": "select.sleepnumber_side_a_core_climate", "domain": "select", "name": "Core Climate", "state": "Off"},
        {"entity_id": "number.sleepnumber_side_a_core_climate_timer", "domain": "number", "name": "Core Climate Timer", "state": "600"},
        {"entity_id": "select.sleepnumber_side_a_foot_warmer", "domain": "select", "name": "Foot Warmer", "state": "Off"},
    ]
    cap_a = {"areas": {"great_room": {"name": "Great Room"}}, "entities": list(entities)}
    cap_b = {"areas": {"great_room": {"name": "Great Room"}}, "entities": list(entities)}
    random.Random(99).shuffle(cap_b["entities"])

    res_a = audit_home_blueprint(None, cap_a)
    res_b = audit_home_blueprint(None, cap_b)
    assert json.dumps(res_a, sort_keys=True) == json.dumps(res_b, sort_keys=True)

    by_id = {bp["blueprint_id"]: bp for bp in res_a["blueprints"]}
    expected = {
        "bp_climate_5band_outdoor_offsets",
        "bp_climate_smart_bed_phased_core",
        "bp_security_unified_presence_bedtime_alarm",
        "bp_lighting_sun_elevation_adaptive",
    }
    assert expected.issubset(set(by_id.keys()))

    for eid in expected:
        assert by_id[eid]["validation_errors"] == [], f"{eid} errors: {by_id[eid]['validation_errors']}"

    assert "desired_mode" in by_id["bp_climate_5band_outdoor_offsets"]["yaml"]
    assert "600" in by_id["bp_climate_smart_bed_phased_core"]["yaml"]
    assert "wait_for_trigger" in by_id["bp_climate_smart_bed_phased_core"]["yaml"]
    assert "otis_ai.ambient_lighting" in by_id["bp_lighting_sun_elevation_adaptive"]["yaml"]
    assert "calendar.get_events" in by_id["bp_lighting_sun_elevation_adaptive"]["yaml"]
    assert "open_sensors" in by_id["bp_security_unified_presence_bedtime_alarm"]["yaml"]
    assert "code:" not in by_id["bp_security_unified_presence_bedtime_alarm"]["yaml"].lower()

    # Metric (°C) unit adaptation check
    hass_c = SimpleNamespace(config=SimpleNamespace(units=SimpleNamespace(temperature_unit="°C")))
    res_c = audit_home_blueprint(hass_c, cap_a)
    c_bp = next(bp for bp in res_c["blueprints"] if bp["blueprint_id"] == "bp_climate_5band_outdoor_offsets")
    assert "°C" in c_bp["description"]
    assert "20.5" in c_bp["yaml"]


def test_config_snapshot_manager_scrubs_secrets_and_caps_at_50():
    """ConfigSnapshotManager saves, lists, marks reverted, deletes, scrubs PINs/secrets, and caps storage at 50."""
    from custom_components.otis_ai.config_snapshot_manager import MAX_SNAPSHOTS, ConfigSnapshotManager

    saved_data: list[dict] = []
    mgr = ConfigSnapshotManager(SimpleNamespace())
    mgr._store = MagicMock(
        async_load=AsyncMock(return_value=None),
        async_save=AsyncMock(side_effect=lambda d: saved_data.append(d)),
    )

    res = asyncio.run(
        mgr.async_save_snapshot(
            target_type="automation",
            target_id="auto_test_1",
            alias="Test Auto",
            suggestion_id="sugg_1",
            existed_before=True,
            previous_config={"alias": "Old", "alarm_code": "1234", "api_key": "sk-secret"},
            applied_config={"alias": "New", "pin": "9876"},
        )
    )
    assert res["success"] is True
    snap = res["snapshot"]
    assert snap["previous_config"]["alarm_code"] == "[REDACTED]"
    assert snap["previous_config"]["api_key"] == "[REDACTED]"
    assert snap["applied_config"]["pin"] == "[REDACTED]"
    assert "1234" not in json.dumps(saved_data)
    assert "9876" not in json.dumps(saved_data)

    rev = asyncio.run(mgr.async_mark_reverted(snap["snapshot_id"]))
    assert rev["success"] is True and rev["snapshot"]["reverted"] is True

    # Cap at 50 retained snapshots
    for i in range(MAX_SNAPSHOTS + 5):
        asyncio.run(
            mgr.async_save_snapshot(
                target_type="automation",
                target_id=f"auto_{i}",
                alias=f"Auto {i}",
            )
        )
    all_snaps = asyncio.run(mgr.async_list_snapshots(limit=50))
    assert len(all_snaps) == MAX_SNAPSHOTS

    del_res = asyncio.run(mgr.async_delete_snapshot(all_snaps[0]["snapshot_id"]))
    assert del_res["success"] is True


def test_chunk6_translations_and_frontend_snapshot_ui():
    """All 10 translation files define Chunk 6 services and frontend exposes snapshot/revert + architecture UI."""
    trans_files = sorted((COMPONENT_DIR / "translations").glob("*.json"))
    assert len(trans_files) == 10
    for tf in trans_files:
        data = json.loads(tf.read_text(encoding="utf-8"))
        assert "audit_ha_architecture" in data["services"], f"Missing audit_ha_architecture in {tf.name}"
        assert "snapshot_recommendation" in data["services"], f"Missing snapshot_recommendation in {tf.name}"

    modals_js = (FRONTEND_DIR / "card-modals.js").read_text(encoding="utf-8")
    tabs_js = (FRONTEND_DIR / "card-tabs.js").read_text(encoding="utf-8")
    card_js = (FRONTEND_DIR / "otis-companion-card.js").read_text(encoding="utf-8")

    assert "Auto-snapshot before apply" in modals_js
    assert "HA Architecture Best Practices" in tabs_js
    assert "btn-run-arch-audit" in tabs_js and "btn-run-arch-audit" in card_js
    assert "btn-revert-snapshot" in tabs_js and "btn-revert-snapshot" in card_js
    assert "snapshot_recommendation" in card_js
    assert "audit_ha_architecture" in card_js
