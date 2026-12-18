"""Unit tests for HACS compliance review hardening (websession, unload, OptionsFlow, RBAC)."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


@pytest.mark.asyncio
async def test_github_client_uses_ha_shared_clientsession():
    """Verify github_client uses async_get_clientsession(hass) and does not close HA's shared session."""
    from custom_components.otis_ai import github_client

    mock_resp = AsyncMock()
    mock_resp.status = 200
    mock_resp.json = AsyncMock(return_value={"device_code": "dc_123", "user_code": "ABCD-1234"})

    post_cm = MagicMock()
    post_cm.__aenter__ = AsyncMock(return_value=mock_resp)
    post_cm.__aexit__ = AsyncMock(return_value=False)

    shared_session = MagicMock()
    shared_session.post = MagicMock(return_value=post_cm)
    shared_session.close = AsyncMock()

    fake_hass = SimpleNamespace()
    with patch.object(github_client, "async_get_clientsession", return_value=shared_session) as mock_get_sess:
        res = await github_client.request_device_code("client_test", hass=fake_hass)

    assert res == {"device_code": "dc_123", "user_code": "ABCD-1234"}
    mock_get_sess.assert_called_once_with(fake_hass)
    shared_session.close.assert_not_awaited()


@pytest.mark.asyncio
async def test_async_unload_entry_removes_all_registered_services_despite_shared_domain_keys():
    """Verify async_unload_entry removes all tracked services even when shared keys exist in hass.data[DOMAIN]."""
    from custom_components.otis_ai import async_unload_entry
    from custom_components.otis_ai.const import DOMAIN

    removed: list[tuple[str, str]] = []
    fake_hass = SimpleNamespace(
        data={
            DOMAIN: {
                "entry_1": {
                    "agent": object(),
                    "service_call_unsub": MagicMock(),
                    "vision_manager": SimpleNamespace(stop_presence_tracking=MagicMock()),
                },
                "copilot_engine": object(),
                "sessions": {},
                "registered_services": {"chat", "notify", "restyle_dashboard"},
            }
        },
        config_entries=SimpleNamespace(
            async_unload_platforms=AsyncMock(return_value=True),
        ),
        services=SimpleNamespace(
            async_services=lambda: {DOMAIN: {"chat": {}, "notify": {}, "restyle_dashboard": {}, "extra_svc": {}}},
            has_service=lambda dom, srv: dom == DOMAIN,
            async_remove=lambda dom, srv: removed.append((dom, srv)),
        ),
    )
    entry = SimpleNamespace(entry_id="entry_1")

    ok = await async_unload_entry(fake_hass, entry)
    assert ok is True
    assert "entry_1" not in fake_hass.data[DOMAIN]
    assert "copilot_engine" not in fake_hass.data[DOMAIN]
    assert set(removed) == {
        (DOMAIN, "chat"),
        (DOMAIN, "notify"),
        (DOMAIN, "restyle_dashboard"),
        (DOMAIN, "extra_svc"),
    }


@pytest.mark.asyncio
async def test_async_unload_entry_aborts_when_platform_unload_fails():
    """Verify async_unload_entry returns False and preserves entry state if platform unload fails."""
    from custom_components.otis_ai import async_unload_entry
    from custom_components.otis_ai.const import DOMAIN

    fake_hass = SimpleNamespace(
        data={
            DOMAIN: {
                "entry_1": {"agent": object()},
                "registered_services": {"notify"},
            }
        },
        config_entries=SimpleNamespace(
            async_unload_platforms=AsyncMock(return_value=False),
        ),
        services=SimpleNamespace(
            has_service=lambda dom, srv: True,
            async_remove=MagicMock(),
        ),
    )
    entry = SimpleNamespace(entry_id="entry_1")

    ok = await async_unload_entry(fake_hass, entry)
    assert ok is False
    assert "entry_1" in fake_hass.data[DOMAIN]
    fake_hass.services.async_remove.assert_not_called()


