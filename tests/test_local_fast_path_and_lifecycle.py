"""Unit tests for v0.4.5 Local Fast-Path Resolver & Non-Blocking Task Lifecycles."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

from custom_components.otis_ai import OtisAIConversationAgent, async_unload_entry
from custom_components.otis_ai.const import DOMAIN
from custom_components.otis_ai.local_fast_path import resolve_local_fast_path
from custom_components.otis_ai.macro_manager import MacroManager
from custom_components.otis_ai.vision_manager import VisionPresenceManager


def _build_mock_home():
    hass = MagicMock()
    hass.config.version = "2026.11.2"
    hass.data = {DOMAIN: {}}

    states = [
        SimpleNamespace(entity_id="light.great_room_chandelier", state="on", attributes={"friendly_name": "Great Room Chandelier"}),
        SimpleNamespace(entity_id="light.great_room_sconces", state="off", attributes={"friendly_name": "Great Room Sconces"}),
        SimpleNamespace(entity_id="light.great_room_tablet_screen", state="on", attributes={"friendly_name": "Great Room Tablet Screen"}),
        SimpleNamespace(entity_id="light.study_desk", state="on", attributes={"friendly_name": "Study Desk Lamp"}),
        SimpleNamespace(entity_id="lock.front_door", state="locked", attributes={"friendly_name": "Front Door Deadbolt"}),
        SimpleNamespace(entity_id="lock.back_patio", state="unlocked", attributes={"friendly_name": "Back Patio Lock"}),
        SimpleNamespace(entity_id="binary_sensor.garage_bay_door", state="off", attributes={"friendly_name": "Garage Bay Door", "device_class": "garage_door"}),
        SimpleNamespace(entity_id="binary_sensor.foyer_door", state="on", attributes={"friendly_name": "Foyer Entry Door", "device_class": "door"}),
        SimpleNamespace(entity_id="climate.great_room", state="cool", attributes={"friendly_name": "Great Room Thermostat", "current_temperature": 71, "temperature": 70}),
        SimpleNamespace(entity_id="sensor.great_room_humidity", state="46", attributes={"friendly_name": "Great Room Humidity", "device_class": "humidity", "unit_of_measurement": "%"}),
        SimpleNamespace(entity_id="sensor.front_lock_battery", state="14", attributes={"friendly_name": "Front Lock Battery", "device_class": "battery", "unit_of_measurement": "%"}),
        SimpleNamespace(entity_id="sensor.patio_sensor_temp", state="unavailable", attributes={"friendly_name": "Patio Temp Sensor", "device_class": "temperature"}),
        SimpleNamespace(entity_id="person.alex", state="home", attributes={"friendly_name": "Alex"}),
        SimpleNamespace(entity_id="person.sam", state="not_home", attributes={"friendly_name": "Sam"}),
        SimpleNamespace(entity_id="weather.home", state="sunny", attributes={"friendly_name": "Home Weather", "temperature": 68, "temperature_unit": "°F", "humidity": 52}),
        SimpleNamespace(entity_id="sun.sun", state="above_horizon", attributes={"next_rising": "2026-12-01T12:10:00+00:00", "next_setting": "2026-11-30T22:15:00+00:00"}),
        SimpleNamespace(entity_id="media_player.great_room_sonos", state="playing", attributes={"friendly_name": "Great Room Sonos", "media_title": "Jazz Lounge"}),
    ]
    hass.states.async_all = MagicMock(return_value=states)
    hass.states.get = MagicMock(side_effect=lambda eid: next((s for s in states if s.entity_id == eid), None))
    hass.states.async_entity_ids = MagicMock(return_value=[s.entity_id for s in states])

    cap_map = {
        "areas": {
            "great_room": {
                "name": "Great Room",
                "entities": [
                    "light.great_room_chandelier",
                    "light.great_room_sconces",
                    "light.great_room_tablet_screen",
                    "climate.great_room",
                    "sensor.great_room_humidity",
                    "media_player.great_room_sonos",
                ],
            },
            "study": {"name": "Study", "entities": ["light.study_desk"]},
        },
        "entities": [
            {
                "entity_id": s.entity_id,
                "domain": s.entity_id.split(".", 1)[0],
                "state": s.state,
                "name": s.attributes.get("friendly_name", s.entity_id),
                "area_id": "great_room" if "great_room" in s.entity_id else ("study" if "study" in s.entity_id else None),
                "attributes": s.attributes,
            }
            for s in states
        ],
        "integrations": [{"domain": "otis_ai"}, {"domain": "zwave_js"}, {"domain": "sonos"}],
        "climate_topology": {"area_to_thermostat": {"great_room": "climate.great_room"}},
    }
    return hass, cap_map


def test_local_fast_path_counts_states_and_telemetry():
    """Verify local_fast_path answers room/home counts, state filters, climate, weather, sun, and presence without LLM."""
    hass, cap_map = _build_mock_home()
    great_room_match = [("great_room", "Great Room", cap_map["areas"]["great_room"])]

    # 1. Room light count (exact test case from user testing!)
    res_lights = resolve_local_fast_path(hass, "How many lights do I have in the Great Room?", cap_map, great_room_match, [])
    assert res_lights is not None
    assert "**3** lights in **Great Room**" in res_lights[0]
    assert "**2** room lighting fixture(s)" in res_lights[0]
    assert "**1** device screen/status LED(s)" in res_lights[0]

    # 2. Which lights are on
    res_on = resolve_local_fast_path(hass, "Which lights are on?", cap_map, [], [])
    assert res_on is not None
    assert "light.great_room_chandelier" in res_on[0]
    assert "light.study_desk" in res_on[0]

    # 3. Lock status check
    res_locks = resolve_local_fast_path(hass, "Are all doors locked?", cap_map, [], [])
    assert res_locks is not None
    assert "not locked" in res_locks[0]
    assert "lock.back_patio" in res_locks[0]

    # 4. Open door check
    res_doors = resolve_local_fast_path(hass, "Are any doors or windows open?", cap_map, [], [])
    assert res_doors is not None
    assert "binary_sensor.foyer_door" in res_doors[0]

    # 5. Room temperature & humidity
    res_temp = resolve_local_fast_path(hass, "What is the temperature in the Great Room?", cap_map, great_room_match, [])
    assert res_temp is not None
    assert "71" in res_temp[0]
    assert "climate.great_room" in res_temp[0]

    # 6. Low battery audit
    res_batt = resolve_local_fast_path(hass, "Are any batteries low?", cap_map, [], [])
    assert res_batt is not None
    assert "sensor.front_lock_battery" in res_batt[0]

    # 7. Unavailable entities check
    res_unavail = resolve_local_fast_path(hass, "Which sensors are unavailable?", cap_map, [], [])
    assert res_unavail is not None
    assert "sensor.patio_sensor_temp" in res_unavail[0]

    # 8. Household presence, weather, sunset, playing media, HA version
    assert "Alex" in resolve_local_fast_path(hass, "Who is home?", cap_map, [], [])[0]
    assert "68°F" in resolve_local_fast_path(hass, "What is the weather outside?", cap_map, [], [])[0]
    assert "Next Sunset" in resolve_local_fast_path(hass, "What time is sunset tonight?", cap_map, [], [])[0]
    assert "Jazz Lounge" in resolve_local_fast_path(hass, "What is playing right now?", cap_map, [], [])[0]
    assert "2026.11.2" in resolve_local_fast_path(hass, "What version of Home Assistant am I running?", cap_map, [], [])[0]

    # 9. Must NEVER hijack automation authoring or control commands
    assert resolve_local_fast_path(hass, "Create an automation to turn on Great Room lights", cap_map, great_room_match, [], is_create_auto_intent=True) is None
    assert resolve_local_fast_path(hass, "Turn off the Great Room lights", cap_map, great_room_match, []) is None


def test_conversation_agent_uses_local_fast_path_without_cloud_converse():
    """Verify OtisAIConversationAgent answers 'How many lights do I have in the Great Room?' locally with zero cloud calls."""
    hass, cap_map = _build_mock_home()
    entry = MagicMock(entry_id="test_e", data={}, options={})
    engine = MagicMock()
    engine.async_build_capability_map = AsyncMock(return_value=cap_map)

    agent = OtisAIConversationAgent(hass, entry, engine, MagicMock())
    agent.copilot_engine = None
    agent._create_response = MagicMock(side_effect=lambda ui, sp: sp)

    ui = SimpleNamespace(
        text="How many lights do I have in the Great Room?",
        conversation_id="conv_local_count",
        context=SimpleNamespace(user_id=None),
        language="en",
    )
    speech = asyncio.run(agent.async_process(ui))
    assert "**3** lights in **Great Room**" in speech
    assert hass.data[DOMAIN]["sessions"]["conv_local_count"]["last_resolved_agent"] == "Otis Local Telemetry"


def test_preconditioning_respects_rules_and_unload_stops_all_managers():
    """Verify MacroManager skips pre-conditioning when disabled in Rules and async_unload_entry stops all listeners/tasks."""
    hass = MagicMock()
    rules_mgr = MagicMock()
    rules_mgr.get_rules.return_value = {"predictive_preconditioning_enabled": False}

    mm = MacroManager(hass, rules_manager=rules_mgr)
    res = asyncio.run(
        mm.async_process_spatial_migration(
            {"intent": "movie_night", "target_area": "theater", "preconditioning_state": "armed"}
        )
    )
    assert res is None
    assert mm._watchdog_task is None

    # Direct vision dispatch marks listeners to skip duplicate state_changed execution
    am = MagicMock()
    vm = VisionPresenceManager(hass, macro_manager=mm, audio_manager=am)
    assert mm._direct_vision_dispatch is True
    assert am._direct_vision_dispatch is True

    # Verify async_unload_entry invokes stop hooks across all managers
    vm.stop_presence_tracking = MagicMock()
    mm.stop = MagicMock()
    am.stop_listeners = MagicMock()
    unsub_sc = MagicMock()
    entry = MagicMock(entry_id="entry_cleanup")
    hass.data = {
        DOMAIN: {
            "entry_cleanup": {
                "vision_manager": vm,
                "macro_manager": mm,
                "audio_manager": am,
                "service_call_unsub": unsub_sc,
            }
        }
    }
    hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
    asyncio.run(async_unload_entry(hass, entry))
    vm.stop_presence_tracking.assert_called_once()
    mm.stop.assert_called_once()
    am.stop_listeners.assert_called_once()
    unsub_sc.assert_called_once()
