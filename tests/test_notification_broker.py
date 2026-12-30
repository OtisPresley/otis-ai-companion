"""Unit tests for Phase 10A NotificationBroker & Pillow banner renderer."""
from __future__ import annotations

import asyncio
import io
import os
from types import SimpleNamespace
from unittest.mock import MagicMock

from PIL import Image


def _make_hass(tmp_path):
    hass = MagicMock()
    hass.config.path = lambda *parts: os.path.join(str(tmp_path), *parts)
    hass.states.get = MagicMock(return_value=None)
    hass.states.async_all = MagicMock(return_value=[])

    async def _run_exec(fn, *args):
        return fn(*args)

    hass.async_add_executor_job = _run_exec
    hass.http = MagicMock()
    hass.http.async_sign_path = MagicMock(side_effect=lambda url, td: f"{url}?authSig=test_sig_{int(td.total_seconds())}")
    return hass


def _sample_jpeg_bytes(color=(180, 90, 40), size=(640, 360)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="JPEG")
    return buf.getvalue()


def test_resolve_theme_palette_presets_and_fallback():
    from custom_components.otis_ai.notification_broker import DEFAULT_PALETTE, resolve_theme_palette

    default_pal = resolve_theme_palette(None)
    assert default_pal["primary"] == DEFAULT_PALETTE["primary"]

    cyber = resolve_theme_palette("cyberpunk")
    assert cyber["primary"].lower() == "#00f0ff"
    assert cyber["dark_mode"] is True

    prefixed = resolve_theme_palette("otis_generate_cyberpunk")
    assert prefixed["primary"].lower() == "#00f0ff"


def test_render_banner_png_bytes_dimensions_and_archetypes():
    from custom_components.otis_ai.notification_broker import (
        BANNER_HEIGHT,
        BANNER_WIDTH,
        NotificationBannerSpec,
        render_banner_png_bytes,
    )

    for severity, icon in [
        ("critical", "smoke_co"),
        ("warning", "leak_sensor"),
        ("success", "dryer"),
        ("info", "lock"),
        ("info", "camera"),
        ("info", "ev_charger"),
        ("info", "network"),
        ("info", "media"),
    ]:
        spec = NotificationBannerSpec(
            title=f"Test {severity.title()} Alert",
            message="Detailed alert message wrapping cleanly across lines.",
            severity=severity,
            icon=icon,
            room="Amy's Office",
            metric="98%",
            metric_label="Battery Level",
            tag=f"test_{icon}",
            timestamp="4:55 PM",
        )
        png = render_banner_png_bytes(spec)
        assert png[:8] == b"\x89PNG\r\n\x1a\n"
        with Image.open(io.BytesIO(png)) as img:
            assert img.size == (BANNER_WIDTH, BANNER_HEIGHT)
            assert img.format == "PNG"


def test_broker_renders_to_private_storage_signs_url_and_prunes(tmp_path):
    from custom_components.otis_ai.notification_broker import NotificationBannerSpec, NotificationBroker

    hass = _make_hass(tmp_path)
    broker = NotificationBroker(hass)

    results = []
    for i in range(4):
        spec = NotificationBannerSpec(
            title=f"Smoke Alert #{i}",
            message="Smoke detected in Amy's Office.",
            severity="critical",
            icon="smoke_co",
            room="Amy's Office",
            metric="42 ppm",
            metric_label="CO Level",
            tag="smoke_alert",
            snapshot_bytes=_sample_jpeg_bytes() if i == 3 else None,
        )
        res = asyncio.run(broker.async_render_banner(spec, expiry_seconds=3600, max_banners=2))
        results.append(res)

    latest = results[-1]
    assert latest["success"] is True
    assert latest["has_snapshot"] is True
    assert latest["width"] == 1200
    assert latest["height"] == 600
    # Must be stored strictly under .storage/otis_ai/media/notifications (never /config/www)
    assert ".storage/otis_ai/media/notifications" in latest["path"].replace("\\", "/")
    assert "/www/" not in latest["path"].replace("\\", "/")
    assert os.path.isfile(latest["path"])
    assert latest["signed_url"].startswith("/api/otis_ai/media/notifications/otis_smoke_alert_")
    assert "authSig=test_sig_3600" in latest["signed_url"]

    # Retention pruning kept at most 2 banners
    remaining = [f for f in os.listdir(broker.media_dir) if f.endswith(".png")]
    assert len(remaining) <= 2


def test_notification_media_view_auth_and_traversal_guards(tmp_path):
    from unittest.mock import patch

    from custom_components.otis_ai.notification_broker import (
        NotificationBannerSpec,
        NotificationBroker,
        OtisNotificationMediaView,
    )

    hass = _make_hass(tmp_path)
    broker = NotificationBroker(hass)
    view = OtisNotificationMediaView(hass, broker.media_dir)

    assert view.requires_auth is True

    rendered = asyncio.run(
        broker.async_render_banner(NotificationBannerSpec(title="Dryer Done", severity="success", icon="dryer"))
    )
    fname = rendered["filename"]

    def _fake_resp(*, status=200, text=None, body=None, content_type=None, headers=None):
        return SimpleNamespace(status=status, text=text, body=body, content_type=content_type, headers=headers or {})

    with patch("custom_components.otis_ai.notification_broker.web.Response", side_effect=_fake_resp):
        # Valid file returns 200 PNG
        resp_ok = asyncio.run(view.get(MagicMock(), fname))
        assert resp_ok.status == 200
        assert resp_ok.content_type == "image/png"
        assert resp_ok.body[:8] == b"\x89PNG\r\n\x1a\n"

        # Path traversal & disallowed extensions rejected with 400
        for bad in ("../secrets.yaml", "foo/bar.png", "evil.svg", "banner.html"):
            resp_bad = asyncio.run(view.get(MagicMock(), bad))
            assert resp_bad.status == 400

        # Non-existent valid PNG name returns 404
        resp_404 = asyncio.run(view.get(MagicMock(), "otis_missing_123.png"))
        assert resp_404.status == 404


def test_non_admin_camera_snapshot_permission_enforced(tmp_path):
    from custom_components.otis_ai.notification_broker import NotificationBroker

    hass = _make_hass(tmp_path)
    broker = NotificationBroker(hass)

    denied_user = SimpleNamespace(
        is_admin=False,
        permissions=SimpleNamespace(check_entity=lambda eid, perm: False),
    )
    snap = asyncio.run(broker._async_fetch_camera_snapshot("camera.front_door", ha_user=denied_user))
    assert snap is None


