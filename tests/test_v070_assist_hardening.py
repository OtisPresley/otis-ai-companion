"""Regression tests for v0.7.0 Phase 2 live Assist Co-Pilot & lifecycle hardening."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch


def test_is_otis_self_agent_id_detection():
    """_is_otis_self_agent_id identifies Otis entity/entry IDs while allowing external cloud agents."""
    from custom_components.otis_ai import _is_otis_self_agent_id

    otis_entry = SimpleNamespace(entry_id="01KW7V69WESKJY0Y78SQ6M30HM", domain="otis_ai")
    google_entry = SimpleNamespace(entry_id="01KKF2DBZGVEFFTPYJB6GSK919", domain="google_generative_ai_conversation")
    entries = {otis_entry.entry_id: otis_entry, google_entry.entry_id: google_entry}
    reg_entities = {
        "conversation.custom_otis_alias": SimpleNamespace(platform="otis_ai", config_entry_id=otis_entry.entry_id),
        "conversation.google_ai_conversation": SimpleNamespace(platform="google_generative_ai_conversation", config_entry_id=google_entry.entry_id),
    }

    hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_get_entry=lambda eid: entries.get(eid)),
    )
    fake_er = SimpleNamespace(async_get=lambda eid: reg_entities.get(eid))

    with patch("custom_components.otis_ai.er.async_get", return_value=fake_er):
        assert _is_otis_self_agent_id(hass, "conversation.otis_ai_companion", otis_entry) is True
        assert _is_otis_self_agent_id(hass, otis_entry.entry_id, otis_entry) is True
        assert _is_otis_self_agent_id(hass, "conversation.custom_otis_alias", otis_entry) is True
        assert _is_otis_self_agent_id(hass, "otis_grounded_engine", otis_entry) is True

        assert _is_otis_self_agent_id(hass, "conversation.google_ai_conversation", otis_entry) is False
        assert _is_otis_self_agent_id(hass, google_entry.entry_id, otis_entry) is False
        assert _is_otis_self_agent_id(hass, "", otis_entry) is False


def test_async_get_prioritized_agents_excludes_otis_self():
    """async_get_prioritized_agents filters out Otis itself even when passed as preferred_agent_id."""
    from custom_components.otis_ai import async_get_prioritized_agents

    agents = [
        SimpleNamespace(id="conversation.otis_ai_companion", name="Otis AI Companion"),
        SimpleNamespace(id="conversation.google_ai_conversation", name="Google AI Conversation"),
    ]
    hass = SimpleNamespace(
        data={},
        config_entries=SimpleNamespace(
            async_entries=lambda _d=None: [],
            async_get_entry=lambda _eid: None,
        ),
    )

    with (
        patch("custom_components.otis_ai.config_flow._get_agents", return_value=agents),
        patch("custom_components.otis_ai.config_flow.async_get_system_ai_preferred_agent", new=AsyncMock(return_value="conversation.otis_ai_companion")),
    ):
        ordered = asyncio.run(
            async_get_prioritized_agents(hass, preferred_agent_id="conversation.otis_ai_companion")
        )
    assert "conversation.otis_ai_companion" not in ordered
    assert ordered == ["conversation.google_ai_conversation"]


def test_dynamic_device_status_skips_generic_and_trackers_keeps_real_appliances(monkeypatch):
    """Dynamic device matcher must not hijack light/door/alarm queries, while still matching real appliances."""
    from custom_components.otis_ai import local_system_broker as lsb

    state_map = [
        SimpleNamespace(entity_id="device_tracker.ks225_4", state="home", attributes={"friendly_name": "living-room-lights"}),
        SimpleNamespace(entity_id="device_tracker.ks225_5", state="home", attributes={"friendly_name": "theater-lights"}),
        SimpleNamespace(entity_id="sensor.amy_s_alarm_clock_next_alarm", state="2026-12-30T07:00:00", attributes={"friendly_name": "Amy's Alarm Clock Next alarm"}),
        SimpleNamespace(entity_id="vacuum.acme_aquabot", state="docked", attributes={"friendly_name": "Acme AquaBot"}),
        SimpleNamespace(entity_id="sensor.dryer_machine_state", state="running", attributes={"friendly_name": "Dryer Machine State"}),
    ]
    fake_dev_reg = SimpleNamespace(devices={
        "dev_lr": SimpleNamespace(id="dev_lr", name="living-room-lights", name_by_user=None, model="KS225", manufacturer="TP-Link"),
        "dev_ac": SimpleNamespace(id="dev_ac", name="Amy's Alarm Clock", name_by_user=None, model="Echo Spot", manufacturer="Amazon"),
        "dev_bot": SimpleNamespace(id="dev_bot", name="Acme AquaBot 9000", name_by_user=None, model="AQ9", manufacturer="Acme"),
        "dev_dryer": SimpleNamespace(id="dev_dryer", name="Samsung Dryer", name_by_user=None, model="DVE", manufacturer="Samsung"),
    })
    fake_ent_reg = SimpleNamespace(entities={
        "device_tracker.ks225_4": SimpleNamespace(entity_id="device_tracker.ks225_4", device_id="dev_lr", disabled_by=None),
        "sensor.amy_s_alarm_clock_next_alarm": SimpleNamespace(entity_id="sensor.amy_s_alarm_clock_next_alarm", device_id="dev_ac", disabled_by=None),
        "vacuum.acme_aquabot": SimpleNamespace(entity_id="vacuum.acme_aquabot", device_id="dev_bot", disabled_by=None),
        "sensor.dryer_machine_state": SimpleNamespace(entity_id="sensor.dryer_machine_state", device_id="dev_dryer", disabled_by=None),
    })

    hass = MagicMock()
    hass.auth.async_get_user = AsyncMock(return_value=SimpleNamespace(id="admin_1", is_admin=True))
    hass.states.async_all = MagicMock(return_value=state_map)
    monkeypatch.setattr(lsb.dr, "async_get", lambda _h: fake_dev_reg)
    monkeypatch.setattr(lsb.er, "async_get", lambda _h: fake_ent_reg)
    broker = lsb.LocalSystemBroker(hass)
    ctx = SimpleNamespace(user_id="admin_1")

    for bad_q in (
        "What lights are currently on in the house right now?",
        "How many lights are currently on?",
        "What doors or windows are currently open, and is the alarm armed?",
    ):
        assert asyncio.run(lsb.async_query_composite_appliance_status(broker, bad_q, context=ctx)) is None

    res_bot = asyncio.run(lsb.async_query_composite_appliance_status(broker, "How is Acme AquaBot?", context=ctx))
    assert res_bot is not None and "Acme AquaBot 9000" in res_bot[0]

    res_dryer = asyncio.run(lsb.async_query_composite_appliance_status(broker, "What is the status of the dryer?", context=ctx))
    assert res_dryer is not None and "Dryer" in res_dryer[0]


def test_local_fast_path_compound_guard_and_consistent_light_counts():
    """Compound multi-category queries yield to grounded LLM; light counts match 'which lights are on' by excluding LEDs."""
    from custom_components.otis_ai.local_fast_path import resolve_local_fast_path

    states = [
        SimpleNamespace(entity_id="light.kitchen", state="on", attributes={"friendly_name": "Kitchen Light"}),
        SimpleNamespace(entity_id="light.foyer", state="off", attributes={"friendly_name": "Foyer Light"}),
        SimpleNamespace(entity_id="light.ap_study_led", state="on", attributes={"friendly_name": "Study AP LED"}),
        SimpleNamespace(entity_id="binary_sensor.garage_door", state="on", attributes={"friendly_name": "Garage Door", "device_class": "door"}),
        SimpleNamespace(entity_id="alarm_control_panel.alarmo", state="disarmed", attributes={"friendly_name": "Alarmo"}),
    ]
    hass = SimpleNamespace(
        states=SimpleNamespace(async_all=lambda: states),
        config=SimpleNamespace(version="2026.12.4"),
    )
    cap_map = {"areas": {}, "entities": []}

    # Compound query must yield (return None)
    assert resolve_local_fast_path(
        hass,
        "What doors or windows are currently open, and is the alarm armed?",
        cap_map,
        [],
        [],
    ) is None

    # Consistent light count (excludes light.ap_study_led -> 1 of 2 on)
    cnt_res = resolve_local_fast_path(hass, "How many lights are currently on?", cap_map, [], [])
    list_res = resolve_local_fast_path(hass, "Which lights are currently on?", cap_map, [], [])
    assert cnt_res is not None and list_res is not None
    assert "**1** of **2**" in cnt_res[0]
    assert "**1** of **2**" in list_res[0]
    assert "light.kitchen" in cnt_res[0]
    assert "light.ap_study_led" not in cnt_res[0]


def test_notification_intake_watcher_unsub_ha_started_once():
    """NotificationIntakeWatcher clears _unsub_ha_started when fired and does not call it again on stop()."""
    from custom_components.otis_ai.notification_broker import NotificationIntakeWatcher

    unsub_once = MagicMock()
    unsub_reg = MagicMock()
    started_cb = {}

    def fake_listen(_evt, _cb):
        return unsub_reg

    def fake_listen_once(_evt, cb):
        started_cb["cb"] = cb
        return unsub_once

    hass = SimpleNamespace(
        is_running=False,
        bus=SimpleNamespace(async_listen=fake_listen, async_listen_once=fake_listen_once),
    )
    watcher = NotificationIntakeWatcher(hass, broker=MagicMock(), rules_manager=MagicMock(get_rules=lambda: {"notification_intake_startup": False}))
    watcher.start()
    assert watcher._unsub_ha_started is unsub_once

    # Simulate HA starting -> callback fires and clears handle
    started_cb["cb"](None)
    assert watcher._unsub_ha_started is None

    watcher.stop()
    unsub_once.assert_not_called()
    assert unsub_reg.call_count == 3


def test_lighting_effects_persist_and_resume_only_on_lights_across_restart():
    """Active lighting effects survive HA restart and resume ONLY for target lights still turned on."""
    import time
    from custom_components.otis_ai.lighting_effects import LightingEffectsManager

    saved_payload: dict = {}

    async def _fake_save(data):
        saved_payload.clear()
        saved_payload.update(data)

    async def _fake_load():
        return dict(saved_payload) if saved_payload else None

    def _make_mgr(state_map):
        hass = MagicMock()
        hass.states.get = lambda eid: state_map.get(eid)
        hass.states.async_all = lambda dom=None: [
            v for k, v in state_map.items() if not dom or k.startswith(f"{dom}.")
        ]
        hass.services.async_call = AsyncMock()
        hass.async_create_background_task = lambda coro, name=None: asyncio.create_task(coro)
        hass.async_create_task = lambda coro: asyncio.create_task(coro)
        mgr = LightingEffectsManager(hass)
        mgr._runs_store = SimpleNamespace(async_save=_fake_save, async_load=_fake_load)
        mgr._store = SimpleNamespace(async_save=AsyncMock(), async_load=AsyncMock(return_value={}))
        return mgr, hass

    async def _run():
        states_before = {
            "light.a": SimpleNamespace(
                entity_id="light.a",
                state="on",
                attributes={"friendly_name": "Light A", "supported_color_modes": ["rgb"], "color_mode": "rgb", "rgb_color": [255, 0, 0], "brightness": 180},
            ),
            "light.b": SimpleNamespace(
                entity_id="light.b",
                state="on",
                attributes={"friendly_name": "Light B", "supported_color_modes": ["rgb"], "color_mode": "rgb", "rgb_color": [0, 255, 0], "brightness": 180},
            ),
        }
        mgr1, _h1 = _make_mgr(states_before)
        res = await mgr1.async_apply_effect(
            "aurora",
            entity_ids=["light.a", "light.b"],
            duration_minutes=60,
        )
        assert res["success"] is True
        run_id = res["run_id"]
        assert len(saved_payload.get("runs", [])) == 1
        pub = mgr1._active_runs[run_id].to_public_dict()
        assert int(pub["expires_at"][:4]) >= 2026

        # Simulate HA shutdown -> MUST NOT wipe persisted runs
        mgr1.stop()
        assert len(saved_payload.get("runs", [])) == 1

        # Simulate post-restart boot where light.a stayed ON and light.b was turned OFF
        states_after = {
            "light.a": SimpleNamespace(
                entity_id="light.a",
                state="on",
                attributes={"friendly_name": "Light A", "supported_color_modes": ["rgb"], "color_mode": "rgb", "rgb_color": [255, 0, 0], "brightness": 180},
            ),
            "light.b": SimpleNamespace(
                entity_id="light.b",
                state="off",
                attributes={"friendly_name": "Light B", "supported_color_modes": ["rgb"]},
            ),
        }
        mgr2, h2 = _make_mgr(states_after)
        resumed = await mgr2.async_resume_active_runs(retry_delay_s=0)
        assert resumed["resumed"] == [run_id]
        assert resumed["pruned"] == []
        active = mgr2._active_runs[run_id]
        assert active.target_entity_ids == ["light.a"]
        assert active.sequenced_entity_ids == ["light.a"]
        # Ensure light.b was never turned back on
        for call in h2.services.async_call.call_args_list:
            assert call.args[2].get("entity_id") != "light.b"
        assert saved_payload["runs"][0]["target_entity_ids"] == ["light.a"]
        mgr2.stop()

    asyncio.run(_run())
    assert time.time() > 0


def test_lighting_effects_prunes_all_off_expired_and_stopped_runs():
    """All-off lights, expired runs, and explicitly stopped runs are pruned and never resumed."""
    import time
    from custom_components.otis_ai.lighting_effects import LightingEffectsManager

    saved_payload: dict = {}

    async def _fake_save(data):
        saved_payload.clear()
        saved_payload.update(data)

    async def _fake_load():
        return dict(saved_payload) if saved_payload else None

    def _make_mgr(state_map):
        hass = MagicMock()
        hass.states.get = lambda eid: state_map.get(eid)
        hass.states.async_all = lambda dom=None: [
            v for k, v in state_map.items() if not dom or k.startswith(f"{dom}.")
        ]
        hass.services.async_call = AsyncMock()
        hass.async_create_background_task = lambda coro, name=None: asyncio.create_task(coro)
        hass.async_create_task = lambda coro: asyncio.create_task(coro)
        mgr = LightingEffectsManager(hass)
        mgr._runs_store = SimpleNamespace(async_save=_fake_save, async_load=_fake_load)
        mgr._store = SimpleNamespace(async_save=AsyncMock(), async_load=AsyncMock(return_value={}))
        return mgr

    async def _run():
        now_wall = time.time()
        saved_payload["runs"] = [
            {
                "run_id": "fx_expired",
                "effect_id": "aurora",
                "name": "Expired",
                "target_entity_ids": ["light.on_now"],
                "native_applied": {},
                "sequenced_entity_ids": ["light.on_now"],
                "snapshots": {},
                "started_at": now_wall - 7200,
                "expires_at_wall": now_wall - 60,
                "motion": "wave",
                "engine_mode": "auto",
                "keyframes": [],
                "loop": True,
            },
            {
                "run_id": "fx_all_off",
                "effect_id": "aurora",
                "name": "All Off",
                "target_entity_ids": ["light.off_now"],
                "native_applied": {},
                "sequenced_entity_ids": ["light.off_now"],
                "snapshots": {},
                "started_at": now_wall - 60,
                "expires_at_wall": now_wall + 3600,
                "motion": "wave",
                "engine_mode": "auto",
                "keyframes": [],
                "loop": True,
            },
        ]
        states = {
            "light.on_now": SimpleNamespace(entity_id="light.on_now", state="on", attributes={"supported_color_modes": ["rgb"]}),
            "light.off_now": SimpleNamespace(entity_id="light.off_now", state="off", attributes={"supported_color_modes": ["rgb"]}),
        }
        mgr = _make_mgr(states)
        res = await mgr.async_resume_active_runs(retry_delay_s=0)
        assert res["resumed"] == []
        assert set(res["pruned"]) == {"fx_expired", "fx_all_off"}
        assert saved_payload["runs"] == []

        # Explicit async_stop_effect clears persisted storage
        applied = await mgr.async_apply_effect(
            "aurora",
            entity_ids=["light.on_now"],
            duration_minutes=60,
        )
        assert len(saved_payload["runs"]) == 1
        await mgr.async_stop_effect(run_id=applied["run_id"])
        assert saved_payload["runs"] == []

    asyncio.run(_run())


def test_guest_mode_persists_across_restart_and_syncs_mobile_app():
    """Guest Mode persists across HA restart, re-arms auto-off, and syncs guest user + mobile_app (never admins)."""
    from datetime import datetime, timedelta, timezone
    from custom_components.otis_ai.guest_mode import ConfigEntryDisabler, GuestModeManager
    from custom_components.otis_ai.switch import SWITCH_DEFINITIONS, OtisSwitchEntity

    guest_sw_def = next(d for d in SWITCH_DEFINITIONS if d["key"] == "guest_mode")

    async def _run():
        # 1. Guest Mode persisted ON with future auto_off_at
        future_iso = (datetime.now(timezone.utc) + timedelta(hours=4)).isoformat()
        rules_on = {
            "guest_mode_enabled": True,
            "guest_mode_auto_off_at": future_iso,
            "guest_ha_user_management_enabled": True,
            "guest_ha_user_id": "uid_guest",
            "guest_mobile_app_management_enabled": True,
            "guest_mobile_app_entry_ids": ["ce_guest_phone"],
        }
        guest_user = SimpleNamespace(id="uid_guest", name="Guest User", is_admin=False, is_owner=False, system_generated=False, is_active=False)
        admin_user = SimpleNamespace(id="uid_admin", name="Admin", is_admin=True, is_owner=True, system_generated=False, is_active=True)
        ce_guest = SimpleNamespace(entry_id="ce_guest_phone", title="Guest iPhone", data={"user_id": "uid_guest"}, disabled_by="user")
        ce_admin = SimpleNamespace(entry_id="ce_admin_phone", title="Admin Phone", data={"user_id": "uid_admin"}, disabled_by=None)

        hass = MagicMock()
        hass.data = {}
        hass.states.async_all = lambda _dom=None: []
        hass.auth.async_get_users = AsyncMock(return_value=[guest_user, admin_user])
        hass.auth.async_update_user = AsyncMock()
        hass.config_entries.async_entries = lambda dom=None: [ce_guest, ce_admin] if dom == "mobile_app" else []
        hass.config_entries.async_set_disabled_by = AsyncMock()
        hass.services.async_call = AsyncMock()

        rm = SimpleNamespace(
            get_rules=lambda: dict(rules_on),
            async_load=AsyncMock(side_effect=lambda: dict(rules_on)),
            async_save=AsyncMock(),
        )
        entry = SimpleNamespace(entry_id="entry_1")
        sw = OtisSwitchEntity(hass, entry, guest_sw_def, rules_manager=rm)
        sw.async_write_ha_state = MagicMock()
        assert sw.is_on is True
        sw.async_set_state = MagicMock(side_effect=lambda st, attrs=None: setattr(sw, "_attr_is_on", bool(st)))
        hass.data["otis_ai"] = {"entry_1": {"entities": {"switch.otis_guest_mode": sw}}}

        gm = GuestModeManager(hass, "entry_1", rm)
        with patch("custom_components.otis_ai.guest_mode.async_call_later", return_value=lambda: None) as mock_later:
            await gm.async_restore_timer_on_boot()
            assert mock_later.called
        assert sw.is_on is True
        hass.auth.async_update_user.assert_awaited_once_with(guest_user, is_active=True)
        hass.config_entries.async_set_disabled_by.assert_awaited_once_with("ce_guest_phone", None)
        # Never calls climate services during boot restore
        hass.services.async_call.assert_not_called()

        # 2. Guest Mode persisted OFF -> disables guest mobile_app and guest user, never touches admin
        rules_on["guest_mode_enabled"] = False
        rules_on["guest_mode_auto_off_at"] = ""
        guest_user.is_active = True
        ce_guest.disabled_by = None
        hass.auth.async_update_user.reset_mock()
        hass.config_entries.async_set_disabled_by.reset_mock()

        sw2 = OtisSwitchEntity(hass, entry, guest_sw_def, rules_manager=rm)
        assert sw2.is_on is False
        sw2.async_set_state = MagicMock(side_effect=lambda st, attrs=None: setattr(sw2, "_attr_is_on", bool(st)))
        hass.data["otis_ai"]["entry_1"]["entities"]["switch.otis_guest_mode"] = sw2

        await gm.async_restore_timer_on_boot()
        assert sw2.is_on is False
        hass.auth.async_update_user.assert_awaited_once_with(guest_user, is_active=False)
        hass.config_entries.async_set_disabled_by.assert_awaited_once_with(
            "ce_guest_phone", ConfigEntryDisabler.USER
        )

    asyncio.run(_run())


def test_lock_code_autodetect_zwave_yale_zha_schlage_and_slot_allocation():
    """Auto-detects Schlage, Z-Wave JS (CC 99 check), and ZHA locks; auto-allocates slots and skips unsupported."""
    from custom_components.otis_ai.guest_mode import GuestModeManager
    from custom_components.otis_ai.lock_code_manager import UniversalLockCodeManager

    lock_states = [
        SimpleNamespace(entity_id="lock.front_schlage", state="locked", attributes={"friendly_name": "Front Schlage"}),
        SimpleNamespace(entity_id="lock.yale_zwave", state="locked", attributes={"friendly_name": "Yale Z-Wave"}),
        SimpleNamespace(entity_id="lock.zwave_no_keypad", state="locked", attributes={"friendly_name": "ZWave Bolt"}),
        SimpleNamespace(entity_id="lock.yale_zigbee", state="locked", attributes={"friendly_name": "Yale Zigbee"}),
        SimpleNamespace(entity_id="lock.august_wifi", state="locked", attributes={"friendly_name": "August Wifi"}),
        SimpleNamespace(entity_id="lock.matter_door", state="locked", attributes={"friendly_name": "Matter Door"}),
    ]
    ent_map = {
        "lock.front_schlage": SimpleNamespace(platform="schlage", device_id="d_sch"),
        "lock.yale_zwave": SimpleNamespace(platform="zwave_js", device_id="d_yale_zw"),
        "lock.zwave_no_keypad": SimpleNamespace(platform="zwave_js", device_id="d_zw_nokp"),
        "lock.yale_zigbee": SimpleNamespace(platform="zha", device_id="d_yale_zb"),
        "lock.august_wifi": SimpleNamespace(platform="august", device_id="d_aug"),
        "lock.matter_door": SimpleNamespace(platform="matter", device_id="d_mat"),
    }
    dev_map = {
        "d_yale_zw": SimpleNamespace(identifiers={("zwave_js", "12345-10")}),
        "d_zw_nokp": SimpleNamespace(identifiers={("zwave_js", "12345-11")}),
    }
    zw_nodes = {
        10: SimpleNamespace(command_classes={99: object(), 98: object()}),  # CC 99 User Code supported
        11: SimpleNamespace(command_classes={98: object()}),  # No CC 99
    }
    services = {
        "schlage": {"add_code": {}, "delete_code": {}, "get_codes": {}},
        "zwave_js": {"set_lock_usercode": {}, "clear_lock_usercode": {}},
        "zha": {"set_lock_user_code": {}, "clear_lock_user_code": {}},
        "matter": {"set_lock_user": {"fields": {"user_index": {}, "user_name": {}}}},
    }

    hass = MagicMock()
    hass.states.async_all = lambda dom=None: lock_states if dom == "lock" else []
    hass.services.async_services = lambda: services
    hass.services.async_call = AsyncMock()
    hass.data = {
        "zwave_js": {
            "entry_zw": SimpleNamespace(
                client=SimpleNamespace(driver=SimpleNamespace(controller=SimpleNamespace(home_id=12345, nodes=zw_nodes)))
            )
        }
    }

    fake_er = SimpleNamespace(async_get=lambda eid: ent_map.get(eid))
    fake_dr = SimpleNamespace(async_get=lambda did: dev_map.get(did))

    async def _run():
        with (
            patch("custom_components.otis_ai.lock_code_manager.er.async_get", return_value=fake_er),
            patch("custom_components.otis_ai.lock_code_manager.dr.async_get", return_value=fake_dr),
            patch("custom_components.otis_ai.guest_mode.er.async_get", return_value=fake_er),
        ):
            lcm = UniversalLockCodeManager(hass)
            lcm._store = SimpleNamespace(async_load=AsyncMock(return_value={}), async_save=AsyncMock())
            disc = await lcm.async_discover_locks()
            by_eid = {lk["entity_id"]: lk for lk in disc["locks"]}

            assert by_eid["lock.front_schlage"]["code_management_supported"] is True
            assert by_eid["lock.yale_zwave"]["code_management_supported"] is True
            assert by_eid["lock.yale_zwave"]["capability_reason"] == "zwave_user_code_cc99"
            assert by_eid["lock.yale_zigbee"]["code_management_supported"] is True
            assert by_eid["lock.zwave_no_keypad"]["code_management_supported"] is False
            assert by_eid["lock.zwave_no_keypad"]["capability_reason"] == "zwave_no_user_code_cc"
            assert by_eid["lock.august_wifi"]["code_management_supported"] is False
            assert by_eid["lock.matter_door"]["code_management_supported"] is False
            assert by_eid["lock.matter_door"]["capability_reason"] == "matter_no_pin_field"

            # Add code without explicit code_slot -> auto-allocates slot 1 for Z-Wave JS and ZHA
            add_res = await lcm.async_add_code("Guest", "2468")
            assert add_res["success"] is True
            assert set(add_res["locks_updated"]) == {"lock.front_schlage", "lock.yale_zwave", "lock.yale_zigbee"}
            zw_call = next(c for c in hass.services.async_call.call_args_list if c.args[0] == "zwave_js")
            assert zw_call.args[2]["code_slot"] == 1
            assert zw_call.args[2]["usercode"] == "2468"
            zha_call = next(c for c in hass.services.async_call.call_args_list if c.args[0] == "zha")
            assert zha_call.args[2]["code_slot"] == 1
            assert zha_call.args[2]["user_code"] == "2468"

            # Delete code automatically clears slot 1 on Z-Wave JS and ZHA
            hass.services.async_call.reset_mock()
            del_res = await lcm.async_delete_code("Guest")
            assert del_res["success"] is True
            assert set(del_res["locks_deleted"]) == {"lock.front_schlage", "lock.yale_zwave", "lock.yale_zigbee"}
            zw_del = next(c for c in hass.services.async_call.call_args_list if c.args[0] == "zwave_js")
            assert zw_del.args[2]["code_slot"] == 1
            zha_del = next(c for c in hass.services.async_call.call_args_list if c.args[0] == "zha")
            assert zha_del.args[2]["code_slot"] == 1

            # GuestModeManager with empty guestLockEntities auto-detects and programs ONLY supported locks
            hass.services.async_call.reset_mock()
            hass.data["otis_ai"] = {"lock_code_manager": lcm}
            gm_rules = {
                "guest_mode_enabled": False,
                "guest_ha_user_management_enabled": False,
                "guest_mobile_app_management_enabled": False,
                "guest_dashboard_sync_enabled": False,
                "wizard_state": {"guestLockCode": "1357", "guestLockEntities": [], "guestLockSlot": 9},
            }
            gm_rm = SimpleNamespace(
                get_rules=lambda: dict(gm_rules),
                async_load=AsyncMock(side_effect=lambda: dict(gm_rules)),
                async_save=AsyncMock(),
            )
            gm = GuestModeManager(hass, "entry_1", gm_rm)
            gm_res = await gm.async_handle_transition(True)
            assert set(gm_res["locks"]) == {"lock.front_schlage", "lock.yale_zwave", "lock.yale_zigbee"}

    asyncio.run(_run())


