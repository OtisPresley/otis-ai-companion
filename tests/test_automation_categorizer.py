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


def test_categorize_automations_scripts_and_scenes_multi_scope():
    """Verify multi-scope categorization across automation, script, and scene + uncategorized counting."""
    import asyncio
    from types import SimpleNamespace
    from unittest.mock import MagicMock, patch
    from custom_components.otis_ai.automation_categorizer import (
        async_categorize_automations,
        count_uncategorized_items,
    )

    created_cats: list[tuple[str, str]] = []
    updated_ents: dict[str, dict[str, str]] = {}

    class _FakeCatReg:
        def __init__(self):
            self._by_scope: dict[str, list[object]] = {}

        def async_list_categories(self, scope: str):
            return list(self._by_scope.get(scope, []))

        def async_create(self, *, scope: str, name: str, icon: str = ""):
            cid = f"{scope}_{len(self._by_scope.get(scope, [])) + 1}"
            obj = SimpleNamespace(category_id=cid, name=name, icon=icon)
            self._by_scope.setdefault(scope, []).append(obj)
            created_cats.append((scope, name))
            return obj

    fake_ent_reg = MagicMock()
    fake_ent_reg.entities = {
        "automation.kitchen_lights": SimpleNamespace(entity_id="automation.kitchen_lights", name="Kitchen Lights", categories={}),
        "script.notify_router": SimpleNamespace(entity_id="script.notify_router", name="Notify Router", categories={}),
        "scene.movie_night": SimpleNamespace(entity_id="scene.movie_night", name="Movie Night", categories={}),
        "script.already_done": SimpleNamespace(entity_id="script.already_done", name="Already Done", categories={"script": "cat_existing"}),
    }

    def _update_entity(eid: str, *, categories: dict[str, str]):
        updated_ents[eid] = dict(categories)
        fake_ent_reg.entities[eid].categories = dict(categories)

    fake_ent_reg.async_update_entity = MagicMock(side_effect=_update_entity)
    fake_cat_reg = _FakeCatReg()

    hass = MagicMock()
    hass.states = MagicMock()
    hass.states.get = MagicMock(return_value=None)

    with (
        patch("custom_components.otis_ai.automation_categorizer.cr") as mock_cr,
        patch("custom_components.otis_ai.automation_categorizer.er") as mock_er,
    ):
        mock_cr.async_get.return_value = fake_cat_reg
        mock_er.async_get.return_value = fake_ent_reg

        before = count_uncategorized_items(hass)
        assert before["total"] == 3
        assert before["by_scope"] == {"automation": 1, "script": 1, "scene": 1}

        res = asyncio.run(async_categorize_automations(hass))
        assert res["success"] is True
        assert res["categorized_count"] == 3
        assert res["skipped_already_categorized"] == 1
        assert set(updated_ents.keys()) == {
            "automation.kitchen_lights",
            "script.notify_router",
            "scene.movie_night",
        }
        assert "automation" in updated_ents["automation.kitchen_lights"]
        assert "script" in updated_ents["script.notify_router"]
        assert "scene" in updated_ents["scene.movie_night"]

        after = count_uncategorized_items(hass)
        assert after["total"] == 0


def test_is_categorize_automations_query_variants():
    from custom_components.otis_ai.automation_categorizer import (
        format_categorize_automations_response,
        is_categorize_automations_query,
    )

    matched, opts = is_categorize_automations_query("Categorize my automations, scripts, and scenes")
    assert matched is True
    assert opts["scopes"] == ["automation", "script", "scene"]
    assert opts["dry_run"] is False
    assert opts["overwrite_existing"] is False

    matched2, opts2 = is_categorize_automations_query("Preview auto-categorizing my scripts")
    assert matched2 is True
    assert opts2["scopes"] == ["script"]
    assert opts2["dry_run"] is True

    matched3, opts3 = is_categorize_automations_query("Re-categorize all uncategorized items")
    assert matched3 is True
    assert opts3["scopes"] == ["automation", "script", "scene"]
    assert opts3["overwrite_existing"] is True

    matched4, _ = is_categorize_automations_query("Turn on the kitchen lights")
    assert matched4 is False

    msg = format_categorize_automations_response({
        "success": True,
        "dry_run": False,
        "categorized_count": 4,
        "skipped_existing_count": 2,
        "created_categories": ["Lighting"],
        "scopes": ["automation", "script"],
        "by_scope": {"automation": {"categorized": 3, "skipped": 1}, "script": {"categorized": 1, "skipped": 1}},
    })
    assert "**4**" in msg
    assert "Lighting" in msg
    assert "Existing categories preserved" in msg


