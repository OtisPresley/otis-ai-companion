"""Unit tests for Otis AI Companion v0.7.0 Chunk 2 improvements."""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock


def _make_broker_hass(*, notify_svcs: list[str], persons: list, areas: list, sensors: list = None, alarms: list = None):
    """Build a lightweight mock HomeAssistant object for NotificationBroker tests."""
    svc_dict = {"notify": {s: {} for s in notify_svcs}}
    async_call = AsyncMock()
    hass = SimpleNamespace(
        services=SimpleNamespace(
            async_services=lambda: svc_dict,
            has_service=lambda dom, svc: dom == "browser_mod" and svc == "popup" and any(
                str(getattr(s, "entity_id", "")).endswith("_browser_id") for s in (sensors or [])
            ),
            async_call=async_call,
        ),
        states=SimpleNamespace(
            async_all=lambda domain=None: (
                persons if domain == "person"
                else (sensors or []) if domain == "sensor"
                else (alarms or []) if domain == "alarm_control_panel"
                else []
            ),
            get=lambda eid: None,
        ),
        auth=SimpleNamespace(
            async_get_users=AsyncMock(return_value=[
                SimpleNamespace(id="u_jamie", name="Jamie Owen", is_admin=True, is_active=True, system_generated=False),
                SimpleNamespace(id="u_amy", name="Amy Owen", is_admin=True, is_active=True, system_generated=False),
                SimpleNamespace(id="u_kitchen", name="Kitchen", is_admin=False, is_active=True, system_generated=False),
            ]),
        ),
        data={},
        config=SimpleNamespace(path=lambda *parts: "/tmp/" + "/".join(parts)),
    )
    return hass, async_call


def test_audience_skips_area_kiosk_and_pet_profiles(monkeypatch):
    """Mentioning 'Kitchen' or a pet name must not hijack auto push away from phones."""
    from custom_components.otis_ai import notification_broker as nb

    persons = [
        SimpleNamespace(entity_id="person.jamie_owen", state="home", attributes={"friendly_name": "Jamie Owen", "user_id": "u_jamie", "device_trackers": ["device_tracker.jamie_s_phone"]}),
        SimpleNamespace(entity_id="person.amy_owen", state="home", attributes={"friendly_name": "Amy Owen", "user_id": "u_amy", "device_trackers": ["device_tracker.amys_iphone"]}),
        SimpleNamespace(entity_id="person.kitchen", state="unknown", attributes={"friendly_name": "Kitchen", "user_id": "u_kitchen", "device_trackers": ["device_tracker.kitchen_tablet_2"]}),
        SimpleNamespace(entity_id="person.dexter", state="home", attributes={"friendly_name": "Dexter", "user_id": None, "device_trackers": []}),
    ]
    areas = [SimpleNamespace(id="kitchen", name="Kitchen")]
    hass, _ = _make_broker_hass(
        notify_svcs=["mobile_app_jamie_s_phone", "mobile_app_amys_iphone", "mobile_app_kitchen_tablet_2"],
        persons=persons,
        areas=areas,
    )
    fake_ar = SimpleNamespace(async_list_areas=lambda: areas)
    monkeypatch.setattr(nb, "ar", SimpleNamespace(async_get=lambda _h: fake_ar))

    broker = nb.NotificationBroker(hass)
    svcs_kitchen, aud_kitchen, _ = asyncio.run(
        broker._async_resolve_audience(
            audience="auto",
            explicit_targets=None,
            combined_text="Water leak detected in Kitchen near Dexter bowl",
            canonical_icon="water",
            studio_key="home",
            is_critical=False,
        )
    )
    assert aud_kitchen == "everyone"
    assert "mobile_app_jamie_s_phone" in svcs_kitchen
    assert "mobile_app_amys_iphone" in svcs_kitchen

    svcs_jamie, aud_jamie, _ = asyncio.run(
        broker._async_resolve_audience(
            audience="auto",
            explicit_targets=None,
            combined_text="Reminder for Jamie to take out trash",
            canonical_icon="bell",
            studio_key="home",
            is_critical=False,
        )
    )
    assert aud_jamie == "user:Jamie Owen"
    assert svcs_jamie == ["mobile_app_jamie_s_phone"]