def test_async_notify_deep_linking_routing_quiet_hours_and_dedup(tmp_path):
    from datetime import datetime
    from unittest.mock import AsyncMock, patch

    from custom_components.otis_ai.notification_broker import NotificationBroker

    hass = _make_hass(tmp_path)
    hass.services = MagicMock()
    hass.services.async_services = MagicMock(return_value={"notify": {"mobile_app_jamies_iphone": {}, "other": {}}})
    hass.services.async_call = AsyncMock()

    area_reg = MagicMock()
    area_reg.async_list_areas.return_value = [
        SimpleNamespace(id="amys_office", name="Amy's Office"),
        SimpleNamespace(id="kitchen", name="Kitchen"),
    ]
    broker = NotificationBroker(hass)
    ctx = SimpleNamespace(id="ctx-1", user_id="admin-1")

    with patch("custom_components.otis_ai.notification_broker.ar.async_get", return_value=area_reg):
        # 1. Daytime info notification with area deep-linking + custom action + TTS
        res = asyncio.run(
            broker.async_notify(
                title="Smoke Battery Low",
                message="Replace battery soon.",
                severity="info",
                icon="smoke_co",
                area="amys_office",
                metric="12%",
                metric_label="Battery",
                tag="office_bat",
                actions=[{"action": "ACK_BAT", "title": "Acknowledge"}],
                persistent=True,
                tts=True,
                tts_media_player="media_player.office_speaker",
                context=ctx,
                now=datetime(2026, 12, 15, 14, 0),
            )
        )
        assert res["success"] is True
        assert res["deduplicated"] is False
        assert res["deep_link"] == "/command-center/area_amys_office"
        assert res["room"] == "Amy's Office"
        assert res["quiet_hours_active"] is False
        assert "notify.mobile_app_jamies_iphone" in res["delivered_targets"]
        assert "persistent_notification.create" in res["delivered_targets"]
        assert "tts.cloud_say:media_player.office_speaker" in res["delivered_targets"]

        # Verify Companion App payload carries url, clickAction, signed image, actions, and forwarded context
        mobile_call = next(c for c in hass.services.async_call.call_args_list if c.args[0] == "notify")
        assert mobile_call.args[1] == "mobile_app_jamies_iphone"
        assert mobile_call.kwargs["context"] is ctx
        mdata = mobile_call.args[2]["data"]
        assert mdata["url"] == "/command-center/area_amys_office"
        assert mdata["clickAction"] == "/command-center/area_amys_office"
        assert "authSig=" in mdata["image"]
        assert mdata["attachment"]["url"] == mdata["image"]
        assert any(a["action"] == "URI" and a["uri"] == "/command-center/area_amys_office" for a in mdata["actions"])

        # 2. Identical tag within dedup window is deduplicated
        calls_before = hass.services.async_call.call_count
        res_dup = asyncio.run(
            broker.async_notify(
                title="Smoke Battery Low",
                message="Replace battery soon.",
                severity="info",
                area="amys_office",
                metric="12%",
                tag="office_bat",
                now=datetime(2026, 12, 15, 14, 0),
            )
        )
        assert res_dup["deduplicated"] is True
        assert hass.services.async_call.call_count == calls_before

        # 3. Quiet hours (23:30) silences info push + suppresses TTS, but critical bypasses quiet hours
        hass.services.async_call.reset_mock()
        res_quiet = asyncio.run(
            broker.async_notify(
                title="Dryer Done",
                message="Cycle finished.",
                severity="info",
                area="kitchen",
                tag="dryer_done",
                tts=True,
                tts_media_player="media_player.kitchen",
                now=datetime(2026, 12, 15, 23, 30),
            )
        )
        assert res_quiet["quiet_hours_active"] is True
        assert res_quiet["silent_push"] is True
        assert res_quiet["tts_suppressed"] is True

        hass.services.async_call.reset_mock()
        res_crit = asyncio.run(
            broker.async_notify(
                title="Smoke Detected",
                message="Evacuate immediately!",
                severity="critical",
                icon="smoke_co",
                area="amys_office",
                tag="smoke_alarm",
                tts=True,
                tts_media_player="media_player.all_speakers",
                now=datetime(2026, 12, 15, 23, 30),
            )
        )
        assert res_crit["quiet_hours_active"] is False
        assert res_crit["tts_suppressed"] is False
        assert "tts.cloud_say:media_player.all_speakers" in res_crit["delivered_targets"]
        crit_call = next(c for c in hass.services.async_call.call_args_list if c.args[0] == "notify")
        assert crit_call.args[2]["data"]["push"]["interruption-level"] == "critical"
        assert crit_call.args[2]["data"]["priority"] == "high"


def test_automation_architect_and_proactive_feed_notify_migration(tmp_path):
    from custom_components.otis_ai import DiscoveryEngine
    from custom_components.otis_ai.automation_architect import (
        AutomationArchitect,
        dump_ha_2026_yaml,
        upgrade_proactive_automation_payload,
    )

    hass = _make_hass(tmp_path)
    hass.services = MagicMock()
    hass.services.has_service = MagicMock(side_effect=lambda dom, srv: dom == "otis_ai" and srv == "notify")

    # 1. AutomationArchitect routes to otis_ai.notify when no script.notify_router exists
    arch = AutomationArchitect(hass)
    auto = arch.build_notification_router_automation(
        alias="Kitchen Leak Alert",
        description="Alert on kitchen leak.",
        triggers=[{"trigger": "state", "entity_id": "binary_sensor.kitchen_leak", "to": "on"}],
        title="Kitchen Leak Detected",
        message="Water detected under sink.",
        severity="critical",
        area="kitchen",
        icon="leak_sensor",
    )
    yaml_out = dump_ha_2026_yaml(auto)
    assert "action: otis_ai.notify" in yaml_out
    assert "area: kitchen" in yaml_out
    assert "icon: leak_sensor" in yaml_out

    # 2. upgrade_proactive_automation_payload upgrades mobile_app notify call to otis_ai.notify
    legacy = {
        "alias": "Kitchen Smoke Alert",
        "trigger": [{"platform": "state", "entity_id": "binary_sensor.kitchen_smoke", "to": "on"}],
        "action": [
            {
                "service": "notify.mobile_app_jamies_iphone",
                "data": {"title": "Smoke!", "message": "Check kitchen."},
            }
        ],
    }
    upgraded = upgrade_proactive_automation_payload(hass, legacy, prefer_otis_notify=True, area="kitchen")
    up_yaml = dump_ha_2026_yaml(upgraded)
    assert "action: otis_ai.notify" in up_yaml
    assert "area: kitchen" in up_yaml
    assert "notify.mobile_app_jamies_iphone" in up_yaml  # preserved in targets

    # 3. Proactive Feed _inspect_config_files_sync emits migration card for legacy notify automations
    autos_yaml = os.path.join(str(tmp_path), "automations.yaml")
    with open(autos_yaml, "w", encoding="utf-8") as fh:
        fh.write(
            "- id: '99112233'\n"
            "  alias: 'Kitchen Leak Phone Alert'\n"
            "  trigger:\n"
            "    - platform: state\n"
            "      entity_id: binary_sensor.kitchen_leak\n"
            "      to: 'on'\n"
            "  action:\n"
            "    - service: notify.mobile_app_jamies_iphone\n"
            "      data:\n"
            "        title: 'Leak Detected'\n"
            "        message: 'Check under the sink.'\n"
        )

    engine = DiscoveryEngine(hass)
    audit = engine._inspect_config_files_sync({"binary_sensor.kitchen_leak"})
    notify_cards = [s for s in audit["improvement_suggestions"] if s["id"] == "migrate_notify_broker_99112233"]
    assert len(notify_cards) == 1
    card = notify_cards[0]
    assert card["action_type"] == "upgrade_notify_yaml"
    assert card["action_payload"]["target_coordinator"] == "notification_broker"
    assert card["action_payload"]["changes_count"] == 1
    assert "service: otis_ai.notify" in card["action_payload"]["yaml"]
    assert "area: kitchen" in card["action_payload"]["yaml"]
    # Surgical guarantee: original trigger key & entity preserved verbatim
    assert "trigger:" in card["action_payload"]["yaml"]
    assert "binary_sensor.kitchen_leak" in card["action_payload"]["yaml"]


def test_surgical_notify_upgrade_leaves_everything_else_untouched():
    from custom_components.otis_ai.automation_architect import upgrade_notify_calls_surgically

    original = {
        "id": "1711111",
        "alias": "Lighting: Adaptive Inside Lights",
        "description": "Custom adaptive lighting",
        "trigger": [{"platform": "state", "entity_id": "light.great_room_led", "to": "on"}],
        "condition": [{"condition": "state", "entity_id": "input_boolean.guest_mode", "state": "off"}],
        "action": [
            {"service": "light.turn_on", "target": {"entity_id": "light.great_room_led"}, "data": {"brightness_pct": 85}},
            {"service": "notify.mobile_app_jamies_iphone", "data": {"title": "Lights", "message": "Turned on"}},
        ],
        "mode": "parallel",
        "max": 5,
    }
    upgraded, changes = upgrade_notify_calls_surgically(original, area="great_room")
    assert len(changes) == 1
    assert upgraded["id"] == original["id"]
    assert upgraded["alias"] == original["alias"]
    assert upgraded["trigger"] == original["trigger"]
    assert upgraded["condition"] == original["condition"]
    assert upgraded["mode"] == "parallel"
    assert upgraded["max"] == 5
    # Non-notify light action is 100% untouched (even indicator LED & brightness_pct)
    assert upgraded["action"][0] == original["action"][0]
    # Only the notify action was replaced
    assert upgraded["action"][1]["service"] == "otis_ai.notify"
    assert upgraded["action"][1]["data"]["area"] == "great_room"
    assert upgraded["action"][1]["data"]["targets"] == ["notify.mobile_app_jamies_iphone"]


