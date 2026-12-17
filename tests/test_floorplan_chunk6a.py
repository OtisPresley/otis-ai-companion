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


def test_floorplan_editor_custom_features_canvas_resize_and_polygon_merge(tmp_path):
    """Verify +Stairs, +Box, Canvas Resize, and Box-to-Room Polygon Merge end-to-end."""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock
    from custom_components.otis_ai.floorplan_parser import DEFAULT_OUTPUT_SVG_PATH, FloorplanParser

    fp_src = Path("custom_components/otis_ai/frontend/floorplan-3d.js").read_text(encoding="utf-8")
    card_src = Path("custom_components/otis_ai/frontend/otis-companion-card.js").read_text(encoding="utf-8")

    # Frontend toolbar & merge wiring
    assert "btn-add-custom-stairs" in fp_src
    assert "btn-add-custom-box" in fp_src
    assert "btn-merge-custom-box" in fp_src
    assert "fp-canvas-width" in fp_src
    assert "fp-canvas-height" in fp_src
    assert "_computeOrthogonalPolygonUnion" in card_src
    assert "_applyCustomCanvasSizeToSvg" in card_src

    # Backend SVG persistence for canvas_size, custom_features, and room polygon
    svg_file = tmp_path / DEFAULT_OUTPUT_SVG_PATH
    svg_file.parent.mkdir(parents=True, exist_ok=True)
    svg_file.write_text(
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1300 1080" data-full-viewbox="0 0 1300 1080" width="1300" height="1080" class="otis-floorplan cyberpunk">\n'
        '  <rect width="1300" height="1080" fill="url(#grid)" style="pointer-events: none;" />\n'
        '  <g id="view-mode-2d">\n'
        '  <g id="plan-ground" data-plan="ground" data-viewbox="0 20 1300 860">\n'
        '    <rect x="40" y="40" width="1220" height="800" class="plan-frame" />\n'
        '    <g class="room-group" data-area-id="great_room" data-zone="main">\n'
        '      <rect x="100" y="100" width="200" height="150" class="room-box" />\n'
        '      <text x="114" y="122" class="room-header">Great Room</text>\n'
        '    </g>\n'
        '  </g>\n'
        '  </g>  <!-- /view-mode-2d -->\n'
        '</svg>\n',
        encoding="utf-8",
    )

    hass = MagicMock()
    hass.config.path = MagicMock(side_effect=lambda *parts: str(tmp_path.joinpath(*parts)))

    async def _run_exec(fn, *args):
        return fn(*args)

    hass.async_add_executor_job = AsyncMock(side_effect=_run_exec)

    parser = FloorplanParser(hass)
    parser._initialized = True
    parser._metadata = {"custom_layout": {"rooms": [], "badges": []}}
    parser.async_save_metadata = AsyncMock()
    parser.async_refresh_svg_cache = AsyncMock()

    l_poly = [[100, 100], [300, 100], [300, 200], [400, 200], [400, 300], [100, 300]]
    res = asyncio.run(
        parser.async_update_floorplan_layout(
            rooms=[
                {
                    "id": "great_room",
                    "name": "Great Room",
                    "x": 100,
                    "y": 100,
                    "width": 300,
                    "height": 200,
                    "polygon": l_poly,
                    "label_x": 114,
                    "label_y": 122,
                }
            ],
            custom_features=[
                {"id": "cf_stairs_1", "type": "stairs", "zone": "main", "x": 500, "y": 300},
                {"id": "cf_box_1", "type": "box", "zone": "main", "x": 600, "y": 300, "width": 160, "height": 100, "label": "Nook"},
            ],
            canvas_size={"width": 1800, "height": 1400},
            svg_relative_path=DEFAULT_OUTPUT_SVG_PATH,
        )
    )
    assert res["success"] is True
    updated_svg = svg_file.read_text(encoding="utf-8")
    assert 'viewBox="0 0 1800 1400"' in updated_svg
    assert 'width="1800" height="1400"' in updated_svg
    assert 'width="1720"' in updated_svg
    assert '<polygon points="100.0,100.0 300.0,100.0 300.0,200.0 400.0,200.0 400.0,300.0 100.0,300.0"' in updated_svg
    assert 'data-custom-id="cf_stairs_1"' in updated_svg
    assert 'data-custom-id="cf_box_1"' in updated_svg
    assert parser._metadata["custom_layout"]["canvas_size"] == {"width": 1800, "height": 1400}


