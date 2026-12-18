"""Regression & codebase-wide compliance tests for HACS PR #13059 round (v0.6.2)."""
from __future__ import annotations

import ast
import asyncio
import bisect
import logging
import pathlib
import re
import sys
import types
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent
COMP_ROOT = REPO_ROOT / "custom_components" / "otis_ai"
FRONTEND_ROOT = COMP_ROOT / "frontend"


# ---------------------------------------------------------------------------
# 1. Secret Leakage & Debug Logging
# ---------------------------------------------------------------------------


def test_scrub_sensitive_rules_and_prompt_snippet():
    """Verify lock codes (str & int), PINs, and tokens are scrubbed in dicts and prompts."""
    from custom_components.otis_ai.rules_manager import (
        BehavioralRulesManager,
        scrub_sensitive_rules,
        scrub_sensitive_text,
    )

    raw = {
        "wizard_state": {
            "guestLockCode": "4411",
            "guestPinInt": 9876,
            "guestLockSlot": 9,
        },
        "apiKey": "sk-secret-value",
        "country_code": "US",
        "pinned": True,
    }
    scrubbed = scrub_sensitive_rules(raw)
    assert scrubbed["wizard_state"]["guestLockCode"] == "[REDACTED]"
    assert scrubbed["wizard_state"]["guestPinInt"] == "[REDACTED]"
    assert scrubbed["wizard_state"]["guestLockSlot"] == 9
    assert scrubbed["apiKey"] == "[REDACTED]"
    assert scrubbed["country_code"] == "US"
    assert scrubbed["pinned"] is True

    clean_text = scrub_sensitive_text("Use guest lock code: 4411 and Bearer abcdef1234567890")
    assert "4411" not in clean_text
    assert "abcdef1234567890" not in clean_text
    assert "[REDACTED]" in clean_text

    hass = MagicMock()
    rm = BehavioralRulesManager(hass)
    rm._rules["custom_instructions"] = "Temporary guest lock code: 4411"
    snippet = rm.get_system_prompt_snippet()
    assert "4411" not in snippet
    assert "[REDACTED]" in snippet


def test_get_capability_map_and_set_user_rules_scrub_secrets_and_no_raw_log(caplog, tmp_path):
    """Verify get_capability_map scrubs guestLockCode and set_user_rules never logs call.data."""
    from custom_components.otis_ai import async_setup_entry
    from custom_components.otis_ai.const import (
        DOMAIN,
        SERVICE_GET_CAPABILITY_MAP,
        SERVICE_SET_USER_RULES,
    )

    hass = MagicMock()
    hass.data = {}
    hass.states.async_all = MagicMock(return_value=[])
    hass.states.get = MagicMock(return_value=None)
    hass.bus.async_fire = MagicMock()
    hass.bus.async_listen = MagicMock(return_value=MagicMock())
    hass.bus.async_listen_once = MagicMock(return_value=MagicMock())
    hass.http = MagicMock()
    hass.http.async_register_static_paths = AsyncMock()
    hass.async_add_executor_job = AsyncMock(side_effect=lambda fn, *args: fn(*args))
    hass.config.path = lambda *parts: str(tmp_path.joinpath(*parts))
    hass.config.version = "2026.12.0"
    hass.config_entries = MagicMock()
    hass.config_entries.async_forward_entry_setups = AsyncMock()

    registered: dict[str, object] = {}

    def _capture_register(domain, name, handler, **_kwargs):
        registered[name] = handler

    hass.services.async_register = MagicMock(side_effect=_capture_register)
    hass.services.has_service = MagicMock(return_value=False)

    entry = MagicMock()
    entry.entry_id = "test_secret_entry"
    entry.data = {"api_token": "super-secret-entry-token"}
    entry.options = {}
    entry.add_update_listener = MagicMock(return_value=MagicMock())

    def _close_bg_coro(_hass, coro, _name):
        if asyncio.iscoroutine(coro):
            coro.close()

    with (
        patch("custom_components.otis_ai.async_register_frontend_paths", AsyncMock()),
        patch("custom_components.otis_ai.async_register_admin_service", side_effect=lambda _h, _d, n, fn, **_kw: registered.__setitem__(n, fn)),
        patch("custom_components.otis_ai._schedule_background_task", side_effect=_close_bg_coro),
    ):
        asyncio.run(async_setup_entry(hass, entry))

    rm = hass.data[DOMAIN][entry.entry_id]["rules_manager"]
    eng = hass.data[DOMAIN][entry.entry_id]["engine"]
    eng.async_build_capability_map = AsyncMock(return_value={"areas": {}, "entities": []})
    dm = hass.data[DOMAIN][entry.entry_id]["dashboard_manager"]
    dm.async_ensure_user_command_center_dashboard = AsyncMock()
    dm.async_ensure_admin_companion_dashboard = AsyncMock()

    set_handler = registered[SERVICE_SET_USER_RULES]
    get_cap_handler = registered[SERVICE_GET_CAPABILITY_MAP]

    secret_pin = "839217"
    with caplog.at_level(logging.DEBUG, logger="custom_components.otis_ai"):
        set_res = asyncio.run(
            set_handler(SimpleNamespace(data={"rules": {"wizard_state": {"guestLockCode": secret_pin}}}))
        )

    assert set_res["success"] is True
    assert set_res["rules"]["wizard_state"]["guestLockCode"] == "[REDACTED]"
    assert secret_pin not in caplog.text
    assert "super-secret-entry-token" not in caplog.text

    # Stored rule still has the real code for admin Guest Mode programming
    assert rm.get_rules()["wizard_state"]["guestLockCode"] == secret_pin

    # Non-admin get_capability_map MUST return scrubbed rules
    cap_res = asyncio.run(get_cap_handler(SimpleNamespace(data={})))
    assert cap_res["user_rules"]["wizard_state"]["guestLockCode"] == "[REDACTED]"