def test_async_notify_critical_triggers_tablet_popup_and_push_fallback(monkeypatch):
    """Critical alerts pop up Browser Mod tablets dynamically and retry fallback devices on error."""
    from custom_components.otis_ai import notification_broker as nb

    persons = [
        SimpleNamespace(entity_id="person.jamie_owen", state="home", attributes={"friendly_name": "Jamie Owen", "user_id": "u_jamie", "device_trackers": ["device_tracker.jamie_s_phone"]}),
        SimpleNamespace(entity_id="person.amy_owen", state="home", attributes={"friendly_name": "Amy Owen", "user_id": "u_amy", "device_trackers": ["device_tracker.amys_iphone"]}),
    ]
    sensors = [
        SimpleNamespace(entity_id="sensor.kitchen_tablet_browser_id", state="tab_kitchen_01", attributes={"friendly_name": "Kitchen Tablet Browser ID"}),
    ]
    alarms = [
        SimpleNamespace(entity_id="alarm_control_panel.alarmo", state="triggered", attributes={}),
    ]
    hass, async_call = _make_broker_hass(
        notify_svcs=["mobile_app_jamie_s_phone", "mobile_app_amys_iphone"],
        persons=persons,
        areas=[],
        sensors=sensors,
        alarms=alarms,
    )

    async def _call_side_effect(domain, service, data, blocking=False, context=None):
        if domain == "notify" and service == "mobile_app_jamie_s_phone":
            raise RuntimeError("Push endpoint unreachable")
        return None

    async_call.side_effect = _call_side_effect
    fake_ar = SimpleNamespace(async_list_areas=lambda: [])
    monkeypatch.setattr(nb, "ar", SimpleNamespace(async_get=lambda _h: fake_ar))

    broker = nb.NotificationBroker(hass)
    res = asyncio.run(
        broker.async_notify(
            title="ALARM TRIGGERED",
            message="Back Door opened",
            severity="critical",
            icon="alarm",
            render_banner=False,
            tts=False,
            popup_tablets="auto",
        )
    )
    assert "notify.mobile_app_amys_iphone" in res["delivered_targets"]
    assert "notify.mobile_app_jamie_s_phone" not in res["delivered_targets"]
    assert "browser_mod:tab_kitchen_01" in res["tablet_popups"]
    assert any("mobile_app_jamie_s_phone" in e for e in res["errors"])


def test_intake_watcher_alarm_triggered_dispatches_critical_popup():
    """alarm_control_panel transitioning to triggered invokes critical notify + popup_tablets."""
    from custom_components.otis_ai.notification_broker import NotificationIntakeWatcher

    broker = MagicMock()
    broker.async_notify = AsyncMock(return_value={"success": True})
    rules_mgr = MagicMock()
    rules_mgr.get_rules = MagicMock(return_value={"notification_intake_enabled": True, "notification_intake_alarm_triggered": True})

    hass = SimpleNamespace(
        states=SimpleNamespace(
            get=lambda eid: SimpleNamespace(attributes={"friendly_name": "Back Door Contact"})
        )
    )
    watcher = NotificationIntakeWatcher(hass, broker, rules_manager=rules_mgr)
    spawned = []
    watcher._spawn = lambda coro, name: spawned.append((coro, name))

    event = SimpleNamespace(data={
        "entity_id": "alarm_control_panel.alarmo",
        "old_state": SimpleNamespace(state="armed_away", attributes={}),
        "new_state": SimpleNamespace(
            state="triggered",
            attributes={"open_sensors": {"binary_sensor.back_door": "open"}, "arm_mode": "away"},
        ),
    })
    watcher._on_state_changed(event)
    assert len(spawned) == 1
    coro, name = spawned[0]
    assert name == "otis_ai_intake_alarm_triggered"
    asyncio.run(coro)
    broker.async_notify.assert_awaited_once()
    kw = broker.async_notify.call_args.kwargs
    assert kw["severity"] == "critical"
    assert kw["popup_tablets"] is True
    assert "Back Door Contact (open)" in kw["message"]
    assert "Mode: away" in kw["message"]