def test_sign_ha_http_path_uses_canonical_http_auth_module(tmp_path):
    """Verify persistent notification banners get real ?authSig= URLs via http.auth.async_sign_path."""
    from datetime import timedelta
    from unittest.mock import patch

    from custom_components.otis_ai import notification_broker as nb

    # Simulate real Home Assistant where hass.http does NOT expose async_sign_path as a method
    hass = MagicMock()
    hass.http = SimpleNamespace()  # no async_sign_path attribute
    hass.config.path = lambda *parts: str(tmp_path.joinpath(*parts))

    fake_sign = MagicMock(
        side_effect=lambda _h, path, td: f"{path}?authSig=real_sig_{int(td.total_seconds())}"
    )
    with patch.object(nb, "_ha_async_sign_path", fake_sign):
        signed = nb.sign_ha_http_path(hass, "/api/otis_ai/media/notifications/banner.png", timedelta(seconds=3600))
    assert signed == "/api/otis_ai/media/notifications/banner.png?authSig=real_sig_3600"
    fake_sign.assert_called_once()




def test_notification_broker_smart_inference_for_calendar_room_and_camera(tmp_path):
    """Verify NotificationBroker automatically infers icon, severity, metric, camera, and deep link from title/message."""
    from datetime import datetime
    from unittest.mock import AsyncMock, patch

    from custom_components.otis_ai.notification_broker import NotificationBroker

    hass = _make_hass(tmp_path)
    hass.services = MagicMock()
    hass.services.async_services = MagicMock(return_value={"notify": {"mobile_app_phone": {}}})
    hass.services.async_call = AsyncMock()

    cal_state = SimpleNamespace(entity_id="calendar.household", state="on", attributes={"friendly_name": "Household"})
    cam_state = SimpleNamespace(
        entity_id="camera.front_door_clear",
        state="idle",
        attributes={"friendly_name": "Front Door Camera"},
    )
    hass.states.async_all = MagicMock(
        side_effect=lambda domain=None: (
            [cal_state] if domain == "calendar"
            else ([cam_state] if domain == "camera" else [cal_state, cam_state])
        )
    )

    area_reg = SimpleNamespace(
        async_list_areas=lambda: [
            SimpleNamespace(id="laundry_room", name="Laundry Room"),
            SimpleNamespace(id="kitchen", name="Kitchen"),
        ]
    )

    broker = NotificationBroker(hass)
    fixed_now = datetime(2026, 12, 16, 10, 0, 0)

    with patch("custom_components.otis_ai.notification_broker.ar.async_get", return_value=area_reg, create=True):
        # 1. Calendar entry automation: Trash & Recycling (only title + message passed!)
        res_trash = asyncio.run(
            broker.async_notify(
                title="Trash & Recycling Pickup",
                message="Put bins at the curb by 7:00 AM",
                now=fixed_now,
            )
        )
        assert res_trash["success"] is True
        assert res_trash["icon"] == "trash"
        assert res_trash["severity"] == "info"
        assert res_trash["metric"] == "7:00 AM"
        assert res_trash["deep_link"] == "/calendar"
        assert res_trash["banner"]["success"] is True

        # 2. Calendar appointment -> calendar icon + date tile + /calendar deep link
        res_appt = asyncio.run(
            broker.async_notify(
                title="Soccer Practice",
                message="Starts at 5:30 PM",
                now=fixed_now,
            )
        )
        assert res_appt["icon"] == "calendar"
        assert res_appt["deep_link"] == "/calendar"
        assert res_appt["banner"]["success"] is True

        # 3. Room + appliance completion -> Laundry Room area deep link + success severity + drum icon
        res_dryer = asyncio.run(
            broker.async_notify(
                title="Laundry Room Dryer Finished",
                message="Cycle complete",
                now=fixed_now,
            )
        )
        assert res_dryer["icon"] == "drum"
        assert res_dryer["severity"] == "success"
        assert res_dryer["room"] == "Laundry Room"
        assert res_dryer["deep_link"] == "/command-center/area_laundry_room"

        # 4. Delivery at Front Door -> package icon + auto camera.front_door_clear + security studio deep link
        res_pkg = asyncio.run(
            broker.async_notify(
                title="Front Door Package Delivered",
                message="UPS dropped off a parcel on the porch",
                now=fixed_now,
            )
        )
        assert res_pkg["icon"] == "package"
        assert res_pkg["camera_entity_id"] == "camera.front_door_clear"
        assert res_pkg["deep_link"] == "/command-center/security"

        # 5. Explicit caller overrides always win over inferred defaults
        res_explicit = asyncio.run(
            broker.async_notify(
                title="Trash & Recycling Pickup",
                message="Put bins out",
                icon="bell",
                severity="warning",
                url="/lovelace/chores",
                metric="2 Bins",
                now=fixed_now,
            )
        )
        assert res_explicit["icon"] == "bell"
        assert res_explicit["severity"] == "warning"
        assert res_explicit["deep_link"] == "/lovelace/chores"
        assert res_explicit["metric"] == "2 Bins"

        # 6. Dentist/doctor appointment -> calendar icon, parsed date tile, mdi:calendar, Open action & link
        hass.services.async_call.reset_mock()
        res_dentist = asyncio.run(
            broker.async_notify(
                title="Dentist Appointment Tomorrow",
                message="Dr. Smith checkup at 2:30 PM on Dec 17",
                persistent=True,
                now=fixed_now,
            )
        )
        assert res_dentist["icon"] == "calendar"
        assert res_dentist["deep_link"] == "/calendar"
        assert res_dentist["metric"] == "2:30 PM"
        mobile_call = next(c for c in hass.services.async_call.call_args_list if c.args[0] == "notify")
        mdata = mobile_call.args[2]["data"]
        assert mdata["notification_icon"] == "mdi:calendar"
        assert mdata["icon_url"] == mdata["image"]
        assert {"action": "URI", "title": "Open", "uri": "/calendar"} in mdata["actions"]
        pn_call = next(c for c in hass.services.async_call.call_args_list if c.args[0] == "persistent_notification")
        assert "[Open](/calendar)" in pn_call.args[2]["message"]
        assert "Open Command Center" not in pn_call.args[2]["message"]