def test_codebase_wide_no_raw_call_data_or_entry_data_logging():
    """AST/regex audit (proved both ways) verifying zero raw call.data/entry.data debug logs."""
    def find_unsafe_log_lines(source: str) -> list[str]:
        hits = []
        for line in source.splitlines():
            if "_LOGGER." in line and ("call.data" in line or "entry.data" in line):
                if ".keys()" not in line and "scrub_sensitive_rules" not in line:
                    hits.append(line.strip())
        return hits

    # Prove scanner catches known-bad input
    assert len(find_unsafe_log_lines('_LOGGER.debug("Service triggered: %s", call.data)')) == 1
    assert len(find_unsafe_log_lines('_LOGGER.debug("Opts: %s", entry.data)')) == 1

    # Verify whole codebase has zero hits
    all_hits = []
    for py in sorted(COMP_ROOT.rglob("*.py")):
        for h in find_unsafe_log_lines(py.read_text()):
            all_hits.append(f"{py.name}: {h}")
    assert all_hits == [], f"Found raw call.data/entry.data logging: {all_hits}"


# ---------------------------------------------------------------------------
# 2. Context Forwarding & LLM Tool Allowlist Hardening
# ---------------------------------------------------------------------------


def test_otis_ai_removed_from_allowed_service_domains_and_tool_plan():
    """Verify otis_ai is removed from ALLOWED_SERVICE_DOMAINS and blocked in dotted/call_ha_service."""
    from custom_components.otis_ai.local_llm import ALLOWED_SERVICE_DOMAINS, LocalLLMManager

    assert "otis_ai" not in ALLOWED_SERVICE_DOMAINS

    hass = MagicMock()
    hass.data = {}
    hass.auth = None
    hass.services.async_call = AsyncMock()
    mgr = LocalLLMManager(hass)

    res_dotted = asyncio.run(
        mgr.async_execute_tool_plan([{"name": "otis_ai.set_user_rules", "parameters": {"rules": {}}}])
    )
    assert res_dotted[0]["success"] is False
    assert "allowlist" in res_dotted[0]["error"].lower()

    res_call = asyncio.run(
        mgr.async_execute_tool_plan(
            [{"name": "call_ha_service", "parameters": {"domain": "otis_ai", "service": "set_user_rules"}}]
        )
    )
    assert res_call[0]["success"] is False
    assert "allowlist" in res_call[0]["error"].lower()

    # Lock unlock via LLM tool plan must also be blocked by confirmation guardrail
    res_lock = asyncio.run(
        mgr.async_execute_tool_plan(
            [{"name": "lock.unlock", "parameters": {"entity_id": "lock.front_door"}}]
        )
    )
    assert res_lock[0]["success"] is False
    assert "confirmation" in res_lock[0]["error"].lower()
    hass.services.async_call.assert_not_awaited()


