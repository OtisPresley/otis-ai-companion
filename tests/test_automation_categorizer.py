"""Tests for Phase 12B — HA Native Automation Categorizer & Surgical Best-Practice Converter."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import MagicMock, patch


def test_classify_automation_category_covers_all_domains():
    from custom_components.otis_ai.automation_categorizer import classify_automation_category

    assert classify_automation_category("automation.smoke_alarm_alert", alias="Smoke Alarm") == "Safety & Security"
    assert classify_automation_category("automation.kitchen_motion_lights", alias="Kitchen Lights", raw_config={"actions": [{"action": "light.turn_on"}]}) == "Lighting"
    assert classify_automation_category("automation.ecobee_night_setback", raw_config={"actions": [{"action": "climate.set_temperature"}]}) == "Climate & Comfort"
    assert classify_automation_category("automation.house_mode_away", alias="House Mode Away") == "Presence & House Modes"
    assert classify_automation_category("automation.media_quiet_hours", raw_config={"actions": [{"action": "media_player.volume_set"}]}) == "Media & Audio"
    assert classify_automation_category("automation.dryer_cycle_complete", alias="Dryer Done") == "Appliances"
    assert classify_automation_category("automation.solar_peak_load", alias="Peak Load Guard") == "Energy & Power"
    assert classify_automation_category("automation.trash_day_reminder", raw_config={"actions": [{"action": "otis_ai.notify"}]}) == "Notifications & Alerts"
    assert classify_automation_category("automation.daily_db_backup", alias="Nightly Maintenance") == "System & Maintenance"


def test_async_categorize_automations_dry_run_and_apply():
    from custom_components.otis_ai.automation_categorizer import async_categorize_automations

    created_cats: list[SimpleNamespace] = []
    existing_cats = [SimpleNamespace(category_id="cat_lighting", name="Lighting")]

    cat_reg = MagicMock()
    cat_reg.async_list_categories = MagicMock(side_effect=lambda scope="automation": existing_cats + created_cats)

    def _create(scope="automation", name="", icon=None):
        c = SimpleNamespace(category_id=f"cat_{len(created_cats) + 1}", name=name, icon=icon)
        created_cats.append(c)
        return c

    cat_reg.async_create = MagicMock(side_effect=_create)

    ent_entries = {
        "automation.kitchen_lights": SimpleNamespace(entity_id="automation.kitchen_lights", name="Kitchen Lights", categories={}),
        "automation.front_door_lockup": SimpleNamespace(entity_id="automation.front_door_lockup", name="Front Door Lock", categories={}),
        "automation.already_sorted": SimpleNamespace(entity_id="automation.already_sorted", name="Already Sorted", categories={"automation": "cat_custom"}),
    }
    updated_calls: list[tuple[str, dict]] = []
    ent_reg = MagicMock()
    ent_reg.entities = ent_entries
    ent_reg.async_update_entity = MagicMock(side_effect=lambda eid, **kw: updated_calls.append((eid, kw)))

    hass = MagicMock()
    hass.states.get = MagicMock(side_effect=lambda eid: SimpleNamespace(
        entity_id=eid,
        state="on",
        attributes={"friendly_name": ent_entries[eid].name},
    ) if eid in ent_entries else None)

    mock_cr = SimpleNamespace(async_get=lambda _hass: cat_reg)

    with (
        patch("custom_components.otis_ai.automation_categorizer.cr", mock_cr),
        patch("custom_components.otis_ai.automation_categorizer.er.async_get", return_value=ent_reg, create=True),
    ):
        # 1. Dry run previews without mutating registries
        preview = asyncio.run(async_categorize_automations(hass, dry_run=True))
        assert preview["success"] is True
        assert preview["dry_run"] is True
        assert preview["categorized_count"] == 2
        assert preview["skipped_already_categorized"] == 1
        assert "Safety & Security" in preview["categories_created"]
        cat_reg.async_create.assert_not_called()
        ent_reg.async_update_entity.assert_not_called()

        # 2. Apply creates missing category & updates only uncategorized automations
        applied = asyncio.run(async_categorize_automations(hass, dry_run=False, overwrite_existing=False))
        assert applied["success"] is True
        assert applied["categorized_count"] == 2
        assert applied["skipped_already_categorized"] == 1
        cat_reg.async_create.assert_called_once()
        assert len(updated_calls) == 2
        updated_map = {eid: kw["categories"]["automation"] for eid, kw in updated_calls}
        assert updated_map["automation.kitchen_lights"] == "cat_lighting"
        assert updated_map["automation.front_door_lockup"] == "cat_1"


def test_surgical_best_practice_upgrade_preserves_unrelated_logic():
    from custom_components.otis_ai.automation_categorizer import upgrade_automation_best_practices_surgically

    raw_yaml = """
id: "kitchen_auto_42"
alias: "Kitchen Motion Lights"
description: "Custom user lighting automation"
variables:
  custom_dim: 65
triggers:
  - trigger: state
    entity_id: binary_sensor.kitchen_motion
    to: "on"
conditions:
  - condition: numeric_state
    entity_id: sensor.kitchen_lux
    below: 40
actions:
  - action: light.turn_on
    target:
      entity_id: light.kitchen_pendants
    data:
      brightness_pct: "{{ custom_dim }}"
  - delay: "00:02:30"
  - action: notify.mobile_app_phone
    data:
      title: "Kitchen"
      message: "Lights on"
"""
    res = upgrade_automation_best_practices_surgically(
        raw_yaml,
        presence_by_slug={"kitchen": "binary_sensor.otis_presence_kitchen"},
        available_guards={"guest_mode": True, "house_mode": True},
        upgrade_pir=True,
        add_mode=True,
        add_guards=True,
        upgrade_notify=True,
    )
    assert res["success"] is True
    assert res["changed"] is True
    assert res["suggested_category"] == "Lighting"
    assert res["edit_url"] == "/config/automation/edit/kitchen_auto_42"

    kinds = {c["kind"] for c in res["changes"]}
    assert kinds == {"pir_to_otis_presence", "add_mode", "add_house_mode_guard", "upgrade_notify"}

    cfg = res["upgraded_config"]
    # PIR swapped to fused otis_presence_kitchen
    assert cfg["triggers"][0]["entity_id"] == "binary_sensor.otis_presence_kitchen"
    # Missing mode added
    assert cfg["mode"] == "restart"
    # Existing lux condition preserved AND house_mode guard appended
    assert len(cfg["conditions"]) == 2
    assert cfg["conditions"][0]["entity_id"] == "sensor.kitchen_lux"
    assert cfg["conditions"][1]["entity_id"] == "input_select.house_mode"
    # Unrelated variables, templates, and delays completely untouched
    assert cfg["variables"] == {"custom_dim": 65}
    assert cfg["actions"][0]["data"]["brightness_pct"] == "{{ custom_dim }}"
    assert cfg["actions"][1] == {"delay": "00:02:30"}
    # Legacy notify upgraded surgically
    assert cfg["actions"][2]["action"] == "otis_ai.notify"
    assert "binary_sensor.otis_presence_kitchen" in res["upgraded_yaml"]
