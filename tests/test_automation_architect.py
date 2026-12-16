"""Tests for Phase 7 Chunk 7A: Professional Multi-Trigger Router Automation Architect."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import yaml


def _make_state(entity_id: str, state: str = "on", attrs: dict | None = None):
    return SimpleNamespace(entity_id=entity_id, state=state, attributes=attrs or {})


def _make_hass(states_list: list[SimpleNamespace], scripts: set[str] | None = None):
    states_map = {s.entity_id: s for s in states_list}
    script_set = scripts or set()
    hass = MagicMock()
    hass.states = MagicMock()
    hass.states.get = MagicMock(side_effect=lambda eid: states_map.get(eid))
    hass.states.async_all = MagicMock(return_value=list(states_map.values()))
    hass.services = MagicMock()
    hass.services.has_service = MagicMock(
        side_effect=lambda domain, svc: domain == "script" and svc in script_set
    )
    return hass


def test_normalize_and_dump_ha_2026_yaml_no_anchors():
    """Legacy keys normalize to HA 2026 plural/trigger/action syntax with zero YAML anchors."""
    from custom_components.otis_ai.automation_architect import (
        dump_ha_2026_yaml,
        validate_ha_2026_automation,
    )

    shared_target = {"entity_id": ["light.kitchen_main"]}
    legacy_cfg = {
        "alias": "Legacy Test",
        "trigger": [
            {"platform": "state", "entity_id": "binary_sensor.kitchen_motion", "to": "on"},
            {"platform": "state", "entity_id": "binary_sensor.kitchen_motion", "to": "off"},
        ],
        "condition": [],
        "action": [
            {"service": "light.turn_on", "target": shared_target},
            {"service": "light.turn_off", "target": shared_target},
        ],
    }

    yaml_str = dump_ha_2026_yaml(legacy_cfg, default_mode="restart")
    assert "&id001" not in yaml_str
    assert "*id001" not in yaml_str
    assert "triggers:" in yaml_str
    assert "actions:" in yaml_str
    assert "platform:" not in yaml_str
    assert "service:" not in yaml_str
    assert validate_ha_2026_automation(yaml_str) == []


def test_indicator_led_blacklist_filters_ap_and_status_leds():
    """Indicator LEDs (_led, ap_, unifi_, backlight) are excluded while real lights remain."""
    from custom_components.otis_ai.automation_architect import (
        filter_room_lights,
        is_blacklisted_indicator_light,
    )

    assert is_blacklisted_indicator_light("light.study_status_led") is True
    assert is_blacklisted_indicator_light("light.ap_hallway") is True
    assert is_blacklisted_indicator_light("light.unifi_uap_pro") is True
    assert is_blacklisted_indicator_light("light.keypad_backlight") is True
    assert is_blacklisted_indicator_light("light.kitchen_island") is False

    filtered = filter_room_lights([
        "light.kitchen_island",
        "light.kitchen_status_led",
        "light.ap_kitchen",
        "light.kitchen_pendants",
        "switch.not_a_light",
    ])
    assert filtered == ["light.kitchen_island", "light.kitchen_pendants"]


def test_presence_lighting_router_with_guards_and_smooth_ramp():
    """Presence lighting router enforces LED blacklist, sun/house-mode/state guards, restart mode, and smooth ramp."""
    from custom_components.otis_ai.automation_architect import (
        AutomationArchitect,
        validate_ha_2026_automation,
    )

    hass = _make_hass(
        states_list=[
            _make_state("sun.sun", "below_horizon", {"elevation": -4.0}),
            _make_state("input_select.house_mode", "Home"),
            _make_state("light.office_ceiling", "off", {"friendly_name": "Office Ceiling"}),
            _make_state("light.ap_office", "on", {"friendly_name": "AP Office LED"}),
        ],
        scripts={"smooth_brightness_ramp"},
    )

    architect = AutomationArchitect(hass)
    auto = architect.build_presence_lighting_router(
        room_name="Office",
        presence_entities=["binary_sensor.otis_presence_office"],
        light_entities=["light.office_ceiling", "light.ap_office"],
        vacancy_minutes=7,
    )
    yaml_str = architect.to_yaml(auto)

    assert validate_ha_2026_automation(yaml_str) == []
    parsed = yaml.safe_load(yaml_str)
    assert parsed["mode"] == "restart"
    assert [t["id"] for t in parsed["triggers"]] == ["occupied", "vacant"]
    assert "light.ap_office" not in yaml_str
    assert "script.smooth_brightness_ramp" in yaml_str
    assert "sun.sun" in yaml_str
    assert "input_select.house_mode" in yaml_str


def test_spatial_migration_router_enforces_from_area_and_to_area():
    """Spatial migration router includes explicit from_area/to_area attribute conditions and queued mode."""
    from custom_components.otis_ai.automation_architect import (
        AutomationArchitect,
        validate_ha_2026_automation,
    )

    hass = _make_hass([_make_state("sun.sun", "below_horizon", {"elevation": -2.0})])
    architect = AutomationArchitect(hass)
    auto = architect.build_spatial_migration_router(
        source_area="Living Room",
        target_area="Kitchen",
        target_lights=["light.kitchen_island", "light.kitchen_status_led"],
        source_lights=["light.living_room_lamp"],
    )
    yaml_str = architect.to_yaml(auto)

    assert validate_ha_2026_automation(yaml_str) == []
    parsed = yaml.safe_load(yaml_str)
    assert parsed["mode"] == "queued"
    assert parsed["max"] == 10
    assert "attribute: from_area" in yaml_str
    assert "state: living_room" in yaml_str
    assert "attribute: to_area" in yaml_str
    assert "state: kitchen" in yaml_str
    assert "light.kitchen_status_led" not in yaml_str


def test_notification_router_prefers_discovered_notify_router_and_validator_catches_bad():
    """Notification router uses script.notify_router when discovered, and validator flags legacy/LED violations."""
    from custom_components.otis_ai.automation_architect import (
        AutomationArchitect,
        validate_ha_2026_automation,
    )

    hass = _make_hass([], scripts={"notify_router"})
    architect = AutomationArchitect(hass)
    auto = architect.build_notification_router_automation(
        alias="Otis: Door Left Open",
        description="Alert when garage door stays open.",
        triggers=[{"id": "door_open", "trigger": "state", "entity_id": "cover.garage", "to": "open", "for": {"minutes": 10}}],
        title="Garage Open",
        message="Garage door has been open for 10 minutes.",
    )
    yaml_str = architect.to_yaml(auto)
    assert validate_ha_2026_automation(yaml_str) == []
    assert "action: script.notify_router" in yaml_str

    # Verify validator catches known-bad legacy + indicator LED + anchor inputs
    bad_yaml = (
        "alias: Bad\n"
        "trigger:\n"
        "  - platform: state\n"
        "    entity_id: binary_sensor.x\n"
        "action:\n"
        "  - service: light.turn_on\n"
        "    target: &id001\n"
        "      entity_id: light.ap_hallway\n"
    )
    bad_issues = validate_ha_2026_automation(bad_yaml)
    assert len(bad_issues) >= 3


def test_upgrade_proactive_payload_wires_router_scripts_and_strips_leds():
    """upgrade_proactive_automation_payload upgrades legacy cards, strips indicator LEDs, and wires user router scripts."""
    from custom_components.otis_ai.automation_architect import (
        dump_ha_2026_yaml,
        upgrade_proactive_automation_payload,
        validate_ha_2026_automation,
    )

    hass = _make_hass(
        [],
        scripts={"notify_router", "smooth_brightness_ramp"},
    )
    legacy_card = {
        "alias": "Evening Ramp & Notify",
        "trigger": [{"platform": "state", "entity_id": "binary_sensor.hall_motion", "to": "on"}],
        "action": [
            {
                "service": "light.turn_on",
                "target": {"entity_id": ["light.hall_ceiling", "light.ap_hallway"]},
                "data": {"brightness_pct": 75, "transition": 4},
            },
            {
                "service": "persistent_notification.create",
                "data": {"title": "Hall Active", "message": "Motion detected"},
            },
        ],
    }

    upgraded = upgrade_proactive_automation_payload(hass, legacy_card)
    yaml_str = dump_ha_2026_yaml(upgraded)
    assert validate_ha_2026_automation(yaml_str) == []
    assert "light.ap_hallway" not in yaml_str
    assert "action: script.smooth_brightness_ramp" in yaml_str
    assert "action: script.notify_router" in yaml_str
    assert "persistent_notification.create" not in yaml_str

