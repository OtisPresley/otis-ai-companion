"""Tests verifying floorplan Recalculate preserves all manual additions, edits, and deletions."""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest


def _make_parser(tmp_path: Path):
    from custom_components.otis_ai.floorplan_parser import FloorplanParser

    hass = MagicMock()
    hass.config.path = lambda *parts: str(tmp_path.joinpath(*parts))

    async def _run_exec(fn, *args, **kwargs):
        return fn(*args, **kwargs)

    hass.async_add_executor_job = _run_exec
    parser = FloorplanParser(hass)
    parser._initialized = True
    parser._metadata = {}
    return parser


def _sample_capability_map() -> dict:
    return {
        "areas": {
            "living_room": {
                "name": "Living Room",
                "entities": ["light.living_main"],
            },
            "kitchen": {
                "name": "Kitchen",
                "entities": ["light.kitchen_main"],
            },
            "backyard": {
                "name": "Backyard",
                "entities": ["light.backyard_flood"],
            },
            "guest_room": {
                "name": "Guest Room",
                "entities": ["light.guest_lamp"],
            },
        },
        "entities": [
            {"entity_id": "light.living_main", "area_id": "living_room", "state": "on"},
            {"entity_id": "light.kitchen_main", "area_id": "kitchen", "state": "off"},
            {"entity_id": "light.backyard_flood", "area_id": "backyard", "state": "off"},
            {"entity_id": "light.guest_lamp", "area_id": "guest_room", "state": "off"},
        ],
        "spatial_graph": {"adjacencies": {"living_room": ["kitchen"], "kitchen": ["living_room"]}},
    }


@pytest.mark.asyncio
async def test_recalculate_preserves_added_rooms_boxes_stairs_polygons_and_deletions(tmp_path: Path):
    """Recalculate must keep re-added rooms, custom boxes/stairs/doors/windows, merged polygons, and deleted rooms."""
    parser = _make_parser(tmp_path)
    cap_map = _sample_capability_map()
    svg_rel = "otis_floorplan.svg"

    await parser.async_generate_svg_floorplan(cap_map, output_relative_path=svg_rel)

    # 1. Delete kitchen and guest_room
    await parser.async_update_floorplan_layout(
        deleted_rooms=["kitchen", "guest_room"],
        svg_relative_path=svg_rel,
    )

    # 2. Re-add guest_room on upper floor, merge living_room into an L-polygon with custom label,
    #    add a custom room not in areas_map, and add custom box + stairs + door + window
    l_points = "100,100 300,100 300,200 220,200 220,280 100,280"
    await parser.async_update_floorplan_layout(
        rooms=[
            {
                "id": "guest_room",
                "name": "Guest Suite",
                "zone": "upper",
                "x": 120,
                "y": 860,
                "width": 200,
                "height": 140,
                "is_new": True,
            },
            {
                "id": "living_room",
                "x": 100,
                "y": 100,
                "width": 200,
                "height": 180,
                "points": l_points,
                "label_x": 145,
                "label_y": 135,
            },
            {
                "id": "sunroom_custom",
                "name": "Sunroom",
                "zone": "main",
                "x": 420,
                "y": 120,
                "width": 160,
                "height": 120,
                "is_new": True,
            },
        ],
        custom_features=[
            {
                "id": "cf_box_1",
                "type": "box",
                "zone": "main",
                "x": 320,
                "y": 300,
                "width": 140,
                "height": 80,
                "label": "PATIO",
                "color": "#10b981",
                "border_style": "solid",
            },
            {
                "id": "cf_stairs_1",
                "type": "stairs",
                "zone": "main",
                "x": 260,
                "y": 140,
                "width": 50,
                "height": 30,
                "rotation": 90,
            },
            {
                "id": "cf_door_1",
                "type": "door",
                "zone": "main",
                "x": 200,
                "y": 100,
                "width": 36,
                "rotation": 0,
            },
            {
                "id": "cf_win_1",
                "type": "window",
                "zone": "upper",
                "x": 180,
                "y": 860,
                "width": 48,
                "rotation": 0,
            },
        ],
        svg_relative_path=svg_rel,
    )

    # 3. Trigger Recalculate
    res = await parser.async_recalculate_floorplan(
        cap_map,
        preserve_custom_pins=True,
        output_relative_path=svg_rel,
    )
    assert res["status"] == "ok"

    svg_after = (tmp_path / svg_rel).read_text(encoding="utf-8")

    # Deleted room stays deleted
    assert 'data-area-id="kitchen"' not in svg_after
    # Re-added room stays present in upper zone with custom name
    assert 'data-area-id="guest_room"' in svg_after
    assert 'data-area-id="guest_room" data-zone="upper"' in svg_after
    assert "Guest Suite" in svg_after
    # Custom room not in areas_map stays present
    assert 'data-area-id="sunroom_custom"' in svg_after
    # Merged polygon & custom label position preserved
    assert f'points="{l_points}"' in svg_after
    assert 'x="145.0" y="135.0" class="room-header"' in svg_after
    # Custom box, stairs, door, window all preserved
    assert 'data-custom-id="cf_box_1"' in svg_after
    assert "PATIO" in svg_after
    assert 'data-custom-id="cf_stairs_1"' in svg_after
    assert 'data-custom-id="cf_door_1"' in svg_after
    assert 'data-custom-id="cf_win_1"' in svg_after