def test_notification_broker_smart_audience_and_auto_persistent(tmp_path):
    """Verify auto audience routing (admins / named user / home / everyone) and persistent='auto'."""
    from datetime import datetime
    from unittest.mock import AsyncMock, patch

    from custom_components.otis_ai.notification_broker import NotificationBroker

    hass = _make_hass(tmp_path)
    hass.services = MagicMock()
    hass.services.async_services = MagicMock(
        return_value={
            "notify": {
                "mobile_app_admin_pixel": {},
                "mobile_app_alex_iphone": {},
            }
        }
    )
    hass.services.async_call = AsyncMock()

    admin_user = SimpleNamespace(id="uid-admin", name="Admin User", is_admin=True, is_active=True, system_generated=False)
    alex_user = SimpleNamespace(id="uid-alex", name="Alex", is_admin=False, is_active=True, system_generated=False)
    hass.auth = SimpleNamespace(async_get_users=AsyncMock(return_value=[admin_user, alex_user]))

    person_admin = SimpleNamespace(
        entity_id="person.admin_user",
        state="home",
        attributes={"user_id": "uid-admin", "friendly_name": "Admin User", "device_trackers": ["device_tracker.admin_pixel"]},
    )
    person_alex = SimpleNamespace(
        entity_id="person.alex",
        state="not_home",
        attributes={"user_id": "uid-alex", "friendly_name": "Alex", "device_trackers": ["device_tracker.alex_iphone"]},
    )
    hass.states.async_all = MagicMock(
        side_effect=lambda domain=None: (
            [person_admin, person_alex] if domain == "person" else []
        )
    )

    broker = NotificationBroker(hass)
    fixed_now = datetime(2026, 12, 16, 11, 0, 0)

    with patch("custom_components.otis_ai.notification_broker.ar.async_get", side_effect=RuntimeError("no ar")):
        # 1. System/backup warning -> admins only, /config/backups, persistent='auto' -> persisted!
        res_bkp = asyncio.run(
            broker.async_notify(
                title="Nightly Backup Failed",
                message="Snapshot error on storage volume",
                now=fixed_now,
            )
        )
        assert res_bkp["icon"] == "backup"
        assert res_bkp["severity"] == "warning"
        assert res_bkp["audience"] == "admins"
        assert res_bkp["deep_link"] == "/config/backups"
        assert res_bkp["persisted_in_ha"] is True
        assert res_bkp["delivered_targets"] == ["notify.mobile_app_admin_pixel", "persistent_notification.create"]

        # 2. Named user reminder (info) -> Alex only, persistent='auto' -> NOT persisted in HA drawer
        hass.services.async_call.reset_mock()
        res_alex = asyncio.run(
            broker.async_notify(
                title="Alex's Dentist Appointment",
                message="Checkup at 3:00 PM tomorrow",
                now=fixed_now,
            )
        )
        assert res_alex["audience"] == "user:Alex"
        assert res_alex["persisted_in_ha"] is False
        assert res_alex["delivered_targets"] == ["notify.mobile_app_alex_iphone"]

        # 3. Household-wide info alert -> everyone, persistent='auto' -> NOT persisted
        hass.services.async_call.reset_mock()
        res_all = asyncio.run(
            broker.async_notify(
                title="Trash & Recycling Pickup",
                message="Put bins out tonight",
                now=fixed_now,
            )
        )
        assert res_all["audience"] == "everyone"
        assert res_all["persisted_in_ha"] is False
        assert set(res_all["delivered_targets"]) == {"notify.mobile_app_admin_pixel", "notify.mobile_app_alex_iphone"}

        # 4. audience='home' -> only users currently home (Admin User)
        hass.services.async_call.reset_mock()
        res_home = asyncio.run(
            broker.async_notify(
                title="Doorbell Ring",
                message="Someone is at the porch",
                audience="home",
                now=fixed_now,
            )
        )
        assert res_home["audience"] == "home"
        assert res_home["delivered_targets"] == ["notify.mobile_app_admin_pixel"]

        # 5. Explicit user audience ('person.alex') -> Alex only
        hass.services.async_call.reset_mock()
        res_explicit_user = asyncio.run(
            broker.async_notify(
                title="Package Ready",
                message="Your order arrived",
                audience="person.alex",
                now=fixed_now,
            )
        )
        assert res_explicit_user["delivered_targets"] == ["notify.mobile_app_alex_iphone"]

        # 6. Tagless duplicate call within dedup window is deduplicated and mobile_data always carries a tag
        res_dup_tagless = asyncio.run(
            broker.async_notify(
                title="Package Ready",
                message="Your order arrived",
                audience="person.alex",
                now=fixed_now,
            )
        )
        assert res_dup_tagless["deduplicated"] is True
        assert res_dup_tagless["delivered_targets"] == []
        mobile_call = next(c for c in hass.services.async_call.call_args_list if c.args[0] == "notify")
        assert str(mobile_call.args[2]["data"]["tag"]).startswith("otis_")


def test_notification_intake_watcher_filters_routes_and_stops(tmp_path):
    """Verify NotificationIntakeWatcher handles system_log, startup, updates, persistent_notifications, noise, and stop()."""
    from unittest.mock import AsyncMock

    from custom_components.otis_ai.notification_broker import NotificationIntakeWatcher

    hass = _make_hass(tmp_path)
    listeners: dict[str, list] = {}
    unsub_calls: list[str] = []

    def _listen(event_type, cb):
        listeners.setdefault(event_type, []).append(cb)
        return lambda: unsub_calls.append(event_type)

    hass.bus = SimpleNamespace(async_listen=_listen, async_listen_once=_listen)
    broker = SimpleNamespace(async_notify=AsyncMock(return_value={"success": True}))
    rules_state = {"notification_intake_enabled": True, "notification_intake_updates": True}
    rules_mgr = SimpleNamespace(get_rules=lambda: dict(rules_state))

    async def _run():
        watcher = NotificationIntakeWatcher(hass, broker, rules_manager=rules_mgr)
        watcher.start()
        assert "system_log_event" in listeners
        assert "call_service" in listeners
        assert "state_changed" in listeners
        assert "homeassistant_started" in listeners

        # 1. Automation failure in system_log_event -> admins, automation icon, /config/automation/dashboard
        listeners["system_log_event"][0](
            SimpleNamespace(
                data={
                    "level": "ERROR",
                    "name": "homeassistant.components.automation.kitchen_lights",
                    "message": ["Error executing script: ValueError"],
                    "exception": "",
                }
            )
        )
        await asyncio.sleep(0)
        assert broker.async_notify.call_count == 1
        kw = broker.async_notify.call_args.kwargs
        assert kw["audience"] == "admins"
        assert kw["icon"] == "automation"
        assert kw["url"] == "/config/automation/dashboard"

        # 2. Transient timeout & ipp & self-logger noise -> suppressed!
        broker.async_notify.reset_mock()
        for noisy in (
            {"level": "ERROR", "name": "homeassistant.components.ipp", "message": ["Printer offline"]},
            {"level": "ERROR", "name": "homeassistant.components.mobile_app.notify", "message": ["Error sending notification to chromebook"]},
            {"level": "ERROR", "name": "custom_components.foo", "message": ["TimeoutError: timed out"]},
            {"level": "ERROR", "name": "custom_components.otis_ai.notification_broker", "message": ["Self error"]},
            {"level": "WARNING", "name": "custom_components.foo", "message": ["Routine warning"]},
        ):
            listeners["system_log_event"][0](SimpleNamespace(data=noisy))
        await asyncio.sleep(0)
        assert broker.async_notify.call_count == 0

        # 3. Update entity transition off -> on -> admins, update icon, /config/updates
        listeners["state_changed"][0](
            SimpleNamespace(
                data={
                    "entity_id": "update.home_assistant_core_update",
                    "old_state": SimpleNamespace(state="off", attributes={}),
                    "new_state": SimpleNamespace(
                        state="on",
                        attributes={"friendly_name": "Home Assistant Core", "latest_version": "2026.12.2", "installed_version": "2026.12.1"},
                    ),
                }
            )
        )
        await asyncio.sleep(0)
        assert broker.async_notify.call_count == 1
        kw = broker.async_notify.call_args.kwargs
        assert kw["icon"] == "update"
        assert kw["url"] == "/config/updates"
        assert kw["metric"] == "2026.12.2"
        assert kw["persistent"] is False

        # 4. Disabled category toggle suppresses updates
        broker.async_notify.reset_mock()
        rules_state["notification_intake_updates"] = False
        listeners["state_changed"][0](
            SimpleNamespace(
                data={
                    "entity_id": "update.supervisor",
                    "old_state": SimpleNamespace(state="off", attributes={}),
                    "new_state": SimpleNamespace(state="on", attributes={"friendly_name": "Supervisor", "latest_version": "2026.12.3"}),
                }
            )
        )
        await asyncio.sleep(0)
        assert broker.async_notify.call_count == 0

        # 5. persistent_notification.create: ignores otis_* and routes backup alerts with data URI scrubbed
        listeners["call_service"][0](
            SimpleNamespace(
                data={
                    "domain": "persistent_notification",
                    "service": "create",
                    "service_data": {"notification_id": "otis_self", "title": "Backup Failed", "message": "Ignored"},
                }
            )
        )
        listeners["call_service"][0](
            SimpleNamespace(
                data={
                    "domain": "persistent_notification",
                    "service": "create",
                    "service_data": {
                        "notification_id": "ha_backup_1",
                        "title": "Nightly Backup Error",
                        "message": "Snapshot failed data:image/png;base64,AAAA",
                    },
                }
            )
        )
        await asyncio.sleep(0)
        assert broker.async_notify.call_count == 1
        kw = broker.async_notify.call_args.kwargs
        assert kw["icon"] == "backup"
        assert kw["url"] == "/config/backups"
        assert kw["persistent"] is False
        assert "[image]" in kw["message"]
        assert "base64" not in kw["message"]

        # 6. HA started event -> admins, system icon
        broker.async_notify.reset_mock()
        listeners["homeassistant_started"][0](SimpleNamespace(data={}))
        await asyncio.sleep(0)
        assert broker.async_notify.call_count == 1
        assert broker.async_notify.call_args.kwargs["icon"] == "system"

        # 7. stop() unsubscribes the 3 persistent listeners (async_listen_once auto-cleared on fire)
        watcher.stop()
        assert len(unsub_calls) == 3

    asyncio.run(_run())