def test_notification_broker_start_schedules_and_stops_banner_prune():
    from custom_components.otis_ai.notification_broker import NotificationBroker

    created_tasks = []

    class _FakeTask:
        def __init__(self, coro, name):
            self.coro = coro
            self.name = name
            self.cancelled = False
            coro.close()

        def done(self):
            return False

        def cancel(self):
            self.cancelled = True

    hass = MagicMock()
    hass.bus = MagicMock()
    hass.bus.async_listen = MagicMock(return_value=MagicMock())
    hass.async_create_background_task = MagicMock(
        side_effect=lambda coro, name: created_tasks.append(_FakeTask(coro, name)) or created_tasks[-1]
    )

    broker = NotificationBroker(hass)
    broker.start()
    assert len(created_tasks) == 1
    assert created_tasks[0].name == "otis_ai_prune_notification_banners"

    broker.stop()
    assert created_tasks[0].cancelled is True


def test_proactive_feed_and_rules_ui_wiring():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1] / "custom_components" / "otis_ai"
    init_src = (root / "__init__.py").read_text(encoding="utf-8")
    card_src = (root / "frontend" / "otis-companion-card.js").read_text(encoding="utf-8")
    modals_src = (root / "frontend" / "card-modals.js").read_text(encoding="utf-8")

    # guided_yaml & categorize_automations wired in apply_suggestion
    assert 'elif action_type == "guided_yaml":' in init_src
    assert 'elif action_type == "categorize_automations":' in init_src
    assert "is_categorize_automations_query" in init_src

    # Action labels & 1-click HA Config API apply wiring present in card/modals
    for act in ("upgrade_best_practices_yaml", "categorize_automations", "guided_yaml"):
        assert f'case "{act}":' in card_src
    assert '"automation_config":' in init_src
    assert "btn-yaml-modal-apply-api" in modals_src
    assert "btn-yaml-modal-apply-api" in card_src
    assert "config/automation/config/" in card_src

    # Notification Intake & Announcement Engine controls wired in Rules modal + card
    for rule_key in (
        "notification_intake_enabled",
        "notification_intake_cooldown_seconds",
        "announcements_enabled",
        "announcement_tts_player",
        "announcement_tts_volume",
        "announcement_zones",
        "announcement_quiet_sensor",
        "announcement_suppress_when_no_humans_home",
    ):
        assert rule_key in modals_src
        assert rule_key in card_src


def test_surgical_notify_upgrade_uses_ha_area_registry_per_branch():
    from custom_components.otis_ai.automation_architect import upgrade_notify_calls_surgically

    auto = {
        "id": "1672800960518",
        "alias": "Notification: Automation Events",
        "actions": [
            {
                "choose": [
                    {
                        "alias": "Laundry washer finished",
                        "conditions": [{"condition": "trigger", "id": "washer_done"}],
                        "sequence": [
                            {
                                "action": "script.notify_router",
                                "data": {"title": "Washer Done", "message": "Laundry is finished"},
                            }
                        ],
                    },
                    {
                        "alias": "Vacuum finished",
                        "conditions": [{"condition": "trigger", "id": "vacuum_done"}],
                        "sequence": [
                            {
                                "action": "script.notify_router",
                                "data": {"title": "Vacuum Done", "message": "Robot vacuum docked"},
                            }
                        ],
                    },
                ]
            }
        ],
    }
    area_reg = {
        "laundry_room": "laundry_room",
        "laundry room": "laundry_room",
        "laundry": "laundry_room",
        "dining_room": "dining_room",
        "dining room": "dining_room",
        "theater": "theater",
    }
    upgraded, changes = upgrade_notify_calls_surgically(auto, area=None, area_registry=area_reg)
    assert len(changes) == 2
    branches = upgraded["actions"][0]["choose"]
    washer_data = branches[0]["sequence"][0]["data"]
    vacuum_data = branches[1]["sequence"][0]["data"]
    assert washer_data["area"] == "laundry_room"
    assert "area" not in vacuum_data