@pytest.mark.asyncio
async def test_options_flow_validates_ssrf_url_and_scrubs_legacy_cloud_api_key():
    """Verify OptionsFlow blocks SSRF/invalid Local LLM URLs, exposes local_vision_model, and scrubs legacy raw cloud API keys."""
    from custom_components.otis_ai.config_flow import OtisAIOptionsFlowHandler
    from custom_components.otis_ai.const import (
        CONF_GEMINI_API_KEY,
        CONF_LOCAL_LLM_URL,
        CONF_LOCAL_VISION_MODEL,
    )

    entry = SimpleNamespace(
        entry_id="e1",
        data={CONF_GEMINI_API_KEY: "AIzaSy_LEGACY_KEY"},
        options={CONF_GEMINI_API_KEY: "AIzaSy_LEGACY_KEY"},
    )
    flow = OtisAIOptionsFlowHandler(entry)
    flow.hass = SimpleNamespace(data={})

    # 1. Form must expose local_vision_model and never prompt for duplicate raw cloud Gemini API keys
    with patch("custom_components.otis_ai.config_flow.vol.Optional", wraps=lambda k, **kw: MagicMock()) as mock_opt:
        form_res = await flow.async_step_init(None)
    assert form_res["type"] == "form"
    gemini_calls = [c for c in mock_opt.call_args_list if c.args and c.args[0] == CONF_GEMINI_API_KEY]
    assert len(gemini_calls) == 0
    vision_calls = [c for c in mock_opt.call_args_list if c.args and c.args[0] == CONF_LOCAL_VISION_MODEL]
    assert len(vision_calls) == 1
    assert "AIzaSy_LEGACY_KEY" not in repr(mock_opt.call_args_list)

    # 2. Submitting an SSRF metadata URL must return invalid_url error
    bad_res = await flow.async_step_init({
        CONF_LOCAL_LLM_URL: "http://169.254.169.254/latest/meta-data",
    })
    assert bad_res["type"] == "form"
    assert bad_res["errors"] == {CONF_LOCAL_LLM_URL: "invalid_url"}

    # 3. Submitting a valid URL scrubs any legacy raw cloud API key and saves local_vision_model
    good_res = await flow.async_step_init({
        CONF_LOCAL_LLM_URL: "http://192.168.1.50:11434",
        CONF_LOCAL_VISION_MODEL: "qwen2.5vl:3b",
    })
    assert good_res["type"] == "create_entry"
    assert CONF_GEMINI_API_KEY not in good_res["data"]
    assert good_res["data"][CONF_LOCAL_LLM_URL] == "http://192.168.1.50:11434"
    assert good_res["data"][CONF_LOCAL_VISION_MODEL] == "qwen2.5vl:3b"


@pytest.mark.asyncio
async def test_idle_media_cleanup_fails_closed_without_authenticated_user():
    """Verify async_cleanup_idle_media_players refuses unauthenticated callers when hass.auth is active."""
    from custom_components.otis_ai.local_fast_path import async_cleanup_idle_media_players

    states = [
        SimpleNamespace(
            entity_id="media_player.living_room_speaker",
            state="idle",
            attributes={"friendly_name": "Living Room Speaker", "supported_features": 256},
        )
    ]
    hass = MagicMock()
    hass.states.async_all = MagicMock(return_value=states)
    hass.services.async_call = AsyncMock()
    hass.auth = MagicMock()
    hass.auth.async_get_user = AsyncMock(return_value=None)

    speech, detail = await async_cleanup_idle_media_players(
        hass,
        "Turn off all idle media players",
        context=None,
        ha_user=None,
    )
    assert "Authentication is required" in speech
    assert "blocked" in detail
    hass.services.async_call.assert_not_awaited()


@pytest.mark.asyncio
async def test_broker_call_verified_service_blocks_nested_data_and_unauthenticated_bypasses():
    """Verify LocalSystemBroker.call_verified_service blocks unauthenticated, otis_ai, area-only, and nested entity_id bypasses."""
    from custom_components.otis_ai.local_system_broker import BrokerCaller, LocalSystemBroker

    hass = MagicMock()
    st_allowed = SimpleNamespace(entity_id="light.allowed", state="off", attributes={})
    st_secret = SimpleNamespace(entity_id="light.secret", state="off", attributes={})
    state_map = {"light.allowed": st_allowed, "light.secret": st_secret}
    hass.states.get = MagicMock(side_effect=lambda eid: state_map.get(eid))
    hass.services.async_call = AsyncMock()

    broker = LocalSystemBroker(hass)

    # 1. Unauthenticated caller (user_id=None, ha_user=None, is_admin=False)
    anon = BrokerCaller(user_id=None, is_admin=False, ha_user=None, context=None)
    res_anon = await broker.async_execute_broker_tool(
        "call_verified_service",
        {"domain": "light", "service": "turn_on", "entity_id": "light.allowed"},
        anon,
    )
    assert res_anon["success"] is False
    assert "Authenticated user context" in res_anon["error"]

    # 2. Non-admin user restricted solely to light.allowed with "control" policy
    restricted_user = MagicMock(is_admin=False, is_owner=False)
    restricted_user.permissions.check_entity.side_effect = (
        lambda eid, policy: eid == "light.allowed" and policy == "control"
    )
    non_admin = BrokerCaller(
        user_id="user_low",
        is_admin=False,
        ha_user=restricted_user,
        context=SimpleNamespace(user_id="user_low"),
    )

    # 2a. Nested data.entity_id targeting light.secret must be blocked
    res_nested = await broker.async_execute_broker_tool(
        "call_verified_service",
        {"domain": "light", "service": "turn_on", "data": {"entity_id": "light.secret"}},
        non_admin,
    )
    assert res_nested["success"] is False
    assert "Permission denied" in res_nested["error"]

    # 2b. Area-wide call without explicit entity_id must be blocked for non-admin
    res_area = await broker.async_execute_broker_tool(
        "call_verified_service",
        {"domain": "light", "service": "turn_off", "data": {"area_id": "study"}},
        non_admin,
    )
    assert res_area["success"] is False
    assert "Admin privileges or an explicit permitted entity_id" in res_area["error"]

    # 2c. Calling otis_ai services must be blocked completely from broker tool execution
    res_otis = await broker.async_execute_broker_tool(
        "call_verified_service",
        {"domain": "otis_ai", "service": "regenerate_dashboards"},
        non_admin,
    )
    assert res_otis["success"] is False
    assert "not permitted" in res_otis["error"]

    hass.services.async_call.assert_not_awaited()


