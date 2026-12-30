"""Unit tests for Otis AI Companion v0.7.0 Chunk 1 improvements."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch


REPO_ROOT = Path(__file__).resolve().parent.parent
FRONTEND_DIR = REPO_ROOT / "custom_components" / "otis_ai" / "frontend"


def test_discover_public_ip_prefers_dnsip_and_ignores_private_and_mobile():
    """Public IP discovery selects valid global non-mobile IP sensors dynamically."""
    from custom_components.otis_ai import _discover_public_ip_info

    states = [
        SimpleNamespace(entity_id="sensor.lan_ip", state="10.0.12.246", attributes={"friendly_name": "Public IP LAN"}),
        SimpleNamespace(entity_id="sensor.phone_public_ip_address", state="93.184.216.35", attributes={"friendly_name": "Phone Public IP"}),
        SimpleNamespace(entity_id="sensor.myip", state="93.184.216.34", attributes={"friendly_name": "MyIP"}),
        SimpleNamespace(entity_id="sensor.bad_ip", state="unavailable", attributes={"friendly_name": "External IP"}),
    ]
    reg_entries = {
        "sensor.phone_public_ip_address": SimpleNamespace(platform="mobile_app"),
        "sensor.myip": SimpleNamespace(platform="dnsip"),
        "sensor.lan_ip": SimpleNamespace(platform="local_ip"),
    }
    hass = SimpleNamespace(
        states=SimpleNamespace(async_all=lambda domain=None: states),
    )
    fake_reg = SimpleNamespace(async_get=lambda eid: reg_entries.get(eid))
    with patch("custom_components.otis_ai.er.async_get", return_value=fake_reg):
        info = _discover_public_ip_info(hass)

    assert info is not None
    assert info["ip"] == "93.184.216.34"
    assert info["entity_id"] == "sensor.myip"
    assert info["platform"] == "dnsip"


def test_classify_openrouter_with_concrete_paid_model_not_free_restricted():
    """OpenRouter titled 'Free Models Router' using openai/gpt-4o-mini must classify as paid."""
    from custom_components.otis_ai import classify_and_score_agent

    sub_paid = SimpleNamespace(subentry_type="conversation", title="Free Models Router", data={"model": "openai/gpt-4o-mini"})
    entry_paid = SimpleNamespace(
        entry_id="or_1",
        domain="open_router",
        title="OpenRouter",
        data={},
        options={},
        subentries={"s1": sub_paid},
    )
    sub_free = SimpleNamespace(subentry_type="conversation", title="Free Models Router", data={"model": "openrouter/free"})
    entry_free = SimpleNamespace(
        entry_id="or_2",
        domain="open_router",
        title="OpenRouter",
        data={},
        options={},
        subentries={"s2": sub_free},
    )

    with patch("custom_components.otis_ai._resolve_agent_config_entry", return_value=(entry_paid, sub_paid, "open_router", "conversation.or_paid")):
        paid_info = classify_and_score_agent(None, "conversation.or_paid", {})
    assert paid_info["tier"] == "paid"

    with patch("custom_components.otis_ai._resolve_agent_config_entry", return_value=(entry_free, sub_free, "open_router", "conversation.or_free")):
        free_info = classify_and_score_agent(None, "conversation.or_free", {})
    assert free_info["tier"] == "free_restricted"


def test_reasoning_queries_bypass_local_fast_path():
    """Troubleshooting, advice, and conditional queries must not be hijacked by fast paths."""
    from custom_components.otis_ai.local_fast_path import (
        is_reasoning_or_troubleshooting_query,
        resolve_local_fast_path,
    )

    assert is_reasoning_or_troubleshooting_query("why am i getting double push notifications?")
    assert is_reasoning_or_troubleshooting_query("how does the kitchen theme restore work?")
    assert is_reasoning_or_troubleshooting_query("should i delete notify router?")
    assert not is_reasoning_or_troubleshooting_query("how many lights are on")
    assert not is_reasoning_or_troubleshooting_query("are all doors locked")

    hass = SimpleNamespace(states=SimpleNamespace(async_all=lambda: []))
    cap_map = {"areas": {"kitchen": {"name": "Kitchen", "entities": ["light.kitchen"]}}, "entities": []}
    for q in (
        "Why is the kitchen light turning on by itself?",
        "What happens if the front door is unlocked while armed?",
        "I am open to better ways to manage my blinds",
        "Battery optimization tips for my sensors",
    ):
        res = resolve_local_fast_path(
            hass, q, cap_map, [("kitchen", "Kitchen", cap_map["areas"]["kitchen"])], [], False
        )
        assert res is None, f"Fast path unexpectedly hijacked: {q}"


def test_theme_fix_frontend_contracts():
    """Ensure bare-string settheme dispatch is gone and global theme bootstrapper is present."""
    modals_js = (FRONTEND_DIR / "card-modals.js").read_text(encoding="utf-8")
    card_js = (FRONTEND_DIR / "otis-companion-card.js").read_text(encoding="utf-8")
    tabs_js = (FRONTEND_DIR / "card-tabs.js").read_text(encoding="utf-8")

    assert 'new CustomEvent("settheme", { detail: themeKey' not in modals_js
    assert "__otisUserThemeSyncInstalled" in card_js
    assert "/api/otis_ai/user_theme" in card_js
    assert "btn-copy-public-ip" in card_js
    assert "btn-test-all-agents" in tabs_js
    assert "btn-test-all-agents" in card_js


def test_user_theme_view_get_returns_linked_person_theme():
    """GET /api/otis_ai/user_theme resolves caller's assigned theme without admin rights."""
    from custom_components.otis_ai import OtisUserThemeView

    theme_mgr = MagicMock()
    theme_mgr.async_get_user_themes = AsyncMock(return_value={"person.kitchen": "otis_generate_sunset_amber"})
    theme_mgr.async_list_otis_themes = AsyncMock(return_value=[{"theme_key": "otis_generate_sunset_amber"}])
    hass = SimpleNamespace(
        states=SimpleNamespace(
            async_all=lambda dom=None: [
                SimpleNamespace(entity_id="person.kitchen", attributes={"user_id": "uid_kitchen"})
            ]
        )
    )
    view = OtisUserThemeView(hass, theme_manager=theme_mgr)
    req = {"hass_user": SimpleNamespace(id="uid_kitchen", is_admin=False)}
    def _fake_json_resp(data, status=200):
        return SimpleNamespace(status=status, body=json.dumps(data).encode("utf-8"))

    with patch("custom_components.otis_ai.web.json_response", side_effect=_fake_json_resp):
        resp = asyncio.run(view.get(req))
    assert resp.status == 200
    payload = json.loads(resp.body.decode("utf-8"))
    assert payload["theme"] == "otis_generate_sunset_amber"
    assert payload["user_id"] == "uid_kitchen"


