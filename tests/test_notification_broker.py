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