def test_local_llm_fallback_passes_user_context_and_blocks_contextless_when_auth_active():
    """Verify every async_chat_with_tools call in __init__.py passes context= and auth blocks context=None."""
    from custom_components.otis_ai.local_llm import LocalLLMManager

    # 1. Static AST audit across __init__.py (proved both ways)
    def find_missing_context_calls(source: str) -> list[int]:
        tree = ast.parse(source)
        missing = []
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "async_chat_with_tools"
            ):
                if not any(kw.arg == "context" for kw in node.keywords):
                    missing.append(node.lineno)
        return missing

    assert find_missing_context_calls("mgr.async_chat_with_tools(prompt='hi')") == [1]
    assert find_missing_context_calls("mgr.async_chat_with_tools(prompt='hi', context=ctx)") == []

    init_src = (COMP_ROOT / "__init__.py").read_text()
    assert find_missing_context_calls(init_src) == []

    # 2. Runtime: real auth active + context=None must refuse execution
    class FakeAuth:
        async def async_get_user(self, uid):
            return None

    hass = MagicMock()
    hass.auth = FakeAuth()
    hass.data = {}
    hass.services.async_call = AsyncMock()
    mgr = LocalLLMManager(hass)

    res = asyncio.run(
        mgr.async_execute_tool_plan(
            [{"name": "light.turn_on", "parameters": {"entity_id": "light.kitchen"}}],
            context=None,
        )
    )
    assert res[0]["success"] is False
    assert "context" in res[0]["error"].lower()
    hass.services.async_call.assert_not_awaited()


# ---------------------------------------------------------------------------
# 3. Assist Exposure Gating (async_should_expose) & Rollback Unlock Confirmation
# ---------------------------------------------------------------------------


def _install_fake_exposed_entities(monkeypatch, exposed_set: set[str]):
    """Install a fake homeassistant.components.homeassistant.exposed_entities module."""
    ha_comp_mod = types.ModuleType("homeassistant.components.homeassistant")
    ha_comp_mod.__path__ = []
    exposed_mod = types.ModuleType("homeassistant.components.homeassistant.exposed_entities")

    calls: list[tuple[str, str]] = []

    def async_should_expose(_hass, assistant: str, entity_id: str) -> bool:
        calls.append((assistant, entity_id))
        return entity_id in exposed_set

    exposed_mod.async_should_expose = async_should_expose
    monkeypatch.setitem(sys.modules, "homeassistant.components.homeassistant", ha_comp_mod)
    monkeypatch.setitem(sys.modules, "homeassistant.components.homeassistant.exposed_entities", exposed_mod)
    return calls


def test_direct_control_enforces_async_should_expose_entity_and_area(monkeypatch):
    """Verify Assist direct control refuses unexposed entities and filters area targets to exposed only."""
    from custom_components.otis_ai import OtisAIConversationAgent

    calls = _install_fake_exposed_entities(monkeypatch, {"light.study_exposed"})

    hass = MagicMock()
    hass.data = {"otis_ai": {}}
    hass.auth = None
    hass.states.async_all = MagicMock(return_value=[])
    hass.services.async_call = AsyncMock()
    hass.bus.async_fire = MagicMock()

    entry = MagicMock()
    entry.entry_id = "test_exp_entry"
    entry.options = {"ai_agent_id": "conversation.test_ai"}
    entry.data = {}

    engine = MagicMock()
    engine.async_build_capability_map = AsyncMock(
        return_value={
            "areas": {"study": {"name": "Study"}},
            "entities": [
                {"entity_id": "light.study_exposed", "domain": "light", "name": "Study Exposed", "area_id": "study", "state": "off"},
                {"entity_id": "light.study_hidden", "domain": "light", "name": "Study Hidden", "area_id": "study", "state": "off"},
            ],
            "orphaned_entities": [],
            "integrations": [],
            "proactive_suggestions": [],
        }
    )

    agent = OtisAIConversationAgent(hass, entry, engine, MagicMock())
    agent._create_response = lambda _ui, txt: SimpleNamespace(
        response=SimpleNamespace(speech={"plain": {"speech": txt}})
    )

    # 1. Single unexposed entity must be blocked
    agent._resolve_control_target = MagicMock(
        return_value={
            "type": "entity",
            "entity_id": "light.study_hidden",
            "domain": "light",
            "service_domain": "light",
            "service_name": "turn_on",
            "action": "turn_on",
            "name": "Study Hidden",
        }
    )
    ui_ent = SimpleNamespace(text="Turn on Study Hidden", conversation_id="conv_exp_1", context=None, language="en")
    with patch("custom_components.otis_ai.async_get_prioritized_agents", AsyncMock(return_value=["conversation.test_ai"])):
        resp_hidden = asyncio.run(agent.async_process(ui_ent))
    assert "not exposed to Assist" in resp_hidden.response.speech["plain"]["speech"]
    hass.services.async_call.assert_not_awaited()
    assert any(eid == "light.study_hidden" for _, eid in calls)

    # 2. Area control must target ONLY the exposed entity, never the hidden one or raw area_id
    agent._resolve_control_target = MagicMock(
        return_value={"type": "area", "area_id": "study", "area_name": "Study", "action": "turn_on"}
    )
    ui_area = SimpleNamespace(text="Turn on Study lights", conversation_id="conv_exp_2", context=None, language="en")
    with patch("custom_components.otis_ai.async_get_prioritized_agents", AsyncMock(return_value=["conversation.test_ai"])):
        asyncio.run(agent.async_process(ui_area))
    hass.services.async_call.assert_awaited_once_with(
        "light", "turn_on", {"entity_id": ["light.study_exposed"]}, blocking=True
    )


