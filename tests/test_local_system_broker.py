"""Unit tests for Otis AI Companion LocalSystemBroker (Phase 2A)."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from custom_components.otis_ai.local_system_broker import (
    BrokerCaller,
    LocalSystemBroker,
    extract_broker_calls,
    filter_negative_learned_instructions,
    is_cloud_access_refusal,
    make_ephemeral_conversation_id,
    strip_broker_calls,
    validate_prose_entity_references,
)


def _make_state(entity_id: str, state: str, attributes: dict | None = None):
    return SimpleNamespace(entity_id=entity_id, state=state, attributes=attributes or {})


def _make_mock_hass(states_list: list):
    hass = MagicMock()
    states_map = {s.entity_id: s for s in states_list}
    hass.states.async_all.return_value = states_list
    hass.states.get.side_effect = lambda eid: states_map.get(eid)
    hass.services.async_call = AsyncMock()
    return hass, states_map


def test_filter_negative_learned_instructions_removes_pink_elephants():
    raw = [
        "Entity 'light.great_room_lights' does not exist on this Home Assistant instance; always verify entity IDs.",
        "Remember that I prefer media_player.bravia_4k_gb_atv3 for the Great Room TV.",
        "Entity 'binary_sensor.study_person_occupancy' does not exist on this Home Assistant instance.",
        "Remember to always use mode: restart for occupancy automations.",
    ]
    cleaned = filter_negative_learned_instructions(raw)
    assert cleaned == [
        "Remember that I prefer media_player.bravia_4k_gb_atv3 for the Great Room TV.",
        "Remember to always use mode: restart for occupancy automations.",
    ]


def test_cloud_refusal_detection_and_ephemeral_id():
    assert is_cloud_access_refusal("I do not have access to your local Home Assistant system.")
    assert is_cloud_access_refusal("Sorry, there are no exposed entities available to me.")
    assert is_cloud_access_refusal("As an AI model, I cannot access your local logs or files.")
    assert not is_cloud_access_refusal("The Laundry Room dryer is currently drying at 65% progress.")
    cid1 = make_ephemeral_conversation_id()
    cid2 = make_ephemeral_conversation_id()
    assert cid1.startswith("otis_broker_")
    assert cid1 != cid2


def test_extract_and_strip_broker_calls():
    reply = (
        "Let me check the Laundry Room.\n"
        '<broker_call>{"tool": "get_area_snapshot", "args": {"area": "Laundry Room"}}</broker_call>'
    )
    calls = extract_broker_calls(reply)
    assert calls == [{"tool": "get_area_snapshot", "args": {"area": "Laundry Room"}}]
    assert strip_broker_calls(reply) == "Let me check the Laundry Room."


def test_validate_prose_entity_references_catches_hallucinations():
    valid_ids = {"light.great_room_ceiling", "sensor.laundry_room_dryer_progress"}
    res = validate_prose_entity_references(
        "Turn on light.great_room_lights and check sensor.laundry_room_dryer_progress (v0.4.5, settings.json).",
        valid_ids,
    )
    assert res["valid"] is False
    assert res["hallucinated_entities"] == ["light.great_room_lights"]
    assert res["verified_entities"] == ["sensor.laundry_room_dryer_progress"]


@pytest.mark.asyncio
async def test_fact_packet_includes_live_sensor_states_and_scrubs_secrets():
    states = [
        _make_state(
            "sensor.laundry_room_dryer_progress",
            "65",
            {
                "friendly_name": "Dryer Progress",
                "unit_of_measurement": "%",
                "access_token": "super-secret-token-123",
            },
        ),
        _make_state(
            "sensor.laundry_room_dryer_job_state",
            "drying",
            {"friendly_name": "Dryer Job State"},
        ),
        _make_state(
            "select.laundry_room_dryer",
            "run",
            {"friendly_name": "Dryer", "options": ["run", "pause", "stop"]},
        ),
    ]
    hass, _ = _make_mock_hass(states)
    area_reg = MagicMock()
    area_reg.async_list_areas.return_value = [SimpleNamespace(id="laundry_room", name="Laundry Room")]
    ent_reg = MagicMock()
    ent_reg.entities = {
        s.entity_id: SimpleNamespace(entity_id=s.entity_id, area_id="laundry_room", device_id=None)
        for s in states
    }
    dev_reg = MagicMock()
    dev_reg.devices = {}

    rag = MagicMock()
    rag.query.return_value = [{"text": "Samsung dryer is connected via SmartThings in Laundry Room."}]

    broker = LocalSystemBroker(hass, rag_manager=rag)
    caller = BrokerCaller(user_id="admin-1", is_admin=True, ha_user=MagicMock(is_admin=True))

    with (
        patch("custom_components.otis_ai.local_system_broker.ar.async_get", return_value=area_reg),
        patch("custom_components.otis_ai.local_system_broker.er.async_get", return_value=ent_reg),
        patch("custom_components.otis_ai.local_system_broker.dr.async_get", return_value=dev_reg),
    ):
        packet = await broker.async_build_fact_packet(
            "What is the status of the dryer in the Laundry Room?",
            caller,
            tier="local_small",
        )

    assert "sensor.laundry_room_dryer_progress" in packet.text
    assert "65 %" in packet.text
    assert "drying" in packet.text
    assert "SmartThings" in packet.text
    assert "super-secret-token-123" not in packet.text
    assert "Laundry Room" in packet.matched_areas


@pytest.mark.asyncio
async def test_broker_tools_enforce_rbac_existence_and_state_verification():
    states = [
        _make_state("light.study_lamp", "off", {"friendly_name": "Study Lamp"}),
        _make_state("lock.front_door", "locked", {"friendly_name": "Front Door"}),
    ]
    hass, states_map = _make_mock_hass(states)

    async def _fake_service_call(domain, service, data, blocking=True, context=None):
        eid = data.get("entity_id")
        if domain == "light" and service == "turn_on" and eid in states_map:
            states_map[eid] = _make_state(eid, "on", states_map[eid].attributes)

    hass.services.async_call.side_effect = _fake_service_call
    log_monitor = MagicMock()
    log_monitor.async_get_recent_errors = AsyncMock(return_value=["ERROR sample"])
    rules_mgr = MagicMock()
    rules_mgr.get_rules.return_value = {"require_lock_confirmation": True}

    broker = LocalSystemBroker(hass, log_monitor=log_monitor, rules_manager=rules_mgr)

    non_admin_user = MagicMock(is_admin=False, is_owner=False)
    non_admin_user.permissions.check_entity.side_effect = lambda eid, perm: eid == "light.study_lamp"
    non_admin = BrokerCaller(user_id="user-2", is_admin=False, ha_user=non_admin_user, context=MagicMock())
    admin = BrokerCaller(user_id="admin-1", is_admin=True, ha_user=MagicMock(is_admin=True), context=MagicMock())

    # 1. Non-admin cannot read logs
    log_res = await broker.async_execute_broker_tool("get_recent_logs", {"limit": 5}, non_admin)
    assert log_res["success"] is False

    # 2. Admin can read logs
    admin_log_res = await broker.async_execute_broker_tool("get_recent_logs", {"limit": 5}, admin)
    assert admin_log_res["success"] is True
    assert admin_log_res["count"] == 1

    # 3. Calling service on nonexistent entity fails cleanly (no blind success=True!)
    missing_res = await broker.async_execute_broker_tool(
        "call_verified_service",
        {"domain": "light", "service": "turn_on", "entity_id": "light.does_not_exist"},
        admin,
    )
    assert missing_res["success"] is False
    assert "does not exist" in missing_res["error"]

    # 4. Lock control respects require_lock_confirmation
    lock_res = await broker.async_execute_broker_tool(
        "call_verified_service",
        {"domain": "lock", "service": "unlock", "entity_id": "lock.front_door"},
        admin,
    )
    assert lock_res["success"] is False
    assert lock_res.get("requires_confirmation") is True

    # 5. Valid service call verifies before/after state and forwards context
    ok_res = await broker.async_execute_broker_tool(
        "call_verified_service",
        {"domain": "light", "service": "turn_on", "entity_id": "light.study_lamp"},
        non_admin,
    )
    assert ok_res["success"] is True
    assert ok_res["state_before"] == "off"
    assert ok_res["state_after"] == "on"
    assert ok_res["verified_changed"] is True
    assert hass.services.async_call.call_args.kwargs["context"] is non_admin.context


@pytest.mark.asyncio
async def test_rules_manager_filters_negative_entity_instructions():
    from custom_components.otis_ai.rules_manager import BehavioralRulesManager

    hass = MagicMock()
    rm = BehavioralRulesManager(hass)
    rm._loaded = True
    rm._store.async_save = AsyncMock()
    rm._rules["learned_instructions"] = [
        "Entity 'light.great_room_lights' does not exist on this Home Assistant instance.",
        "Remember to always use mode: restart for occupancy automations.",
    ]

    snippet = rm.get_system_prompt_snippet()
    assert "light.great_room_lights" not in snippet
    assert "mode: restart" in snippet

    updated = await rm.async_learn_from_interaction(
        "just checking",
        correction_notes=[
            "Entity 'binary_sensor.fake_motion' does not exist on this Home Assistant instance.",
            "Always prefer numeric_state triggers for thermostats.",
        ],
    )
    assert not any("binary_sensor.fake_motion" in x for x in updated)
    assert any("numeric_state" in x for x in updated)


@pytest.mark.asyncio
async def test_local_llm_rejects_nonexistent_entity_in_call_ha_service():
    from custom_components.otis_ai.local_llm import LocalLLMManager

    hass, _ = _make_mock_hass([_make_state("light.real_lamp", "off")])
    mgr = LocalLLMManager(hass)
    results = await mgr.async_execute_tool_plan(
        [
            {
                "name": "call_ha_service",
                "parameters": {
                    "domain": "light",
                    "service": "turn_on",
                    "service_data": {"entity_id": "light.hallucinated_lamp"},
                },
            }
        ]
    )
    assert len(results) == 1
    assert results[0]["success"] is False
    assert "does not exist" in results[0]["error"]
    hass.services.async_call.assert_not_awaited()


@pytest.mark.asyncio
async def test_copilot_engine_injects_broker_snapshot_into_both_prompts():
    from custom_components.otis_ai.copilot_engine import CopilotEngine
    from custom_components.otis_ai.local_system_broker import BROKER_TOOL_PROTOCOL_PROMPT

    engine = CopilotEngine(MagicMock())
    full_p, compact_p, _ = engine.build_prompts(
        ha_version="2026.12",
        user_text="How is the dryer?",
        rules_snippet="",
        history_snippet="",
        matched_yaml_context="",
        compact_matched_yaml_context="",
        rag_context="Samsung SmartThings Dryer in Laundry Room",
        maturity_summary="80/100",
        notable_integrations="smartthings",
        spatial_summary="",
        climate_summary="",
        vision_presence_summary="",
        media_summary="",
        security_summary="",
        energy_summary="",
        area_breakdown_summary="",
        entity_summary="",
        detailed_entities=[],
        existing_automations=[],
        existing_scripts=[],
        orphan_summary="",
        suggestions_summary="",
        backup_summary="",
        broker_snapshot="[LOCAL_SYSTEM_BROKER_SNAPSHOT]\n- sensor.laundry_room_dryer_progress: 65 %\n[/LOCAL_SYSTEM_BROKER_SNAPSHOT]",
        broker_protocol=BROKER_TOOL_PROTOCOL_PROMPT,
    )
    assert "sensor.laundry_room_dryer_progress: 65 %" in full_p
    assert "LOCAL SYSTEM BROKER ACCESS" in full_p
    assert "sensor.laundry_room_dryer_progress: 65 %" in compact_p
    assert "Samsung SmartThings Dryer" in compact_p


@pytest.mark.asyncio
async def test_multi_agent_orchestrator_uses_broker_grounding():
    from custom_components.otis_ai.agent_orchestrator import AGENT_EXECUTIVE, MultiAgentOrchestrator

    states = [
        _make_state(
            "sensor.laundry_room_dryer_progress",
            "80",
            {"friendly_name": "Dryer Progress", "unit_of_measurement": "%"},
        )
    ]
    hass, _ = _make_mock_hass(states)
    area_reg = MagicMock()
    area_reg.async_list_areas.return_value = [SimpleNamespace(id="laundry_room", name="Laundry Room")]
    ent_reg = MagicMock()
    ent_reg.entities = {
        "sensor.laundry_room_dryer_progress": SimpleNamespace(
            entity_id="sensor.laundry_room_dryer_progress", area_id="laundry_room", device_id=None
        )
    }
    dev_reg = MagicMock()
    dev_reg.devices = {}

    orchestrator = MultiAgentOrchestrator(hass)
    with (
        patch("custom_components.otis_ai.local_system_broker.ar.async_get", return_value=area_reg),
        patch("custom_components.otis_ai.local_system_broker.er.async_get", return_value=ent_reg),
        patch("custom_components.otis_ai.local_system_broker.dr.async_get", return_value=dev_reg),
    ):
        res = await orchestrator._async_invoke_specialist(
            AGENT_EXECUTIVE,
            "Check dryer progress in Laundry Room",
            "conv-1",
            None,
            10.0,
        )

    assert "80 %" in res["response"]
    assert "sensor.laundry_room_dryer_progress" in res["response"]


@pytest.mark.asyncio
async def test_local_llm_chat_with_tools_forwards_images_on_first_iteration():
    from custom_components.otis_ai.local_llm import LocalLLMManager

    hass, _ = _make_mock_hass([])
    mgr = LocalLLMManager(hass)
    mgr.async_generate = AsyncMock(
        return_value={"success": True, "response": "I see a Samsung dryer.", "tool_calls": [], "tokens_generated": 10}
    )

    res = await mgr.async_chat_with_tools(
        prompt="What is in this screenshot?",
        tools=[],
        max_iterations=1,
        images=["data:image/png;base64,iVBORw0KGgo="],
    )
    assert res["success"] is True
    assert mgr.async_generate.call_args.kwargs["images"] == ["data:image/png;base64,iVBORw0KGgo="]


