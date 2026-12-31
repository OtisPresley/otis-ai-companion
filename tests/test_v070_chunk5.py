"""Unit tests for Otis AI Companion v0.7.0 Chunk 5 + Notification DND Bypass & Banner Polish."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch


REPO_ROOT = Path(__file__).resolve().parent.parent
COMPONENT_DIR = REPO_ROOT / "custom_components" / "otis_ai"
FRONTEND_DIR = COMPONENT_DIR / "frontend"


def test_critical_alarm_push_uses_dnd_and_bedtime_bypass():
    """Critical alarm pushes use Android alarm_stream_max + high priority + sticky and iOS critical sound."""
    from custom_components.otis_ai.notification_broker import NotificationBroker

    async_call = AsyncMock()
    hass = SimpleNamespace(
        services=SimpleNamespace(
            async_services=lambda: {"notify": {"mobile_app_phone": {}}},
            has_service=lambda d, s: False,
            async_call=async_call,
        ),
        states=SimpleNamespace(
            get=lambda _eid: None,
            async_all=lambda _dom=None: [],
        ),
    )
    broker = NotificationBroker(hass)
    asyncio.run(
        broker.async_notify(
            title="ALARM TRIGGERED",
            message="Front Door Contact (open)",
            severity="critical",
            icon="alarm",
            audience="everyone",
            tts="never",
            popup_tablets=False,
            render_banner=False,
        )
    )
    notify_calls = [c for c in async_call.call_args_list if c.args and c.args[0] == "notify"]
    assert notify_calls
    payload = notify_calls[0].args[2]["data"]
    assert payload["channel"] == "alarm_stream_max"
    assert payload["priority"] == "high"
    assert payload["ttl"] == 0
    assert payload["importance"] == "high"
    assert payload["sticky"] is True
    assert payload["persistent"] is True
    assert payload["push"]["interruption-level"] == "critical"
    assert payload["push"]["sound"]["critical"] == 1
    assert payload["push"]["sound"]["volume"] == 1.0


def test_intake_watcher_handles_both_alarm_pending_and_triggered():
    """Alarm panel transitions to both pending and triggered dispatch critical alerts with area resolution."""
    from custom_components.otis_ai.notification_broker import NotificationIntakeWatcher

    broker = SimpleNamespace(async_notify=AsyncMock())
    rules_mgr = SimpleNamespace(get_rules=lambda: {"notification_intake_enabled": True, "notification_intake_alarm_triggered": True})
    spawned: list[tuple[str, dict]] = []

    hass = SimpleNamespace(
        states=SimpleNamespace(
            get=lambda eid: SimpleNamespace(attributes={"friendly_name": "Front Door Contact"}) if eid == "binary_sensor.front_door" else None
        ),
        async_create_background_task=lambda coro, name="": spawned.append((name, coro)),
    )
    watcher = NotificationIntakeWatcher(hass, broker, rules_manager=rules_mgr)

    for state_name in ("pending", "triggered"):
        event = SimpleNamespace(
            data={
                "entity_id": "alarm_control_panel.alarmo",
                "old_state": SimpleNamespace(state="armed_away", attributes={}),
                "new_state": SimpleNamespace(
                    state=state_name,
                    attributes={"open_sensors": {"binary_sensor.front_door": "open"}, "arm_mode": "away", "delay": 30},
                ),
            }
        )
        with patch("custom_components.otis_ai.notification_broker.er", None):
            watcher._on_state_changed(event)

    assert [n for n, _ in spawned] == ["otis_ai_intake_alarm_pending", "otis_ai_intake_alarm_triggered"]
    for _n, coro in spawned:
        asyncio.run(coro)
    assert broker.async_notify.call_count == 2
    first_kw = broker.async_notify.call_args_list[0].kwargs
    second_kw = broker.async_notify.call_args_list[1].kwargs
    assert "PENDING" in first_kw["title"]
    assert "30s" in first_kw["message"]
    assert first_kw["severity"] == "critical"
    assert first_kw["popup_tablets"] is True
    assert second_kw["title"] == "ALARM TRIGGERED"
    assert second_kw["severity"] == "critical"


def test_banner_headline_is_concise_and_visual():
    """Banner headline derives a short visual kicker rather than echoing full message prose."""
    from custom_components.otis_ai.notification_broker import (
        HAS_PILLOW,
        NotificationBannerSpec,
        _derive_banner_headline,
        render_banner_png_bytes,
    )

    assert _derive_banner_headline(NotificationBannerSpec(title="ALARM PENDING — Disarm Now", message="long msg", severity="critical", icon="alarm")) == "ENTRY DELAY · DISARM"
    assert _derive_banner_headline(NotificationBannerSpec(title="ALARM TRIGGERED", message="long msg", severity="critical", icon="alarm")) == "SECURITY BREACH"
    assert _derive_banner_headline(NotificationBannerSpec(title="Washer Done", message="finished", severity="success", icon="appliance")) == "CYCLE COMPLETE"
    if HAS_PILLOW:
        png = render_banner_png_bytes(
            NotificationBannerSpec(title="ALARM TRIGGERED", message="Front Door opened while armed away", severity="critical", icon="alarm", room="Foyer")
        )
        assert png[:8] == b"\x89PNG\r\n\x1a\n"


def test_parse_verified_keypad_unlock_strictly_rejects_manual_and_remote():
    """Fast unlock disarm accepts verified keypad PIN events only and rejects manual thumbturn/key/app unlocks."""
    from custom_components.otis_ai.lock_code_manager import parse_verified_keypad_unlock

    # Verified accepts
    assert parse_verified_keypad_unlock("Keypad unlock by Jamie")[0] is True
    assert parse_verified_keypad_unlock("Unlocked via keypad by Guest")[1] == "Guest"
    assert parse_verified_keypad_unlock("User 2") == (True, "User 2", "keypad_slot")
    assert parse_verified_keypad_unlock("Unlocked by Jamie", known_user_names={"Jamie"}) == (True, "Jamie", "known_keypad_user")
    assert parse_verified_keypad_unlock(zwave_event={"event_label": "Keypad unlock operation", "parameters": {"userId": 3}}) == (True, "User 3", "zwave_keypad")

    # Strict rejects
    for bad in (
        None,
        "",
        "Manual unlock",
        "Unlocked by thumbturn",
        "Inside thumbturn",
        "Physical key",
        "Key",
        "Unlocked by key cylinder",
        "Mobile app",
        "Home Assistant",
        "Remote unlock",
        "RF unlock",
        "Auto unlock",
        "1-touch",
        "Unknown",
        "Stranger",  # not in known_user_names
    ):
        assert parse_verified_keypad_unlock(bad, known_user_names={"Jamie"})[0] is False, f"Should reject {bad!r}"

    assert parse_verified_keypad_unlock(zwave_event={"event_label": "Manual unlock operation", "parameters": {"userId": 1}})[0] is False
    assert parse_verified_keypad_unlock(zwave_event={"event_label": "Keypad unlock operation", "parameters": {"userId": 0}})[0] is False


def test_lock_code_manager_scrubs_pins_syncs_alarmo_and_fast_disarms():
    """UniversalLockCodeManager never stores/returns plaintext PINs, syncs Alarmo safely, and disarms only on keypad."""
    from custom_components.otis_ai.lock_code_manager import UniversalLockCodeManager

    svc_calls: list[tuple[str, str, dict]] = []

    async def _async_call(domain, service, data=None, target=None, blocking=False, return_response=False, context=None):
        svc_calls.append((domain, service, dict(data or {})))
        if domain == "schlage" and service == "get_codes":
            return {"lock.front_door": {"codes": [{"name": "Guest", "code": "9876", "notify_on_use": True}]}}
        return None

    alarmo_users = [{"user_id": "u1", "name": "Guest", "code": "hash", "enabled": True, "can_arm": True, "can_disarm": True, "code_length": 4}]
    alarmo_calls: list[tuple[str | None, dict]] = []

    async def _update_alarmo_user(uid, data):
        alarmo_calls.append((uid, dict(data)))
        return None

    alarmo_coord = SimpleNamespace(
        store=SimpleNamespace(async_get_users=lambda: list(alarmo_users)),
        async_update_user_config=_update_alarmo_user,
    )
    saved_payloads: list[dict] = []
    states_map = {
        "lock.front_door": SimpleNamespace(entity_id="lock.front_door", state="locked", attributes={"friendly_name": "Front Door"}),
        "alarm_control_panel.alarmo": SimpleNamespace(entity_id="alarm_control_panel.alarmo", state="armed_away", attributes={}),
    }
    hass = SimpleNamespace(
        data={"alarmo": {"coordinator": alarmo_coord}},
        states=SimpleNamespace(
            get=lambda eid: states_map.get(eid),
            async_all=lambda dom=None: [v for k, v in states_map.items() if not dom or k.startswith(f"{dom}.")],
        ),
        services=SimpleNamespace(
            async_services=lambda: {
                "schlage": {"add_code": {}, "delete_code": {}, "get_codes": {}},
                "alarmo": {"disarm": {}},
            },
            async_call=_async_call,
        ),
    )
    rules = {
        "fast_unlock_disarm_enabled": True,
        "fast_unlock_disarm_locks": [],
        "fast_unlock_disarm_allowed_users": ["Guest"],
        "fast_unlock_disarm_disarm_modes": ["armed_away", "pending"],
        "fast_unlock_disarm_notify": True,
    }
    broker = SimpleNamespace(async_notify=AsyncMock())
    mgr = UniversalLockCodeManager(hass, rules_manager=SimpleNamespace(get_rules=lambda: rules), notification_broker=broker)
    mgr._store = MagicMock(async_load=AsyncMock(return_value=None), async_save=AsyncMock(side_effect=lambda d: saved_payloads.append(d)))

    with patch("custom_components.otis_ai.lock_code_manager.er") as mock_er:
        mock_er.async_get.return_value.async_get = lambda eid: SimpleNamespace(platform="schlage" if eid.startswith("lock.") else "alarmo")

        add_res = asyncio.run(mgr.async_add_code("Guest", "4321", sync_alarmo=True))
        assert add_res["success"] is True
        assert add_res["alarmo_synced"] is True
        assert "4321" not in json.dumps(add_res)
        assert "4321" not in json.dumps(saved_payloads)
        # Alarmo update deletes existing entry first to avoid ATTR_OLD_CODE KeyError
        assert alarmo_calls[0] == ("u1", {"remove": True})
        assert alarmo_calls[1][0] is None and alarmo_calls[1][1]["name"] == "Guest"

        listed = asyncio.run(mgr.async_list_codes())
        assert "9876" not in json.dumps(listed)
        assert listed["locks"]["lock.front_door"][0]["code"] == "[REDACTED]"

        # Manual thumbturn must NOT disarm
        no_disarm = asyncio.run(mgr._async_maybe_fast_disarm("lock.front_door", changed_by="Manual thumbturn"))
        assert no_disarm["disarmed"] is False

        # Triggered state must NOT auto-disarm by default
        states_map["alarm_control_panel.alarmo"].state = "triggered"
        trig_res = asyncio.run(mgr._async_maybe_fast_disarm("lock.front_door", changed_by="Keypad unlock by Guest"))
        assert trig_res["disarmed"] is False

        # Armed away + verified keypad PIN DOES disarm
        states_map["alarm_control_panel.alarmo"].state = "armed_away"
        ok_res = asyncio.run(mgr._async_maybe_fast_disarm("lock.front_door", changed_by="Keypad unlock by Guest"))
        assert ok_res["disarmed"] is True
        assert ok_res["panels"] == ["alarm_control_panel.alarmo"]
        assert broker.async_notify.called


def test_chunk5_translations_and_frontend_ui_synced():
    """All 10 translation files define the new lock services and frontend exposes Safety tab controls."""
    trans_files = sorted((COMPONENT_DIR / "translations").glob("*.json"))
    assert len(trans_files) == 10
    for tf in trans_files:
        data = json.loads(tf.read_text(encoding="utf-8"))
        assert "manage_lock_code" in data["services"], f"Missing manage_lock_code in {tf.name}"
        assert "sync_alarmo_lock_codes" in data["services"], f"Missing sync_alarmo_lock_codes in {tf.name}"

    modals_js = (FRONTEND_DIR / "card-modals.js").read_text(encoding="utf-8")
    card_js = (FRONTEND_DIR / "otis-companion-card.js").read_text(encoding="utf-8")
    assert "rules-input-fast-unlock-enabled" in modals_js
    assert "rules-input-fast-unlock-enabled" in card_js
    assert "btn-lock-code-add" in modals_js and "btn-lock-code-add" in card_js
    assert "btn-lock-code-delete" not in modals_js
    assert "btn-lock-code-sync" not in modals_js
    assert "manage_lock_code" in card_js
    assert "btn-lock-code-list" in modals_js and "btn-lock-code-list" in card_js
    assert "btn-lock-code-reveal" in modals_js and "btn-lock-code-reveal" in card_js
    assert "btn-lock-code-quick-del" in modals_js and "btn-lock-code-quick-del" in card_js
    assert "rules-modal-scroll" in modals_js and "rules-modal-scroll" in card_js
    assert "_fetchLockCodesList" in card_js
    assert "_clearRevealedSchlagePins" in card_js
    assert "lock-codes-list-container" in modals_js
    assert "Discovered Smart Locks" in modals_js
    tabs_js = (FRONTEND_DIR / "card-tabs.js").read_text(encoding="utf-8")
    assert "btn-open-lock-code-manager" in tabs_js and "btn-open-lock-code-manager" in card_js
    assert "Verified Live" in tabs_js


def test_announcements_enabled_independent_of_voice_announcements_and_alarmo_users():
    """NotificationBroker gates only on announcements_enabled (not voice_announcements_enabled) and lock summary redacts alarmo_users."""
    from custom_components.otis_ai.lock_code_manager import UniversalLockCodeManager
    from custom_components.otis_ai.notification_broker import NotificationBroker

    hass = SimpleNamespace(
        services=SimpleNamespace(async_services=lambda: {}, has_service=lambda d, s: False, async_call=AsyncMock()),
        states=SimpleNamespace(get=lambda _eid: None, async_all=lambda _dom=None: []),
        data={
            "alarmo": {
                "coordinator": SimpleNamespace(
                    store=SimpleNamespace(
                        async_get_users=lambda: [
                            {"user_id": "u1", "name": "Jamie", "code": "secret_hash", "enabled": True, "can_arm": True, "can_disarm": True, "code_length": 4}
                        ]
                    )
                )
            }
        },
    )
    # Regular notification TTS must NOT be suppressed by voice_announcements_enabled=False
    rules_independent = SimpleNamespace(
        get_rules=lambda: {
            "announcements_enabled": True,
            "voice_announcements_enabled": False,
            "announcement_tts_player": "media_player.vlc_telnet",
        }
    )
    broker_ind = NotificationBroker(hass, rules_manager=rules_independent)
    ann_ok = asyncio.run(broker_ind._async_announce_audio(spoken_text="Test alert"))
    assert ann_ok["announced"] is True
    assert ann_ok["suppressed"] is False
    hass.services.async_call.assert_called_once()
    call_args = hass.services.async_call.call_args[0]
    assert call_args[0] == "tts"
    assert call_args[1] == "cloud_say"

    # Regular notification TTS IS suppressed when announcements_enabled=False even if voice_announcements_enabled=True
    rules_mgr = SimpleNamespace(get_rules=lambda: {"announcements_enabled": False, "voice_announcements_enabled": True})
    broker = NotificationBroker(hass, rules_manager=rules_mgr)
    ann_res = asyncio.run(broker._async_announce_audio(spoken_text="Test alert"))
    assert ann_res["announced"] is False
    assert ann_res["suppressed"] is True
    assert ann_res["reason"] == "announcements disabled in rules"

    lcm = UniversalLockCodeManager(hass, rules_manager=rules_mgr)
    lcm._store = MagicMock(async_load=AsyncMock(return_value=None), async_save=AsyncMock())
    summary = asyncio.run(lcm.async_get_summary())
    assert "alarmo_users" in summary
    assert len(summary["alarmo_users"]) == 1
    assert summary["alarmo_users"][0]["name"] == "Jamie"
    assert summary["alarmo_users"][0]["code"] == "[REDACTED]"
    assert "secret_hash" not in json.dumps(summary)