def test_rollback_requires_confirmation_before_unlocking_lock():
    """Verify rollback_macro and conversation 'undo changes' require confirmation before unlocking doors."""
    from custom_components.otis_ai import OtisAIConversationAgent
    from custom_components.otis_ai.macro_manager import MacroManager

    hass = MagicMock()
    hass.data = {"otis_ai": {}}
    hass.auth = None
    hass.services.async_call = AsyncMock()
    hass.bus.async_fire = MagicMock()

    # Prior state of front door lock was UNLOCKED before macro locked it
    lock_state = MagicMock()
    lock_state.state = "unlocked"
    lock_state.attributes = {"friendly_name": "Front Door Lock"}
    hass.states.get = MagicMock(side_effect=lambda eid: lock_state if eid == "lock.front_door" else None)

    mm = MacroManager(hass)
    exec_res = asyncio.run(
        mm.async_execute_macro(
            macro_name="Goodnight Lockdown",
            steps=[{"domain": "lock", "service": "lock", "target": {"entity_id": "lock.front_door"}}],
            confirmed=True,
        )
    )
    assert exec_res["success"] is True
    hass.services.async_call.reset_mock()

    # 1. Direct rollback without confirmed=True MUST NOT unlock
    rb_unconfirmed = asyncio.run(mm.async_rollback_macro())
    assert rb_unconfirmed["success"] is False
    assert rb_unconfirmed["requires_confirmation"] is True
    assert "lock.unlock" in rb_unconfirmed["sensitive_actions"][0]
    hass.services.async_call.assert_not_awaited()

    # 2. Conversation 'undo changes' asks for confirmation, then unlocks ONLY after 'yes'
    entry = MagicMock()
    entry.entry_id = "test_rb_entry"
    entry.options = {}
    entry.data = {}
    engine = MagicMock()
    engine.async_build_capability_map = AsyncMock(return_value={"areas": {}, "entities": []})

    agent = OtisAIConversationAgent(hass, entry, engine, MagicMock(), macro_manager=mm)
    agent._create_response = lambda _ui, txt: SimpleNamespace(
        response=SimpleNamespace(speech={"plain": {"speech": txt}})
    )

    ui1 = SimpleNamespace(text="undo changes", conversation_id="conv_rb_1", context=None, language="en")
    r1 = asyncio.run(agent.async_process(ui1))
    assert "Confirmation Required" in r1.response.speech["plain"]["speech"]
    hass.services.async_call.assert_not_awaited()

    ui2 = SimpleNamespace(text="yes", conversation_id="conv_rb_1", context=None, language="en")
    r2 = asyncio.run(agent.async_process(ui2))
    assert "Rolled Back Successfully" in r2.response.speech["plain"]["speech"]
    hass.services.async_call.assert_awaited_once_with(
        "lock", "unlock", {"entity_id": "lock.front_door"}, blocking=True
    )


