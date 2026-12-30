"""Dynamic, TTL-cached LLM model discovery and ranking for Home Assistant conversation agents.

Discovers real available chat models per configured HA conversation integration
without hardcoded static model lists:
- Google Generative AI (`runtime_data.aio.models.list` + dynamic HA `const` hint)
- OpenRouter (`runtime_data.get_models()` + public unauthenticated `/api/v1/models`)
- OpenAI / Anthropic / Groq / OpenAI-compatible (`runtime_data.models.list` + dynamic HA `const` hint)
- Ollama (`local_llm_manager` cached/live models or SSRF-safe `/api/tags`)
- Sibling subentries on the same ConfigEntry
"""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
import importlib
import inspect
import ipaddress
import logging
import re
import time
from typing import Any
from urllib.parse import urlparse

from homeassistant.core import HomeAssistant

try:
    import aiohttp
except ImportError:  # pragma: no cover - optional in stripped test environments
    aiohttp = None  # type: ignore[assignment]

try:
    from homeassistant.helpers.aiohttp_client import async_get_clientsession
except ImportError:  # pragma: no cover - optional in stripped test environments
    async_get_clientsession = None  # type: ignore[assignment]

_LOGGER = logging.getLogger(__name__)

DEFAULT_CACHE_TTL_SECONDS = 3600.0
_DISCOVERY_TIMEOUT_SECONDS = 8.0
_OPENROUTER_MODELS_URL = "https://openrouter.ai/api/v1/models"
_OPENROUTER_KEY_URL = "https://openrouter.ai/api/v1/key"
_OPENROUTER_CHAT_URL = "https://openrouter.ai/api/v1/chat/completions"
_PROBE_TIMEOUT_SECONDS = 6.0

_NON_CHAT_TOKENS: tuple[str, ...] = (
    "tts",
    "stt",
    "whisper",
    "embed",
    "embedding",
    "imagen",
    "veo",
    "dall-e",
    "moderation",
    "audio",
    "realtime",
    "transcribe",
    "rerank",
    "sora",
    "lyria",
    "robotics",
    "computer-use",
    "aqa",
    "bisheng",
    "image-preview",
    "image-generation",
    "codestral",
    "devstral",
    "codellama",
    "starcoder",
    "codegemma",
    "deepseek-coder",
    "qwen-coder",
    "ocr",
    "voxtral",
    "deep-research",
    "search-preview",
    "safeguard",
    "shieldgemma",
    "llama-guard",
)

_NON_CHAT_SUFFIXES: tuple[str, ...] = (
    ":batch",
    ":tee",
    ":offline",
    ":async",
)

_API_KEY_TITLE_RE = re.compile(
    r"^(?:sk|pk|aiza|gsk|xai|or)[-_][a-z0-9_-]*(?:\.\.\.|…)?[a-z0-9_-]*$",
    re.I,
)

_FAST_TIER_TOKENS: tuple[str, ...] = (
    "lite",
    "mini",
    "nano",
    "haiku",
    "instant",
    "small",
    "micro",
    "flash-lite",
    "8b",
    "7b",
    "3b",
)
_BALANCED_TIER_TOKENS: tuple[str, ...] = (
    "flash",
    "sonnet",
    "versatile",
    "turbo",
    "plus",
    "medium",
)
_REASONING_TIER_TOKENS: tuple[str, ...] = (
    "pro",
    "opus",
    "ultra",
    "reasoner",
    "thinking",
    "o1",
    "o3",
    "o4",
    "r1",
    "large",
    "max",
)
_UNSTABLE_TOKENS: tuple[str, ...] = (
    "-exp",
    "experimental",
    "-preview",
    "-alpha",
    "-beta",
    "nightly",
)

_DISCOVERY_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
_PROBE_CACHE: dict[tuple[str, str], tuple[float, dict[str, Any]]] = {}
_KEY_INFO_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}

_CONVERSATION_DOMAIN_HINTS: tuple[str, ...] = (
    "google_generative_ai_conversation",
    "open_router",
    "openai_conversation",
    "extended_openai_conversation",
    "azure_openai_conversation",
    "anthropic",
    "groq",
    "ollama",
    "litellm",
    "perplexity",
    "mistral",
    "cohere",
    "deepseek",
    "xai",
)


def clear_discovery_cache() -> None:
    """Clear the in-memory LLM model discovery, probe, and key-info caches."""
    _DISCOVERY_CACHE.clear()
    _PROBE_CACHE.clear()
    _KEY_INFO_CACHE.clear()


