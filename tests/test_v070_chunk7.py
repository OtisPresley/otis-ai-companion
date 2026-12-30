"""Unit tests for Otis AI Companion v0.7.0 Chunk 7: Guest Mode."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock


REPO_ROOT = Path(__file__).resolve().parent.parent
COMPONENT_DIR = REPO_ROOT / "custom_components" / "otis_ai"
FRONTEND_DIR = COMPONENT_DIR / "frontend"


def _make_state(entity_id: str, state: str, **attrs):
    return SimpleNamespace(entity_id=entity_id, state=state, attributes=dict(attrs))


class _FakeStates:
    def __init__(self, states_list):
        self._map = {s.entity_id: s for s in states_list}

    def get(self, eid: str):
        return self._map.get(eid)

    def async_all(self, domain: str | None = None):
        if domain is None:
            return list(self._map.values())
        prefix = f"{domain}."
        return [s for eid, s in self._map.items() if eid.startswith(prefix)]


class _FakeRules:
    def __init__(self, initial: dict | None = None):
        self._data = dict(initial or {})

    def get_rules(self):
        return dict(self._data)

    async def async_load(self):
        return dict(self._data)

    async def async_save(self, updates: dict):
        self._data.update(updates)
        return dict(self._data)


def test_overnight_window_and_camera_allowlist_and_confirmation(monkeypatch):
    """Overnight window wraps midnight, enforces camera person-only allowlist, and confirms sustained/multi-hit occupancy."""
    from custom_components.otis_ai import guest_mode as gm_mod

    # Midnight wrap tests
    assert gm_mod.is_in_overnight_window(datetime(2026, 12, 29, 23, 15, tzinfo=timezone.utc), "22:00", "06:30")
    assert gm_mod.is_in_overnight_window(datetime(2026, 12, 30, 2, 0, tzinfo=timezone.utc), "22:00", "06:30")
    assert not gm_mod.is_in_overnight_window(datetime(2026, 12, 30, 14, 0, tzinfo=timezone.utc), "22:00", "06:30")

    # Fake entity/area registries with guest area and mixed camera/room sensors
    fake_areas = [SimpleNamespace(id="guest_room", name="Guest Room")]
    fake_entries = {
        "binary_sensor.guest_room_presence": SimpleNamespace(
            entity_id="binary_sensor.guest_room_presence", area_id="guest_room", platform="esphome"
        ),
        "binary_sensor.guest_cam_motion": SimpleNamespace(
            entity_id="binary_sensor.guest_cam_motion", area_id="guest_room", platform="reolink"
        ),
        "binary_sensor.guest_cam_vehicle": SimpleNamespace(
            entity_id="binary_sensor.guest_cam_vehicle", area_id="guest_room", platform="frigate"
        ),
        "binary_sensor.guest_cam_person": SimpleNamespace(
            entity_id="binary_sensor.guest_cam_person", area_id="guest_room", platform="reolink"
        ),
        "binary_sensor.guest_bed_in_bed": SimpleNamespace(
            entity_id="binary_sensor.guest_bed_in_bed", area_id="guest_room", platform="sleepiq"
        ),
    }
    monkeypatch.setattr(gm_mod.ar, "async_get", lambda _h: SimpleNamespace(async_list_areas=lambda: fake_areas))
    monkeypatch.setattr(gm_mod.dr, "async_get", lambda _h: SimpleNamespace(devices={"dev_tv": SimpleNamespace(id="dev_tv", area_id="guest_room")}))
    monkeypatch.setattr(gm_mod.er, "async_get", lambda _h: SimpleNamespace(entities=fake_entries, async_get=fake_entries.get))

    fake_entries["binary_sensor.people_in_bed"] = SimpleNamespace(
        entity_id="binary_sensor.people_in_bed", area_id="guest_room", device_id=None, platform="template"
    )
    fake_entries["binary_sensor.guest_driving"] = SimpleNamespace(
        entity_id="binary_sensor.guest_driving", area_id=None, device_id=None, platform="template"
    )
    fake_entries["binary_sensor.guest_on_home_wi_fi"] = SimpleNamespace(
        entity_id="binary_sensor.guest_on_home_wi_fi", area_id=None, device_id=None, platform="template"
    )
    fake_entries["binary_sensor.guest_room_smoke"] = SimpleNamespace(
        entity_id="binary_sensor.guest_room_smoke", area_id="guest_room", device_id=None, platform="xsense"
    )
    fake_entries["media_player.guest_tv"] = SimpleNamespace(
        entity_id="media_player.guest_tv", area_id=None, device_id="dev_tv", platform="roku"
    )
    fake_entries["light.attic"] = SimpleNamespace(
        entity_id="light.attic", area_id="guest_room", device_id=None, platform="switch_as_x"
    )
    fake_entries["light.ap_guest_closet_led"] = SimpleNamespace(
        entity_id="light.ap_guest_closet_led", area_id="amy_office", device_id=None, platform="unifi"
    )

    states = [
        _make_state("binary_sensor.guest_room_presence", "on", friendly_name="Guest Room Presence", device_class="occupancy"),
        _make_state("binary_sensor.guest_cam_motion", "on", friendly_name="Guest Cam Motion", device_class="motion"),
        _make_state("binary_sensor.guest_cam_vehicle", "on", friendly_name="Guest Cam Vehicle", device_class="occupancy"),
        _make_state("binary_sensor.guest_cam_person", "off", friendly_name="Guest Cam Person", device_class="occupancy"),
        _make_state("binary_sensor.guest_bed_in_bed", "off", friendly_name="Guest Bed", device_class="occupancy"),
        _make_state("binary_sensor.people_in_bed", "on", friendly_name="People in Bed"),
        _make_state("binary_sensor.guest_driving", "on", friendly_name="Guest driving"),
        _make_state("binary_sensor.guest_on_home_wi_fi", "off", friendly_name="Guest on home Wi-Fi"),
        _make_state("binary_sensor.guest_room_smoke", "off", friendly_name="Alarm Status"),
        _make_state("media_player.guest_tv", "idle", friendly_name="Guest TV"),
        _make_state("light.attic", "on", friendly_name="Attic"),
        _make_state("light.ap_guest_closet_led", "on", friendly_name="AP Guest Closet LED"),
    ]
    broker = SimpleNamespace(async_notify=AsyncMock())
    hass = SimpleNamespace(states=_FakeStates(states), data={"otis_ai": {}}, services=SimpleNamespace(async_call=AsyncMock()))
    rules = _FakeRules({
        "guest_mode_enabled": False,
        "guest_overnight_detection_enabled": True,
        "guest_overnight_auto_activate": False,
        "guest_overnight_window_start": "22:00",
        "guest_overnight_window_end": "06:30",
        "guest_overnight_min_minutes": 20,
    })
    mgr = gm_mod.GuestModeManager(hass, "e1", rules, notification_broker=broker)

    discovered = {s["entity_id"] for s in mgr.discover_guest_room_sensors()}
    assert discovered == {
        "binary_sensor.guest_room_presence",
        "binary_sensor.guest_cam_person",
        "binary_sensor.guest_bed_in_bed",
        "binary_sensor.guest_on_home_wi_fi",
        "media_player.guest_tv",
    }
    assert "binary_sensor.people_in_bed" not in discovered
    assert "binary_sensor.guest_driving" not in discovered
    assert "binary_sensor.guest_room_smoke" not in discovered
    assert "light.attic" not in discovered
    assert "light.ap_guest_closet_led" not in discovered

    t0 = datetime(2026, 12, 29, 23, 0, tzinfo=timezone.utc)
    r1 = asyncio.run(mgr.async_evaluate_overnight_occupancy(now=t0))
    assert r1["confirmed_now"] is False
    assert broker.async_notify.call_count == 0

    # Sustained 25 minutes later -> confirmed, alert-only (not auto-activated)
    t1 = t0 + timedelta(minutes=25)
    r2 = asyncio.run(mgr.async_evaluate_overnight_occupancy(now=t1))
    assert r2["confirmed_now"] is True
    assert r2["auto_activated"] is False
    assert r2["notified"] is True
    assert mgr.overnight_occupancy_detected is True
    assert broker.async_notify.call_count == 1

    # Cooldown suppresses duplicate notification 10 minutes later
    r3 = asyncio.run(mgr.async_evaluate_overnight_occupancy(now=t1 + timedelta(minutes=10)))
    assert r3["notified"] is False
    assert broker.async_notify.call_count == 1

    # Auto-activate path
    rules._data["guest_overnight_auto_activate"] = True
    mgr._last_overnight_notify_at = None
    mgr._overnight_detected = False
    r4 = asyncio.run(mgr.async_evaluate_overnight_occupancy(now=t1 + timedelta(minutes=15)))
    assert r4["auto_activated"] is True
    assert rules._data["guest_mode_enabled"] is True


def test_ha_guest_user_and_mobile_app_toggle_and_admin_protection(monkeypatch):
    """Enables/disables eligible guest HA user and mobile_app entries, strictly protecting owner/admin."""
    from custom_components.otis_ai import guest_mode as gm_mod

    admin_user = SimpleNamespace(id="u_admin", name="Jamie", is_owner=True, is_admin=True, system_generated=False, is_active=True)
    sys_user = SimpleNamespace(id="u_sys", name="Supervisor", is_owner=False, is_admin=True, system_generated=True, is_active=True)
    guest_user = SimpleNamespace(id="u_guest", name="Guest", is_owner=False, is_admin=False, system_generated=False, is_active=False)

    async def _update_user(user, is_active=None):
        if is_active is not None:
            user.is_active = is_active

    auth = SimpleNamespace(
        async_get_users=AsyncMock(return_value=[admin_user, sys_user, guest_user]),
        async_update_user=AsyncMock(side_effect=_update_user),
    )

    admin_app = SimpleNamespace(entry_id="ce_admin", domain="mobile_app", title="Jamie iPhone", data={"user_id": "u_admin"}, disabled_by=None)
    admin_tablet = SimpleNamespace(entry_id="ce_admin_tab", domain="mobile_app", title="Jamie Tablet", data={"user_id": "u_kiosk"}, disabled_by=None)
    kiosk_app = SimpleNamespace(entry_id="ce_kiosk", domain="mobile_app", title="Kitchen Tablet", data={"user_id": "u_kitchen"}, disabled_by=None)
    other_app = SimpleNamespace(entry_id="ce_amy", domain="mobile_app", title="Amy Phone", data={"user_id": "u_amy"}, disabled_by=None)
    guest_app = SimpleNamespace(entry_id="ce_guest", domain="mobile_app", title="Guest Phone", data={"user_id": "u_guest"}, disabled_by="user")

    async def _set_disabled_by(entry_id, disabled_by):
        for ce in (admin_app, admin_tablet, kiosk_app, other_app, guest_app):
            if ce.entry_id == entry_id:
                ce.disabled_by = disabled_by

    config_entries = SimpleNamespace(
        async_entries=lambda dom=None: [admin_app, admin_tablet, kiosk_app, other_app, guest_app] if dom == "mobile_app" else [],
        async_set_disabled_by=AsyncMock(side_effect=_set_disabled_by),
    )

    fake_reg = {
        "device_tracker.jamie_tablet_2": SimpleNamespace(entity_id="device_tracker.jamie_tablet_2", config_entry_id="ce_admin_tab"),
        "device_tracker.guest_phone": SimpleNamespace(entity_id="device_tracker.guest_phone", config_entry_id="ce_guest"),
    }
    hass = SimpleNamespace(
        auth=auth,
        config_entries=config_entries,
        states=_FakeStates([
            _make_state("person.jamie_owen", "home", user_id="u_admin", device_trackers=["device_tracker.jamie_tablet_2"]),
            _make_state("person.guest_user", "unknown", user_id="u_guest", friendly_name="Guest User", device_trackers=["device_tracker.guest_phone"]),
        ]),
        data={"otis_ai": {}},
        services=SimpleNamespace(async_services=lambda: {}, async_call=AsyncMock()),
    )
    monkeypatch.setattr(gm_mod.er, "async_get", lambda _h: SimpleNamespace(entities=fake_reg, async_get=fake_reg.get))

    rules = _FakeRules({
        "guest_ha_user_management_enabled": True,
        "guest_mobile_app_management_enabled": True,
        "guest_dashboard_sync_enabled": False,
    })
    mgr = gm_mod.GuestModeManager(hass, "e1", rules)

    disc = asyncio.run(mgr.async_discover_guest_accounts())
    assert [u["user_id"] for u in disc["eligible_users"]] == ["u_guest"]
    app_cats = {m["entry_id"]: m["category"] for m in disc["mobile_apps"]}
    # Admin phone AND admin-tracker-linked tablet MUST be excluded completely
    assert "ce_admin" not in app_cats
    assert "ce_admin_tab" not in app_cats
    assert app_cats["ce_guest"] == "guest"
    assert app_cats["ce_kiosk"] == "kiosk"
    assert app_cats["ce_amy"] == "other_user"

    # Inactive guest user with unknown person state appears in guests_unknown
    geo_snap = mgr.get_geofence_snapshot(rules._data)
    assert geo_snap["guests_unknown"] == ["person.guest_user"]
    assert geo_snap["residents_home"] == ["person.jamie_owen"]

    # Turn Guest Mode ON -> enables guest user & guest mobile app
    on_res = asyncio.run(mgr.async_handle_transition(True))
    assert on_res["ha_user"]["changed"] is True
    assert guest_user.is_active is True
    assert guest_app.disabled_by is None

    # Turn Guest Mode OFF -> disables guest user & guest mobile app
    off_res = asyncio.run(mgr.async_handle_transition(False))
    assert off_res["ha_user"]["changed"] is True
    assert guest_user.is_active is False
    assert guest_app.disabled_by is not None

    # Explicit attempt to target admin user & admin mobile app MUST be refused
    rules._data["guest_ha_user_id"] = "u_admin"
    rules._data["guest_mobile_app_entry_ids"] = ["ce_admin"]
    refused_user = asyncio.run(mgr._async_set_guest_ha_user_active(False, rules._data))
    refused_app = asyncio.run(mgr._async_set_guest_mobile_apps_enabled(False, rules._data))
    assert refused_user["changed"] is False
    assert refused_user["skipped_reason"] == "protected_admin_or_owner_user"
    assert admin_user.is_active is True
    assert refused_app[0]["changed"] is False
    assert admin_app.disabled_by is None


def test_geofence_actions_suppress_away_lock_all_away_and_safe_guest_arrival():
    """Geofence suppresses away when guest home, secures when all away, never unlocks on GPS, never disarms triggered."""
    from custom_components.otis_ai import guest_mode as gm_mod

    broker = SimpleNamespace(async_notify=AsyncMock())
    svc_calls = []

    async def _call(domain, service, data, **kwargs):
        svc_calls.append((domain, service, data))

    states = [
        _make_state("switch.otis_guest_mode", "on"),
        _make_state("person.jamie", "not_home", friendly_name="Jamie"),
        _make_state("person.guest", "home", friendly_name="Guest"),
        _make_state("alarm_control_panel.alarmo", "disarmed"),
        _make_state("lock.front_door", "unlocked"),
    ]
    hass = SimpleNamespace(
        states=_FakeStates(states),
        data={"otis_ai": {}},
        services=SimpleNamespace(async_call=_call),
    )
    rules = _FakeRules({
        "guest_mode_enabled": True,
        "guest_geofence_actions_enabled": True,
        "guest_geofence_lock_on_all_away": True,
        "guest_geofence_arm_away_on_all_away": True,
        "guest_geofence_disarm_on_guest_arrival": True,
        "guest_geofence_notify": True,
    })
    mgr = gm_mod.GuestModeManager(hass, "e1", rules, notification_broker=broker)

    # Case 1: Resident left, guest still home -> suppress away
    r1 = asyncio.run(mgr.async_evaluate_geofence("person.jamie", "home", "not_home"))
    assert r1["decision"] == "suppress_away_guest_home"
    assert svc_calls == []
    assert broker.async_notify.call_count == 1

    # Case 2: Everyone away -> lock + arm_away
    hass.states._map["person.guest"].state = "not_home"
    r2 = asyncio.run(mgr.async_evaluate_geofence("person.guest", "home", "not_home"))
    assert r2["decision"] == "everyone_away"
    assert ("lock", "lock", {"entity_id": "lock.front_door"}) in svc_calls
    assert ("alarm_control_panel", "alarm_arm_away", {"entity_id": "alarm_control_panel.alarmo"}) in svc_calls

    # Case 3a: Guest arrives when armed_away -> disarms alarm, NEVER unlocks deadbolt!
    svc_calls.clear()
    hass.states._map["person.guest"].state = "home"
    hass.states._map["alarm_control_panel.alarmo"].state = "armed_away"
    r3 = asyncio.run(mgr.async_evaluate_geofence("person.guest", "not_home", "home"))
    assert r3["decision"] == "guest_arrived"
    assert ("alarm_control_panel", "alarm_disarm", {"entity_id": "alarm_control_panel.alarmo"}) in svc_calls
    assert not any(dom == "lock" and svc == "unlock" for dom, svc, _ in svc_calls)

    # Case 3b: Guest arrives when TRIGGERED -> NEVER disarms triggered alarm!
    svc_calls.clear()
    hass.states._map["alarm_control_panel.alarmo"].state = "triggered"
    r4 = asyncio.run(mgr.async_evaluate_geofence("person.guest", "not_home", "home"))
    assert r4["decision"] == "guest_arrived"
    assert r4["actions_taken"] == []
    assert svc_calls == []


def test_guest_dashboard_sync_strips_sensitive_entities_and_preserves_admin(monkeypatch):
    """Guest dashboard sync uses DashboardsCollection/LovelaceStorage, strips sensitive cards, and keeps admin security."""
    from custom_components.otis_ai import dashboard_manager as dm_mod

    storage_items = {}
    col = SimpleNamespace(
        data=storage_items,
        async_create_item=AsyncMock(side_effect=lambda item: storage_items.setdefault(item["url_path"], item)),
        async_update_item=AsyncMock(side_effect=lambda key, upd: storage_items[key].update(upd)),
    )

    class _FakeDashObj:
        def __init__(self, cfg=None):
            self.config = cfg

        async def async_load(self, force=False):
            return self.config

        async def async_save(self, cfg):
            self.config = cfg

    admin_cfg = {
        "title": "Otis AI",
        "theme": "otis_midnight",
        "views": [
            {"title": "Home", "path": "home", "cards": []},
            {
                "title": "Guest Room",
                "path": "area_guest_room",
                "icon": "mdi:bed",
                "cards": [
                    {"type": "light", "entity": "light.guest_lamp"},
                    {"type": "picture-entity", "entity": "camera.guest_hall", "camera_image": "camera.guest_hall"},
                    {"type": "entity", "entity": "alarm_control_panel.alarmo"},
                    {"type": "entity", "entity": "lock.front_door"},
                    {"type": "entity", "entity": "switch.otis_guest_mode"},
                ],
            },
        ],
    }
    dashboards = {
        "otis-ai": _FakeDashObj(admin_cfg),
        "command-center": _FakeDashObj({"title": "Command Center", "views": []}),
        "otis-guest": _FakeDashObj({}),
    }
    ll_data = SimpleNamespace(dashboards=dashboards)
    ws_obj = SimpleNamespace(storage_collection=col)

    def _ws_handler():
        return None

    _ws_handler.__self__ = ws_obj  # type: ignore[attr-defined]
    fake_areas = [
        SimpleNamespace(id="guest_room", name="Guest Room"),
        SimpleNamespace(id="master_bedroom", name="Master Bedroom"),
        SimpleNamespace(id="office", name="Office"),
    ]
    fake_entries = {
        "light.guest_lamp": SimpleNamespace(entity_id="light.guest_lamp", area_id="guest_room", disabled_by=None, hidden_by=None, name="Guest Lamp", original_name="Guest Lamp", device_class=None, original_device_class=None),
        "light.master_lamp": SimpleNamespace(entity_id="light.master_lamp", area_id="master_bedroom", disabled_by=None, hidden_by=None, name="Master Lamp", original_name="Master Lamp", device_class=None, original_device_class=None),
        "light.office_lamp": SimpleNamespace(entity_id="light.office_lamp", area_id="office", disabled_by=None, hidden_by=None, name="Office Lamp", original_name="Office Lamp", device_class=None, original_device_class=None),
    }
    monkeypatch.setattr(dm_mod.ar, "async_get", lambda _h: SimpleNamespace(async_list_areas=lambda: fake_areas))
    monkeypatch.setattr(dm_mod.er, "async_get", lambda _h: SimpleNamespace(entities=fake_entries))

    states = [
        _make_state("light.guest_lamp", "off", friendly_name="Guest Lamp"),
        _make_state("light.master_lamp", "off", friendly_name="Master Lamp"),
        _make_state("light.office_lamp", "off", friendly_name="Office Lamp"),
    ]
    hass = SimpleNamespace(
        states=_FakeStates(states),
        data={"lovelace": ll_data, "websocket_api": {"lovelace/dashboards/list": (_ws_handler, {})}},
        bus=SimpleNamespace(async_fire=MagicMock()),
        config=SimpleNamespace(path=lambda *_a: "/nonexistent"),
    )
    rules = _FakeRules({
        "guest_mode_enabled": True,
        "guest_dashboard_sync_enabled": True,
        "guest_dashboard_hide_when_inactive": True,
    })
    dm = dm_mod.DashboardManager(hass, rules_manager=rules)

    # Admin -> Guest sync when active
    res_on = asyncio.run(dm.async_sync_guest_dashboard(guest_mode_active=True, direction="admin_to_guest"))
    assert res_on["success"] is True
    assert res_on["show_in_sidebar"] is True
    assert res_on["require_admin"] is False
    assert res_on["synced_areas"] == ["Guest Room"]
    assert "Master Bedroom" in res_on["excluded_areas"]
    assert "Office" in res_on["excluded_areas"]
    assert res_on["theme"] == "otis_midnight"
    assert res_on["stripped_sensitive_entities_count"] >= 4

    guest_blob = json.dumps(dashboards["otis-guest"].config)
    assert "light.guest_lamp" in guest_blob
    assert "camera.guest_hall" not in guest_blob
    assert "alarm_control_panel.alarmo" not in guest_blob
    assert "lock.front_door" not in guest_blob
    assert "otis_guest_mode" not in guest_blob

    # Admin -> Guest sync when inactive hides from sidebar
    res_off = asyncio.run(dm.async_sync_guest_dashboard(guest_mode_active=False, direction="admin_to_guest"))
    assert res_off["show_in_sidebar"] is False
    assert storage_items["otis-guest"]["show_in_sidebar"] is False

    # Guest -> Admin sync preserves Admin security/camera/lock cards
    res_back = asyncio.run(dm.async_sync_guest_dashboard(direction="guest_to_admin"))
    assert res_back["success"] is True
    assert "area_guest_room" in res_back["updated_views"]
    admin_guest_view_blob = json.dumps([v for v in dashboards["otis-ai"].config["views"] if v["path"] == "area_guest_room"][0])
    assert "camera.guest_hall" in admin_guest_view_blob
    assert "alarm_control_panel.alarmo" in admin_guest_view_blob
    assert "lock.front_door" in admin_guest_view_blob


def test_rules_coercion_fast_path_and_translations_parity(tmp_path):
    """Rules persist & clamp new Guest Mode keys, fast path enforces admin RBAC, and all 10 translations match."""
    from custom_components.otis_ai import local_fast_path as lfp
    from custom_components.otis_ai import rules_manager as rm_mod

    # 1. Rules persistence & coercion
    hass_store = SimpleNamespace(
        data={"otis_ai": {}},
        config=SimpleNamespace(path=lambda *p: str(tmp_path.joinpath(*p))),
        states=_FakeStates([]),
    )
    rm = rm_mod.BehavioralRulesManager(hass_store)
    saved = asyncio.run(
        rm.async_save({
            "guest_mode_programmed_slot": 999,
            "guest_mode_auto_off_at": "2026-12-31T00:00:00+00:00",
            "guest_overnight_min_minutes": 1,
            "guest_overnight_window_start": "23:45",
            "guest_overnight_window_end": "invalid",
            "guest_overnight_sensors": "binary_sensor.a, binary_sensor.b, binary_sensor.a",
            "guest_dashboard_url_path": "My Guest Dash!",
        })
    )
    assert saved["guest_mode_programmed_slot"] == 250
    assert saved["guest_mode_auto_off_at"] == "2026-12-31T00:00:00+00:00"
    assert saved["guest_overnight_min_minutes"] == 5
    assert saved["guest_overnight_window_start"] == "23:45"
    assert saved["guest_overnight_window_end"] == "06:30"
    assert saved["guest_overnight_sensors"] == ["binary_sensor.a", "binary_sensor.b"]
    assert saved["guest_dashboard_url_path"] == "my-guest-dash"

    # 2. Local fast path status + admin-gated toggle
    assert lfp.is_guest_mode_query("Is guest mode on?") is True
    assert lfp.is_guest_mode_query("turn on guest mode") is True
    assert lfp.is_guest_mode_query("create an automation for guest mode") is False

    hass_auth = SimpleNamespace(
        states=_FakeStates([_make_state("switch.otis_guest_mode", "off")]),
        auth=SimpleNamespace(async_get_user=AsyncMock()),
        services=SimpleNamespace(async_call=AsyncMock()),
        data={"otis_ai": {}},
    )
    non_admin_speech, _ = asyncio.run(
        lfp.async_handle_guest_mode_fast_path(
            hass_auth,
            "turn on guest mode",
            context=SimpleNamespace(user_id="u_guest"),
            ha_user=SimpleNamespace(is_admin=False),
        )
    )
    assert "administrators" in non_admin_speech.lower()
    assert hass_auth.services.async_call.call_count == 0

    admin_speech, _ = asyncio.run(
        lfp.async_handle_guest_mode_fast_path(
            hass_auth,
            "turn on guest mode",
            context=SimpleNamespace(user_id="u_admin"),
            ha_user=SimpleNamespace(is_admin=True),
        )
    )
    assert "activated" in admin_speech.lower()
    assert hass_auth.services.async_call.call_count == 1

    status_speech, _ = asyncio.run(lfp.async_handle_guest_mode_fast_path(hass_auth, "guest mode status"))
    assert "OFF" in status_speech

    # 3. Translations parity for manage_guest_mode
    services_yaml = (COMPONENT_DIR / "services.yaml").read_text(encoding="utf-8")
    assert "\nmanage_guest_mode:" in services_yaml
    trans_files = sorted((COMPONENT_DIR / "translations").glob("*.json"))
    assert len(trans_files) == 10
    for tf in trans_files:
        data = json.loads(tf.read_text(encoding="utf-8"))
        assert "manage_guest_mode" in data.get("services", {}), f"Missing manage_guest_mode in {tf.name}"


def test_frontend_guest_mode_2_quickjs_and_version():
    """All modified JS modules parse cleanly in QuickJS, keep CARD_VERSION 0.7.0, and render Guest Mode UI."""
    import quickjs

    card_src = (FRONTEND_DIR / "otis-companion-card.js").read_text(encoding="utf-8")
    modals_src = (FRONTEND_DIR / "card-modals.js").read_text(encoding="utf-8")
    tabs_src = (FRONTEND_DIR / "card-tabs.js").read_text(encoding="utf-8")

    # Verify "Guest Mode 2.0" does not appear anywhere in integration code, UI, services, or translations
    for p in COMPONENT_DIR.rglob("*"):
        if p.is_file() and p.suffix in (".py", ".js", ".yaml", ".json"):
            assert "Guest Mode 2.0" not in p.read_text(encoding="utf-8"), f"Found 'Guest Mode 2.0' in {p}"

    assert 'const CARD_VERSION = "0.7.0";' in card_src
    assert 'id="rules-tab-guest"' in modals_src
    assert "_renderRulesGuestTab(rules)" in modals_src
    assert 'id="btn-open-guest-mode-rules"' in tabs_src
    assert 'case "activate_guest_mode":' in card_src

    ctx = quickjs.Context()
    ctx.eval(
        """
        const _esc = (s) => String(s ?? "").replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;");
        """
    )
    for fname in ("card-modals.js", "card-tabs.js", "otis-companion-card.js"):
        src = (FRONTEND_DIR / fname).read_text(encoding="utf-8")
        # Strip ES module import/export syntax for syntax check in QuickJS script mode
        import re as _re
        cleaned = _re.sub(r"^\s*import\s+.*?;\s*$", "", src, flags=_re.M | _re.S)
        cleaned = _re.sub(r"^\s*export\s+(const|let|var|function|class|default)\s+", r"\1 ", cleaned, flags=_re.M)
        ctx.eval(f"(function(){{\n{cleaned}\n}});")

    # Smoke-execute _renderRulesGuestTab
    m_start = modals_src.index("_renderRulesGuestTab(rules) {")
    m_end = modals_src.index("\n  _renderRulesVoiceTab(", m_start) if "\n  _renderRulesVoiceTab(" in modals_src[m_start:] else modals_src.index("\n  _renderRules", m_start + 30)
    method_body = modals_src[m_start:m_end].rstrip().rstrip(",")
    html = ctx.eval(
        f"""
        (function() {{
          const obj = {{
            _escapeHtml: _esc,
            _hass: {{ states: {{
              "person.jamie": {{ entity_id: "person.jamie", attributes: {{ friendly_name: "Jamie" }} }},
              "person.kitchen": {{ entity_id: "person.kitchen", attributes: {{ friendly_name: "Kitchen" }} }},
              "person.dexter": {{ entity_id: "person.dexter", attributes: {{ friendly_name: "Dexter" }} }},
              "person.guest_user": {{ entity_id: "person.guest_user", attributes: {{ friendly_name: "Guest User" }} }}
            }} }},
            _capabilityMap: {{
              areas: {{ guest_room: {{ name: "Guest Room" }} }},
              guest_mode: {{
                active: true,
                overnight_detection: {{ detected: true, sensors: [{{ entity_id: "binary_sensor.guest_presence", name: "Guest Presence", state: "on" }}] }},
                accounts: {{
                  eligible_users: [{{ user_id: "u2", name: "Guest", is_active: true, auto_matched: true }}],
                  mobile_apps: [
                    {{ entry_id: "m2", title: "Guest Phone", is_enabled: true, auto_matched: true, category: "guest" }},
                    {{ entry_id: "m3", title: "Kitchen Tablet", is_enabled: true, auto_matched: false, category: "kiosk" }}
                  ]
                }},
                geofence: {{ snapshot: {{ residents_home: ["person.jamie"], guests_home: [], guests_unknown: ["person.guest_user"] }} }},
                dashboard_sync: {{ url_path: "otis-guest", exists: true }}
              }}
            }},
            {method_body}
          }};
          return obj._renderRulesGuestTab({{ guest_mode_enabled: true, person_profiles: {{ dexter: {{ entity_type: "pet" }} }} }});
        }})();
        """
    )
    assert "Guest Mode: ACTIVE" in html
    assert "Guest Mode 2.0" not in html
    assert "Sync Guest Dashboard (Admin → Guest)" in html
    assert "btn-guest-sync-dash" in html
    assert "Guest Phone" in html
    assert "Show other non-admin devices (Advanced" in html
    assert "Guest User (Auto)" in html
    assert "Kitchen</span>" not in html
    assert "Dexter</span>" not in html
    assert "Guest Room" in html