def test_best_practices_guards_never_break_security_climate_outdoor_or_rooms():
    from custom_components.otis_ai.automation_categorizer import upgrade_automation_best_practices_surgically

    guards = {"guest_mode": True, "house_mode": True}
    for alias, act in (
        ("Security: Alarm System", [{"action": "alarm_control_panel.alarm_arm_away"}]),
        ("Climate: Thermostat Downstairs", [{"action": "climate.turn_off"}]),
        ("Lighting: Adaptive Outside Lights", [{"action": "light.turn_on"}]),
        ("Lighting: Lights Off at Bed", [{"action": "light.turn_off"}]),
        ("Maintenance: Startup Tasks", [{"action": "light.turn_on"}]),
        ("Area: Study", [{"action": "light.turn_off"}]),
    ):
        res = upgrade_automation_best_practices_surgically(
            {"id": "1", "alias": alias, "mode": "single", "triggers": [{"trigger": "state", "entity_id": "binary_sensor.study_motion"}], "actions": act},
            available_guards=guards,
            upgrade_notify=False,
        )
        kinds = [c["kind"] for c in res["changes"]]
        assert "add_guest_mode_guard" not in kinds, f"{alias} should not get guest_mode guard"
        assert "add_house_mode_guard" not in kinds, f"{alias} should not get house_mode guard"

    # Genuine whole-house Away automation SHOULD get guest_mode guard
    away_res = upgrade_automation_best_practices_surgically(
        {
            "id": "2",
            "alias": "House: Everyone Left Away Routine",
            "mode": "single",
            "triggers": [{"trigger": "state", "entity_id": "zone.home", "to": "0"}],
            "actions": [{"action": "light.turn_off", "target": {"entity_id": "all"}}],
        },
        available_guards=guards,
        upgrade_notify=False,
    )
    assert any(c["kind"] == "add_guest_mode_guard" for c in away_res["changes"])


def test_surgical_notify_preserves_params_and_skips_companion_commands():
    from custom_components.otis_ai.automation_architect import upgrade_notify_calls_surgically

    auto = {
        "id": "10",
        "alias": "Maintenance: UPS Health Watchdog",
        "actions": [
            {
                "action": "script.notify_router",
                "data": {
                    "title": "UPS On Battery",
                    "message": "Power outage detected",
                    "profile": "admin",
                    "cooldown_seconds": 1800,
                    "respect_quiet_hours": False,
                    "announce": True,
                },
            },
            {
                "action": "notify.mobile_app_kitchen_tablet",
                "data": {"message": "command_screen_on"},
            },
        ],
    }
    upgraded, changes = upgrade_notify_calls_surgically(auto)
    assert len(changes) == 1
    first = upgraded["actions"][0]["data"]
    assert first["audience"] == "admins"
    assert first["dedup_seconds"] == 1800
    assert first["respect_quiet_hours"] is False
    assert first["tts"] == "always"
    # Companion App command untouched
    assert upgraded["actions"][1]["action"] == "notify.mobile_app_kitchen_tablet"


def test_notification_broker_excludes_guest_devices_from_household_broadcasts():
    from custom_components.otis_ai.notification_broker import NotificationBroker

    hass = MagicMock()
    broker = NotificationBroker(hass)
    broker._discover_mobile_notify_services = MagicMock(
        return_value=["mobile_app_jamie_iphone", "mobile_app_amy_iphone", "mobile_app_guest_iphone"]
    )
    broker._async_build_user_device_map = MagicMock(
        return_value=asyncio.sleep(0, result=[
            {"name": "Jamie", "entity_id": "person.jamie", "is_admin": True, "is_home": True, "services": ["mobile_app_jamie_iphone"]},
            {"name": "Amy", "entity_id": "person.amy", "is_admin": False, "is_home": True, "services": ["mobile_app_amy_iphone"]},
            {"name": "Guest", "entity_id": "person.guest", "is_admin": False, "is_home": True, "services": ["mobile_app_guest_iphone"]},
        ])
    )
    svcs_auto, _, _ = asyncio.run(
        broker._async_resolve_audience(
            audience="auto",
            explicit_targets=None,
            combined_text="Guest Mode Enabled",
            canonical_icon="bell",
            studio_key="",
            is_critical=False,
        )
    )
    assert "mobile_app_guest_iphone" not in svcs_auto
    assert set(svcs_auto) == {"mobile_app_jamie_iphone", "mobile_app_amy_iphone"}

    broker._async_build_user_device_map = MagicMock(
        return_value=asyncio.sleep(0, result=[
            {"name": "Jamie", "entity_id": "person.jamie", "is_admin": True, "is_home": True, "services": ["mobile_app_jamie_iphone"]},
            {"name": "Guest", "entity_id": "person.guest", "is_admin": False, "is_home": True, "services": ["mobile_app_guest_iphone"]},
        ])
    )
    svcs_guest, _, _ = asyncio.run(
        broker._async_resolve_audience(
            audience="guest",
            explicit_targets=None,
            combined_text="Welcome!",
            canonical_icon="bell",
            studio_key="",
            is_critical=False,
        )
    )
    assert svcs_guest == ["mobile_app_guest_iphone"]