def test_services_yaml_parses_cleanly():
    """Verify services.yaml is valid YAML and exposes lean primary + advanced notify fields."""
    from pathlib import Path
    import yaml

    svc_path = Path(__file__).resolve().parents[1] / "custom_components" / "otis_ai" / "services.yaml"
    parsed = yaml.safe_load(svc_path.read_text(encoding="utf-8"))
    assert isinstance(parsed, dict)
    assert "notify" in parsed
    fields = parsed["notify"]["fields"]
    # Lean primary fields
    for primary in ("title", "message", "audience", "actionable", "tts", "severity"):
        assert primary in fields
        assert not fields[primary].get("advanced", False)
    # Advanced overrides tucked away
    for adv in ("area", "camera_entity_id", "persistent", "tag", "url", "snooze_minutes", "actions", "media_url"):
        assert adv in fields
        assert fields[adv].get("advanced") is True
    # Noisy auto-inferred fields removed from UI
    for removed in ("icon", "room", "metric", "metric_label", "tts_media_player", "theme", "render_banner", "respect_quiet_hours", "dedup_seconds", "targets"):
        assert removed not in fields


def test_actionable_classifier_and_reminder_stripping():
    """Verify REMINDER: stripping and smart actionable classification without Todo lists."""
    from custom_components.otis_ai.notification_broker import classify_actionable, strip_reminder_prefix

    clean_t, clean_m, has_tag = strip_reminder_prefix("Trash Night", "REMINDER: Take the bins to the curb")
    assert has_tag is True
    assert clean_t == "Trash Night"
    assert clean_m == "Take the bins to the curb"

    # REMINDER keyword always actionable
    ok, reason = classify_actionable("Monthly Check", "Check smoke alarms", canonical_icon="calendar", severity="info", has_reminder_tag=True)
    assert ok is True
    assert "REMINDER" in reason

    # Actionable categories & finished appliances & action verbs
    assert classify_actionable("Dryer Stopped", "The dryer has stopped running", canonical_icon="drum", severity="info")[0] is False
    assert classify_actionable("Dryer Finished", "The dryer cycle is complete", canonical_icon="drum", severity="info")[0] is True
    assert classify_actionable("Take out recycling", "Curbside pickup tomorrow", canonical_icon="trash", severity="info")[0] is True
    assert classify_actionable("Heartworm Pill", "Give dog medication", canonical_icon="pill", severity="info")[0] is True
    assert classify_actionable("HVAC Filter", "Replace the downstairs filter", canonical_icon="calendar", severity="info")[0] is True

    # Non-actionable: running appliance, passive calendar event, system alert, emergency, completion
    assert classify_actionable("Dryer Running", "The dryer is now running", canonical_icon="drum", severity="info")[0] is False
    assert classify_actionable("HOLIDAY", "Memorial Day", canonical_icon="calendar", severity="info")[0] is False
    assert classify_actionable("Vacuum", "Starting scheduled vacuum", canonical_icon="bell", severity="info")[0] is False
    assert classify_actionable("Backup Failed", "Nightly snapshot failed", canonical_icon="backup", severity="warning")[0] is False
    assert classify_actionable("Smoke Detected", "Kitchen alarm", canonical_icon="detector", severity="critical")[0] is False
    assert classify_actionable("Completed: Trash", "Jamie completed Trash.", canonical_icon="trash", severity="success")[0] is False

    # Explicit overrides
    assert classify_actionable("HOLIDAY", "Memorial Day", canonical_icon="calendar", severity="info", explicit_actionable="always")[0] is True
    assert classify_actionable("Trash Night", "REMINDER: Bins", canonical_icon="trash", severity="info", explicit_actionable="never", has_reminder_tag=True)[0] is False


