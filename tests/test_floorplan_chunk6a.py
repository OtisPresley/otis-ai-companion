"""Tests for Phase 6 Chunk 6A: floorplan-3d.js bug fixes, parser coroutine guard, and sub-zone callout binding."""
from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
import warnings


def test_floorplan_3d_js_fixes():
    """Verify floorplan-3d.js fixes: ha-icon, single inspector button, \\swidth= regex, dynamic bounds."""
    src = Path("custom_components/otis_ai/frontend/floorplan-3d.js").read_text(encoding="utf-8")

    # 1. Renders <ha-icon> for mdi:* icons instead of literal text
    assert '<ha-icon icon="${this._escapeHtml(icon)}"' in src
    # 2. Duplicate "✓ Update Boundary" label removed
    assert "Update Boundary" not in src
    assert "✓ Update Room" in src
    # 3. Uses \swidth= and \sheight= (never \bwidth= / \bheight= which matches stroke-width=)
    assert r'\swidth="([^"]+)"' in src
    assert r'\sheight="([^"]+)"' in src
    assert r'\bwidth=' not in src
    assert r'\bheight=' not in src
    # 4. Dynamic SVG band bounds replace hardcoded y >= 720 and vbH = 713
    assert "_getSvgZoneBounds()" in src
    assert "y >= 720" not in src
    assert "vbH = 713" not in src


def test_calculate_orthogonal_layout_handles_asyncmock_svg_cache_without_warning():
    """Guard against non-dict _cached_svg_room_bounds prevents RuntimeWarning on AsyncMock."""
    from custom_components.otis_ai.floorplan_parser import FloorplanParser

    hass = MagicMock()
    parser = FloorplanParser(hass)
    parser._cached_svg_room_bounds = AsyncMock()

    zones = {
        "main": [{"id": "living_room", "name": "Living Room", "entities": []}],
        "upper": [],
        "outdoor": [],
    }
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always", RuntimeWarning)
        layout = parser._calculate_orthogonal_layout(zones)

    assert len(layout["main"]) == 1
    runtime_warns = [w for w in caught if issubclass(w.category, RuntimeWarning)]
    assert runtime_warns == []


def test_unmatched_walkthrough_callouts_bound_as_subzones():
    """Unmatched spoken callouts ('kitchen', 'pool') bind as sub_zones on appropriate parent rooms."""
    from custom_components.otis_ai.floorplan_parser import FloorplanParser

    hass = MagicMock()
    parser = FloorplanParser(hass)
    parser._metadata = {
        "walkthrough_completed": True,
        "spoken_order": ["great_room", "kitchen", "back_patio", "pool"],
        "walkthrough_features": {},
    }

    layout = {
        "main": [
            {"id": "great_room", "name": "Great Room", "x": 100, "y": 100, "width": 320, "height": 220},
            {"id": "study", "name": "Study", "x": 420, "y": 100, "width": 180, "height": 160},
        ],
        "upper": [],
        "outdoor": [
            {"id": "back_patio", "name": "Back Patio", "x": 100, "y": 580, "width": 400, "height": 120},
        ],
    }

    parser._apply_walkthrough_features(layout)

    great_room = layout["main"][0]
    back_patio = layout["outdoor"][0]
    assert "Kitchen" in (great_room.get("sub_zones") or [])
    assert "Pool" in (back_patio.get("sub_zones") or [])
    assert back_patio.get("has_pool") is True


def test_floorplan_chunk6b_underlay_snap_and_live_overlays():
    """Verify Chunk 6B trace underlay, magnetic wall-snapping toggle, 4 overlay layers, and camera popover."""
    fp_src = Path("custom_components/otis_ai/frontend/floorplan-3d.js").read_text(encoding="utf-8")
    card_src = Path("custom_components/otis_ai/frontend/otis-companion-card.js").read_text(encoding="utf-8")

    # Trace underlay & magnetic snap controls
    assert "fp-trace-file-input" in fp_src
    assert "floorplan-trace-underlay" in fp_src
    assert "btn-toggle-wall-snap" in fp_src
    assert "_editorSnapEnabled" in card_src

    # 4 toggleable live overlays + Camera Live-Preview Popover
    assert 'data-layer="lights"' in fp_src
    assert 'data-layer="temp"' in fp_src
    assert 'data-layer="presence"' in fp_src
    assert 'data-layer="cameras"' in fp_src
    assert "fp-overlay-light-glow" in fp_src
    assert "fp-overlay-temp-wash" in fp_src
    assert "fp-presence-pill" in fp_src
    assert "fp-camera-popover" in fp_src
    assert "onclick=" not in fp_src.lower()
    assert "onerror=" not in fp_src.lower()