# ---------------------------------------------------------------------------
# 4. Zero-Exclusion Frontend JS XSS Audit (Proved Both Ways)
# ---------------------------------------------------------------------------


def test_frontend_xss_recursive_audit_proved_both_ways():
    """Recursively scan nested JS template literals for unescaped state/config interpolations."""
    def find_unescaped_progress_or_config(src: str) -> list[tuple[int, str]]:
        hits = []
        n = len(src)
        line_starts = [0] + [i + 1 for i, c in enumerate(src) if c == "\n"]

        def off_to_line(pos: int) -> int:
            return bisect.bisect_right(line_starts, pos)

        def parse_code(i: int, stop_rbrace: bool = False) -> int:
            depth = 0
            while i < n:
                ch = src[i]
                if ch == "/" and i + 1 < n and src[i + 1] == "/":
                    nl = src.find("\n", i + 2)
                    i = n if nl == -1 else nl + 1
                elif ch == "/" and i + 1 < n and src[i + 1] == "*":
                    end = src.find("*/", i + 2)
                    i = n if end == -1 else end + 2
                elif ch in ("'", '"'):
                    q = ch
                    i += 1
                    while i < n:
                        if src[i] == "\\":
                            i += 2
                        elif src[i] == q:
                            i += 1
                            break
                        else:
                            i += 1
                elif ch == "`":
                    i = parse_tpl(i + 1)
                elif ch == "{":
                    depth += 1
                    i += 1
                elif ch == "}":
                    if stop_rbrace and depth == 0:
                        return i
                    depth = max(0, depth - 1)
                    i += 1
                else:
                    i += 1
            return i

        def parse_tpl(i: int) -> int:
            exprs = []
            parts = []
            seg = i
            while i < n:
                ch = src[i]
                if ch == "\\":
                    i += 2
                elif ch == "`":
                    parts.append(src[seg:i])
                    static = "".join(parts)
                    if "<" in static and ">" in static:
                        for es, ee in exprs:
                            expr = src[es:ee].strip()
                            if "`" in expr:
                                continue
                            if re.search(r"_uploadProgressText|_config\.max_suggestions|\bm\.sender\b", expr):
                                if not (
                                    expr.startswith("this._escapeHtml(")
                                    or re.fullmatch(r'm\.sender\s*===\s*"user"\s*\?\s*"user"\s*:\s*"otis"', expr)
                                    or re.search(r'^\s*m\.sender\s*===\s*"otis"[\s\S]*\?\s*this\._render[A-Za-z0-9_]+\([^)]*\)\s*:\s*""\s*$', expr)
                                ):
                                    hits.append((off_to_line(es), expr))
                    return i + 1
                elif ch == "$" and i + 1 < n and src[i + 1] == "{":
                    parts.append(src[seg:i])
                    es = i + 2
                    ee = parse_code(es, stop_rbrace=True)
                    exprs.append((es, ee))
                    i = ee + 1
                    seg = i
                else:
                    i += 1
            return i

        parse_code(0)
        return hits

    # Prove scanner catches known-bad nested ternary XSS
    known_bad = 'const x = `${cond ? `<div>${this._uploadProgressText || "Uploading"}</div>` : ""}`;'
    assert len(find_unescaped_progress_or_config(known_bad)) == 1

    # Verify all frontend JS files pass with 0 hits
    for js_file in sorted(FRONTEND_ROOT.glob("*.js")):
        assert find_unescaped_progress_or_config(js_file.read_text()) == [], f"XSS hit in {js_file.name}"

    # Also assert _escapeHtml wraps _uploadProgressText in card-modals.js
    modals_src = (FRONTEND_ROOT / "card-modals.js").read_text()
    assert 'this._escapeHtml(this._uploadProgressText || "Uploading videos")' in modals_src


# ---------------------------------------------------------------------------
# 5. Truthful System Status & Zero No-Op "Success" Claims
# ---------------------------------------------------------------------------