def test_visual_alert_voice_also_dispatches_companion_push():
    """VisionPresenceManager sends a companion push (tts=False) alongside voice alert."""
    from custom_components.otis_ai.vision_manager import VisionPresenceManager

    broker = MagicMock()
    broker.async_notify = AsyncMock(return_value={"success": True})
    audio_mgr = MagicMock()
    audio_mgr.rules_manager = MagicMock(get_rules=lambda: {"voice_announcements_enabled": True, "voice_filter_passersby": False})
    audio_mgr.is_quiet_hours_active = MagicMock(return_value=(False, 100, ""))
    audio_mgr.async_notify_voice = AsyncMock(return_value={"success": True})

    hass = SimpleNamespace(
        data={"otis_ai": {"notification_broker": broker}},
        states=SimpleNamespace(get=lambda _eid: None),
        bus=SimpleNamespace(async_fire=MagicMock()),
    )
    vm = VisionPresenceManager(hass, audio_manager=audio_mgr)
    vm.async_synthesize_visual_alert_summary = AsyncMock(return_value="Person detected at Front Door")
    vm._update_perimeter_sentinel_sensor = MagicMock()

    res = asyncio.run(vm.async_dispatch_visual_alert_voice(
        {"camera": "camera.front", "name": "Front Door", "severity": "high", "detected_objects": ["person"]},
        track={"track_id": "trk_1", "threat_level": "high"},
        force=True,
        target_area="foyer",
    ))
    assert res["dispatched"] is True
    audio_mgr.async_notify_voice.assert_awaited_once()
    broker.async_notify.assert_awaited_once()
    assert broker.async_notify.call_args.kwargs["tts"] is False


def test_ambient_broker_lighting_and_covers():
    """AmbientBroker evaluates cloudy offsets, bed/quiet guards, and cover deadband cleanly."""
    from custom_components.otis_ai.ambient_broker import AmbientBroker

    sun_state = SimpleNamespace(entity_id="sun.sun", state="above_horizon", attributes={"elevation": 2.0, "azimuth": 120.0})
    weather_state = SimpleNamespace(entity_id="weather.home", state="cloudy", attributes={})
    bed_off = SimpleNamespace(entity_id="binary_sensor.bed_is_in_bed", state="off", attributes={})
    light_state = SimpleNamespace(entity_id="light.kitchen", state="off", attributes={})
    cover_near = SimpleNamespace(entity_id="cover.near", state="open", attributes={"current_tilt_position": 48})
    cover_far = SimpleNamespace(entity_id="cover.far", state="open", attributes={"current_tilt_position": 10})

    state_map = {
        "sun.sun": sun_state,
        "weather.home": weather_state,
        "binary_sensor.bed_is_in_bed": bed_off,
        "light.kitchen": light_state,
        "cover.near": cover_near,
        "cover.far": cover_far,
    }
    async_call = AsyncMock()
    hass = SimpleNamespace(
        states=SimpleNamespace(
            get=lambda eid: state_map.get(eid),
            async_all=lambda dom=None: [v for k, v in state_map.items() if not dom or k.startswith(f"{dom}.")],
        ),
        services=SimpleNamespace(async_call=async_call),
    )
    rules_mgr = MagicMock(get_rules=lambda: {"quiet_hours_enabled": False})
    broker = AmbientBroker(hass, rules_manager=rules_mgr)

    # Cloudy offset pushes inside_adaptive threshold 0.0 -> 4.0, so elev 2.0 turns ON
    ctx = SimpleNamespace(user_id="admin_1")
    res_on = asyncio.run(
        broker.async_evaluate_and_control_lighting(
            profile="inside_adaptive",
            action="turn_on",
            target_lights=["light.kitchen"],
            brightness_pct=80,
            context=ctx,
            now=datetime(2026, 12, 29, 17, 0),
        )
    )
    assert res_on["allowed"] is True
    assert res_on["effective_threshold"] == 4.0
    assert res_on["executed_entities"] == ["light.kitchen"]
    assert async_call.call_args.kwargs["context"] is ctx

    # In-bed blocks turn_on
    bed_off.state = "on"
    res_bed = asyncio.run(
        broker.async_evaluate_and_control_lighting(profile="inside_adaptive", action="turn_on", target_lights=["light.kitchen"])
    )
    assert res_bed["allowed"] is False
    assert res_bed["blocked_by"] == "in_bed"

    # Covers: cloudy forces open_tilt=50; cover.near (48) skipped by deadband 10, cover.far (10) moved
    async_call.reset_mock()
    res_cov = asyncio.run(
        broker.async_control_covers(targets=["cover.near", "cover.far"], cover_type="tilt", profile="auto", deadband_pct=10, context=ctx)
    )
    assert res_cov["target_value"] == 50
    assert res_cov["skipped_deadband"] == ["cover.near"]
    assert res_cov["moved_entities"] == ["cover.far"]
    assert async_call.call_args.kwargs["context"] is ctx