@pytest.mark.asyncio
async def test_recalculate_preserves_deleted_room_features_and_deleted_bare_openings(tmp_path: Path):
    """Recalculate must not re-add deleted built-in room features or deleted/moved bare openings."""
    parser = _make_parser(tmp_path)
    cap_map = _sample_capability_map()
    svg_rel = "otis_floorplan.svg"

    # Seed walkthrough features so backyard gets pool + deck and living_room gets inline stairs
    parser._metadata = {
        "walkthrough_completed": True,
        "custom_layout": {
            "rooms": [{"id": "backyard", "x": 100, "y": 585, "width": 320, "height": 180}],
        },
        "walkthrough_features": {
            "stairs": [{"room": "living_room", "direction": "up", "label": "Main Stairs"}],
            "outdoor_features": [
                {"room": "backyard", "feature": "pool"},
                {"room": "backyard", "feature": "deck"},
            ],
        },
    }

    await parser.async_generate_svg_floorplan(cap_map, output_relative_path=svg_rel)
    svg_initial = (tmp_path / svg_rel).read_text(encoding="utf-8")
    assert 'data-feature="stairs"' in svg_initial
    assert 'data-feature="pool"' in svg_initial

    # Find a bare window-cut line in the initial SVG to delete and a bare door-cut to move
    win_m = re.search(
        r'<line\s+x1="([^"]+)"\s+y1="([^"]+)"\s+x2="([^"]+)"\s+y2="([^"]+)"\s+class="window-cut"\s*/>',
        svg_initial,
    )
    assert win_m is not None
    wx1, wy1, wx2, wy2 = (
        int(round(float(win_m.group(1)))),
        int(round(float(win_m.group(2)))),
        int(round(float(win_m.group(3)))),
        int(round(float(win_m.group(4)))),
    )
    del_win_id = f"op_win_{wx1}_{wy1}_{wx2}_{wy2}"

    door_m = re.search(
        r'<line\s+x1="([^"]+)"\s+y1="([^"]+)"\s+x2="([^"]+)"\s+y2="([^"]+)"\s+class="door-cut"\s*/>',
        svg_initial,
    )
    assert door_m is not None
    dx1, dy1, dx2, dy2 = (
        int(round(float(door_m.group(1)))),
        int(round(float(door_m.group(2)))),
        int(round(float(door_m.group(3)))),
        int(round(float(door_m.group(4)))),
    )
    moved_door_id = f"op_door_{dx1}_{dy1}_{dx2}_{dy2}"

    # Delete stairs, pool, and the bare window; move the bare door to a new custom position
    await parser.async_update_floorplan_layout(
        rooms=[
            {"id": "living_room", "x": 100, "y": 100, "width": 200, "height": 160, "features": {"stairs": {"delete": True}}},
            {"id": "backyard", "x": 100, "y": 585, "width": 300, "height": 180, "features": {"pool": {"delete": True}}},
        ],
        custom_features=[
            {"id": del_win_id, "delete": True},
            {"id": moved_door_id, "type": "door", "zone": "main", "x": 150, "y": 260, "width": 36, "rotation": 90},
        ],
        svg_relative_path=svg_rel,
    )

    # Trigger Recalculate
    res = await parser.async_recalculate_floorplan(
        cap_map,
        preserve_custom_pins=True,
        output_relative_path=svg_rel,
    )
    assert res["status"] == "ok"

    svg_after = (tmp_path / svg_rel).read_text(encoding="utf-8")

    # Deleted built-in features stay deleted
    assert 'data-feature="stairs"' not in svg_after
    assert 'data-feature="pool"' not in svg_after

    # Deleted bare window was NOT re-added at its original coordinates
    assert win_m.group(0) not in svg_after

    # Moved door exists once as custom feature and was NOT duplicated as a bare opening
    assert f'data-custom-id="{moved_door_id}"' in svg_after
    assert door_m.group(0) not in svg_after


