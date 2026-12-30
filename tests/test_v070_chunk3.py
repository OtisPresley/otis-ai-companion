"""Unit tests for Otis AI Companion v0.7.0 Chunk 1/2 polish fixes + Chunk 3 dynamic auto-discovery."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock


REPO_ROOT = Path(__file__).resolve().parent.parent
COMPONENT_DIR = REPO_ROOT / "custom_components" / "otis_ai"
FRONTEND_DIR = COMPONENT_DIR / "frontend"


def test_device_status_query_rejects_troubleshooting_prompts():
    """LocalSystemBroker fast path must never hijack troubleshooting or 'why' questions."""
    from custom_components.otis_ai.local_system_broker import is_device_status_query

    assert is_device_status_query("Why am I getting double notifications for HA Core updates?") is False
    assert is_device_status_query("How does the kitchen theme restore work?") is False
    assert is_device_status_query("What is the status of the dryer?") is True


def test_door_window_fast_path_excludes_connectivity_outlets():
    """Outlet cloud connection binary_sensors must never be reported as open doors/windows."""
    from custom_components.otis_ai.local_fast_path import resolve_local_fast_path

    states = [
        SimpleNamespace(
            entity_id="binary_sensor.foyer_door_outlet_cloud_connection",
            state="on",
            attributes={"friendly_name": "Foyer Door Outlet Cloud connection", "device_class": "connectivity"},
        ),
        SimpleNamespace(
            entity_id="binary_sensor.front_door_contact",
            state="off",
            attributes={"friendly_name": "Front Door Contact", "device_class": "door"},
        ),
        SimpleNamespace(
            entity_id="binary_sensor.study_window",
            state="off",
            attributes={"friendly_name": "Study Window", "device_class": "window"},
        ),
    ]
    hass = SimpleNamespace(states=SimpleNamespace(async_all=lambda dom=None: states))
    res = resolve_local_fast_path(
        hass, "Are any doors or windows open?", {"areas": {}, "entities": []}, [], [], False
    )
    assert res is not None
    speech, _ = res
    assert "foyer_door_outlet_cloud_connection" not in speech.lower()
    assert "closed" in speech.lower()
    assert "**2**" in speech


def test_tablet_popup_uses_wide_size_and_dismiss_button():
    """Browser Mod tablet popups use wide layout and include an explicit Dismiss Alert button."""
    from custom_components.otis_ai.notification_broker import NotificationBroker

    async_call = AsyncMock()
    hass = SimpleNamespace(
        services=SimpleNamespace(has_service=lambda d, s: d == "browser_mod" and s == "popup", async_call=async_call),
        states=SimpleNamespace(
            async_all=lambda dom=None: (
                [SimpleNamespace(entity_id="sensor.study_tablet_browser_id", state="tab_study", attributes={"friendly_name": "Study Tablet Browser ID"})]
                if dom == "sensor"
                else []
            )
        ),
    )
    broker = NotificationBroker(hass)
    popped = asyncio.run(
        broker._async_dispatch_tablet_popups(
            title="Test Alert", message="Hello", severity="warning", camera_entity_id=None, signed_url=None
        )
    )
    assert popped == ["browser_mod:tab_study"]
    payload = async_call.call_args.args[2]
    assert payload["size"] == "wide"
    cards = payload["content"]["cards"]
    assert any(
        c.get("type") == "button"
        and c.get("name") == "Dismiss Alert"
        and c.get("tap_action", {}).get("browser_mod", {}).get("service") == "browser_mod.close_popup"
        for c in cards
    )


def test_ambient_broker_reads_admin_rules_and_custom_profiles():
    """AmbientBroker reads thresholds and custom profiles dynamically from rules_manager."""
    from custom_components.otis_ai.ambient_broker import AmbientBroker

    rules = {
        "quiet_hours_enabled": False,
        "ambient_lighting_inside_on_below": 6.0,
        "ambient_lighting_cloudy_offset_deg": 2.0,
        "ambient_lighting_custom_profiles": {
            "cinema": {"sun_on_below": 12.0, "sun_off_above": 15.0, "block_when_in_bed": False, "block_during_quiet_hours": False}
        },
        "ambient_covers_open_tilt": 60,
        "ambient_covers_deadband_pct": 5,
    }
    state_map = {
        "sun.sun": SimpleNamespace(entity_id="sun.sun", state="above_horizon", attributes={"elevation": 10.0, "azimuth": 150.0}),
        "weather.home": SimpleNamespace(entity_id="weather.home", state="cloudy", attributes={}),
        "cover.study_blinds": SimpleNamespace(entity_id="cover.study_blinds", state="open", attributes={"current_tilt_position": 20}),
    }
    hass = SimpleNamespace(
        states=SimpleNamespace(
            get=lambda eid: state_map.get(eid),
            async_all=lambda dom=None: [v for k, v in state_map.items() if not dom or k.startswith(f"{dom}.")],
        ),
        services=SimpleNamespace(async_call=AsyncMock()),
    )
    broker = AmbientBroker(hass, rules_manager=MagicMock(get_rules=lambda: rules))

    res_custom = asyncio.run(broker.async_evaluate_and_control_lighting(profile="cinema", action="evaluate"))
    assert res_custom["success"] is True
    assert res_custom["allowed"] is True
    assert res_custom["effective_threshold"] == 14.0

    res_cov = asyncio.run(broker.async_control_covers(targets=["cover.study_blinds"], cover_type="tilt", profile="auto"))
    assert res_cov["target_value"] == 60
    assert res_cov["moved_entities"] == ["cover.study_blinds"]


def test_composite_appliance_auto_discovers_multi_domain_robot_cleaner():
    """Multi-entity vacuum/remote/light/select/number/button devices become rich composite cards with zero vendor hardcoding."""
    from custom_components.otis_ai.appliance_cards import build_composite_appliance_cards

    entities = [
        {"entity_id": "vacuum.pool_bot", "domain": "vacuum", "platform": "generic_pool_brand", "device_id": "dev_bot", "name": "Pool Bot"},
        {"entity_id": "remote.pool_bot", "domain": "remote", "platform": "generic_pool_brand", "device_id": "dev_bot", "name": "Pool Bot Remote"},
        {"entity_id": "light.pool_bot_led", "domain": "light", "platform": "generic_pool_brand", "device_id": "dev_bot", "name": "Pool Bot LED"},
        {"entity_id": "select.pool_bot_mode", "domain": "select", "platform": "generic_pool_brand", "device_id": "dev_bot", "name": "Clean Mode"},
        {"entity_id": "number.pool_bot_cycle", "domain": "number", "platform": "generic_pool_brand", "device_id": "dev_bot", "name": "Cycle Time"},
        {"entity_id": "button.pool_bot_reset", "domain": "button", "platform": "generic_pool_brand", "device_id": "dev_bot", "name": "Reset Filter"},
        {"entity_id": "sensor.pool_bot_status", "domain": "sensor", "platform": "generic_pool_brand", "device_id": "dev_bot", "name": "Status"},
    ]
    device_meta = {"dev_bot": {"name": "Pool Bot", "model": "HydroX", "manufacturer": "GenericBrand"}}
    cards, claimed = build_composite_appliance_cards(entities, device_meta, is_sections=False, use_custom_card=True)
    assert len(cards) == 1
    assert "vacuum.pool_bot" in claimed
    assert "remote.pool_bot" in claimed
    controls = cards[0]["entities"]["controls"]
    assert "vacuum.pool_bot" in controls
    assert "remote.pool_bot" in controls
    assert "button.pool_bot_reset" in controls


def test_no_hardcoded_poolio_or_mydolphin_in_discovery_and_frontend_contracts():
    """Verify zero hardcoded poolio/mydolphin_plus literals remain and universal UI handlers exist."""
    dm_py = (COMPONENT_DIR / "dashboard_manager.py").read_text(encoding="utf-8")
    rc_py = (COMPONENT_DIR / "room_canvas.py").read_text(encoding="utf-8")
    tabs_js = (FRONTEND_DIR / "card-tabs.js").read_text(encoding="utf-8")
    modals_js = (FRONTEND_DIR / "card-modals.js").read_text(encoding="utf-8")
    card_js = (FRONTEND_DIR / "otis-companion-card.js").read_text(encoding="utf-8")

    assert "poolio" not in dm_py.lower()
    assert "mydolphin_plus" not in dm_py.lower()
    assert "poolio" not in rc_py.lower()
    assert "room-domain-action" in tabs_js
    assert "room-domain-action" in card_js
    assert "data-service=\"start_mowing\"" in tabs_js
    assert "data-service=\"return_to_base\"" in tabs_js
    assert "rules-ambient-input" in modals_js
    assert "rules-ambient-input" in card_js
    assert "notification_intake_alarm_triggered" in modals_js
    assert "persistNativeThemeChoice" in card_js


def test_collect_command_center_valid_eids_retains_offline_appliance_devices():
    """Seasonal or slow-connecting vacuum/remote devices and their siblings stay visible in Command Center."""
    from custom_components.otis_ai.dashboard_manager import DashboardManager

    dm = DashboardManager(SimpleNamespace(data={}))
    entities = [
        {"entity_id": "vacuum.pool_bot", "domain": "vacuum", "device_id": "dev_pool", "state": "unavailable", "disabled_by": None, "hidden_by": None},
        {"entity_id": "remote.pool_bot", "domain": "remote", "device_id": "dev_pool", "state": "unknown", "disabled_by": None, "hidden_by": None},
        {"entity_id": "number.pool_bot_cycle", "domain": "number", "device_id": "dev_pool", "state": "unavailable", "disabled_by": None, "hidden_by": None},
        {"entity_id": "sensor.pool_bot_status", "domain": "sensor", "device_id": "dev_pool", "state": "unavailable", "disabled_by": None, "hidden_by": None},
        {"entity_id": "sensor.pool_bot_disabled", "domain": "sensor", "device_id": "dev_pool", "state": "unavailable", "disabled_by": "user", "hidden_by": None},
        {"entity_id": "sensor.random_dead", "domain": "sensor", "device_id": "dev_other", "state": "unavailable", "disabled_by": None, "hidden_by": None},
    ]
    valid = dm._collect_command_center_valid_eids(entities)
    assert "vacuum.pool_bot" in valid
    assert "remote.pool_bot" in valid
    assert "number.pool_bot_cycle" in valid
    assert "sensor.pool_bot_status" in valid
    assert "sensor.pool_bot_disabled" not in valid
    assert "sensor.random_dead" not in valid


def test_offline_pool_robot_renders_composite_card_in_climate_and_both_dashboards():
    """Offline multi-entity pool robot consolidates into pool_cleaner appliance card in Climate & Backyard on both dashboards."""
    from custom_components.otis_ai.dashboard_manager import DashboardManager

    dm = DashboardManager(SimpleNamespace(data={}))
    dev_id = "dev_pool_bot"
    dm._resolve_device_meta = lambda _ids: {
        dev_id: {"name": "Pool Bot", "model": "HydroX", "manufacturer": "GenericBrand"}
    }
    entities = [
        {"entity_id": "vacuum.pool_bot", "domain": "vacuum", "platform": "generic_pool_brand", "device_id": dev_id, "area_id": "backyard", "name": "Pool Bot", "state": "unavailable", "disabled_by": None, "hidden_by": None},
        {"entity_id": "remote.pool_bot", "domain": "remote", "platform": "generic_pool_brand", "device_id": dev_id, "area_id": "backyard", "name": "Pool Bot Remote", "state": "unavailable", "disabled_by": None, "hidden_by": None},
        {"entity_id": "light.pool_bot_led", "domain": "light", "platform": "generic_pool_brand", "device_id": dev_id, "area_id": "backyard", "name": "Pool Bot LED", "state": "unavailable", "disabled_by": None, "hidden_by": None, "entity_category": "config"},
        {"entity_id": "select.pool_bot_mode", "domain": "select", "platform": "generic_pool_brand", "device_id": dev_id, "area_id": "backyard", "name": "Clean Mode", "state": "unavailable", "disabled_by": None, "hidden_by": None, "entity_category": "config"},
        {"entity_id": "number.pool_bot_cycle", "domain": "number", "platform": "generic_pool_brand", "device_id": dev_id, "area_id": "backyard", "name": "Cycle Time", "state": "unavailable", "disabled_by": None, "hidden_by": None},
        {"entity_id": "button.pool_bot_reset", "domain": "button", "platform": "generic_pool_brand", "device_id": dev_id, "area_id": "backyard", "name": "Reset Filter", "state": "unknown", "disabled_by": None, "hidden_by": None, "entity_category": "config"},
        {"entity_id": "sensor.pool_bot_status", "domain": "sensor", "platform": "generic_pool_brand", "device_id": dev_id, "area_id": "backyard", "name": "Status", "state": "unavailable", "disabled_by": None, "hidden_by": None},
    ]
    cap_map = {
        "areas": {"backyard": {"name": "Backyard", "entities": [e["entity_id"] for e in entities]}},
        "entities": entities,
        "media_topology": {},
        "security_topology": {},
        "energy_topology": {},
    }

    climate_cards = dm._build_climate_view_cards(cap_map, dashboard_url_path="command-center")
    sd = climate_cards[0]["studio_data"]
    assert len(sd["pool_appliances"]) == 1
    assert sd["pool_appliances"][0]["appliance_kind"] == "pool_cleaner"
    assert sd["pool_appliances"][0]["mode"] == "appliance"
    assert sd["pool_controls"] == []
    assert sd["pool_telemetry"] == []

    user_cfg = dm._build_user_command_center_dashboard_config(capability_map=cap_map)
    user_backyard = next(v for v in user_cfg["views"] if v.get("path") == "area_backyard")
    user_apps = user_backyard["cards"][0]["room_data"]["appliances"]
    assert any(a["appliance_kind"] == "pool_cleaner" for a in user_apps)

    admin_cfg = dm._build_otis_companion_dashboard_config(capability_map=cap_map)
    admin_backyard = next(v for v in admin_cfg["views"] if v.get("path") == "area_backyard")
    admin_apps = admin_backyard["cards"][0]["room_data"]["appliances"]
    assert any(a["appliance_kind"] == "pool_cleaner" for a in admin_apps)


def test_internal_helpers_excluded_from_room_controls():
    """Automation scratchpad/state-memory helpers stay out of room controls while real controls remain."""
    from custom_components.otis_ai.room_canvas import build_unified_room_payload, is_internal_helper_entity

    entities = [
        {"entity_id": "input_number.pool_free_chlorine_last", "domain": "input_number", "state": "3.0"},
        {"entity_id": "input_text.pool_ph_alert", "domain": "input_text", "state": "ok"},
        {"entity_id": "input_datetime.last_notified_gym_diffuser_slot_1", "domain": "input_datetime", "state": "2026-12-29 08:00:00"},
        {"entity_id": "input_boolean.garage_arrival_lockout", "domain": "input_boolean", "state": "off"},
        {"entity_id": "input_select.pool_colors", "domain": "input_select", "state": "Blue"},
        {"entity_id": "input_boolean.movie_time", "domain": "input_boolean", "state": "off"},
    ]
    assert is_internal_helper_entity(entities[0]) is True
    assert is_internal_helper_entity(entities[1]) is True
    assert is_internal_helper_entity(entities[2]) is True
    assert is_internal_helper_entity(entities[3]) is True
    assert is_internal_helper_entity(entities[4]) is False
    assert is_internal_helper_entity(entities[5]) is False

    room_data, _ = build_unified_room_payload(
        "backyard",
        "Backyard",
        entities,
        {},
        controllable_domains={"input_number", "input_text", "input_datetime", "input_boolean", "input_select"},
    )
    assert "input_number.pool_free_chlorine_last" not in room_data["controls"]["extra"]
    assert "input_text.pool_ph_alert" not in room_data["controls"]["extra"]
    assert "input_datetime.last_notified_gym_diffuser_slot_1" not in room_data["controls"]["extra"]
    assert "input_boolean.garage_arrival_lockout" not in room_data["controls"]["presets"]
    assert "input_select.pool_colors" in room_data["controls"]["extra"]
    assert "input_boolean.movie_time" in room_data["controls"]["presets"]


def test_door_window_filters_exclude_appliance_doors_and_doorbell_visitor():
    """Both local_fast_path and spatial_manager count only perimeter door/window sensors."""
    from custom_components.otis_ai.local_fast_path import resolve_local_fast_path
    from custom_components.otis_ai.spatial_manager import is_contact_sensor

    states = [
        SimpleNamespace(entity_id="binary_sensor.foyer_front_door_contact_door", state="off", attributes={"friendly_name": "Front Door", "device_class": "door"}),
        SimpleNamespace(entity_id="binary_sensor.great_room_sliding_door_contact_door", state="off", attributes={"friendly_name": "Sliding Door", "device_class": "door"}),
        SimpleNamespace(entity_id="binary_sensor.mudroom_back_door_contact_door", state="off", attributes={"friendly_name": "Back Door", "device_class": "door"}),
        SimpleNamespace(entity_id="binary_sensor.mudroom_garage_door_contact_door", state="off", attributes={"friendly_name": "Garage Door", "device_class": "door"}),
        SimpleNamespace(entity_id="binary_sensor.great_room_kitchen_fridge_door_open", state="off", attributes={"friendly_name": "Fridge door open", "device_class": "door"}),
        SimpleNamespace(entity_id="binary_sensor.great_room_kitchen_freezer_door_open", state="off", attributes={"friendly_name": "Freezer door open", "device_class": "door"}),
        SimpleNamespace(entity_id="binary_sensor.great_room_kitchen_flex_zone_door_open", state="off", attributes={"friendly_name": "Flex zone door open", "device_class": "door"}),
        SimpleNamespace(entity_id="binary_sensor.front_doorbell_visitor", state="off", attributes={"friendly_name": "Front Doorbell Visitor"}),
    ]
    hass = SimpleNamespace(states=SimpleNamespace(async_all=lambda dom=None: states))
    res = resolve_local_fast_path(
        hass, "Are any doors or windows open?", {"areas": {}, "entities": []}, [], [], False
    )
    assert res is not None
    speech, _ = res
    assert "**4**" in speech
    assert "closed" in speech.lower()

    assert is_contact_sensor("binary_sensor.foyer_front_door_contact_door") is True
    assert is_contact_sensor("binary_sensor.great_room_kitchen_fridge_door_open") is False
    assert is_contact_sensor("binary_sensor.great_room_kitchen_freezer_door_open") is False
    assert is_contact_sensor("binary_sensor.great_room_kitchen_flex_zone_door_open") is False
    assert is_contact_sensor("binary_sensor.front_doorbell_visitor") is False


def test_dedicated_ambient_rules_tab_and_custom_profiles_editor():
    """Ambient Broker controls live in their own dedicated Rules tab with tilt & JSON custom profile editing."""
    modals_js = (FRONTEND_DIR / "card-modals.js").read_text(encoding="utf-8")
    card_js = (FRONTEND_DIR / "otis-companion-card.js").read_text(encoding="utf-8")

    assert 'id="rules-tab-ambient"' in modals_js
    assert "_renderRulesAmbientTab(rules)" in modals_js
    assert "ambient_covers_open_tilt" in modals_js
    assert "ambient_covers_glare_tilt" in modals_js
    assert "ambient_covers_closed_tilt" in modals_js
    assert "rules-input-ambient-custom-profiles" in modals_js
    assert '"ambient"' in card_js
    assert "rules-input-ambient-custom-profiles" in card_js