@pytest.mark.asyncio
async def test_conversation_fast_paths_enforce_camera_teaching_and_direct_control_rbac():
    """Verify camera audit, pure teaching, lock confirmation, and area direct control enforce RBAC."""
    from custom_components.otis_ai import OtisAIConversationAgent

    hass = MagicMock()
    hass.data = {"otis_ai": {}}
    hass.states.async_all = MagicMock(return_value=[])
    hass.services.async_call = AsyncMock()
    hass.bus.async_fire = MagicMock()
    hass.auth = MagicMock()

    restricted_user = SimpleNamespace(
        id="u_restricted",
        is_admin=False,
        is_owner=False,
        permissions=SimpleNamespace(
            check_entity=lambda eid, policy: eid == "light.study_desk" and policy == "control"
        ),
    )
    hass.auth.async_get_user = AsyncMock(return_value=restricted_user)

    entry = MagicMock()
    entry.entry_id = "test_entry"
    entry.options = {"ai_agent_id": "conversation.test_ai"}
    entry.data = {}

    engine = MagicMock()
    engine.async_build_capability_map = AsyncMock(return_value={
        "areas": {"study": {"name": "Study"}},
        "entities": [
            {"entity_id": "light.study_desk", "domain": "light", "name": "Study Desk", "area_id": "study", "state": "off"},
            {"entity_id": "light.study_secret", "domain": "light", "name": "Study Secret", "area_id": "study", "state": "off"},
        ],
        "orphaned_entities": [],
        "integrations": [],
        "proactive_suggestions": [],
    })

    agent = OtisAIConversationAgent(hass, entry, engine, MagicMock())
    agent._create_response = lambda _ui, txt: SimpleNamespace(
        response=SimpleNamespace(speech={"plain": {"speech": txt}})
    )
    agent.copilot_engine = MagicMock()
    agent.copilot_engine.async_load = AsyncMock()
    agent.copilot_engine.async_capture_user_correction = AsyncMock(return_value=[{"fact": "x"}])
    agent.vision_manager = MagicMock()
    agent.vision_manager.async_get_cameras = AsyncMock(
        return_value=[{"entity_id": "camera.front_door", "name": "Front Door", "is_doorbell": True}]
    )
    agent.vision_manager.async_analyze_camera = AsyncMock()
    agent.rules_manager = MagicMock()
    agent.rules_manager.get_rules = MagicMock(return_value={"require_lock_confirmation": True})

    ctx = SimpleNamespace(user_id="u_restricted")

    # 1. Camera audit blocked when user lacks read permission on camera.front_door
    agent._resolve_control_target = MagicMock(return_value=None)
    resp_cam = await agent.async_process(
        SimpleNamespace(text="check cameras", conversation_id="c1", context=ctx, language="en")
    )
    assert "do not have permission to inspect security cameras" in resp_cam.response.speech["plain"]["speech"]
    agent.vision_manager.async_analyze_camera.assert_not_awaited()

    # 2. Pure teaching blocked for non-admin
    resp_teach = await agent.async_process(
        SimpleNamespace(text="Remember: always turn off patio lights at 10pm", conversation_id="c2", context=ctx, language="en")
    )
    assert "Administrator privileges are required" in resp_teach.response.speech["plain"]["speech"]
    agent.copilot_engine.async_capture_user_correction.assert_not_awaited()

    # 3. Direct lock control blocked by require_lock_confirmation even for admin
    hass.auth.async_get_user = AsyncMock(return_value=SimpleNamespace(id="u_admin", is_admin=True))
    agent._resolve_control_target = MagicMock(
        return_value={"type": "entity", "entity_id": "lock.front_door", "domain": "lock", "action": "unlock", "name": "Front Door"}
    )
    resp_lock = await agent.async_process(
        SimpleNamespace(text="unlock front door", conversation_id="c3", context=SimpleNamespace(user_id="u_admin"), language="en")
    )
    assert "requires explicit confirmation" in resp_lock.response.speech["plain"]["speech"]
    hass.services.async_call.assert_not_awaited()

    # 4. Non-admin area control scopes entity_id strictly to permitted entities instead of raw area_id
    hass.auth.async_get_user = AsyncMock(return_value=restricted_user)
    agent._resolve_control_target = MagicMock(
        return_value={"type": "area", "area_id": "study", "area_name": "Study", "action": "turn_on"}
    )
    resp_area = await agent.async_process(
        SimpleNamespace(text="turn on the Study lights", conversation_id="c4", context=ctx, language="en")
    )
    assert "Study lights" in resp_area.response.speech["plain"]["speech"]
    hass.services.async_call.assert_awaited_once_with(
        "light",
        "turn_on",
        {"entity_id": ["light.study_desk"]},
        blocking=True,
        context=ctx,
    )