def test_actionable_done_and_snooze_flow(tmp_path):
    """Verify Done broadcasts completion to exact same devices and Snooze replays to all original devices."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock
    from custom_components.otis_ai.notification_broker import (
        ACTION_PREFIX_DONE,
        ACTION_PREFIX_SNOOZE,
        NotificationBroker,
    )

    async def _run():
        hass = _make_hass(tmp_path)
        hass.services = MagicMock()
        hass.services.async_services = MagicMock(
            return_value={"notify": {"mobile_app_jamie_phone": {}, "mobile_app_alex_phone": {}}}
        )
        hass.services.async_call = AsyncMock()
        hass.states = MagicMock()
        hass.states.async_all = MagicMock(side_effect=lambda domain=None: (
            [SimpleNamespace(entity_id="person.jamie", state="home", attributes={"friendly_name": "Jamie", "user_id": "uid-jamie"})]
            if domain == "person"
            else []
        ))
        hass.auth = MagicMock()
        hass.auth.async_get_user = AsyncMock(return_value=SimpleNamespace(id="uid-jamie", name="Jamie"))

        listeners: dict[str, list] = {}
        unsub_calls: list[str] = []

        def _listen(event_type, cb):
            listeners.setdefault(event_type, []).append(cb)
            return lambda: unsub_calls.append(event_type)

        hass.bus = MagicMock()
        hass.bus.async_listen = MagicMock(side_effect=_listen)

        scheduled_timers: list[tuple[float, object]] = []
        broker = NotificationBroker(hass)
        broker.start()
        assert "mobile_app_notification_action" in listeners

        # 1. Send calendar REMINDER: notification -> actionable with Done, Snooze 30m, Open
        res = await broker.async_notify(
            title="Trash Night",
            message="REMINDER: Put trash bins at the curb",
            render_banner=False,
        )
        assert res["actionable"] is True
        action_id = res["action_id"]
        assert action_id
        notify_calls = [c for c in hass.services.async_call.call_args_list if c.args[0] == "notify"]
        assert len(notify_calls) == 2
        first_payload = notify_calls[0].args[2]
        assert "REMINDER:" not in first_payload["message"]
        assert first_payload["message"] == "Put trash bins at the curb"
        btn_actions = [a["action"] for a in first_payload["data"]["actions"]]
        assert btn_actions[0] == f"{ACTION_PREFIX_DONE}{action_id}"
        assert btn_actions[1] == f"{ACTION_PREFIX_SNOOZE}{action_id}"
        orig_tag = first_payload["data"]["tag"]

        # 2. Tap Snooze -> schedules timer & replay re-notifies both original devices
        broker._schedule_snooze_timer = MagicMock(side_effect=lambda aid, secs: scheduled_timers.append((secs, aid)))
        snooze_res = await broker._async_handle_mobile_action(
            SimpleNamespace(
                data={"action": f"{ACTION_PREFIX_SNOOZE}{action_id}"},
                context=SimpleNamespace(user_id="uid-jamie"),
            )
        )
        assert snooze_res["handled"] is True
        assert snooze_res["action"] == "snooze"
        assert scheduled_timers == [(1800, action_id)]

        hass.services.async_call.reset_mock()
        replay_res = await broker._async_replay_snoozed_action(action_id)
        assert replay_res["actionable"] is True
        replay_calls = [c for c in hass.services.async_call.call_args_list if c.args[0] == "notify"]
        assert len(replay_calls) == 2
        assert "(Snoozed)" in replay_calls[0].args[2]["title"]

        # 3. Tap Done -> broadcasts "Jamie completed Trash Night." (without '(Snoozed)') to same 2 devices with same tag
        hass.services.async_call.reset_mock()
        done_res = await broker._async_handle_mobile_action(
            SimpleNamespace(
                data={"action": f"{ACTION_PREFIX_DONE}{action_id}"},
                context=SimpleNamespace(user_id="uid-jamie"),
            )
        )
        assert done_res["handled"] is True
        assert done_res["actor"] == "Jamie"
        done_calls = [c for c in hass.services.async_call.call_args_list if c.args[0] == "notify"]
        assert {c.args[1] for c in done_calls} == {"mobile_app_jamie_phone", "mobile_app_alex_phone"}
        done_payload = done_calls[0].args[2]
        assert done_payload["title"] == "Completed: Trash Night"
        assert done_payload["message"] == "Jamie completed Trash Night."
        assert done_payload["data"]["tag"] == orig_tag
        assert not any(a["action"].startswith(ACTION_PREFIX_DONE) for a in done_payload["data"].get("actions", []))

        # 4. Second Done tap is idempotent (no duplicate broadcast)
        hass.services.async_call.reset_mock()
        dup_res = await broker._async_handle_mobile_action(
            SimpleNamespace(
                data={"action": f"{ACTION_PREFIX_DONE}{action_id}"},
                context=SimpleNamespace(user_id="uid-jamie"),
            )
        )
        assert dup_res["handled"] is False
        assert hass.services.async_call.call_count == 0

        # 5. stop() unsubscribes action listener
        broker.stop()
        assert "mobile_app_notification_action" in unsub_calls

    asyncio.run(_run())


def test_classify_audio_announcement():
    """Verify smart tts='auto' classification respects categories and suppresses noise."""
    from custom_components.otis_ai.notification_broker import classify_audio_announcement

    # Auto-speak cases
    assert classify_audio_announcement(
        tts="auto", severity="info", canonical_icon="trash", is_actionable=True,
        has_reminder_tag=True, has_media_url=False, combined_text="Trash Night Put bins out",
    )[0] is True
    assert classify_audio_announcement(
        tts="auto", severity="info", canonical_icon="drum", is_actionable=True,
        has_reminder_tag=False, has_media_url=False, combined_text="Dryer Finished The dryer has finished",
    )[0] is True
    assert classify_audio_announcement(
        tts="auto", severity="critical", canonical_icon="detector", is_actionable=False,
        has_reminder_tag=False, has_media_url=False, combined_text="Smoke Detected",
    )[0] is True
    assert classify_audio_announcement(
        tts="auto", severity="info", canonical_icon="camera", is_actionable=False,
        has_reminder_tag=False, has_media_url=False, combined_text="Front Doorbell Pressed",
    )[0] is True
    assert classify_audio_announcement(
        tts="auto", severity="info", canonical_icon="bell", is_actionable=False,
        has_reminder_tag=False, has_media_url=True, combined_text="Chime",
    )[0] is True

    # Auto-silent cases
    assert classify_audio_announcement(
        tts="auto", severity="info", canonical_icon="drum", is_actionable=False,
        has_reminder_tag=False, has_media_url=False, combined_text="Dryer Running",
    )[0] is False
    assert classify_audio_announcement(
        tts="auto", severity="warning", canonical_icon="backup", is_actionable=False,
        has_reminder_tag=False, has_media_url=False, combined_text="Backup Failed",
    )[0] is False
    assert classify_audio_announcement(
        tts="auto", severity="success", canonical_icon="trash", is_actionable=False,
        has_reminder_tag=False, has_media_url=False, combined_text="Completed: Trash Night",
    )[0] is False
    # Respects rule category toggle (disable appliance_done)
    assert classify_audio_announcement(
        tts="auto", severity="info", canonical_icon="drum", is_actionable=True,
        has_reminder_tag=False, has_media_url=False, combined_text="Dryer Finished",
        auto_categories=["critical", "reminder"],
    )[0] is False

    # Explicit overrides
    assert classify_audio_announcement(
        tts="always", severity="info", canonical_icon="bell", is_actionable=False,
        has_reminder_tag=False, has_media_url=False, combined_text="Routine notice",
    )[0] is True
    assert classify_audio_announcement(
        tts="never", severity="critical", canonical_icon="detector", is_actionable=False,
        has_reminder_tag=True, has_media_url=False, combined_text="Smoke Detected",
    )[0] is False


def test_multizone_announcement_orchestration_and_guards(tmp_path):
    """Verify multi-zone pre/post-flight orchestration plus quiet-sensor and dogs-only guards."""
    from datetime import datetime
    from types import SimpleNamespace
    from typing import Any
    from unittest.mock import AsyncMock, MagicMock
    from custom_components.otis_ai.notification_broker import NotificationBroker

    async def _run():
        hass = _make_hass(tmp_path)
        hass.services = MagicMock()
        hass.services.async_services = MagicMock(return_value={"notify": {"mobile_app_jamie": {}}})
        hass.services.async_call = AsyncMock()

        entity_states: dict[str, Any] = {
            "media_player.vlc_telnet": SimpleNamespace(entity_id="media_player.vlc_telnet", state="idle", attributes={"volume_level": 0.4}),
            "media_player.kitchen_zone": SimpleNamespace(entity_id="media_player.kitchen_zone", state="off", attributes={"source": "None", "volume_level": 0.5}),
            "media_player.patio_zone": SimpleNamespace(entity_id="media_player.patio_zone", state="on", attributes={"source": "Spotify", "volume_level": 0.5}),
            "media_player.bedroom_zone": SimpleNamespace(entity_id="media_player.bedroom_zone", state="on", attributes={"source": "Home Assistant", "volume_level": 0.45}),
            "media_player.living_tv": SimpleNamespace(entity_id="media_player.living_tv", state="playing", attributes={}),
            "binary_sensor.people_in_bed": SimpleNamespace(entity_id="binary_sensor.people_in_bed", state="off", attributes={}),
            "person.jamie": SimpleNamespace(entity_id="person.jamie", state="home", attributes={"friendly_name": "Jamie"}),
            "person.bella": SimpleNamespace(entity_id="person.bella", state="home", attributes={"friendly_name": "Bella"}),
        }
        hass.states = MagicMock()
        hass.states.get = MagicMock(side_effect=lambda eid: entity_states.get(eid))
        hass.states.async_all = MagicMock(side_effect=lambda domain=None: (
            [v for k, v in entity_states.items() if k.startswith(f"{domain}.")] if domain else list(entity_states.values())
        ))

        rules_data: dict[str, Any] = {
            "quiet_hours_enabled": True,
            "quiet_hours_start": "22:00",
            "quiet_hours_end": "07:00",
            "announcements_enabled": True,
            "announcement_auto_categories": ["critical", "security", "doorbell", "reminder", "appliance_done"],
            "announcement_tts_player": "media_player.vlc_telnet",
            "announcement_tts_service": "tts.cloud_say",
            "announcement_tts_volume": 0.6,
            "announcement_zones": ["media_player.kitchen_zone", "media_player.patio_zone"],
            "announcement_excluded_zones": ["media_player.bedroom_zone"],
            "announcement_zone_source_name": "Home Assistant",
            "announcement_pause_targets": ["media_player.living_tv"],
            "announcement_restore_state": True,
            "announcement_quiet_sensor": "binary_sensor.people_in_bed",
            "announcement_suppress_when_no_humans_home": True,
            "announcement_pet_entities": ["person.bella"],
        }
        rules_mgr = MagicMock()
        rules_mgr.get_rules = MagicMock(return_value=rules_data)

        broker = NotificationBroker(hass, rules_manager=rules_mgr)
        daytime = datetime(2026, 12, 16, 14, 0)

        # 1. Daytime REMINDER: with tts="auto" -> full multi-zone pre-flight, TTS, and post-flight restore
        res = await broker.async_notify(
            title="Trash Night",
            message="REMINDER: Put bins out",
            render_banner=False,
            now=daytime,
        )
        assert res["tts_announced"] is True
        assert res["tts_suppressed"] is False
        assert "tts.cloud_say:media_player.vlc_telnet" in res["delivered_targets"]

        calls = [(c.args[0], c.args[1], c.args[2]) for c in hass.services.async_call.call_args_list]
        assert ("media_player", "media_pause", {"entity_id": "media_player.living_tv"}) in calls
        assert ("media_player", "turn_on", {"entity_id": "media_player.kitchen_zone"}) in calls
        assert ("media_player", "select_source", {"entity_id": "media_player.patio_zone", "source": "Home Assistant"}) in calls
        assert ("media_player", "volume_set", {"entity_id": "media_player.bedroom_zone", "volume_level": 0.0}) in calls
        assert ("media_player", "volume_set", {"entity_id": "media_player.vlc_telnet", "volume_level": 0.6}) in calls
        assert any(d == "tts" and s == "cloud_say" and p["entity_id"] == "media_player.vlc_telnet" and "REMINDER:" not in p["message"] for d, s, p in calls)
        # Post-flight restore
        assert ("media_player", "media_play", {"entity_id": "media_player.living_tv"}) in calls
        assert ("media_player", "turn_off", {"entity_id": "media_player.kitchen_zone"}) in calls
        assert ("media_player", "select_source", {"entity_id": "media_player.patio_zone", "source": "Spotify"}) in calls
        assert ("media_player", "volume_set", {"entity_id": "media_player.bedroom_zone", "volume_level": 0.45}) in calls

        # 2. Dogs-only home (human away, pet home) -> suppresses non-critical audio
        hass.services.async_call.reset_mock()
        entity_states["person.jamie"] = SimpleNamespace(entity_id="person.jamie", state="not_home", attributes={"friendly_name": "Jamie"})
        res_dogs = await broker.async_notify(
            title="Dryer Finished",
            message="The dryer has finished",
            tts="always",
            render_banner=False,
            now=daytime,
        )
        assert res_dogs["tts_announced"] is False
        assert res_dogs["tts_suppressed"] is True
        assert "no humans" in res_dogs["tts_reason"]

        # 3. Quiet sensor ON (people_in_bed) during daytime -> suppresses non-critical audio, allows critical
        entity_states["person.jamie"] = SimpleNamespace(entity_id="person.jamie", state="home", attributes={"friendly_name": "Jamie"})
        entity_states["binary_sensor.people_in_bed"] = SimpleNamespace(entity_id="binary_sensor.people_in_bed", state="on", attributes={})
        res_bed = await broker.async_notify(
            title="Take Medication",
            message="REMINDER: Evening pill",
            render_banner=False,
            now=daytime,
        )
        assert res_bed["quiet_hours_active"] is True
        assert res_bed["tts_announced"] is False
        assert res_bed["tts_suppressed"] is True

        res_crit = await broker.async_notify(
            title="Smoke Alarm",
            message="Smoke detected in Kitchen",
            severity="critical",
            render_banner=False,
            now=daytime,
        )
        assert res_crit["tts_announced"] is True

    asyncio.run(_run())


def test_surgical_notify_router_upgrade_skips_disabled_and_handles_partial():
    """Verify script.notify_router calls upgrade cleanly, disabled steps are skipped, and partial migrations work."""
    from custom_components.otis_ai.automation_architect import upgrade_notify_calls_surgically

    auto = {
        "id": "1672800960518",
        "alias": "Notification: Automation Events",
        "mode": "single",
        "actions": [
            {
                "action": "script.notify_router",
                "enabled": False,
                "data": {"title": "Disabled Old", "message": "Should stay untouched"},
            },
            {
                "action": "otis_ai.notify",
                "data": {"title": "Already Migrated", "message": "Keep as-is"},
            },
            {
                "if": [{"condition": "state", "entity_id": "select.dryer", "state": "stop"}],
                "then": [
                    {
                        "action": "script.notify_router",
                        "data": {
                            "title": "Dryer Stopped",
                            "message": "The dryer has stopped running",
                            "severity": "info",
                            "tag": "dryer-done",
                            "announce": False,
                        },
                    },
                    {
                        "action": "script.notify_router",
                        "data": {
                            "title": "Trash Night",
                            "message": "REMINDER: Put bins out",
                            "severity": "warning",
                            "announce": True,
                        },
                    },
                ],
            },
        ],
    }

    upgraded, changes = upgrade_notify_calls_surgically(auto, area="laundry")
    # Only the 2 active script.notify_router calls are upgraded (disabled + otis_ai.notify untouched)
    assert len(changes) == 2
    assert upgraded["actions"][0]["action"] == "script.notify_router"
    assert upgraded["actions"][0]["enabled"] is False
    assert upgraded["actions"][1]["action"] == "otis_ai.notify"

    first_up = upgraded["actions"][2]["then"][0]
    assert first_up["action"] == "otis_ai.notify"
    assert first_up["data"]["title"] == "Dryer Stopped"
    assert first_up["data"]["severity"] == "auto"
    assert first_up["data"]["tag"] == "dryer-done"
    assert first_up["data"]["tts"] == "never"
    assert first_up["data"]["area"] == "laundry"

    second_up = upgraded["actions"][2]["then"][1]
    assert second_up["action"] == "otis_ai.notify"
    assert second_up["data"]["severity"] == "warning"
    assert second_up["data"]["tts"] == "always"


def test_proactive_feed_emits_notify_router_and_best_practices_cards(tmp_path):
    """Verify Proactive Feed emits both Notification Broker (script.notify_router) and Best-Practices cards."""
    import yaml
    from custom_components.otis_ai import DiscoveryEngine

    autos_yaml = tmp_path / "automations.yaml"
    autos_yaml.write_text(
        yaml.safe_dump(
            [
                {
                    "id": "auto_notify_1",
                    "alias": "Dryer Alerts",
                    "triggers": [{"trigger": "state", "entity_id": "binary_sensor.kitchen_motion", "to": "on"}],
                    "actions": [
                        {
                            "action": "script.notify_router",
                            "data": {"title": "Dryer Stopped", "message": "Done", "announce": False},
                        }
                    ],
                }
            ],
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    hass = _make_hass(tmp_path)
    engine = DiscoveryEngine(hass)
    audit = engine._inspect_config_files_sync(
        {
            "binary_sensor.otis_presence_kitchen",
            "input_boolean.guest_mode",
            "input_select.house_mode",
        }
    )
    suggs = audit.get("improvement_suggestions") or []
    by_id = {s["id"]: s for s in suggs}
    assert "migrate_notify_broker_auto_notify_1" in by_id
    assert by_id["migrate_notify_broker_auto_notify_1"]["action_type"] == "upgrade_notify_yaml"
    assert "upgrade_best_practices_auto_notify_1" in by_id
    assert by_id["upgrade_best_practices_auto_notify_1"]["action_type"] == "upgrade_best_practices_yaml"
    assert "binary_sensor.otis_presence_kitchen" in by_id["upgrade_best_practices_auto_notify_1"]["action_payload"]["yaml"]


def test_intelligent_speaker_auto_discovery_alexa_and_tts_speak(tmp_path):
    """Verify zero-config speaker auto-discovery prefers occupied rooms, dispatches Alexa natively, and fixes tts.speak."""
    from datetime import datetime
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock, patch
    from custom_components.otis_ai.const import DOMAIN
    from custom_components.otis_ai.notification_broker import NotificationBroker

    async def _run():
        hass = _make_hass(tmp_path)
        hass.services = MagicMock()
        hass.services.async_services = MagicMock(return_value={"notify": {"alexa_media": {}}})
        hass.services.has_service = MagicMock(side_effect=lambda d, s: (d, s) == ("notify", "alexa_media"))
        hass.services.async_call = AsyncMock()

        pm = MagicMock()
        pm.get_occupied_areas = MagicMock(return_value=["study"])
        hass.data = {DOMAIN: {"presence_manager": pm}}

        entity_states = {
            "media_player.alexa_study": SimpleNamespace(entity_id="media_player.alexa_study", state="idle", attributes={}),
            "media_player.alexa_great_room": SimpleNamespace(entity_id="media_player.alexa_great_room", state="idle", attributes={}),
            "media_player.great_room_tv": SimpleNamespace(entity_id="media_player.great_room_tv", state="on", attributes={}),
            "media_player.sonos_kitchen": SimpleNamespace(entity_id="media_player.sonos_kitchen", state="idle", attributes={}),
            "tts.home_assistant_cloud": SimpleNamespace(entity_id="tts.home_assistant_cloud", state="unknown", attributes={}),
            "person.jamie": SimpleNamespace(entity_id="person.jamie", state="home", attributes={"friendly_name": "Jamie"}),
        }
        hass.states = MagicMock()
        hass.states.get = MagicMock(side_effect=lambda eid: entity_states.get(eid))
        hass.states.async_all = MagicMock(side_effect=lambda domain=None: (
            [v for k, v in entity_states.items() if k.startswith(f"{domain}.")] if domain else list(entity_states.values())
        ))

        fake_er = MagicMock()
        area_by_eid = {
            "media_player.alexa_study": "study",
            "media_player.alexa_great_room": "great_room",
            "media_player.sonos_kitchen": "kitchen",
        }
        fake_er.async_get = MagicMock(side_effect=lambda eid: SimpleNamespace(area_id=area_by_eid.get(eid), device_id=None))

        rules_mgr = MagicMock()
        rules_mgr.get_rules = MagicMock(return_value={"announcements_enabled": True, "announcement_tts_player": ""})
        broker = NotificationBroker(hass, rules_manager=rules_mgr)
        daytime = datetime(2026, 12, 16, 14, 0)

        # 1. Zero-config: study is occupied -> auto-picks media_player.alexa_study and uses notify.alexa_media announce!
        with patch("custom_components.otis_ai.notification_broker.er.async_get", return_value=fake_er):
            res = await broker.async_notify(
                title="Vacuum Scheduled",
                message="Starting scheduled vacuum",
                tts="always",
                render_banner=False,
                now=daytime,
            )
        assert res["tts_announced"] is True
        assert any("notify.alexa_media:media_player.alexa_study" in t for t in res["delivered_targets"])
        alexa_calls = [c for c in hass.services.async_call.call_args_list if c.args[:2] == ("notify", "alexa_media")]
        assert len(alexa_calls) == 1
        assert alexa_calls[0].args[2]["target"] == ["media_player.alexa_study"]
        assert alexa_calls[0].args[2]["data"] == {"type": "announce"}

        # 2. tts.speak with Sonos speaker auto-attaches entity_id='tts.home_assistant_cloud'
        hass.services.async_call.reset_mock()
        rules_mgr.get_rules = MagicMock(
            return_value={
                "announcements_enabled": True,
                "announcement_tts_player": "media_player.sonos_kitchen",
                "announcement_tts_service": "tts.speak",
            }
        )
        res2 = await broker.async_notify(
            title="Laundry Done",
            message="Dryer stopped",
            tts="always",
            render_banner=False,
            now=daytime,
        )
        assert res2["tts_announced"] is True
        speak_calls = [c for c in hass.services.async_call.call_args_list if c.args[:2] == ("tts", "speak")]
        assert len(speak_calls) == 1
        assert speak_calls[0].args[2]["entity_id"] == "tts.home_assistant_cloud"
        assert speak_calls[0].args[2]["media_player_entity_id"] == "media_player.sonos_kitchen"

    asyncio.run(_run())


def test_matrix_amp_linked_inputs_auto_routes_zones_and_source_without_manual_config():
    """Verify Control4 `linked_inputs` auto-discovers matrix zones, source name, and restores previous source."""
    from datetime import datetime
    from types import SimpleNamespace
    from unittest.mock import AsyncMock, MagicMock, patch
    from custom_components.otis_ai.notification_broker import NotificationBroker

    async def _run():
        linked_inputs = {
            "Bridge 1": "media_player.bridge_1",
            "Theater Yamaha Zone 2": "media_player.theater_yamaha_zone_2",
            "Home Assistant": "media_player.vlc_telnet",
        }
        entity_states = {
            "person.jamie": SimpleNamespace(entity_id="person.jamie", state="home", attributes={"friendly_name": "Jamie"}),
            "media_player.alexa_study": SimpleNamespace(
                entity_id="media_player.alexa_study",
                state="standby",
                attributes={},
            ),
            "media_player.theater_yamaha_zone_2": SimpleNamespace(
                entity_id="media_player.theater_yamaha_zone_2",
                state="off",
                attributes={},
            ),
            "media_player.vlc_telnet": SimpleNamespace(
                entity_id="media_player.vlc_telnet",
                state="idle",
                attributes={"volume_level": 0.5},
            ),
            "media_player.matrix_amp_1_kitchen": SimpleNamespace(
                entity_id="media_player.matrix_amp_1_kitchen",
                state="off",
                attributes={"source": "Bridge 1", "linked_inputs": linked_inputs},
            ),
            "media_player.matrix_amp_1_great_room": SimpleNamespace(
                entity_id="media_player.matrix_amp_1_great_room",
                state="on",
                attributes={"source": "Bridge 1", "linked_inputs": linked_inputs},
            ),
            "media_player.matrix_amp_1_patio": SimpleNamespace(
                entity_id="media_player.matrix_amp_1_patio",
                state="off",
                attributes={"source": "Bridge 1", "linked_inputs": linked_inputs},
            ),
            "media_player.matrix_amp_1_bedroom": SimpleNamespace(
                entity_id="media_player.matrix_amp_1_bedroom",
                state="on",
                attributes={"source": "Bridge 1", "volume_level": 0.4, "linked_inputs": linked_inputs},
            ),
        }

        hass = MagicMock()
        hass.data = {}
        hass.states.get = MagicMock(side_effect=lambda eid: entity_states.get(eid))
        hass.states.async_all = MagicMock(
            side_effect=lambda domain=None: [
                st for eid, st in entity_states.items() if domain is None or eid.startswith(f"{domain}.")
            ]
        )
        hass.services.async_call = AsyncMock()
        hass.services.has_service = MagicMock(return_value=False)

        # Zero-config: no announcement_tts_player, no announcement_zones, no announcement_zone_source_name!
        # Only bedroom is excluded. Otis should auto-pick media_player.vlc_telnet via linked_inputs,
        # auto-discover kitchen + great_room zones, route them to "Home Assistant", and restore afterward.
        rules_mgr = MagicMock()
        rules_mgr.get_rules = MagicMock(
            return_value={
                "announcements_enabled": True,
                "announcement_tts_player": "",
                "announcement_zones": [],
                "announcement_excluded_zones": ["media_player.matrix_amp_1_bedroom"],
                "announcement_zone_source_name": "",
                "announcement_restore_state": True,
            }
        )
        broker = NotificationBroker(hass, rules_manager=rules_mgr)
        daytime = datetime(2026, 12, 16, 14, 0)

        with patch("custom_components.otis_ai.notification_broker.asyncio.sleep", new=AsyncMock()):
            res = await broker.async_notify(
                title="Laundry Done",
                message="The dryer has stopped running",
                tts="always",
                render_banner=False,
                now=daytime,
            )

        assert res["tts_announced"] is True
        assert "tts.cloud_say:media_player.vlc_telnet" in res["delivered_targets"]
        calls = [(c.args[0], c.args[1], c.args[2]) for c in hass.services.async_call.call_args_list]
        assert ("media_player", "turn_on", {"entity_id": "media_player.matrix_amp_1_kitchen"}) in calls
        assert ("media_player", "turn_on", {"entity_id": "media_player.matrix_amp_1_patio"}) not in calls
        assert ("media_player", "select_source", {"entity_id": "media_player.matrix_amp_1_kitchen", "source": "Home Assistant"}) in calls
        assert ("media_player", "select_source", {"entity_id": "media_player.matrix_amp_1_great_room", "source": "Home Assistant"}) in calls
        assert ("media_player", "volume_set", {"entity_id": "media_player.matrix_amp_1_bedroom", "volume_level": 0.0}) in calls
        # Post-flight restore
        assert ("media_player", "turn_off", {"entity_id": "media_player.matrix_amp_1_kitchen"}) in calls
        assert ("media_player", "select_source", {"entity_id": "media_player.matrix_amp_1_great_room", "source": "Bridge 1"}) in calls
        assert ("media_player", "volume_set", {"entity_id": "media_player.matrix_amp_1_bedroom", "volume_level": 0.4}) in calls

    asyncio.run(_run())