def test_system_status_does_not_fabricate_unchecked_sensors():
    """Verify HA Core status does not fabricate CPU/memory/WAN/SNMP status when unchecked."""
    from custom_components.otis_ai import OtisAIConversationAgent

    hass = MagicMock()
    hass.data = {"otis_ai": {}}
    hass.config.version = "2026.12.0"
    hass.states.async_all = MagicMock(return_value=[])
    hass.states.get = MagicMock(return_value=None)
    hass.bus.async_fire = MagicMock()

    entry = MagicMock()
    entry.entry_id = "test_stat_entry"
    entry.options = {}
    entry.data = {}

    engine = MagicMock()
    engine.async_build_capability_map = AsyncMock(return_value={"areas": {}, "entities": []})

    agent = OtisAIConversationAgent(hass, entry, engine, MagicMock())
    agent._create_response = lambda _ui, txt: SimpleNamespace(
        response=SimpleNamespace(speech={"plain": {"speech": txt}})
    )

    ui = SimpleNamespace(text="What is the current status of HA Core?", conversation_id="conv_st_1", context=None, language="en")
    resp = asyncio.run(agent.async_process(ui))
    speech = resp.response.speech["plain"]["speech"]

    assert "online and stable" not in speech.lower()
    assert "all systems are running normally" not in speech.lower()
    assert "no cpu, memory, wan, or snmp sensors found" in speech.lower()


def test_mesh_manager_no_fake_success_and_real_update_entity():
    """Verify mesh_manager never records fake zha.refresh or uncalled homeassistant.update_entity."""
    from custom_components.otis_ai.mesh_manager import MeshManager

    hass = MagicMock()
    hass.services.has_service = MagicMock(side_effect=lambda d, s: (d, s) == ("homeassistant", "update_entity"))
    hass.services.async_call = AsyncMock()
    hass.bus.async_fire = MagicMock()

    mm = MeshManager(hass)
    mm.async_audit_mesh_topology = AsyncMock()

    # No child entities -> must NOT claim success or append fake actions
    with patch("custom_components.otis_ai.mesh_manager.er.async_get", return_value=SimpleNamespace(entities={})):
        res_zha = asyncio.run(mm.async_heal_mesh_node("dev_123", protocol="zha"))
        assert res_zha["success"] is False
        assert res_zha["actions_taken"] == []
        hass.services.async_call.assert_not_awaited()

        res_thread = asyncio.run(mm.async_heal_mesh_node("dev_456", protocol="thread"))
        assert res_thread["success"] is False
        assert res_thread["actions_taken"] == []
        hass.services.async_call.assert_not_awaited()

    # With a real child entity -> MUST actually call homeassistant.update_entity
    fake_ent = SimpleNamespace(entity_id="sensor.zigbee_temp", device_id="dev_123", disabled_by=None)
    with patch("custom_components.otis_ai.mesh_manager.er.async_get", return_value=SimpleNamespace(entities={"k": fake_ent})):
        res_real = asyncio.run(mm.async_heal_mesh_node("dev_123", protocol="zha"))
    assert res_real["success"] is True
    hass.services.async_call.assert_awaited_once_with(
        "homeassistant", "update_entity", {"entity_id": ["sensor.zigbee_temp"]}, blocking=True
    )


def test_sentinel_manager_no_fake_dispatched_claims():
    """Verify sentinel_manager returns success=False when no real service is available to call."""
    from custom_components.otis_ai.sentinel_manager import SentinelManager

    hass = MagicMock()
    hass.services.has_service = MagicMock(return_value=False)
    hass.services.async_call = AsyncMock()

    sm = SentinelManager(hass)
    sm._anomalies["ble_1"] = {
        "remediation_action": "restart_ble_proxy",
        "remediation_payload": {"entity_id": "sensor.ble_proxy_1"},
    }
    sm._anomalies["mesh_1"] = {
        "remediation_action": "heal_mesh_node",
        "remediation_payload": {"entity_id": "sensor.mesh_1", "mesh_type": "Zigbee"},
    }
    sm._anomalies["bat_1"] = {
        "remediation_action": "notify_battery_replacement",
        "remediation_payload": {"entity_id": "sensor.door_bat", "battery_level": 5},
    }
    sm._anomalies["unk_1"] = {
        "remediation_action": "unknown_noop_action",
        "remediation_payload": {},
    }

    for aid in ("ble_1", "mesh_1", "bat_1", "unk_1"):
        res = asyncio.run(sm.async_remediate_anomaly(aid))
        assert res["success"] is False, f"{aid} should not claim success when no service ran"
        assert "dispatched" not in res["message"].lower()
        assert "no action taken" in res["message"].lower()

    hass.services.async_call.assert_not_awaited()