def _is_safe_http_url(raw_url: str) -> bool:
    """Validate HTTP(S) URL and block link-local / cloud metadata SSRF targets."""
    if not raw_url or not isinstance(raw_url, str):
        return False
    try:
        parsed = urlparse(raw_url.strip())
    except Exception:
        return False
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return False
    if parsed.username or parsed.password:
        return False
    if parsed.port is not None and not (1 <= parsed.port <= 65535):
        return False
    host = parsed.hostname.strip("[]").lower()
    if host in ("metadata.google.internal", "metadata"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_link_local or ip.is_multicast or ip.is_unspecified:
            return False
    except ValueError:
        pass
    return True


def get_clean_entry_display_title(ce: Any, fallback: str = "") -> str:
    """Return a human-friendly provider/subentry title instead of raw/masked API key titles."""
    raw_title = str(getattr(ce, "title", "") or "").strip() if ce is not None else ""
    domain = str(getattr(ce, "domain", "") or "").strip().lower() if ce is not None else ""
    looks_like_key = bool(raw_title) and (
        bool(_API_KEY_TITLE_RE.fullmatch(raw_title))
        and (("..." in raw_title or "…" in raw_title) or len(raw_title) >= 16)
    )
    if raw_title and not looks_like_key:
        return raw_title

    # Prefer the first conversation/text_generation subentry title when entry title is an API key fragment
    if ce is not None:
        subentries = getattr(ce, "subentries", None)
        sub_vals: list[Any] = []
        if isinstance(subentries, Mapping):
            sub_vals = list(subentries.values())
        elif isinstance(subentries, (list, tuple)):
            sub_vals = list(subentries)
        preferred = [
            s for s in sub_vals
            if str(
                getattr(s, "subentry_type", "")
                or (s.get("subentry_type") if isinstance(s, Mapping) else "")
            ).lower() in ("conversation", "text_generation")
        ]
        for sub in preferred + [s for s in sub_vals if s not in preferred]:
            s_title = str(
                getattr(sub, "title", "")
                or (sub.get("title") if isinstance(sub, Mapping) else "")
                or ""
            ).strip()
            if s_title and not (
                bool(_API_KEY_TITLE_RE.fullmatch(s_title))
                and (("..." in s_title or "…" in s_title) or len(s_title) >= 16)
            ):
                return s_title

    if fallback and not (
        bool(_API_KEY_TITLE_RE.fullmatch(fallback.strip()))
        and (("..." in fallback or "…" in fallback) or len(fallback.strip()) >= 16)
    ):
        return fallback.strip()
    if domain == "open_router":
        return "OpenRouter"
    if domain:
        return domain.replace("_", " ").title()
    return raw_title or "AI Provider"


def _extract_version_tuple(model_id: str) -> tuple[float, ...]:
    """Extract numeric version tokens generically for ordering newer releases ahead of older ones."""
    cleaned = re.sub(r"\d+(?:\.\d+)?[bmk](?=$|[^a-z0-9])", "", str(model_id or "").lower())
    matches = re.findall(r"(?:^|[-/._]|(?<=[a-z]))(\d+(?:\.\d+)?)", cleaned)
    nums: list[float] = []
    for tok in matches:
        try:
            val = float(tok)
        except ValueError:
            continue
        # Ignore compact dates like 2508, 0731, 2025, 20250514 when picking version prefix
        if val >= 100:
            continue
        nums.append(val)
    return tuple(nums[:3]) if nums else (0.0,)


def _is_chat_capable_model(
    model_id: str,
    *,
    supported_actions: list[str] | set[str] | tuple[str, ...] | None = None,
    output_modalities: list[str] | set[str] | tuple[str, ...] | None = None,
) -> bool:
    """Return True if a model appears suitable for HA text/tool conversation."""
    mid = str(model_id or "").strip().lower()
    if not mid:
        return False
    if mid.startswith("~"):
        return False
    if any(mid.endswith(suffix) for suffix in _NON_CHAT_SUFFIXES):
        return False
    if any(tok in mid for tok in _NON_CHAT_TOKENS):
        return False
    if supported_actions:
        actions_low = {str(a).lower() for a in supported_actions if a}
        if actions_low and not any("generatecontent" in a for a in actions_low):
            return False
    if output_modalities:
        mods_low = {str(m).lower() for m in output_modalities if m}
        if mods_low and "text" not in mods_low:
            return False
    return True


def _has_model_token(model_id: str, tokens: tuple[str, ...]) -> bool:
    """Return True if any token matches as a delimited segment (prevents 'mini' matching 'gemini')."""
    mid_low = str(model_id or "").strip().lower()
    if not mid_low:
        return False
    parts = set(re.split(r"[^a-z0-9]+", mid_low))
    for tok in tokens:
        t_low = tok.lower().strip("-")
        if "-" in t_low:
            if re.search(rf"(?:^|[^a-z0-9]){re.escape(t_low)}(?:$|[^a-z0-9])", mid_low):
                return True
        elif t_low in parts:
            return True
    return False


def _infer_tier(model_id: str, *, is_free: bool = False) -> str:
    """Infer a concise presentation tier for a model ID using token boundaries."""
    mid = str(model_id or "").strip().lower()
    if is_free or mid == "openrouter/free" or ":free" in mid:
        return "free"
    if _has_model_token(mid, ("legacy", "deprecated", "davinci", "babbage", "curie")):
        return "legacy"
    if _has_model_token(mid, _FAST_TIER_TOKENS):
        return "fast"
    if _has_model_token(mid, _BALANCED_TIER_TOKENS):
        return "balanced"
    if _has_model_token(mid, _REASONING_TIER_TOKENS):
        return "reasoning"
    return "balanced"


def _normalize_model(
    model_id: str,
    *,
    label: str | None = None,
    context_length: int | None = None,
    prompt_price_per_m: float | None = None,
    supports_tools: bool = True,
    is_free: bool | None = None,
    tier: str | None = None,
) -> dict[str, Any]:
    """Build a normalized model descriptor dict."""
    clean_id = str(model_id or "").strip()
    mid_low = clean_id.lower()
    computed_free = (
        bool(is_free)
        if is_free is not None
        else (
            mid_low == "openrouter/free"
            or ":free" in mid_low
            or (prompt_price_per_m is not None and prompt_price_per_m == 0.0)
        )
    )
    clean_label = str(label or "").strip() or clean_id.split("/", 1)[-1]
    ctx_int: int | None = None
    if context_length is not None:
        try:
            ctx_val = int(context_length)
            ctx_int = ctx_val if ctx_val > 0 else None
        except (TypeError, ValueError):
            ctx_int = None
    price_val: float | None = None
    if prompt_price_per_m is not None:
        try:
            pf = float(prompt_price_per_m)
            price_val = round(pf, 4) if pf >= 0 else None
        except (TypeError, ValueError):
            price_val = None
    return {
        "id": clean_id,
        "label": clean_label,
        "tier": tier or _infer_tier(clean_id, is_free=computed_free),
        "is_free": computed_free,
        "context_length": ctx_int,
        "prompt_price_per_m": price_val,
        "supports_tools": bool(supports_tools),
    }


def _extract_model_from_item(item: Any) -> dict[str, Any] | None:
    """Normalize a model entry returned by an SDK object, dict, or bare string."""
    if isinstance(item, str):
        mid = item.strip()
        return _normalize_model(mid) if _is_chat_capable_model(mid) else None

    if isinstance(item, Mapping):
        mid = str(item.get("id") or item.get("name") or item.get("model") or "").strip()
        supported_actions = item.get("supported_actions") or item.get("supported_generation_methods")
        arch = item.get("architecture") if isinstance(item.get("architecture"), Mapping) else {}
        out_mods = item.get("output_modalities") or arch.get("output_modalities")
        if not _is_chat_capable_model(
            mid,
            supported_actions=supported_actions,
            output_modalities=out_mods,
        ):
            return None
        label = str(item.get("label") or item.get("display_name") or item.get("name") or "").strip() or None
        if label == mid:
            label = None
        ctx = item.get("context_length") or item.get("input_token_limit") or item.get("context_window")
        prompt_price_per_m: float | None = None
        if item.get("prompt_price_per_m") is not None:
            try:
                prompt_price_per_m = float(item["prompt_price_per_m"])
            except (TypeError, ValueError):
                prompt_price_per_m = None
        elif isinstance(item.get("pricing"), Mapping) and item["pricing"].get("prompt") is not None:
            try:
                raw_p = float(item["pricing"]["prompt"])
                # OpenRouter / public APIs report USD per token; values < 0.01 are per-token
                prompt_price_per_m = raw_p * 1_000_000.0 if 0.0 <= raw_p < 0.01 else raw_p
            except (TypeError, ValueError):
                prompt_price_per_m = None
        supported_params = item.get("supported_parameters")
        supports_tools = True
        if isinstance(supported_params, (list, tuple, set)):
            sp_low = {str(p).lower() for p in supported_params}
            if sp_low:
                supports_tools = "tools" in sp_low or "tool_choice" in sp_low
        return _normalize_model(
            mid,
            label=label,
            context_length=ctx,
            prompt_price_per_m=prompt_price_per_m,
            supports_tools=supports_tools,
            is_free=item.get("is_free"),
            tier=item.get("tier"),
        )

    # SDK dataclass / object (Google GenAI Model, OpenAI Model, Anthropic Model, python-open-router Model)
    mid = str(getattr(item, "id", None) or getattr(item, "name", None) or getattr(item, "model", None) or "").strip()
    if not mid:
        return None
    supported_actions = getattr(item, "supported_actions", None) or getattr(item, "supported_generation_methods", None)
    arch = getattr(item, "architecture", None)
    out_mods = getattr(item, "output_modalities", None) or (getattr(arch, "output_modalities", None) if arch else None)
    if not _is_chat_capable_model(mid, supported_actions=supported_actions, output_modalities=out_mods):
        return None
    label = str(getattr(item, "display_name", None) or "").strip() or None
    ctx = getattr(item, "context_length", None) or getattr(item, "input_token_limit", None)
    prompt_price_per_m = None
    pricing = getattr(item, "pricing", None)
    raw_prompt = None
    if isinstance(pricing, Mapping):
        raw_prompt = pricing.get("prompt")
    elif pricing is not None:
        raw_prompt = getattr(pricing, "prompt", None)
    if raw_prompt is not None:
        try:
            pf = float(raw_prompt)
            prompt_price_per_m = pf * 1_000_000.0 if 0.0 <= pf < 0.01 else pf
        except (TypeError, ValueError):
            prompt_price_per_m = None
    supported_params = getattr(item, "supported_parameters", None)
    supports_tools = True
    if isinstance(supported_params, (list, tuple, set)):
        sp_low = {str(p).lower() for p in supported_params}
        if sp_low:
            supports_tools = "tools" in sp_low or "tool_choice" in sp_low
    return _normalize_model(
        mid,
        label=label,
        context_length=ctx,
        prompt_price_per_m=prompt_price_per_m,
        supports_tools=supports_tools,
    )


def _read_integration_const_hints(domain: str) -> tuple[str | None, set[str]]:
    """Dynamically inspect HA integration const module for RECOMMENDED_CHAT_MODEL / DEFAULT_MODEL / UNSUPPORTED_MODELS."""
    dom = str(domain or "").strip().lower()
    if not dom or not re.fullmatch(r"[a-z0-9_]+", dom):
        return None, set()
    rec_model: str | None = None
    unsupported: set[str] = set()
    for mod_path in (f"homeassistant.components.{dom}.const", f"custom_components.{dom}.const"):
        try:
            mod = importlib.import_module(mod_path)
        except Exception:
            continue
        for attr in ("RECOMMENDED_CHAT_MODEL", "RECOMMENDED_MODEL", "DEFAULT_MODEL", "DEFAULT_CHAT_MODEL"):
            val = getattr(mod, attr, None)
            if isinstance(val, str) and val.strip():
                rec_model = val.strip()
                break
        unsup = getattr(mod, "UNSUPPORTED_MODELS", None)
        if isinstance(unsup, (list, tuple, set, frozenset)):
            for m in unsup:
                if isinstance(m, str) and m.strip():
                    unsupported.add(m.strip().lower())
        if rec_model:
            break
    return rec_model, unsupported


def _collect_peer_subentry_models(ce: Any) -> list[dict[str, Any]]:
    """Collect distinct chat-capable models from sibling subentries on a ConfigEntry."""
    if ce is None:
        return []
    subentries = getattr(ce, "subentries", None)
    sub_vals: list[Any] = []
    if isinstance(subentries, Mapping):
        sub_vals = list(subentries.values())
    elif isinstance(subentries, (list, tuple)):
        sub_vals = list(subentries)
    seen: set[str] = set()
    models: list[dict[str, Any]] = []
    for sub in sub_vals:
        s_type = str(
            getattr(sub, "subentry_type", "")
            or (sub.get("subentry_type") if isinstance(sub, Mapping) else "")
        ).lower()
        if s_type in ("tts", "stt"):
            continue
        s_data = getattr(sub, "data", None) if not isinstance(sub, Mapping) else sub.get("data")
        if not isinstance(s_data, Mapping):
            continue
        for mk in ("chat_model", "model", "llm_model"):
            mv = str(s_data.get(mk) or "").strip()
            if mv and mv.lower() not in seen and _is_chat_capable_model(mv):
                seen.add(mv.lower())
                models.append(_normalize_model(mv))
    return models


def _extract_entry_current_model(ce: Any) -> str:
    """Extract the currently configured chat model from a ConfigEntry or its subentries."""
    if ce is None:
        return ""
    subentries = getattr(ce, "subentries", None)
    sub_vals: list[Any] = []
    if isinstance(subentries, Mapping):
        sub_vals = list(subentries.values())
    elif isinstance(subentries, (list, tuple)):
        sub_vals = list(subentries)
    preferred = [
        s for s in sub_vals
        if str(
            getattr(s, "subentry_type", "")
            or (s.get("subentry_type") if isinstance(s, Mapping) else "")
        ).lower() in ("conversation", "text_generation")
    ]
    for sub in preferred + [s for s in sub_vals if s not in preferred]:
        s_type = str(
            getattr(sub, "subentry_type", "")
            or (sub.get("subentry_type") if isinstance(sub, Mapping) else "")
        ).lower()
        if s_type in ("tts", "stt"):
            continue
        s_data = getattr(sub, "data", None) if not isinstance(sub, Mapping) else sub.get("data")
        if isinstance(s_data, Mapping):
            for mk in ("chat_model", "model", "llm_model"):
                mv = str(s_data.get(mk) or "").strip()
                if mv:
                    return mv
    for src in (getattr(ce, "options", None), getattr(ce, "data", None)):
        if isinstance(src, Mapping):
            for mk in ("chat_model", "model", "llm_model"):
                mv = str(src.get(mk) or "").strip()
                if mv:
                    return mv
    return ""


async def _collect_async_or_sync_models(list_fn: Any) -> list[dict[str, Any]]:
    """Invoke a model-listing callable (sync/async/async-iterable) safely with a timeout."""

    async def _run() -> list[dict[str, Any]]:
        result = list_fn()
        if inspect.isawaitable(result):
            result = await result
        raw_items: list[Any] = []
        if hasattr(result, "__aiter__"):
            async for item in result:
                raw_items.append(item)
                if len(raw_items) >= 250:
                    break
        elif hasattr(result, "data") and isinstance(result.data, (list, tuple)):
            raw_items = list(result.data[:250])
        elif isinstance(result, Mapping) and isinstance(result.get("data"), (list, tuple)):
            raw_items = list(result["data"][:250])
        elif isinstance(result, (list, tuple)):
            raw_items = list(result[:250])
        elif hasattr(result, "__iter__") and not isinstance(result, (str, bytes)):
            for item in result:
                raw_items.append(item)
                if len(raw_items) >= 250:
                    break
        out: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in raw_items:
            norm = _extract_model_from_item(item)
            if norm and norm["id"].lower() not in seen:
                seen.add(norm["id"].lower())
                out.append(norm)
        return out

    return await asyncio.wait_for(_run(), timeout=_DISCOVERY_TIMEOUT_SECONDS)


async def _fetch_openrouter_public_models(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Fetch OpenRouter's public unauthenticated model catalog (zero API keys, zero household data)."""
    if async_get_clientsession is None or aiohttp is None:
        return []
    try:
        session = async_get_clientsession(hass)
        timeout = aiohttp.ClientTimeout(total=_DISCOVERY_TIMEOUT_SECONDS)
        async with session.get(_OPENROUTER_MODELS_URL, timeout=timeout) as resp:
            if resp.status != 200:
                return []
            payload = await resp.json()
    except (TimeoutError, asyncio.TimeoutError):
        _LOGGER.debug("OpenRouter public model catalog request timed out")
        return []
    except Exception as err:
        _LOGGER.debug("Could not fetch OpenRouter public model catalog: %s", err)
        return []

    raw_data = payload.get("data") if isinstance(payload, Mapping) else None
    if not isinstance(raw_data, list):
        return []
    models: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_data:
        norm = _extract_model_from_item(item)
        if norm and norm["id"].lower() not in seen:
            seen.add(norm["id"].lower())
            models.append(norm)
    return models


async def _fetch_ollama_tags(hass: HomeAssistant, base_url: str) -> list[dict[str, Any]]:
    """Fetch installed Ollama models from /api/tags after SSRF validation."""
    clean_url = str(base_url or "").strip().rstrip("/")
    if not _is_safe_http_url(clean_url) or async_get_clientsession is None or aiohttp is None:
        return []
    try:
        session = async_get_clientsession(hass)
        timeout = aiohttp.ClientTimeout(total=_DISCOVERY_TIMEOUT_SECONDS)
        async with session.get(f"{clean_url}/api/tags", timeout=timeout) as resp:
            if resp.status != 200:
                return []
            payload = await resp.json()
    except (TimeoutError, asyncio.TimeoutError):
        return []
    except Exception as err:
        _LOGGER.debug("Could not query Ollama tags at %s: %s", clean_url, err)
        return []
    raw_models = payload.get("models") if isinstance(payload, Mapping) else None
    if not isinstance(raw_models, list):
        return []
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw_models:
        mid = str(item.get("name") or item.get("model") or "").strip() if isinstance(item, Mapping) else str(item or "").strip()
        if mid and mid.lower() not in seen and _is_chat_capable_model(mid):
            seen.add(mid.lower())
            out.append(_normalize_model(mid, is_free=True, tier=_infer_tier(mid, is_free=False)))
    return out


async def async_discover_models_for_entry(
    hass: HomeAssistant,
    ce: Any,
    *,
    local_llm_manager: Any = None,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Discover real available chat models for a configured HA conversation ConfigEntry."""
    if ce is None:
        return {
            "domain": "",
            "entry_id": "",
            "title": "",
            "current_model": "",
            "models": [],
            "peer_models": [],
            "ha_recommended_model": None,
            "unsupported_models": [],
            "source": "none",
            "source_label": "No provider entry",
            "discovered_at": time.time(),
        }

    domain = str(getattr(ce, "domain", "") or "").lower()
    entry_id = str(getattr(ce, "entry_id", "") or "")
    title = get_clean_entry_display_title(ce, fallback=domain)
    cache_key = (domain, entry_id or title)
    now = time.monotonic()

    if not force_refresh and cache_key in _DISCOVERY_CACHE:
        cached_ts, cached_val = _DISCOVERY_CACHE[cache_key]
        if (now - cached_ts) < DEFAULT_CACHE_TTL_SECONDS:
            return cached_val

    cur_model = _extract_entry_current_model(ce)
    peer_models = _collect_peer_subentry_models(ce)
    ha_rec_model: str | None = None
    unsupported_set: set[str] = set()
    if hasattr(hass, "async_add_executor_job"):
        try:
            hint_res = await hass.async_add_executor_job(_read_integration_const_hints, domain)
            if isinstance(hint_res, tuple) and len(hint_res) == 2:
                ha_rec_model, unsupported_set = hint_res
        except Exception as hint_err:
            _LOGGER.debug("Could not read const hints for %s: %s", domain, hint_err)
    rt = getattr(ce, "runtime_data", None)

    models: list[dict[str, Any]] = []
    source = "none"
    source_label = "No live catalog"
    key_is_free_only = False

    # Strategy 1: Google Generative AI via runtime_data.aio.models.list
    if domain == "google_generative_ai_conversation":
        aio_models = getattr(getattr(rt, "aio", None), "models", None)
        list_fn = getattr(aio_models, "list", None)
        if callable(list_fn):
            try:
                models = await _collect_async_or_sync_models(list_fn)
                if models:
                    source = "runtime_api"
                    source_label = "Google GenAI Live API"
            except (TimeoutError, asyncio.TimeoutError):
                _LOGGER.debug("Timed out listing Google GenAI models for %s", entry_id)
            except Exception as err:
                _LOGGER.debug("Google GenAI live model list failed for %s: %s", entry_id, err)

    # Strategy 2: OpenRouter via runtime_data.get_models() or public catalog
    elif domain == "open_router":
        get_models_fn = getattr(rt, "get_models", None)
        if callable(get_models_fn):
            try:
                models = await _collect_async_or_sync_models(get_models_fn)
                if models:
                    source = "runtime_api"
                    source_label = "OpenRouter Live API"
            except (TimeoutError, asyncio.TimeoutError):
                _LOGGER.debug("Timed out listing OpenRouter models via runtime_data")
            except Exception as err:
                _LOGGER.debug("OpenRouter runtime_data.get_models failed: %s", err)
        if not models:
            models = await _fetch_openrouter_public_models(hass)
            if models:
                source = "public_catalog"
                source_label = "OpenRouter Live Catalog"
        ce_data = getattr(ce, "data", None)
        api_key = str(ce_data.get("api_key") or "").strip() if isinstance(ce_data, Mapping) else ""
        if api_key:
            key_info = await _fetch_openrouter_key_info(hass, entry_id, api_key)
            key_is_free_only = bool(key_info.get("is_free_only"))

    # Strategy 3: Ollama local installed models
    elif domain == "ollama":
        if local_llm_manager is not None:
            cached = list(getattr(local_llm_manager, "_cached_models", None) or [])
            if cached:
                models = [
                    _normalize_model(str(m), is_free=True, tier=_infer_tier(str(m), is_free=False))
                    for m in cached
                    if _is_chat_capable_model(str(m))
                ]
                if models:
                    source = "ollama_local"
                    source_label = "Installed Ollama Models"
        if not models:
            ce_data = getattr(ce, "data", None)
            ollama_url = str(ce_data.get("url") or "") if isinstance(ce_data, Mapping) else ""
            if ollama_url:
                models = await _fetch_ollama_tags(hass, ollama_url)
                if models:
                    source = "ollama_local"
                    source_label = "Installed Ollama Models"

    # Strategy 4: Generic OpenAI / Anthropic / Groq / OpenAI-compatible runtime_data.models.list
    else:
        models_obj = getattr(rt, "models", None)
        list_fn = getattr(models_obj, "list", None)
        if callable(list_fn):
            try:
                models = await _collect_async_or_sync_models(list_fn)
                if models:
                    source = "runtime_api"
                    source_label = f"{title} Live API"
            except (TimeoutError, asyncio.TimeoutError):
                _LOGGER.debug("Timed out listing models for %s (%s)", domain, entry_id)
            except Exception as err:
                _LOGGER.debug("Live model list failed for %s (%s): %s", domain, entry_id, err)

    # Filter integration-reported unsupported models
    if unsupported_set and models:
        models = [m for m in models if m["id"].lower() not in unsupported_set]

    # Merge peer subentry models and HA const hint when live API returned nothing (or to preserve visibility)
    seen_ids = {m["id"].lower() for m in models}
    if not models:
        for pm in peer_models:
            if pm["id"].lower() not in seen_ids and pm["id"].lower() not in unsupported_set:
                models.append(pm)
                seen_ids.add(pm["id"].lower())
        if ha_rec_model and ha_rec_model.lower() not in seen_ids and ha_rec_model.lower() not in unsupported_set:
            models.append(_normalize_model(ha_rec_model))
            seen_ids.add(ha_rec_model.lower())
        if models and source == "none":
            if peer_models:
                source = "peer_subentries"
                source_label = "Configured Subentries"
            elif ha_rec_model:
                source = "ha_default"
                source_label = "HA Integration Default"
    else:
        for pm in peer_models:
            if pm["id"].lower() not in seen_ids and pm["id"].lower() not in unsupported_set:
                models.append(pm)
                seen_ids.add(pm["id"].lower())

    result = {
        "domain": domain,
        "entry_id": entry_id,
        "title": title,
        "current_model": cur_model,
        "models": models,
        "peer_models": [m["id"] for m in peer_models],
        "ha_recommended_model": ha_rec_model,
        "unsupported_models": sorted(unsupported_set),
        "key_is_free_only": key_is_free_only,
        "source": source,
        "source_label": source_label,
        "discovered_at": time.time(),
    }
    _DISCOVERY_CACHE[cache_key] = (now, result)
    return result


async def _fetch_openrouter_key_info(
    hass: HomeAssistant,
    entry_id: str,
    api_key: str,
) -> dict[str, Any]:
    """Query OpenRouter /api/v1/key to detect free-tier or spend-exhausted API keys (never logs key)."""
    default_info: dict[str, Any] = {"is_free_only": False, "checked": False}
    clean_key = str(api_key or "").strip()
    if not clean_key or async_get_clientsession is None or aiohttp is None:
        return default_info
    cache_key = entry_id or "open_router"
    now = time.monotonic()
    if cache_key in _KEY_INFO_CACHE:
        cached_ts, cached_val = _KEY_INFO_CACHE[cache_key]
        if (now - cached_ts) < DEFAULT_CACHE_TTL_SECONDS:
            return cached_val
    try:
        session = async_get_clientsession(hass)
        timeout = aiohttp.ClientTimeout(total=_PROBE_TIMEOUT_SECONDS)
        headers = {"Authorization": f"Bearer {clean_key}"}
        async with session.get(_OPENROUTER_KEY_URL, headers=headers, timeout=timeout) as resp:
            if resp.status != 200:
                return default_info
            payload = await resp.json()
    except (TimeoutError, asyncio.TimeoutError):
        return default_info
    except Exception:
        return default_info

    data = payload.get("data") if isinstance(payload, Mapping) else {}
    if not isinstance(data, Mapping):
        return default_info
    is_free_tier = bool(data.get("is_free_tier"))
    limit_val = data.get("limit")
    remaining_val = data.get("limit_remaining")
    is_free_only = is_free_tier
    try:
        if limit_val is not None and float(limit_val) <= 0:
            is_free_only = True
    except (TypeError, ValueError):
        pass
    try:
        if remaining_val is not None and float(remaining_val) <= 0:
            is_free_only = True
    except (TypeError, ValueError):
        pass
    info = {
        "is_free_only": is_free_only,
        "is_free_tier": is_free_tier,
        "checked": True,
    }
    _KEY_INFO_CACHE[cache_key] = (now, info)
    return info


async def async_probe_model_candidate(
    hass: HomeAssistant,
    ce: Any,
    model_id: str,
) -> dict[str, Any] | None:
    """Run a tiny live completion probe for one candidate model.

    Returns None if no probeable client/API key exists for this entry.
    Otherwise returns {"ok": bool, "status": int|str, "latency_ms": float, "free_only_hint": bool}.
    """
    clean_model = str(model_id or "").strip()
    if ce is None or not clean_model:
        return None
    domain = str(getattr(ce, "domain", "") or "").lower()
    entry_id = str(getattr(ce, "entry_id", "") or domain)
    cache_key = (entry_id, clean_model.lower())
    now = time.monotonic()
    if cache_key in _PROBE_CACHE:
        cached_ts, cached_val = _PROBE_CACHE[cache_key]
        if (now - cached_ts) < DEFAULT_CACHE_TTL_SECONDS:
            return cached_val

    t0 = time.perf_counter()
    res: dict[str, Any] | None = None

    # OpenRouter direct chat completion probe (requires entry data.api_key + aiohttp session)
    if domain == "open_router":
        ce_data = getattr(ce, "data", None)
        api_key = str(ce_data.get("api_key") or "").strip() if isinstance(ce_data, Mapping) else ""
        if not api_key or async_get_clientsession is None or aiohttp is None:
            return None
        try:
            session = async_get_clientsession(hass)
            timeout = aiohttp.ClientTimeout(total=_PROBE_TIMEOUT_SECONDS)
            headers = {
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            }
            body = {
                "model": clean_model,
                "messages": [{"role": "user", "content": "OK"}],
                "max_tokens": 1,
            }
            async with session.post(_OPENROUTER_CHAT_URL, json=body, headers=headers, timeout=timeout) as resp:
                lat_ms = round((time.perf_counter() - t0) * 1000.0, 1)
                if resp.status == 200:
                    res = {"ok": True, "status": 200, "latency_ms": lat_ms, "free_only_hint": False}
                elif resp.status in (402, 403):
                    res = {"ok": False, "status": resp.status, "latency_ms": lat_ms, "free_only_hint": True}
                else:
                    res = {"ok": False, "status": resp.status, "latency_ms": lat_ms, "free_only_hint": False}
        except (TimeoutError, asyncio.TimeoutError):
            res = {"ok": False, "status": "timeout", "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1), "free_only_hint": False}
        except Exception:
            res = {"ok": False, "status": "error", "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1), "free_only_hint": False}

    # Google Generative AI runtime client probe
    elif domain == "google_generative_ai_conversation":
        rt = getattr(ce, "runtime_data", None)
        gen_fn = getattr(getattr(getattr(rt, "aio", None), "models", None), "generate_content", None)
        if not callable(gen_fn):
            return None
        try:
            out = gen_fn(model=clean_model, contents="OK")
            if inspect.isawaitable(out):
                await asyncio.wait_for(out, timeout=_PROBE_TIMEOUT_SECONDS)
            res = {"ok": True, "status": 200, "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1), "free_only_hint": False}
        except (TimeoutError, asyncio.TimeoutError):
            res = {"ok": False, "status": "timeout", "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1), "free_only_hint": False}
        except Exception:
            res = {"ok": False, "status": "error", "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1), "free_only_hint": False}

    # Generic OpenAI / Anthropic / Groq / compatible runtime client probe
    else:
        rt = getattr(ce, "runtime_data", None)
        chat_create = getattr(getattr(getattr(rt, "chat", None), "completions", None), "create", None)
        msg_create = getattr(getattr(rt, "messages", None), "create", None)
        probe_fn = chat_create if callable(chat_create) else (msg_create if callable(msg_create) else None)
        if probe_fn is None:
            return None
        try:
            out = probe_fn(
                model=clean_model,
                messages=[{"role": "user", "content": "OK"}],
                max_tokens=1,
            )
            if inspect.isawaitable(out):
                await asyncio.wait_for(out, timeout=_PROBE_TIMEOUT_SECONDS)
            res = {"ok": True, "status": 200, "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1), "free_only_hint": False}
        except (TimeoutError, asyncio.TimeoutError):
            res = {"ok": False, "status": "timeout", "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1), "free_only_hint": False}
        except Exception:
            res = {"ok": False, "status": "error", "latency_ms": round((time.perf_counter() - t0) * 1000.0, 1), "free_only_hint": False}

    if res is not None:
        _PROBE_CACHE[cache_key] = (now, res)
    return res


async def async_rank_and_verify_models_for_agent(
    hass: HomeAssistant,
    ce: Any,
    discovered_models: list[dict[str, Any] | str] | None,
    *,
    key_is_free_only: bool = False,
    **rank_kwargs: Any,
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], str, str, bool]:
    """Rank models and verify top candidates live against the configured provider API key."""
    dom_low = str(rank_kwargs.get("domain") or getattr(ce, "domain", "") or "").lower()
    cur_model = str(rank_kwargs.get("current_model") or "").strip()
    effective_free_only = bool(rank_kwargs.get("protect_free_tier")) or bool(key_is_free_only)

    rk = dict(rank_kwargs)
    rk["protect_free_tier"] = effective_free_only
    best, alts, advice, src_label = rank_models_for_agent(discovered_models, **rk)
    if best is None:
        return None, [], advice, src_label, False

    def _build_pool(first: dict[str, Any] | None, rest: list[dict[str, Any]]) -> list[dict[str, Any]]:
        pool: list[dict[str, Any]] = []
        seen: set[str] = set()
        for item in ([first] if first else []) + list(rest or []):
            if not item or not isinstance(item, Mapping):
                continue
            mid_l = str(item.get("id") or "").strip().lower()
            if mid_l and mid_l not in seen:
                seen.add(mid_l)
                pool.append(dict(item))
        return pool

    def _free_fallback_advice(verified_id: str, reason_note: str = "") -> str:
        note = f" ({reason_note})" if reason_note else ""
        if any(cur_model.lower().endswith(s) for s in _NON_CHAT_SUFFIXES):
            return (
                f"`{cur_model}` is a batch/non-interactive endpoint{note}. "
                f"Switch to `{verified_id}`, which was verified live on your API key."
            )
        return (
            f"Your OpenRouter key is currently free-tier / spend-limited{note}. "
            f"Switch to `{verified_id}`, which was verified live and responds reliably on your key."
        )

    candidates = _build_pool(best, alts)[:4]
    failed_ids: set[str] = set()
    probed_any = False
    hit_free_only = False

    for cand in candidates:
        probe = await async_probe_model_candidate(hass, ce, cand["id"])
        if probe is None:
            # Entry is not live-probeable (e.g. missing runtime client/key or unit test stub)
            return best, alts, advice, src_label, False
        probed_any = True
        if probe.get("ok"):
            verified_best = dict(cand)
            verified_best["verified"] = True
            verified_best["verified_latency_ms"] = probe.get("latency_ms")
            remaining_alts = [
                a for a in alts
                if a["id"].lower() != verified_best["id"].lower() and a["id"].lower() not in failed_ids
            ]
            if effective_free_only and dom_low == "open_router":
                final_advice = _free_fallback_advice(verified_best["id"])
            elif any(cur_model.lower().endswith(s) for s in _NON_CHAT_SUFFIXES):
                final_advice = (
                    f"`{cur_model}` is a batch/non-interactive endpoint. "
                    f"Switch to `{verified_best['id']}` (verified live against your API key)."
                )
            else:
                final_advice = (
                    f"Switch to `{verified_best['id']}` — verified live against your API key "
                    f"(ranked from {src_label})."
                )
            return verified_best, remaining_alts, final_advice, src_label, True
        failed_ids.add(cand["id"].lower())
        if probe.get("free_only_hint") and dom_low == "open_router":
            hit_free_only = True
            break

    # If OpenRouter returned 402/403 (free-tier or spend limit exhausted), re-rank strictly over free models and verify
    if dom_low == "open_router" and (hit_free_only or effective_free_only):
        free_rk = dict(rank_kwargs)
        free_rk["protect_free_tier"] = True
        f_best, f_alts, _f_adv, f_src = rank_models_for_agent(discovered_models, **free_rk)
        free_pool = _build_pool(f_best, f_alts)[:3]
        if all(c["id"].lower() != "openrouter/free" for c in free_pool):
            free_pool.append(_normalize_model("openrouter/free", is_free=True, tier="free"))
        for cand in free_pool:
            if cand["id"].lower() in failed_ids:
                continue
            probe = await async_probe_model_candidate(hass, ce, cand["id"])
            if probe is None:
                continue
            probed_any = True
            if probe.get("ok"):
                verified_best = dict(cand)
                verified_best["verified"] = True
                verified_best["verified_latency_ms"] = probe.get("latency_ms")
                remaining_free = [
                    a for a in free_pool
                    if a["id"].lower() != verified_best["id"].lower() and a["id"].lower() not in failed_ids
                ]
                reason = "paid models returned HTTP 402/403 key limit" if hit_free_only else ""
                return (
                    verified_best,
                    remaining_free,
                    _free_fallback_advice(verified_best["id"], reason),
                    f_src or src_label,
                    True,
                )
            failed_ids.add(cand["id"].lower())

    if probed_any:
        return (
            None,
            [],
            (
                "Live verification could not find a working model for this API key right now. "
                "Check your provider billing/key spend limit or try again after refreshing models."
            ),
            src_label,
            False,
        )
    return best, alts, advice, src_label, False


def rank_models_for_agent(
    discovered_models: list[dict[str, Any] | str] | None,
    *,
    domain: str = "",
    agent_name: str = "",
    current_model: str = "",
    protect_free_tier: bool = False,
    last_error: str = "",
    avg_latency: float = 0.0,
    deprecated_models: set[str] | None = None,
    peer_working_models: list[str] | None = None,
    ha_recommended_model: str | None = None,
    source_label: str = "",
) -> tuple[dict[str, Any] | None, list[dict[str, Any]], str, str]:
    """Rank live discovered models and return (best, alternatives, advice, source_label)."""
    dom_low = str(domain or "").lower()
    mod_low = str(current_model or "").strip().lower()
    err_low = str(last_error or "").lower()
    dep_low = {str(m).strip().lower() for m in (deprecated_models or set()) if str(m).strip()}
    peer_low = {str(m).strip().lower() for m in (peer_working_models or []) if str(m).strip()}
    ha_rec_low = str(ha_recommended_model or "").strip().lower()
    eff_source_label = source_label or "Live Model Discovery"

    # Special case: Groq free-tier hard payload/TPM caps
    if (dom_low == "groq" or "groq" in str(agent_name or "").lower()) and (
        protect_free_tier or "413" in err_low or "429" in err_low
    ):
        return (
            None,
            [],
            (
                "Groq's Free Tier enforces strict TPM / payload limits (causing HTTP 413/429 rejections) "
                "and is not recommended for Otis. Open Settings → Devices & Services → Groq and "
                "disable/remove it from the Assist rotation (or upgrade to a Paid tier and uncheck 'Protect free tier')."
            ),
            eff_source_label,
        )

    # Normalize incoming candidates (dicts or bare model ID strings)
    candidates: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    # Include explicit error-suggested model ID if present (e.g. "use models/...")
    suggested_match = re.search(r"use\s+(models/[a-z0-9._-]+)", err_low)
    if suggested_match:
        sm_id = suggested_match.group(1)
        if sm_id.lower() not in dep_low and sm_id.lower() != mod_low:
            candidates.append(_normalize_model(sm_id))
            seen_ids.add(sm_id.lower())

    for raw in list(discovered_models or []):
        norm = _extract_model_from_item(raw)
        if not norm:
            continue
        mid_l = norm["id"].lower()
        if mid_l in seen_ids or mid_l in dep_low or mid_l == mod_low:
            continue
        seen_ids.add(mid_l)
        candidates.append(norm)

    # Also allow peer_working_models / ha_recommended_model if caller supplied them outside discovered_models
    for extra in list(peer_working_models or []) + ([ha_recommended_model] if ha_recommended_model else []):
        if not extra:
            continue
        ex_id = str(extra).strip()
        ex_low = ex_id.lower()
        if ex_low in seen_ids or ex_low in dep_low or ex_low == mod_low or not _is_chat_capable_model(ex_id):
            continue
        seen_ids.add(ex_low)
        candidates.append(_normalize_model(ex_id))

    if not candidates:
        return (
            None,
            [],
            (
                "No alternative chat models were reported by this provider yet. "
                "Open Settings → Devices & Services to review the configured model and API quota."
            ),
            eff_source_label,
        )

    # Prefer paid concrete models over free/router entries when upgrading off a free or failing agent
    needs_speed = (
        avg_latency >= 15.0
        or any(k in err_low for k in ("429", "503", "quota", "resource_exhausted", "timeout", "timed out", "overloaded"))
    )
    is_invalid_endpoint = any(mod_low.endswith(suffix) for suffix in _NON_CHAT_SUFFIXES)
    is_openrouter_free = (
        dom_low == "open_router"
        and (mod_low in ("openrouter/free", "") or ":free" in mod_low)
    )

    paid_candidates = [c for c in candidates if not c["is_free"]]
    free_tool_candidates = [
        c for c in candidates
        if c["is_free"] and c["id"].lower() != "openrouter/free" and c.get("supports_tools", True)
    ]
    if dom_low == "open_router" and protect_free_tier and free_tool_candidates:
        pool = free_tool_candidates
    elif paid_candidates and (dom_low == "open_router" or is_openrouter_free or needs_speed or mod_low in ("openrouter/free", "")):
        pool = paid_candidates
    else:
        pool = candidates

    def _score(model: dict[str, Any]) -> tuple[float, tuple[float, ...], str]:
        mid_l = model["id"].lower()
        score = 0.0
        if mid_l in peer_low:
            score += 35.0
        if ha_rec_low and mid_l == ha_rec_low:
            score += 30.0
        if suggested_match and mid_l == suggested_match.group(1).lower():
            score += 40.0
        if model.get("supports_tools", True):
            score += 18.0
        if not model["is_free"]:
            score += 20.0
        else:
            score -= 25.0
        if _has_model_token(mid_l, _UNSTABLE_TOKENS):
            score -= 18.0

        tier = model.get("tier", "balanced")
        if needs_speed:
            score += {"fast": 28.0, "balanced": 14.0, "reasoning": -5.0, "free": -20.0, "legacy": -30.0}.get(tier, 0.0)
        else:
            score += {"balanced": 24.0, "fast": 18.0, "reasoning": 10.0, "free": -20.0, "legacy": -30.0}.get(tier, 0.0)

        price = model.get("prompt_price_per_m")
        if price is not None:
            if 0.05 <= price <= 3.5:
                score += 16.0
            elif 0.0 < price < 0.05:
                score += 12.0
            elif price > 10.0:
                score -= 12.0
            elif price == 0.0:
                score -= 20.0

        ctx = model.get("context_length")
        if ctx is not None:
            if ctx >= 128_000:
                score += 8.0
            elif ctx >= 64_000:
                score += 5.0
            elif ctx < 16_000:
                score -= 8.0

        return (score, _extract_version_tuple(model["id"]), model["id"])

    ranked = sorted(pool, key=_score, reverse=True)
    best = ranked[0]
    alternatives = ranked[1:5]

    quota_hint = (
        " Enable Pay-As-You-Go billing in Google AI Studio if hitting 429/quota limits."
        if dom_low == "google_generative_ai_conversation"
        and any(k in err_low for k in ("429", "quota", "resource_exhausted", "timeout"))
        else ""
    )

    if is_invalid_endpoint:
        advice = (
            f"`{current_model}` is a batch/non-interactive endpoint that cannot be used for Home Assistant chat completions. "
            f"Switch to `{best['id']}` (or `openrouter/free` if on the OpenRouter free tier)."
        )
    elif is_openrouter_free:
        advice = (
            f"`{current_model or 'openrouter/free'}` routes through congested community queues. "
            f"If you have OpenRouter credits, switch the OpenRouter Conversation subentry to `{best['id']}` for reliable, fast tool execution — or stay on `openrouter/free` if using the free tier."
        )
    elif needs_speed:
        advice = (
            f"Switch to `{best['id']}` for lower latency and stronger rate-limit availability "
            f"(ranked from {eff_source_label}).{quota_hint}"
        )
    else:
        advice = (
            f"Switch to `{best['id']}` for better reliability and Home Assistant tool calling "
            f"(ranked from {eff_source_label}).{quota_hint}"
        )

    return best, alternatives, advice, eff_source_label


def recommend_cloud_agent_optimization(
    domain: str,
    agent_name: str,
    current_model: str,
    protect_free_tier: bool,
    last_error: str,
    avg_latency: float,
    deprecated_models: set[str] | None = None,
    peer_working_models: list[str] | None = None,
    available_models: list[dict[str, Any] | str] | None = None,
    ha_recommended_model: str | None = None,
    source_label: str = "",
) -> tuple[str, str]:
    """Compatibility helper returning (recommended_model_id, actionable_advice)."""
    best, _alts, advice, _src = rank_models_for_agent(
        available_models,
        domain=domain,
        agent_name=agent_name,
        current_model=current_model,
        protect_free_tier=protect_free_tier,
        last_error=last_error,
        avg_latency=avg_latency,
        deprecated_models=deprecated_models,
        peer_working_models=peer_working_models,
        ha_recommended_model=ha_recommended_model,
        source_label=source_label,
    )
    return (best["id"] if best else ""), advice


def _is_conversation_config_entry(ce: Any) -> bool:
    """Return True if a ConfigEntry looks like a configurable external/local LLM conversation provider."""
    dom = str(getattr(ce, "domain", "") or "").lower()
    if not dom or dom in ("otis_ai", "homeassistant", "conversation"):
        return False
    if dom in _CONVERSATION_DOMAIN_HINTS:
        return True
    subentries = getattr(ce, "subentries", None)
    sub_vals: list[Any] = []
    if isinstance(subentries, Mapping):
        sub_vals = list(subentries.values())
    elif isinstance(subentries, (list, tuple)):
        sub_vals = list(subentries)
    for sub in sub_vals:
        st = str(
            getattr(sub, "subentry_type", "")
            or (sub.get("subentry_type") if isinstance(sub, Mapping) else "")
        ).lower()
        if st in ("conversation", "ai_task_data", "text_generation"):
            return True
    return False


async def async_discover_all_conversation_agents(
    hass: HomeAssistant,
    *,
    local_llm_manager: Any = None,
    force_refresh: bool = False,
) -> dict[str, dict[str, Any]]:
    """Discover live model options across all configured HA conversation integrations."""
    results: dict[str, dict[str, Any]] = {}
    config_entries = getattr(hass, "config_entries", None)
    if config_entries is None or not hasattr(config_entries, "async_entries"):
        return results
    for ce in list(config_entries.async_entries() or []):
        if not _is_conversation_config_entry(ce):
            continue
        entry_id = str(getattr(ce, "entry_id", "") or "")
        if not entry_id:
            continue
        try:
            disc = await async_discover_models_for_entry(
                hass,
                ce,
                local_llm_manager=local_llm_manager,
                force_refresh=force_refresh,
            )
            best, alts, _advice, src_label = rank_models_for_agent(
                disc.get("models"),
                domain=disc.get("domain", ""),
                agent_name=disc.get("title", ""),
                current_model=disc.get("current_model", ""),
                peer_working_models=disc.get("peer_models"),
                ha_recommended_model=disc.get("ha_recommended_model"),
                source_label=disc.get("source_label", ""),
            )
            results[entry_id] = {
                "entry_id": entry_id,
                "domain": disc.get("domain", ""),
                "title": disc.get("title", ""),
                "current_model": disc.get("current_model", ""),
                "source": disc.get("source", "none"),
                "source_label": src_label,
                "model_count": len(disc.get("models") or []),
                "recommended_model": best,
                "alternatives": alts,
                "discovered_at": disc.get("discovered_at"),
            }
        except Exception as err:
            _LOGGER.debug("Conversation agent discovery skipped for %s: %s", entry_id, err)
    return results
