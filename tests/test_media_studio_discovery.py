"""Tests for Phase 5 Chunk 5A: Media Studio dynamic discovery, caching, filtering, and browse_media."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest


def _make_state(entity_id: str, state: str, attrs: dict | None = None):
    return SimpleNamespace(entity_id=entity_id, state=state, attributes=attrs or {})


def _make_hass(states_list: list[SimpleNamespace]):
    states_map = {s.entity_id: s for s in states_list}
    hass = MagicMock()
    hass.data = {}
    hass.states = MagicMock()
    hass.states.get = MagicMock(side_effect=lambda eid: states_map.get(eid))
    hass.states.async_all = MagicMock(
        side_effect=lambda domain=None: [
            s for s in states_map.values() if not domain or s.entity_id.startswith(f"{domain}.")
        ]
    )
    hass.services = MagicMock()
    hass.services.has_service = MagicMock(return_value=False)
    hass.services.async_call = AsyncMock()
    hass.config_entries = MagicMock()
    hass.config_entries.async_entries = MagicMock(return_value=[])

    listeners: dict[str, list] = {}
    unsubs: list[MagicMock] = []

    def _listen(event_type, cb):
        listeners.setdefault(event_type, []).append(cb)
        unsub = MagicMock()
        unsubs.append(unsub)
        return unsub

    hass.bus = MagicMock()
    hass.bus.async_listen = MagicMock(side_effect=_listen)
    hass._listeners = listeners
    hass._unsubs = unsubs
    hass._states_map = states_map
    return hass


def _make_registries(
    entities: dict[str, SimpleNamespace] | None = None,
    devices: dict[str, SimpleNamespace] | None = None,
    areas: dict[str, SimpleNamespace] | None = None,
):
    ent_map = entities or {}
    dev_map = devices or {}
    area_map = areas or {}

    ent_reg = MagicMock()
    ent_reg.async_get = MagicMock(side_effect=lambda eid: ent_map.get(eid))

    dev_reg = MagicMock()
    dev_reg.async_get = MagicMock(side_effect=lambda did: dev_map.get(did))

    area_reg = MagicMock()
    area_reg.async_get_area = MagicMock(side_effect=lambda aid: area_map.get(aid))
    return ent_reg, dev_reg, area_reg


@pytest.mark.asyncio
async def test_topology_cache_and_callback_invalidation():
    """Topology is cached across calls, overlays live state, and invalidates on registry/service events."""
    from custom_components.otis_ai.audio_manager import AudioHandoffManager

    hass = _make_hass([
        _make_state(
            "media_player.matrix_amp_1_kitchen",
            "on",
            {"friendly_name": "Kitchen", "volume_level": 0.3, "source": "Spotify"},
        ),
    ])
    ent_reg, dev_reg, area_reg = _make_registries(
        entities={
            "media_player.matrix_amp_1_kitchen": SimpleNamespace(
                platform="control4_mediaplayer", area_id=None, device_id="dev_c4_k", unique_id="c4_10_ch1"
            )
        },
        devices={"dev_c4_k": SimpleNamespace(area_id="kitchen")},
        areas={"kitchen": SimpleNamespace(name="Kitchen")},
    )

    mgr = AudioHandoffManager(hass)
    mgr.async_start_topology_listeners()
    assert "entity_registry_updated" in hass._listeners
    assert "device_registry_updated" in hass._listeners
    assert "service_registered" in hass._listeners

    with (
        patch("homeassistant.helpers.entity_registry.async_get", return_value=ent_reg),
        patch("homeassistant.helpers.device_registry.async_get", return_value=dev_reg),
        patch("homeassistant.helpers.area_registry.async_get", return_value=area_reg),
    ):
        res1 = await mgr.async_get_active_media_zones()
        assert len(res1["matrix_zones"]) == 1
        assert res1["matrix_zones"][0]["area_id"] == "kitchen"
        assert res1["matrix_zones"][0]["area_name"] == "Kitchen"
        assert res1["matrix_zones"][0]["volume_level"] == 0.3
        first_call_count = ent_reg.async_get.call_count

        # Mutate live volume without invalidating cache -> should NOT re-scan registries, MUST reflect new volume
        hass._states_map["media_player.matrix_amp_1_kitchen"] = _make_state(
            "media_player.matrix_amp_1_kitchen",
            "playing",
            {"friendly_name": "Kitchen", "volume_level": 0.55, "source": "Spotify"},
        )
        res2 = await mgr.async_get_active_media_zones()
        assert ent_reg.async_get.call_count == first_call_count
        assert res2["matrix_zones"][0]["volume_level"] == 0.55
        assert res2["matrix_zones"][0]["state"] == "playing"

        # Fire device_registry_updated -> invalidates cache so next call rebuilds
        for cb in hass._listeners["device_registry_updated"]:
            cb(SimpleNamespace(data={"action": "update", "device_id": "dev_c4_k"}))
        assert mgr._topology_cache is None

        await mgr.async_get_active_media_zones()
        assert ent_reg.async_get.call_count > first_call_count

        # Fire entity_registry_updated for media_player -> invalidates cache
        for cb in hass._listeners["entity_registry_updated"]:
            cb(SimpleNamespace(data={"entity_id": "media_player.matrix_amp_1_kitchen"}))
        assert mgr._topology_cache is None

        # Fire service_registered for music_assistant -> invalidates cache
        await mgr.async_get_active_media_zones()
        assert mgr._topology_cache is not None
        for cb in hass._listeners["service_registered"]:
            cb(SimpleNamespace(data={"domain": "music_assistant", "service": "get_library"}))
        assert mgr._topology_cache is None

    mgr.stop_listeners()
    assert mgr._topology_unsubs == []
    assert all(u.called for u in hass._unsubs)


@pytest.mark.asyncio
async def test_filters_ma_ghosts_and_ephemeral_browser_phone_sinks():
    """Unavailable/duplicate Music Assistant ghosts and browser_mod/phone sinks are excluded."""
    from custom_components.otis_ai.audio_manager import AudioHandoffManager

    hass = _make_hass([
        _make_state("media_player.matrix_amp_1_kitchen", "on", {"friendly_name": "Kitchen"}),
        _make_state("media_player.amy_s_office_tv", "idle", {"friendly_name": "Amy's Office TV", "device_class": "tv"}),
        _make_state("media_player.amy_s_office_tv_2", "unavailable", {"friendly_name": "Amy's Office TV 2"}),
        _make_state("media_player.amy_s_office_tv_18", "unknown", {"friendly_name": "Amy's Office TV 18"}),
        _make_state("media_player.living_room", "idle", {"friendly_name": "Living Room"}),
        _make_state("media_player.living_room_2", "off", {"friendly_name": "Living Room 2"}),
        _make_state("media_player.living_room_3", "unavailable", {"friendly_name": "Living Room 3"}),
        _make_state("media_player.browser_mod_ab12cd34", "idle", {"friendly_name": "Wall Tablet Browser"}),
        _make_state("media_player.jamie_iphone", "off", {"friendly_name": "Jamie iPhone"}),
    ])
    ent_reg, dev_reg, area_reg = _make_registries(
        entities={
            "media_player.matrix_amp_1_kitchen": SimpleNamespace(platform="control4_mediaplayer", area_id="kitchen", device_id="d1", unique_id="c4_1"),
            "media_player.amy_s_office_tv": SimpleNamespace(platform="androidtv_remote", area_id="office", device_id="d2", unique_id="tv_1"),
            "media_player.amy_s_office_tv_2": SimpleNamespace(platform="music_assistant", area_id=None, device_id="d3", unique_id="ma_2"),
            "media_player.amy_s_office_tv_18": SimpleNamespace(platform="music_assistant", area_id=None, device_id="d4", unique_id="ma_18"),
            "media_player.living_room": SimpleNamespace(platform="music_assistant", area_id="living_room", device_id="d5", unique_id="ma_lr"),
            "media_player.living_room_2": SimpleNamespace(platform="music_assistant", area_id=None, device_id="d6", unique_id="ma_lr_2"),
            "media_player.living_room_3": SimpleNamespace(platform="music_assistant", area_id=None, device_id="d7", unique_id="ma_lr_3"),
            "media_player.browser_mod_ab12cd34": SimpleNamespace(platform="browser_mod", area_id=None, device_id="d8", unique_id="bm_1"),
            "media_player.jamie_iphone": SimpleNamespace(platform="mobile_app", area_id=None, device_id="d9", unique_id="mob_1"),
        }
    )

    mgr = AudioHandoffManager(hass)
    with (
        patch("homeassistant.helpers.entity_registry.async_get", return_value=ent_reg),
        patch("homeassistant.helpers.device_registry.async_get", return_value=dev_reg),
        patch("homeassistant.helpers.area_registry.async_get", return_value=area_reg),
    ):
        zones = await mgr.async_get_active_media_zones()
        all_eids = {
            z["entity_id"]
            for b in ("matrix_zones", "input_streamers", "tv_cinema_players", "other_players")
            for z in zones[b]
        }
        assert "media_player.matrix_amp_1_kitchen" in all_eids
        assert "media_player.amy_s_office_tv" in all_eids
        assert "media_player.living_room" in all_eids
        # Ghosts & ephemeral sinks must be excluded
        assert "media_player.amy_s_office_tv_2" not in all_eids
        assert "media_player.amy_s_office_tv_18" not in all_eids
        assert "media_player.living_room_2" not in all_eids
        assert "media_player.living_room_3" not in all_eids
        assert "media_player.browser_mod_ab12cd34" not in all_eids
        assert "media_player.jamie_iphone" not in all_eids


@pytest.mark.asyncio
async def test_control4_input_gain_mapping_and_companion_controls_discovery():
    """Auto-infers Control4 input mappings from *_input_gain and discovers per-zone DSP/EQ/MaxVol/Projector."""
    from custom_components.otis_ai.audio_manager import AudioHandoffManager

    hass = _make_hass([
        # Matrix zone 1 (Kitchen) & zone 2 (Patio) sharing a chassis device
        _make_state(
            "media_player.matrix_amp_1_kitchen",
            "on",
            {"friendly_name": "Kitchen", "source": "Input 1", "source_list": ["Input 1", "Input 2", "None"]},
        ),
        _make_state(
            "media_player.matrix_amp_1_patio",
            "off",
            {"friendly_name": "Patio", "source": "None", "source_list": ["Input 1", "Input 2", "None"]},
        ),
        # Streamers
        _make_state("media_player.spotify_bridge", "idle", {"friendly_name": "Spotify Bridge"}),
        _make_state("media_player.airplay_receiver", "idle", {"friendly_name": "AirPlay Receiver"}),
        # Yamaha AVR with sound_mode_list & Projector
        _make_state(
            "media_player.theater_yamaha_avr",
            "on",
            {
                "friendly_name": "Theater AVR",
                "device_class": "receiver",
                "sound_mode": "Straight",
                "sound_mode_list": ["Straight", "Sci-Fi", "7ch Stereo"],
            },
        ),
        _make_state(
            "media_player.theater_epson_projector",
            "on",
            {"friendly_name": "Theater Projector", "device_class": "tv", "app_name": "Plex"},
        ),
        # Control4 chassis input gains
        _make_state(
            "number.matrix_amp_1_input_gain_1",
            "0",
            {"friendly_name": "Matrix Amp 1 Spotify Bridge Input Gain", "min": -12, "max": 12, "unit_of_measurement": "dB"},
        ),
        _make_state(
            "number.matrix_amp_1_input_gain_2",
            "2",
            {"friendly_name": "Matrix Amp 1 AirPlay Receiver Input Gain", "min": -12, "max": 12, "unit_of_measurement": "dB"},
        ),
        # Kitchen companion DSP, 5-band PEQ, Max Volume
        _make_state("select.matrix_amp_1_kitchen_dsp_preset", "Warm", {"friendly_name": "Kitchen DSP Preset", "options": ["Flat", "Warm"]}),
        _make_state("number.matrix_amp_1_kitchen_max_volume", "75", {"friendly_name": "Kitchen Max Volume", "min": 10, "max": 100}),
        _make_state("number.matrix_amp_1_kitchen_peq_band_1_gain", "2.0", {"friendly_name": "Kitchen PEQ Band 1 Gain", "min": -12, "max": 12}),
        _make_state("number.matrix_amp_1_kitchen_peq_band_2_gain", "0.5", {"friendly_name": "Kitchen PEQ Band 2 Gain", "min": -12, "max": 12}),
        # Patio companion Max Volume (must NOT leak into Kitchen!)
        _make_state("number.matrix_amp_1_patio_max_volume", "60", {"friendly_name": "Patio Max Volume", "min": 10, "max": 100}),
        # Yamaha tone switch
        _make_state("switch.theater_yamaha_avr_extra_bass", "on", {"friendly_name": "Theater AVR Extra Bass"}),
    ])

    ent_reg, dev_reg, area_reg = _make_registries(
        entities={
            "media_player.matrix_amp_1_kitchen": SimpleNamespace(platform="control4_mediaplayer", area_id=None, device_id="dev_k", unique_id="c4_10_ch1"),
            "media_player.matrix_amp_1_patio": SimpleNamespace(platform="control4_mediaplayer", area_id=None, device_id="dev_p", unique_id="c4_10_ch2"),
            "select.matrix_amp_1_kitchen_dsp_preset": SimpleNamespace(platform="control4_mediaplayer", area_id=None, device_id="dev_k", unique_id="c4_10_ch1_dsp_preset"),
            "number.matrix_amp_1_kitchen_max_volume": SimpleNamespace(platform="control4_mediaplayer", area_id=None, device_id="dev_k", unique_id="c4_10_ch1_max_volume"),
            "number.matrix_amp_1_kitchen_peq_band_1_gain": SimpleNamespace(platform="control4_mediaplayer", area_id=None, device_id="dev_k", unique_id="c4_10_ch1_peq_band_1_gain"),
            "number.matrix_amp_1_kitchen_peq_band_2_gain": SimpleNamespace(platform="control4_mediaplayer", area_id=None, device_id="dev_k", unique_id="c4_10_ch1_peq_band_2_gain"),
            "number.matrix_amp_1_patio_max_volume": SimpleNamespace(platform="control4_mediaplayer", area_id=None, device_id="dev_p", unique_id="c4_10_ch2_max_volume"),
            "media_player.theater_yamaha_avr": SimpleNamespace(platform="yamaha_musiccast", area_id=None, device_id="dev_yam", unique_id="yam_main"),
            "switch.theater_yamaha_avr_extra_bass": SimpleNamespace(platform="yamaha_musiccast", area_id=None, device_id="dev_yam", unique_id="yam_main_extra_bass"),
            "media_player.theater_epson_projector": SimpleNamespace(platform="epson", area_id=None, device_id="dev_proj", unique_id="epson_1"),
        },
        devices={
            "dev_k": SimpleNamespace(area_id="kitchen"),
            "dev_p": SimpleNamespace(area_id="patio"),
            "dev_yam": SimpleNamespace(area_id="theater"),
            "dev_proj": SimpleNamespace(area_id="theater"),
        },
        areas={
            "kitchen": SimpleNamespace(name="Kitchen"),
            "patio": SimpleNamespace(name="Patio"),
            "theater": SimpleNamespace(name="Home Theater"),
        },
    )

    mgr = AudioHandoffManager(hass)
    with (
        patch("homeassistant.helpers.entity_registry.async_get", return_value=ent_reg),
        patch("homeassistant.helpers.device_registry.async_get", return_value=dev_reg),
        patch("homeassistant.helpers.area_registry.async_get", return_value=area_reg),
    ):
        zones = await mgr.async_get_active_media_zones()
        kitchen = next(z for z in zones["matrix_zones"] if z["entity_id"] == "media_player.matrix_amp_1_kitchen")
        patio = next(z for z in zones["matrix_zones"] if z["entity_id"] == "media_player.matrix_amp_1_patio")

        # Parent device area resolution
        assert kitchen["area_id"] == "kitchen"
        assert kitchen["area_name"] == "Kitchen"
        assert patio["area_id"] == "patio"

        # Companion controls isolated per zone
        k_ctrl = kitchen["companion_controls"]
        assert len(k_ctrl["dsp_presets"]) == 1
        assert k_ctrl["dsp_presets"][0]["entity_id"] == "select.matrix_amp_1_kitchen_dsp_preset"
        assert k_ctrl["max_volume"]["entity_id"] == "number.matrix_amp_1_kitchen_max_volume"
        assert len(k_ctrl["eq_bands"]) == 2
        assert patio["companion_controls"]["max_volume"]["entity_id"] == "number.matrix_amp_1_patio_max_volume"
        assert patio["companion_controls"]["eq_bands"] == []

        # Yamaha AVR sound modes + tone switch & Projector discovery
        avr = next(z for z in zones["tv_cinema_players"] if z["entity_id"] == "media_player.theater_yamaha_avr")
        assert avr["companion_controls"]["sound_mode"] == "Straight"
        assert "Sci-Fi" in avr["companion_controls"]["sound_mode_list"]
        assert len(avr["companion_controls"]["tone_switches"]) == 1

        proj = next(z for z in zones["tv_cinema_players"] if z["entity_id"] == "media_player.theater_epson_projector")
        assert proj["is_projector"] is True
        assert proj["area_name"] == "Home Theater"
        assert proj["app_name"] == "Plex"

        # Chassis input gains discovered
        assert len(zones["input_gains"]) == 2

        # Control4 *_input_gain auto-inference maps "Input 1" -> spotify_bridge, "Input 2" -> airplay_receiver
        mappings = mgr.resolve_effective_input_mappings(shared_sources=["Input 1", "Input 2", "None"])
        assert mappings["Input 1"] == "media_player.spotify_bridge"
        assert mappings["Input 2"] == "media_player.airplay_receiver"


@pytest.mark.asyncio
async def test_standard_ha_browse_media_support():
    """Supports standard HA media_player.browse_media service and BROWSE_MEDIA feature detection."""
    from custom_components.otis_ai.audio_manager import AudioHandoffManager

    hass = _make_hass([
        _make_state(
            "media_player.sonos_living_room",
            "idle",
            {"friendly_name": "Sonos Living Room", "supported_features": 131072 | 16384},
        ),
    ])
    hass.services.has_service = MagicMock(
        side_effect=lambda domain, svc: (domain, svc) == ("media_player", "browse_media")
    )
    hass.services.async_call = AsyncMock(
        return_value={
            "media_player.sonos_living_room": {
                "title": "Favorites",
                "children": [
                    {
                        "title": "Chill Vibes",
                        "media_content_id": "FV:2/1",
                        "media_content_type": "playlist",
                        "media_class": "playlist",
                        "can_play": True,
                        "can_expand": False,
                        "thumbnail": "/api/media_player_proxy/chill.jpg",
                    },
                    {
                        "title": "Radio Stations",
                        "media_content_id": "radio_root",
                        "media_content_type": "directory",
                        "media_class": "directory",
                        "can_play": False,
                        "can_expand": True,
                        "thumbnail": "",
                    },
                ],
            }
        }
    )

    mgr = AudioHandoffManager(hass)
    profile = mgr.get_player_service_profile("media_player.sonos_living_room")
    assert profile["supports_browse"] is True

    res = await mgr.async_browse_player_library(
        player_entity_id="media_player.sonos_living_room",
        media_content_id="favorites",
        media_content_type="favorites",
    )
    assert res["success"] is True
    assert res["title"] == "Favorites"
    assert len(res["items"]) == 2
    assert res["items"][0]["name"] == "Chill Vibes"
    assert res["items"][0]["can_play"] is True
    assert res["items"][1]["can_expand"] is True

    # Search filtering works on browse_media results
    filtered = await mgr.async_browse_player_library(
        player_entity_id="media_player.sonos_living_room",
        search_query="chill",
    )
    assert filtered["success"] is True
    assert [it["name"] for it in filtered["items"]] == ["Chill Vibes"]


@pytest.mark.asyncio
async def test_media_studio_payload_is_compact_and_ui_has_consumer_layout():
    """Media Studio API payload strips redundant duplicates and frontend uses Room Pills + Listen/Watch + Pro drawer."""
    from pathlib import Path

    from custom_components.otis_ai.audio_manager import AudioHandoffManager

    hass = _make_hass([
        _make_state(
            "media_player.matrix_amp_1_kitchen",
            "on",
            {"friendly_name": "Kitchen", "source": "Spotify", "source_list": ["Spotify", "None"]},
        ),
        _make_state("media_player.spotify", "playing", {"friendly_name": "Spotify"}),
    ])
    mgr = AudioHandoffManager(hass)
    mgr._fav_loaded = True
    state = await mgr.async_get_user_media_studio_state(user_id="u1", user_name="Jamie")
    assert state["success"] is True
    assert "zones" in state
    assert "effective_mappings" in state
    assert "favorites" in state
    # Redundant duplicates removed for sub-100ms payload size
    assert "matrix_zones" not in state
    assert "input_mappings" not in state
    assert "user_favorites" not in state
    assert "shared_favorites" not in state
    # Empty companion_controls omitted from zone dict
    assert "companion_controls" not in state["zones"][0]

    # Verify Chunk 5B frontend consumer layout markers & zero inline JS handlers
    tabs_src = Path("custom_components/otis_ai/frontend/card-tabs.js").read_text(encoding="utf-8")
    assert "media-room-pills" in tabs_src
    assert "btn-media-mode" in tabs_src
    assert "btn-toggle-pro-audio-drawer" in tabs_src
    assert "Pro Audio &amp; Matrix Settings" in tabs_src
    assert "onclick=" not in tabs_src.lower()
    assert "onerror=" not in tabs_src.lower()

