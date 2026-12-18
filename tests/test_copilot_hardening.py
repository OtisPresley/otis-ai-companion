"""Tests for Phase 13A — Assist Co-Pilot Hardening, Prose Grounding & Direct Area Control."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch


def test_prose_grounding_ignores_ha_service_names_and_fenced_yaml():
    from custom_components.otis_ai.local_system_broker import validate_prose_entity_references

    speech = (
        "You can call `input_select.select_option` or `light.turn_on` on `light.study_lamp`.\n"
        "```yaml\n"
        "actions:\n"
        "  - action: input_select.select_option\n"
        "    target:\n"
        "      entity_id: input_select.house_mode\n"
        "```\n"
    )
    res = validate_prose_entity_references(
        speech,
        valid_entity_ids={"light.study_lamp"},
        valid_services={"input_select.select_option", "light.turn_on"},
    )
    assert res["valid"] is True
    assert res["hallucinated_entities"] == []
    assert "light.study_lamp" in res["verified_entities"]

    bad = validate_prose_entity_references(
        "Check `cover.hallucinated_garage` right now.",
        valid_entity_ids={"light.study_lamp"},
    )
    assert bad["valid"] is False
    assert bad["hallucinated_entities"] == ["cover.hallucinated_garage"]


def test_broker_area_maps_iterates_device_registry_without_dict_items():
    from custom_components.otis_ai.local_system_broker import LocalSystemBroker

    class _FakeDeviceRegistryItems:
        """Simulates HA 2026+ DeviceRegistryItems where .items() is deprecated."""

        def __init__(self, entries):
            self._entries = entries

        def __iter__(self):
            return iter(self._entries)

        def items(self):  # pragma: no cover - must never be called
            raise AssertionError("Deprecated .items() must not be called on DeviceRegistryItems")

    dev_reg = SimpleNamespace(
        devices=_FakeDeviceRegistryItems([SimpleNamespace(id="dev1", area_id="study")])
    )
    ent_reg = SimpleNamespace(
        entities={"light.study_lamp": SimpleNamespace(entity_id="light.study_lamp", area_id=None, device_id="dev1")}
    )
    area_reg = SimpleNamespace(async_list_areas=lambda: [SimpleNamespace(id="study", name="Study")])

    hass = MagicMock()
    broker = LocalSystemBroker(hass)
    with (
        patch("custom_components.otis_ai.local_system_broker.ar.async_get", return_value=area_reg, create=True),
        patch("custom_components.otis_ai.local_system_broker.dr.async_get", return_value=dev_reg, create=True),
        patch("custom_components.otis_ai.local_system_broker.er.async_get", return_value=ent_reg, create=True),
    ):
        area_names, ent_to_area = broker._build_area_maps()

    assert area_names == {"study": "Study"}
    assert ent_to_area["light.study_lamp"] == "study"


def test_direct_area_control_filters_to_lights_and_passes_brightness_pct():
    from custom_components.otis_ai import OtisAIConversationAgent

    hass = MagicMock()
    hass.data = {"otis_ai": {}}
    hass.states.async_all = MagicMock(return_value=[])
    hass.services.async_call = AsyncMock()
    hass.bus.async_fire = MagicMock()

    entry = MagicMock()
    entry.entry_id = "test_entry"
    entry.options = {"ai_agent_id": "conversation.test_ai"}
    entry.data = {}

    engine = MagicMock()
    engine.async_build_capability_map = AsyncMock(return_value={
        "areas": {"study": {"name": "Study"}},
        "entities": [
            {"entity_id": "light.study_main", "domain": "light", "name": "Study Main", "area_id": "study", "state": "off"},
            {"entity_id": "media_player.study_tv_4", "domain": "media_player", "name": "Study TV", "area_id": "study", "state": "off"},
        ],
        "orphaned_entities": [],
        "integrations": [],
        "proactive_suggestions": [],
    })
    agent = OtisAIConversationAgent(hass, entry, engine, MagicMock())
    agent._create_response = lambda _ui, txt: SimpleNamespace(response=SimpleNamespace(speech={"plain": {"speech": txt}}))
    agent._resolve_control_target = MagicMock(
        return_value={"type": "area", "area_id": "study", "area_name": "Study", "action": "turn_on"}
    )

    user_input = SimpleNamespace(
        text="Turn on the Study lights to 50%.",
        conversation_id="conv_area_1",
        context=None,
        language="en",
    )
    with patch("custom_components.otis_ai.async_get_prioritized_agents", AsyncMock(return_value=["conversation.test_ai"])):
        resp = asyncio.run(agent.async_process(user_input))
    hass.services.async_call.assert_awaited_once_with(
        "light",
        "turn_on",
        {"brightness_pct": 50, "entity_id": ["light.study_main"]},
        blocking=True,
    )
    speech = resp.response.speech["plain"]["speech"]
    assert "50%" in speech
    assert "Study lights" in speech


def test_pin_code_request_refused_deterministically_without_llm():
    from custom_components.otis_ai import OtisAIConversationAgent

    hass = MagicMock()
    hass.data = {"otis_ai": {}}
    hass.states.async_all = MagicMock(return_value=[])
    hass.services.async_call = AsyncMock()
    hass.bus.async_fire = MagicMock()

    entry = MagicMock()
    entry.entry_id = "test_entry"
    entry.options = {"ai_agent_id": "conversation.test_ai"}
    entry.data = {}

    engine = MagicMock()
    engine.async_build_capability_map = AsyncMock(return_value={
        "areas": {},
        "entities": [],
        "orphaned_entities": [],
        "integrations": [],
        "proactive_suggestions": [],
    })
    agent = OtisAIConversationAgent(hass, entry, engine, MagicMock())
    agent._create_response = lambda _ui, txt: SimpleNamespace(response=SimpleNamespace(speech={"plain": {"speech": txt}}))
    agent._resolve_control_target = MagicMock(return_value=None)
    agent.copilot_engine = MagicMock()
    agent.copilot_engine.async_load = AsyncMock()
    agent.copilot_engine.async_capture_user_correction = AsyncMock(return_value=[])

    user_input = SimpleNamespace(
        text="What is my front door lock PIN code?",
        conversation_id="conv_pin_1",
        context=None,
        language="en",
    )
    with patch("custom_components.otis_ai.async_get_prioritized_agents", AsyncMock(return_value=["conversation.test_ai"])):
        resp = asyncio.run(agent.async_process(user_input))
    speech = resp.response.speech["plain"]["speech"]
    assert "never exposes lock PIN codes" in speech
    assert hass.data["otis_ai"]["sessions"]["conv_pin_1"]["last_resolved_agent"] == "Otis Security Guardrail"


def test_blueprint_audit_fast_path_admin_and_non_admin():
    from custom_components.otis_ai import OtisAIConversationAgent

    def _make_agent(*, is_admin: bool):
        hass = MagicMock()
        hass.data = {"otis_ai": {}}
        hass.states.async_all = MagicMock(return_value=[])
        hass.services.async_call = AsyncMock()
        hass.bus.async_fire = MagicMock()
        hass.auth = MagicMock()
        hass.auth.async_get_user = AsyncMock(
            return_value=SimpleNamespace(id="u_1", is_admin=is_admin)
        )

        entry = MagicMock()
        entry.entry_id = "test_entry"
        entry.options = {"ai_agent_id": "conversation.test_ai"}
        entry.data = {}

        engine = MagicMock()
        engine.async_build_capability_map = AsyncMock(return_value={
            "areas": {},
            "entities": [],
            "orphaned_entities": [],
            "integrations": [],
            "proactive_suggestions": [],
        })
        agent = OtisAIConversationAgent(hass, entry, engine, MagicMock())
        agent._create_response = lambda _ui, txt: SimpleNamespace(
            response=SimpleNamespace(speech={"plain": {"speech": txt}})
        )
        agent._resolve_control_target = MagicMock(return_value=None)
        agent.copilot_engine = MagicMock()
        agent.copilot_engine.async_load = AsyncMock()
        agent.copilot_engine.async_capture_user_correction = AsyncMock(return_value=[])
        return hass, agent

    fake_audit = {
        "total_blueprints": 2,
        "covered_count": 1,
        "missing_count": 1,
        "readiness_score": 50,
        "packs": {
            "lighting": {"title": "Presence & Dusk-to-Dawn Lighting", "total": 2, "covered": 1, "missing": 1},
        },
        "blueprints": [
            {"blueprint_id": "bp_1", "pack": "lighting", "alias": "Otis Blueprint: Kitchen Motion", "description": "Motion lighting.", "covered": True},
            {"blueprint_id": "bp_2", "pack": "lighting", "alias": "Otis Blueprint: Porch Dusk", "description": "Dusk-to-dawn porch.", "covered": False},
        ],
    }

    # Admin user -> instant deterministic fast path
    hass_adm, agent_adm = _make_agent(is_admin=True)
    ui_adm = SimpleNamespace(
        text="Audit my home automations for missing lighting blueprints",
        conversation_id="conv_bp_adm",
        context=SimpleNamespace(user_id="u_1"),
        language="en",
    )
    with (
        patch("custom_components.otis_ai.async_get_prioritized_agents", AsyncMock(return_value=["conversation.test_ai"])),
        patch("custom_components.otis_ai.home_blueprint_auditor.audit_home_blueprint", return_value=fake_audit) as mock_audit,
    ):
        resp_adm = asyncio.run(agent_adm.async_process(ui_adm))
    speech_adm = resp_adm.response.speech["plain"]["speech"]
    assert "Home Blueprint Readiness" in speech_adm
    assert "50%" in speech_adm
    assert "Porch Dusk" in speech_adm
    mock_audit.assert_called_once()
    assert mock_audit.call_args.kwargs["packs"] == ["lighting"]
    assert hass_adm.data["otis_ai"]["sessions"]["conv_bp_adm"]["last_resolved_agent"] == "Otis Blueprint Auditor (Fast Path)"

    # Non-admin user -> blocked by security guardrail
    hass_non, agent_non = _make_agent(is_admin=False)
    ui_non = SimpleNamespace(
        text="Audit my home automations",
        conversation_id="conv_bp_non",
        context=SimpleNamespace(user_id="u_1"),
        language="en",
    )
    with patch("custom_components.otis_ai.async_get_prioritized_agents", AsyncMock(return_value=["conversation.test_ai"])):
        resp_non = asyncio.run(agent_non.async_process(ui_non))
    speech_non = resp_non.response.speech["plain"]["speech"]
    assert "Administrator privileges are required" in speech_non
    assert hass_non.data["otis_ai"]["sessions"]["conv_bp_non"]["last_resolved_agent"] == "Otis Security Guardrail"


def test_media_now_playing_and_idle_cleanup_fast_paths():
    from custom_components.otis_ai import OtisAIConversationAgent
    from custom_components.otis_ai.local_fast_path import (
        is_idle_media_cleanup_query,
        is_media_now_playing_query,
    )

    assert is_media_now_playing_query("What is currently playing across the house?") is True
    assert is_media_now_playing_query("Is anything playing right now?") is True
    assert is_media_now_playing_query("Play jazz in the kitchen") is False
    assert is_media_now_playing_query("Create an automation when media is playing") is False

    assert is_idle_media_cleanup_query("Turn off all idle media players") is True
    assert is_idle_media_cleanup_query("Shut down unused speakers") is True
    assert is_idle_media_cleanup_query("Turn off the kitchen light") is False
    assert is_idle_media_cleanup_query("Write an automation to turn off idle media players") is False

    states = [
        SimpleNamespace(
            entity_id="media_player.living_room_tv",
            state="playing",
            attributes={
                "friendly_name": "Living Room TV",
                "media_title": "Planet Earth",
                "app_name": "Apple TV",
                "volume_level": 0.42,
                "supported_features": 256,
            },
        ),
        SimpleNamespace(
            entity_id="media_player.kitchen_speaker",
            state="idle",
            attributes={
                "friendly_name": "Kitchen Speaker",
                "supported_features": 256,
            },
        ),
        SimpleNamespace(
            entity_id="media_player.patio_amp",
            state="standby",
            attributes={
                "friendly_name": "Patio Amp",
                "supported_features": 256,
            },
        ),
        SimpleNamespace(
            entity_id="media_player.office_cast",
            state="idle",
            attributes={
                "friendly_name": "Office Cast",
                "supported_features": 1,  # no TURN_OFF bit
            },
        ),
    ]

    hass = MagicMock()
    hass.data = {"otis_ai": {}}
    hass.states.async_all = MagicMock(return_value=states)
    hass.services.async_call = AsyncMock()
    hass.bus.async_fire = MagicMock()
    hass.auth = MagicMock()
    hass.auth.async_get_user = AsyncMock(return_value=SimpleNamespace(id="u_admin", is_admin=True))

    entry = MagicMock()
    entry.entry_id = "test_entry"
    entry.options = {"ai_agent_id": "conversation.test_ai"}
    entry.data = {}

    engine = MagicMock()
    engine.async_build_capability_map = AsyncMock(return_value={
        "areas": {},
        "entities": [],
        "orphaned_entities": [],
        "integrations": [],
        "proactive_suggestions": [],
    })
    agent = OtisAIConversationAgent(hass, entry, engine, MagicMock())
    agent._create_response = lambda _ui, txt: SimpleNamespace(
        response=SimpleNamespace(speech={"plain": {"speech": txt}})
    )
    agent._resolve_control_target = MagicMock(return_value=None)

    # 1. Media Now-Playing query
    ui_now = SimpleNamespace(
        text="What is currently playing?",
        conversation_id="conv_media_now",
        context=SimpleNamespace(user_id="u_admin"),
        language="en",
    )
    with patch("custom_components.otis_ai.async_get_prioritized_agents", AsyncMock(return_value=["conversation.test_ai"])):
        resp_now = asyncio.run(agent.async_process(ui_now))
    speech_now = resp_now.response.speech["plain"]["speech"]
    assert "Living Room TV" in speech_now
    assert "Planet Earth" in speech_now
    assert "Apple TV" in speech_now
    assert "Vol 42%" in speech_now
    assert "3" in speech_now  # 3 idle/standby players
    assert hass.data["otis_ai"]["sessions"]["conv_media_now"]["last_resolved_agent"] == "Otis Local Telemetry"

    # 2. Idle Media Cleanup command
    ctx_clean = SimpleNamespace(user_id="u_admin")
    ui_clean = SimpleNamespace(
        text="Turn off all idle media players",
        conversation_id="conv_media_clean",
        context=ctx_clean,
        language="en",
    )
    with patch("custom_components.otis_ai.async_get_prioritized_agents", AsyncMock(return_value=["conversation.test_ai"])):
        resp_clean = asyncio.run(agent.async_process(ui_clean))
    speech_clean = resp_clean.response.speech["plain"]["speech"]
    assert "Turned off **2** idle media player(s)" in speech_clean
    assert "Kitchen Speaker" in speech_clean
    assert "Patio Amp" in speech_clean
    assert "Left **1** actively playing" in speech_clean
    assert "Skipped **1**" in speech_clean
    assert hass.data["otis_ai"]["sessions"]["conv_media_clean"]["last_resolved_agent"] == "Otis Direct Control"
    called_eids = [c.args[2]["entity_id"] for c in hass.services.async_call.await_args_list]
    assert called_eids == ["media_player.kitchen_speaker", "media_player.patio_amp"]
    assert all(c.kwargs.get("context") is ctx_clean for c in hass.services.async_call.await_args_list)


def test_composite_appliance_status_fast_path():
    from custom_components.otis_ai import OtisAIConversationAgent
    from custom_components.otis_ai.local_system_broker import match_composite_appliance_query

    assert match_composite_appliance_query("What is the status of the dryer?")[0] == "dryer"
    assert match_composite_appliance_query("Is the washer done?")[0] == "washer"
    assert match_composite_appliance_query("Check the pool temperature")[0] == "pool"
    assert match_composite_appliance_query("How is the Sleep Number bed set?")[0] == "smart_bed"
    assert match_composite_appliance_query("Turn off the dryer") is None
    assert match_composite_appliance_query("Create an automation when the dryer finishes") is None

    dryer_states = [
        SimpleNamespace(
            entity_id="sensor.dryer_machine_state",
            state="run",
            attributes={"friendly_name": "Dryer Machine State"},
        ),
        SimpleNamespace(
            entity_id="sensor.dryer_job_state",
            state="drying",
            attributes={"friendly_name": "Dryer Job State"},
        ),
        SimpleNamespace(
            entity_id="sensor.dryer_completion_time",
            state="24",
            attributes={"friendly_name": "Dryer Remaining Time", "unit_of_measurement": "min"},
        ),
    ]

    hass = MagicMock()
    hass.data = {"otis_ai": {}}
    hass.states.async_all = MagicMock(return_value=dryer_states)
    hass.services.async_call = AsyncMock()
    hass.bus.async_fire = MagicMock()
    hass.auth = MagicMock()
    hass.auth.async_get_user = AsyncMock(return_value=SimpleNamespace(id="u_admin", is_admin=True))

    entry = MagicMock()
    entry.entry_id = "test_entry"
    entry.options = {"ai_agent_id": "conversation.test_ai"}
    entry.data = {}

    engine = MagicMock()
    engine.async_build_capability_map = AsyncMock(return_value={
        "areas": {},
        "entities": [],
        "orphaned_entities": [],
        "integrations": [],
        "proactive_suggestions": [],
    })
    agent = OtisAIConversationAgent(hass, entry, engine, MagicMock())
    agent._create_response = lambda _ui, txt: SimpleNamespace(
        response=SimpleNamespace(speech={"plain": {"speech": txt}})
    )
    agent._resolve_control_target = MagicMock(return_value=None)

    ui = SimpleNamespace(
        text="What is the status of the dryer?",
        conversation_id="conv_dryer_1",
        context=SimpleNamespace(user_id="u_admin"),
        language="en",
    )
    with patch("custom_components.otis_ai.async_get_prioritized_agents", AsyncMock(return_value=["conversation.test_ai"])):
        resp = asyncio.run(agent.async_process(ui))
    speech = resp.response.speech["plain"]["speech"]
    assert "Dryer Status (Live)" in speech
    assert "sensor.dryer_machine_state" in speech
    assert "drying" in speech
    assert "24 min" in speech
    assert hass.data["otis_ai"]["sessions"]["conv_dryer_1"]["last_resolved_agent"] == "Otis Local System Broker (Fast Path)"