def test_conversation_agent_diagnostics_and_formatter():
    """Agent tester probes cloud + local agents, classifies errors, and formats Markdown."""
    from custom_components.otis_ai import (
        _format_agent_diagnostics_markdown,
        async_test_conversation_agents,
    )

    rules_mgr = MagicMock()
    rules_mgr.get_agent_health_metrics = MagicMock(return_value={})
    rules_mgr.async_record_agent_metric = AsyncMock()

    local_mgr = MagicMock()
    local_mgr.model = "qwen2.5:3b"
    local_mgr.async_health_check = AsyncMock(return_value={"status": "online", "model_ready": True, "latency_ms": 12.0})
    local_mgr.async_generate = AsyncMock(return_value={
        "success": True, "response": "OK", "model": "qwen2.5:3b", "tokens_per_sec": 24.5, "ttft_ms": 310.0,
    })

    engine = SimpleNamespace(rules_manager=rules_mgr, local_llm_manager=local_mgr, _last_agent_diagnostics=None)
    agents = [
        SimpleNamespace(id="conversation.google_ai"),
        SimpleNamespace(id="conversation.openrouter"),
        SimpleNamespace(id="conversation.otis_ai_companion"),
    ]

    async def _fake_converse(**kwargs):
        if kwargs["agent_id"] == "conversation.google_ai":
            return SimpleNamespace(response=SimpleNamespace(response_type="action_done", speech={"plain": {"speech": "OK"}}))
        raise RuntimeError("Error code: 403 - Key limit exceeded sk-or-v1-secret1234567890")

    hass = SimpleNamespace(config_entries=SimpleNamespace(async_entries=lambda dom=None: []))
    with (
        patch("custom_components.otis_ai.config_flow._get_agents", return_value=agents),
        patch("custom_components.otis_ai.ha_conversation.async_converse", side_effect=_fake_converse),
        patch("custom_components.otis_ai._resolve_agent_config_entry", return_value=(None, None, "", "")),
        patch("custom_components.otis_ai._extract_cloud_agent_config", return_value=("", "test-model", False)),
    ):
        report = asyncio.run(async_test_conversation_agents(hass, engine, timeout=10.0, include_local=True))

    assert report["total_count"] == 3
    assert report["healthy_count"] == 2
    by_id = {r["agent_id"]: r for r in report["results"]}
    assert by_id["conversation.google_ai"]["status"] == "healthy"
    assert by_id["conversation.openrouter"]["status"] == "quota_exceeded"
    assert by_id["local_llm:qwen2.5:3b"]["status"] == "healthy"
    assert by_id["local_llm:qwen2.5:3b"]["tokens_per_sec"] == 24.5
    md = _format_agent_diagnostics_markdown(report)
    assert "2/3 healthy" in md
    assert "qwen2.5:3b" in md


def test_local_llm_warmup_model():
    """Warmup sends lightweight 1-token keep_alive=30m chat request when online."""
    from custom_components.otis_ai.local_llm import LocalLLMManager

    mgr = LocalLLMManager(SimpleNamespace(), url="http://local-otis-ollama:11434", model="qwen2.5:3b")
    mgr.async_health_check = AsyncMock(return_value={
        "status": "online", "provider": "ollama", "model_ready": True, "active_model": "qwen2.5:3b",
    })

    captured = {}

    class _FakeResp:
        status = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def json(self):
            return {"load_duration": 150_000_000}

    class _FakeSession:
        def post(self, url, json=None, headers=None, timeout=None):
            captured["url"] = url
            captured["json"] = json
            return _FakeResp()

    mgr._get_session = lambda: _FakeSession()
    res = asyncio.run(mgr.async_warmup_model())
    assert res["success"] is True
    assert res["warmed"] is True
    assert captured["json"]["keep_alive"] == "30m"
    assert captured["json"]["options"]["num_predict"] == 1


def test_cross_source_update_push_dedup():
    """Different-wording HA Core Update pushes must share the same semantic dedup key."""
    from custom_components.otis_ai.notification_broker import NotificationBroker

    k1 = NotificationBroker._extract_semantic_update_key(
        "Update Available: Home Assistant Core Update",
        "Version 2026.12.2 available (installed: 2026.12.1)",
        "update",
    )
    k2 = NotificationBroker._extract_semantic_update_key(
        "HA Core Update Available",
        "Home Assistant Core 2026.12.2 is ready to install.",
        "bell",
    )
    assert k1 is not None
    assert k1 == k2
    assert k1 == "semantic_update:ha_core:2026.12.2"