def test_room_canvas_never_attaches_control4_dsp_to_tv_cards():
    """Verify Control4 Matrix Amp DSP entities attach to the audio amp player and never to a TV."""
    from custom_components.otis_ai.room_canvas import build_unified_room_payload

    entities = [
        {
            "entity_id": "media_player.great_room_tv",
            "domain": "media_player",
            "name": "Great Room TV",
            "device_id": "dev_tv",
            "device_class": "tv",
            "platform": "webostv",
            "state": "on",
        },
        {
            "entity_id": "media_player.great_room_c4_amp",
            "domain": "media_player",
            "name": "Great Room Audio Zone",
            "device_id": "dev_c4_zone",
            "platform": "control4_amp",
            "state": "idle",
        },
        {
            "entity_id": "number.great_room_c4_amp_bass",
            "domain": "number",
            "name": "Great Room Bass",
            "device_id": "dev_c4_zone",
            "platform": "control4_amp",
            "state": "2",
        },
        {
            "entity_id": "select.great_room_control4_dsp_mode",
            "domain": "select",
            "name": "Great Room DSP Mode",
            "device_id": "dev_c4_other",
            "platform": "control4",
            "state": "Music",
        },
    ]

    room_data, _ = build_unified_room_payload("great_room", "Great Room", entities, {})
    media = room_data["media"]
    dsp_by_player = media["dsp_by_player"]

    assert "media_player.great_room_tv" not in dsp_by_player
    assert set(dsp_by_player.get("media_player.great_room_c4_amp") or []) == {
        "number.great_room_c4_amp_bass",
        "select.great_room_control4_dsp_mode",
    }


def test_dashboard_restyler_preserves_top_level_and_view_level_extra_config():
    """Verify restyle_dashboard_config preserves extra dashboard/view keys like wallpanel and kiosk_mode."""
    from custom_components.otis_ai.dashboard_restyler import restyle_dashboard_config

    hass = MagicMock()
    hass.services.async_services = MagicMock(return_value={"light": {"turn_on": {}}})
    hass.states.async_all = MagicMock(return_value=[])
    hass.states.get = MagicMock(
        return_value=SimpleNamespace(
            entity_id="light.kitchen_main",
            state="on",
            attributes={"friendly_name": "Kitchen Main"},
        )
    )

    source_cfg = {
        "title": "Wall Tablet",
        "wallpanel": {
            "enabled": True,
            "hide_toolbar": True,
            "hide_sidebar": True,
            "idle_time": 120,
        },
        "kiosk_mode": {"hide_header": True},
        "button_card_templates": {"custom_tile": {"color": "auto"}},
        "views": [
            {
                "title": "Kitchen",
                "path": "kitchen",
                "wallpanel": {"image_url": "media-source://media_source/local/screensaver"},
                "background": "center / cover no-repeat fixed url('/local/bg.jpg')",
                "visible": [{"user": "tablet_user_1"}],
                "cards": [{"type": "tile", "entity": "light.kitchen_main"}],
            }
        ],
    }

    restyled, report = restyle_dashboard_config(
        hass,
        source_cfg,
        source_url_path="wall-tablet",
        target_url_path="wall-tablet-otis",
    )

    assert report["views_converted"] == 1
    assert restyled["wallpanel"] == source_cfg["wallpanel"]
    assert restyled["kiosk_mode"] == {"hide_header": True}
    assert restyled["button_card_templates"] == {"custom_tile": {"color": "auto"}}
    v0 = restyled["views"][0]
    assert v0["wallpanel"] == {"image_url": "media-source://media_source/local/screensaver"}
    assert v0["background"] == "center / cover no-repeat fixed url('/local/bg.jpg')"
    assert v0["visible"] == [{"user": "tablet_user_1"}]
