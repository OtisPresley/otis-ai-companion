"""Tests for Phase 8 Chunk 8A: Proactive Feed Bug #1 (YAML Modal), Bug #2 (Maturity Pills), Bug #3 (Feed Cap & Restore)."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest


@pytest.mark.asyncio
async def test_rules_manager_clear_hidden_recommendations():
    """async_clear_hidden_recommendations restores all hidden recommendation cards."""
    from custom_components.otis_ai.rules_manager import BehavioralRulesManager

    hass = MagicMock()
    mgr = BehavioralRulesManager(hass)
    mgr._loaded = True
    mgr._store.async_save = AsyncMock()

    await mgr.async_hide_recommendation("rec_auto_1")
    await mgr.async_hide_recommendation("rec_auto_2")
    assert mgr.get_hidden_recommendations() == ["rec_auto_1", "rec_auto_2"]

    cleared = await mgr.async_clear_hidden_recommendations()
    assert cleared == []
    assert mgr.get_hidden_recommendations() == []
    assert mgr._store.async_save.await_count >= 3


def test_frontend_chunk8a_fixes():
    """Verify Guided YAML Install Modal, HTTP-safe copy, maturity pill routing, uncapped feed, and Restore Hidden."""
    card_src = Path("custom_components/otis_ai/frontend/otis-companion-card.js").read_text(encoding="utf-8")
    modals_src = Path("custom_components/otis_ai/frontend/card-modals.js").read_text(encoding="utf-8")

    # Bug #1: Guided YAML Install & Live Verification Modal + HTTP-safe copy
    assert "_renderYamlInstallModal()" in modals_src
    assert "/config/automation/edit/new" in modals_src
    assert "btn-yaml-modal-copy" in modals_src
    assert "btn-yaml-modal-verify" in modals_src
    assert "Verify &amp; Claim +Pts" in modals_src
    assert "_copyTextSafe(" in card_src
    assert 'document.execCommand("copy")' in card_src
    assert 'data.action === "present_ha_automation_yaml"' in card_src

    # Bug #2: Maturity pill routes to "suggestions" & _selectedCategory (never "proactive" or _feedFilter)
    assert 'this._activeTab = "proactive"' not in card_src
    assert "this._feedFilter" not in card_src
    assert 'this._activeTab = "suggestions"' in card_src

    # Bug #3: No hardcoded top-5 default cap & Restore Hidden Cards in Settings
    assert "this._config.max_suggestions || 5" not in card_src
    assert "btn-restore-hidden-cards" in modals_src
    assert "Restore Hidden Cards" in modals_src
    assert "btn-restore-hidden-cards" in card_src


def test_system_maturity_true_0_to_100_and_native_otis_credit():
    """_discover_system_maturity scores a blank home at 0 and credits native Otis Sentinel/Audio-Follow/Coordinators to 100."""
    from custom_components.otis_ai import DiscoveryEngine

    hass = MagicMock()
    rules_mgr = MagicMock()
    rules_mgr.get_rules = MagicMock(return_value={})
    engine = DiscoveryEngine(hass, rules_manager=rules_mgr)
    engine.sentinel_manager = None

    # 1. Completely blank home -> true 0/100
    blank = engine._discover_system_maturity(
        areas_map={},
        devices_map={},
        entities_list=[],
        orphaned_entities=[],
        active_integrations=[],
        has_walkthrough=False,
        has_floorplan=False,
        media_topology={"total_media_players": 0, "matrix_amp_detected": False},
        security_topology={},
    )
    assert blank["score"] == 0
    assert blank["breakdown"] == {
        "spatial": 0,
        "hygiene": 0,
        "automation": 0,
        "security": 0,
        "media": 0,
    }

    # 2. Full smart home relying on native Otis Sentinel, Audio Follow-Me & Migrated Coordinators -> 100/100
    rules_mgr.get_rules = MagicMock(
        return_value={
            "audio_follow_enabled": True,
            "migrated_coordinators": {
                "presence_fusion": {"enabled": True},
                "energy_arbitrage": {"enabled": True},
                "climate_scheduler": {"enabled": True},
                "night_sentinel": {"enabled": True},
                "morning_flow": {"enabled": True},
            },
        }
    )
    full = engine._discover_system_maturity(
        areas_map={
            "kitchen": {"name": "Kitchen", "entities": ["light.kitchen"]},
            "living_room": {"name": "Living Room", "entities": ["light.lr"]},
            "bedroom": {"name": "Bedroom", "entities": ["light.bed"]},
        },
        devices_map={"d1": {"name": "Kitchen Light", "area_id": "kitchen"}},
        entities_list=[
            {"entity_id": "light.kitchen", "domain": "light", "area_id": "kitchen"},
            {"entity_id": "binary_sensor.otis_presence_kitchen", "domain": "binary_sensor", "area_id": "kitchen"},
            {"entity_id": "binary_sensor.otis_perimeter_sentinel", "domain": "binary_sensor"},
            {"entity_id": "media_player.sonos_kitchen", "domain": "media_player", "area_id": "kitchen"},
        ],
        orphaned_entities=[],
        active_integrations=[],
        has_walkthrough=False,
        has_floorplan=True,
        media_topology={"total_media_players": 1, "matrix_amp_detected": False},
        security_topology={"locks": ["lock.front_door"]},
    )
    assert full["score"] == 100
    assert full["breakdown"] == {
        "spatial": 20,
        "hygiene": 20,
        "automation": 20,
        "security": 20,
        "media": 20,
    }


def test_chunk8b_inline_picker_and_dead_end_labels_present():
    """Frontend renders Inline Room-Pill Device Commissioning Picker and 1-click starter labels."""
    tabs_src = Path("custom_components/otis_ai/frontend/card-tabs.js").read_text(encoding="utf-8")
    card_src = Path("custom_components/otis_ai/frontend/otis-companion-card.js").read_text(encoding="utf-8")

    assert "commission_device_picker" in tabs_src
    assert "btn-inline-assign-device" in tabs_src
    assert "assign_single_device_area" in card_src
    assert "seed_default_areas" in card_src
    assert "generate_vector_floorplan" in card_src

