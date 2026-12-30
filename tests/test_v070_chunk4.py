"""Unit tests for Otis AI Companion v0.7.0 Chunk 4: Proactive Feed UX + Dynamic LLM Discovery."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import MappingProxyType, SimpleNamespace
from unittest.mock import AsyncMock, patch


REPO_ROOT = Path(__file__).resolve().parent.parent
COMPONENT_DIR = REPO_ROOT / "custom_components" / "otis_ai"
FRONTEND_DIR = COMPONENT_DIR / "frontend"


def test_google_genai_live_discovery_and_speed_ranking():
    """Google GenAI discovery reads runtime_data.aio.models.list, drops non-chat models, and ranks fast lite models on timeouts."""
    from custom_components.otis_ai.llm_discovery import (
        async_discover_models_for_entry,
        clear_discovery_cache,
        rank_models_for_agent,
    )

    clear_discovery_cache()

    async def _aiter_models():
        yield SimpleNamespace(name="models/gemini-2.5-flash", display_name="Gemini 2.5 Flash", input_token_limit=1000000, supported_actions=["generateContent"])
        yield SimpleNamespace(name="models/gemini-2.5-flash-lite", display_name="Gemini 2.5 Flash-Lite", input_token_limit=1000000, supported_actions=["generateContent"])
        yield SimpleNamespace(name="models/gemini-2.5-pro", display_name="Gemini 2.5 Pro", input_token_limit=1000000, supported_actions=["generateContent"])
        yield SimpleNamespace(name="models/gemini-tts-preview", display_name="Gemini TTS", input_token_limit=32000, supported_actions=["generateContent"])
        yield SimpleNamespace(name="models/text-embedding-004", display_name="Embedding", input_token_limit=2048, supported_actions=["embedContent"])

    ce = SimpleNamespace(
        domain="google_generative_ai_conversation",
        entry_id="google_test_1",
        title="Google Generative AI",
        subentries=MappingProxyType({
            "sub1": SimpleNamespace(subentry_type="conversation", data=MappingProxyType({"chat_model": "models/gemini-2.5-pro"})),
        }),
        options=MappingProxyType({}),
        data=MappingProxyType({}),
        runtime_data=SimpleNamespace(aio=SimpleNamespace(models=SimpleNamespace(list=lambda: _aiter_models()))),
    )

    disc = asyncio.run(async_discover_models_for_entry(SimpleNamespace(), ce, force_refresh=True))
    ids = [m["id"] for m in disc["models"]]
    assert disc["source"] == "runtime_api"
    assert "models/gemini-2.5-flash-lite" in ids
    assert "models/gemini-2.5-flash" in ids
    assert "models/gemini-tts-preview" not in ids
    assert "models/text-embedding-004" not in ids

    best, alts, advice, src_label = rank_models_for_agent(
        disc["models"],
        domain=ce.domain,
        agent_name=ce.title,
        current_model="models/gemini-2.5-pro",
        last_error="429 RESOURCE_EXHAUSTED timeout",
        avg_latency=32.0,
        source_label=disc["source_label"],
    )
    assert best is not None
    assert best["id"] == "models/gemini-2.5-flash-lite"
    assert any(a["id"] == "models/gemini-2.5-flash" for a in alts)
    assert "models/gemini-2.5-flash-lite" in advice
    assert src_label == "Google GenAI Live API"


def test_openrouter_discovery_excludes_free_and_ranks_paid_tool_models():
    """OpenRouter discovery prefers paid, tool-capable text models over openrouter/free and :free variants."""
    from custom_components.otis_ai.llm_discovery import (
        async_discover_models_for_entry,
        clear_discovery_cache,
        rank_models_for_agent,
    )

    clear_discovery_cache()

    raw_models = [
        {"id": "openrouter/free", "name": "Free Router", "context_length": 64000, "pricing": {"prompt": "0"}, "supported_parameters": ["tools"], "architecture": {"output_modalities": ["text"]}},
        {"id": "vendor/free-chat:free", "name": "Free Chat", "context_length": 32000, "pricing": {"prompt": "0"}, "supported_parameters": ["tools"], "architecture": {"output_modalities": ["text"]}},
        {"id": "vendor/image-model", "name": "Image Gen", "context_length": 4096, "pricing": {"prompt": "0.000002"}, "architecture": {"output_modalities": ["image"]}},
        {"id": "vendor/fast-paid-mini", "name": "Fast Paid Mini", "context_length": 128000, "pricing": {"prompt": "0.00000015"}, "supported_parameters": ["tools", "temperature"], "architecture": {"output_modalities": ["text"]}},
        {"id": "vendor/ultra-expensive-opus", "name": "Ultra Opus", "context_length": 200000, "pricing": {"prompt": "0.000025"}, "supported_parameters": ["tools"], "architecture": {"output_modalities": ["text"]}},
    ]
    ce = SimpleNamespace(
        domain="open_router",
        entry_id="or_test_1",
        title="OpenRouter",
        subentries={"s1": SimpleNamespace(subentry_type="conversation", data={"model": "openrouter/free"})},
        options={},
        data={},
        runtime_data=SimpleNamespace(get_models=AsyncMock(return_value=raw_models)),
    )

    disc = asyncio.run(async_discover_models_for_entry(SimpleNamespace(), ce, force_refresh=True))
    assert disc["source"] == "runtime_api"
    assert all(m["id"] != "vendor/image-model" for m in disc["models"])

    best, alts, advice, _ = rank_models_for_agent(
        disc["models"],
        domain="open_router",
        agent_name="OpenRouter",
        current_model="openrouter/free",
        source_label=disc["source_label"],
    )
    assert best is not None
    assert best["id"] == "vendor/fast-paid-mini"
    assert best["is_free"] is False
    assert best["prompt_price_per_m"] == 0.15
    assert all(":free" not in a["id"] and a["id"] != "openrouter/free" for a in alts)
    assert "vendor/fast-paid-mini" in advice


def test_discovery_cache_and_timeout_resilience():
    """TTL cache avoids duplicate API calls and timeouts fall back safely to peer/HA hints."""
    from custom_components.otis_ai.llm_discovery import (
        async_discover_models_for_entry,
        clear_discovery_cache,
    )

    clear_discovery_cache()
    calls = 0

    async def _list_once():
        nonlocal calls
        calls += 1
        return SimpleNamespace(data=[SimpleNamespace(id="test-chat-1")])

    ce = SimpleNamespace(
        domain="openai_conversation",
        entry_id="oa_cache_1",
        title="OpenAI",
        subentries={},
        options={"chat_model": "test-chat-0"},
        data={},
        runtime_data=SimpleNamespace(models=SimpleNamespace(list=_list_once)),
    )
    d1 = asyncio.run(async_discover_models_for_entry(SimpleNamespace(), ce))
    d2 = asyncio.run(async_discover_models_for_entry(SimpleNamespace(), ce))
    assert calls == 1
    assert d1["models"][0]["id"] == "test-chat-1"
    assert d2["models"][0]["id"] == "test-chat-1"

    # Timeout resilience
    clear_discovery_cache()

    async def _slow_list():
        raise TimeoutError("timed out")

    ce_timeout = SimpleNamespace(
        domain="anthropic",
        entry_id="ant_timeout_1",
        title="Anthropic",
        subentries={"p1": SimpleNamespace(subentry_type="ai_task_data", data={"model": "peer-working-chat"})},
        options={},
        data={},
        runtime_data=SimpleNamespace(models=SimpleNamespace(list=_slow_list)),
    )
    with patch("custom_components.otis_ai.llm_discovery._read_integration_const_hints", return_value=(None, set())):
        d_to = asyncio.run(async_discover_models_for_entry(SimpleNamespace(), ce_timeout, force_refresh=True))
    assert d_to["source"] == "peer_subentries"
    assert d_to["models"][0]["id"] == "peer-working-chat"


def test_no_hardcoded_cloud_model_lists_in_code_or_failover_modal():
    """Production recommendation logic and Failover Modal contain zero hardcoded cloud model IDs."""
    llm_disc_py = (COMPONENT_DIR / "llm_discovery.py").read_text(encoding="utf-8")
    init_py = (COMPONENT_DIR / "__init__.py").read_text(encoding="utf-8")
    modals_js = (FRONTEND_DIR / "card-modals.js").read_text(encoding="utf-8")

    forbidden = (
        "gemini-3.5-flash-lite",
        "gemini-3.5-flash",
        "gpt-4o-mini",
        "gpt-4.1-mini",
        "claude-3.5-haiku",
        "claude-3-5-haiku-latest",
        "claude-3.5-sonnet",
        "claude-sonnet-4-20250514",
        "x-ai/grok-3",
        "_RECOMMENDED_CLOUD_MODELS",
    )
    for token in forbidden:
        assert token not in llm_disc_py, f"Unexpected hardcoded model '{token}' in llm_discovery.py"
        assert token not in init_py, f"Unexpected hardcoded model '{token}' in __init__.py"
        assert token not in modals_js, f"Unexpected hardcoded model '{token}' in card-modals.js"


def test_proactive_feed_ux_and_structured_llm_card_contracts():
    """Frontend implements safe markdown formatting, AI filter pill, pill counts, copy chips, and live agent test action."""
    tabs_js = (FRONTEND_DIR / "card-tabs.js").read_text(encoding="utf-8")
    styles_js = (FRONTEND_DIR / "card-styles.js").read_text(encoding="utf-8")
    card_js = (FRONTEND_DIR / "otis-companion-card.js").read_text(encoding="utf-8")
    modals_js = (FRONTEND_DIR / "card-modals.js").read_text(encoding="utf-8")

    assert "_formatSuggestionDescription" in tabs_js
    assert "_renderLlmRecommendationBody" in tabs_js
    assert 'key: "ai", label: "🤖 AI & Perf"' in tabs_js
    assert "pill-count" in tabs_js and ".pill-count" in styles_js
    assert "btn-copy-model-id" in tabs_js and "btn-copy-model-id" in card_js
    assert "llm-alt-chip" in tabs_js and "llm-alt-chip" in card_js
    assert "btn-run-agent-test" in tabs_js and "btn-run-agent-test" in card_js
    assert "conversation_agents_discovery" in modals_js
    assert ".llm-rec-compare" in styles_js
    assert ".suggestion-card.priority-high" in styles_js
    assert "ai: [\"performance\", \"ai\", \"llm\"]" in card_js

    # Local Edge AI suitability returns both legacy and normalized keys cleanly
    from custom_components.otis_ai.local_llm import LocalLLMManager

    mgr = LocalLLMManager.__new__(LocalLLMManager)
    mgr.model = "qwen2.5:3b"
    mgr._cached_models = ["qwen2.5:3b", "qwen2.5:1.5b"]
    mgr._last_suitability = None
    mgr._last_suitability_ts = 0.0
    mgr._last_benchmark = {"success": True, "model": "qwen2.5:3b", "tokens_per_second": 4.2, "total_latency_seconds": 14.0}
    mgr._metrics = {}
    mgr._probe_host_hardware_sync = lambda: {
        "cpu_model": "Test CPU",
        "cpu_cores": 8,
        "ram_total_gb": 16.0,
        "ram_available_gb": 10.0,
        "disk_free_gb": 50.0,
        "gpu_detected": False,
    }
    mgr.hass = SimpleNamespace(
        async_add_executor_job=AsyncMock(side_effect=lambda fn, *a: fn(*a)),
        config=SimpleNamespace(components=set()),
    )
    mgr.async_health_check = AsyncMock(return_value={"status": "online"})
    suit = asyncio.run(mgr.async_assess_host_ollama_suitability(force_refresh=True))
    assert suit["current_model"] == "qwen2.5:3b"
    assert suit["reason"] == suit["model_recommendation_reason"]
    assert suit["installed_models"] == ["qwen2.5:3b", "qwen2.5:1.5b"]
    assert suit["recommended_model"] == "qwen2.5:1.5b"
    assert suit["model_switch_recommended"] is True


def test_openrouter_rejects_batch_tee_codestral_and_date_version_skew():
    """Discovery rejects :batch/:tee/~aliases/codestral, ignores 4-digit dates, and formats clean API-key titles."""
    from custom_components.otis_ai.llm_discovery import (
        _extract_version_tuple,
        _is_chat_capable_model,
        get_clean_entry_display_title,
        rank_models_for_agent,
    )

    # Non-interactive suffixes, tilde aliases, and code-only models rejected
    assert _is_chat_capable_model("mistralai/codestral-2508:batch") is False
    assert _is_chat_capable_model("vendor/chat-model:batch") is False
    assert _is_chat_capable_model("vendor/chat-model:tee") is False
    assert _is_chat_capable_model("~z-ai/glm-latest:free") is False
    assert _is_chat_capable_model("mistralai/codestral-2508") is False
    assert _is_chat_capable_model("vendor/ocr-2") is False
    assert _is_chat_capable_model("deepseek/deepseek-chat-v3.2") is True

    # 4-digit date tokens and parameter counts ignored in version tuple
    assert _extract_version_tuple("mistralai/model-2508") == (0.0,)
    assert _extract_version_tuple("deepseek/deepseek-chat-v3-0731") == (3.0,)
    assert _extract_version_tuple("qwen/qwen3-235b-a22b-2507") == (3.0,)

    # Clean display title replaces masked API key fragment with subentry title
    ce_key = SimpleNamespace(
        domain="open_router",
        title="sk-or-v1-62a...35e",
        subentries={"s1": SimpleNamespace(subentry_type="conversation", title="Free Models Router", data={})},
    )
    assert get_clean_entry_display_title(ce_key) == "Free Models Router"

    ce_key_no_sub = SimpleNamespace(domain="open_router", title="sk-or-v1-62a...35e", subentries={})
    assert get_clean_entry_display_title(ce_key_no_sub) == "OpenRouter"

    # Free-tier protected OpenRouter prefers concrete free tool-capable models
    models = [
        {"id": "openrouter/free", "context_length": 64000, "pricing": {"prompt": "0"}, "supported_parameters": ["tools"]},
        {"id": "vendor/free-tool:free", "context_length": 128000, "pricing": {"prompt": "0"}, "supported_parameters": ["tools"]},
        {"id": "vendor/paid-chat", "context_length": 128000, "pricing": {"prompt": "0.0000003"}, "supported_parameters": ["tools"]},
    ]
    best, _alts, advice, _ = rank_models_for_agent(
        models,
        domain="open_router",
        agent_name="Free Models Router",
        current_model="mistralai/codestral-2508:batch",
        protect_free_tier=True,
    )
    assert best is not None
    assert best["id"] == "vendor/free-tool:free"
    assert "batch/non-interactive endpoint" in advice


def test_scrub_sensitive_text_preserves_http_error_codes():
    """Error/status/HTTP/exit codes stay readable while real PINs and lock codes are redacted."""
    from custom_components.otis_ai.rules_manager import scrub_sensitive_text

    assert scrub_sensitive_text("Error code: 400 - bad model") == "Error code: 400 - bad model"
    assert scrub_sensitive_text("status code: 429 rate limit") == "status code: 429 rate limit"
    assert scrub_sensitive_text("HTTP code: 500") == "HTTP code: 500"
    assert scrub_sensitive_text("exit code: 1") == "exit code: 1"
    assert "[REDACTED]" in scrub_sensitive_text("lock code: 1234")
    assert "[REDACTED]" in scrub_sensitive_text("guest code: 4321")
    assert "[REDACTED]" in scrub_sensitive_text("code: 9876")
    assert "[REDACTED]" in scrub_sensitive_text("pin: 4321")
    assert "[REDACTED]" in scrub_sensitive_text("Bearer sk_live_abcdef123456")


def test_openrouter_key_info_and_live_model_verification():
    """OpenRouter key-info detects free-only keys, live verifier skips 403 paid models and picks a verified free model."""
    from custom_components.otis_ai.llm_discovery import (
        _fetch_openrouter_key_info,
        async_rank_and_verify_models_for_agent,
        clear_discovery_cache,
    )

    clear_discovery_cache()

    class _FakeResp:
        def __init__(self, status, payload=None):
            self.status = status
            self._payload = payload or {}

        async def json(self):
            return self._payload

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

    class _FakeSession:
        def __init__(self, get_status=200, get_payload=None, post_results=None):
            self._get_status = get_status
            self._get_payload = get_payload or {}
            self._post_results = post_results or {}

        def get(self, _url, **_kwargs):
            return _FakeResp(self._get_status, self._get_payload)

        def post(self, _url, json=None, **_kwargs):
            mid = (json or {}).get("model", "")
            status = self._post_results.get(mid, 403)
            return _FakeResp(status, {})

    ce = SimpleNamespace(
        domain="open_router",
        entry_id="or_verify_1",
        title="Free Models Router",
        data={"api_key": "sk-or-test-key"},
        subentries=MappingProxyType({
            "s1": SimpleNamespace(subentry_type="conversation", title="Free Models Router", data=MappingProxyType({"model": "cohere/command-r-plus-08-2024"}))
        }),
    )

    # 1. Key info detects exhausted spend limit as free-only
    free_session = _FakeSession(get_payload={"data": {"is_free_tier": False, "limit": 0, "limit_remaining": 0}})
    with patch("custom_components.otis_ai.llm_discovery.async_get_clientsession", return_value=free_session), \
         patch("custom_components.otis_ai.llm_discovery.aiohttp", SimpleNamespace(ClientTimeout=lambda total=6: total)):
        ki = asyncio.run(_fetch_openrouter_key_info(SimpleNamespace(), "or_verify_1", "sk-or-test-key"))
    assert ki["checked"] is True
    assert ki["is_free_only"] is True

    # 2. Paid model returns 403 -> verifier re-ranks to free models and picks verified model
    clear_discovery_cache()
    probe_session = _FakeSession(
        post_results={
            "vendor/paid-chat": 403,
            "vendor/free-tool:free": 200,
        }
    )
    models = [
        {"id": "vendor/paid-chat", "context_length": 128000, "pricing": {"prompt": "0.0000003"}, "supported_parameters": ["tools"]},
        {"id": "vendor/free-tool:free", "context_length": 128000, "pricing": {"prompt": "0"}, "supported_parameters": ["tools"]},
        {"id": "openrouter/free", "context_length": 64000, "pricing": {"prompt": "0"}, "supported_parameters": ["tools"]},
    ]
    with patch("custom_components.otis_ai.llm_discovery.async_get_clientsession", return_value=probe_session), \
         patch("custom_components.otis_ai.llm_discovery.aiohttp", SimpleNamespace(ClientTimeout=lambda total=6: total)):
        best, _alts, advice, _src, verified = asyncio.run(
            async_rank_and_verify_models_for_agent(
                SimpleNamespace(),
                ce,
                models,
                domain="open_router",
                agent_name="Free Models Router",
                current_model="cohere/command-r-plus-08-2024",
            )
        )
    assert verified is True
    assert best is not None
    assert best["id"] == "vendor/free-tool:free"
    assert best["verified"] is True
    assert "402/403" in advice

    # 3. If EVERY candidate fails probing, return None instead of blindly recommending a broken model
    clear_discovery_cache()
    all_fail_session = _FakeSession(post_results={})
    with patch("custom_components.otis_ai.llm_discovery.async_get_clientsession", return_value=all_fail_session), \
         patch("custom_components.otis_ai.llm_discovery.aiohttp", SimpleNamespace(ClientTimeout=lambda total=6: total)):
        best_none, alts_none, adv_none, _src, ver_none = asyncio.run(
            async_rank_and_verify_models_for_agent(
                SimpleNamespace(),
                ce,
                models,
                domain="open_router",
                agent_name="Free Models Router",
                current_model="cohere/command-r-plus-08-2024",
            )
        )
    assert best_none is None
    assert alts_none == []
    assert ver_none is False
    assert "could not find a working model" in adv_none.lower()


def test_classify_agent_reads_mapping_proxy_subentries():
    """classify_and_score_agent reads HA MappingProxyType subentries so paid/free tiers classify accurately."""
    from custom_components.otis_ai import classify_and_score_agent

    sub = SimpleNamespace(
        subentry_id="sub_paid",
        title="Paid OpenRouter",
        subentry_type="conversation",
        data=MappingProxyType({"model": "vendor/paid-chat"}),
    )
    ce = SimpleNamespace(
        domain="open_router",
        entry_id="or_mp_1",
        title="sk-or-v1-abc...xyz",
        data=MappingProxyType({}),
        options=MappingProxyType({}),
        subentries=MappingProxyType({"sub_paid": sub}),
    )
    hass = SimpleNamespace(
        config_entries=SimpleNamespace(
            async_get_entry=lambda eid: ce if eid == "or_mp_1" else None,
            async_entries=lambda _dom=None: [ce],
        )
    )
    info = classify_and_score_agent(hass, "sub_paid")
    assert info["tier"] == "paid"