@pytest.mark.asyncio
async def test_recalculate_preserves_custom_canvas_size_and_plan_frames(tmp_path: Path):
    """Recalculate must preserve custom canvas_size width/height across root SVG and plan-ground/plan-upper frames."""
    parser = _make_parser(tmp_path)
    cap_map = _sample_capability_map()
    svg_rel = "otis_floorplan.svg"

    await parser.async_generate_svg_floorplan(cap_map, output_relative_path=svg_rel)

    # Set custom canvas size (1500 x 1800)
    await parser.async_update_floorplan_layout(
        canvas_size={"width": 1500, "height": 1800},
        svg_relative_path=svg_rel,
    )

    # Recalculate must preserve both width (1500) and expanded height (1800) in root viewBox & plan frames
    res = await parser.async_recalculate_floorplan(
        cap_map,
        preserve_custom_pins=True,
        output_relative_path=svg_rel,
    )
    assert res["status"] == "ok"

    svg_after = (tmp_path / svg_rel).read_text(encoding="utf-8")
    vb_m = re.search(r'viewBox="0 0 (\d+) (\d+)"', svg_after)
    assert vb_m is not None
    assert int(vb_m.group(1)) == 1500
    assert int(vb_m.group(2)) >= 1800

    g_vb = re.search(r'id="plan-ground"[^>]*data-viewbox="0\s+[\d.]+\s+([\d.]+)\s+([\d.]+)"', svg_after)
    u_vb = re.search(r'id="plan-upper"[^>]*data-viewbox="0\s+[\d.]+\s+([\d.]+)\s+([\d.]+)"', svg_after)
    assert g_vb is not None and u_vb is not None
    assert float(g_vb.group(1)) == 1500.0
    assert float(u_vb.group(1)) == 1500.0
    # Combined plan heights should reflect the expanded 1800px canvas (not shrunk back to ~900px)
    assert float(g_vb.group(2)) + float(u_vb.group(2)) >= 1650.0


def test_build_effective_badges_does_not_skip_l_shaped_room_when_overlapping_room_has_custom_pin(tmp_path: Path):
    """An L-shaped room whose bounding box encloses another room's custom pin must still get its own auto pins."""
    parser = _make_parser(tmp_path)
    parser._metadata = {
        "custom_layout": {
            "rooms": [
                {"id": "garage", "name": "Garage", "zone": "main", "x": 605, "y": 225, "width": 500, "height": 455},
                {"id": "downstairs_bath", "name": "Downstairs Bath", "zone": "main", "x": 620, "y": 350, "width": 120, "height": 100},
            ],
            "badges": [
                {"entity_id": "light.bath_vanity", "x": 670, "y": 400, "custom": True},
            ],
        }
    }
    areas_map = {
        "garage": {"name": "Garage"},
        "downstairs_bath": {"name": "Downstairs Bath"},
    }
    entities_list = [
        {"entity_id": "light.bath_vanity", "area_id": "downstairs_bath", "state": "off"},
        {"entity_id": "cover.garage_door", "area_id": "garage", "state": "closed"},
    ]

    effective = parser.build_effective_badges(areas_map, entities_list)
    eids = {b["entity_id"] for b in effective}
    assert "light.bath_vanity" in eids
    assert "cover.garage_door" in eids


