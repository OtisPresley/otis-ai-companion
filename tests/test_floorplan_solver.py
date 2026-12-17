"""Unit tests for 2D architectural floorplan constraint solver and passage-only spatial adjacency graph."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest


def test_architectural_solver_flush_walls_and_stair_alignment():
    """Verify hub-facade-and-wing packing, corridor spine, zero overlaps, and cross-floor stair alignment."""
    from custom_components.otis_ai.floorplan_solver import solve_architectural_floorplan

    zones = {
        "main": [
            {"id": "foyer", "name": "Foyer", "entities": []},
            {"id": "study", "name": "Study", "entities": []},
            {"id": "dining_room", "name": "Dining Room", "entities": []},
            {"id": "great_room", "name": "Great Room", "entities": []},
            {"id": "mudroom", "name": "Mudroom", "entities": []},
            {"id": "downstairs_bath", "name": "Downstairs Bath", "entities": []},
            {"id": "garage", "name": "Garage", "entities": ["cover.large_garage", "cover.small_garage"]},
        ],
        "upper": [
            {"id": "gym", "name": "Gym", "entities": []},
            {"id": "hallway", "name": "Hallway", "entities": []},
            {"id": "theater", "name": "Theater", "entities": []},
            {"id": "amys_office", "name": "Amy's Office", "entities": []},
            {"id": "laundry_room", "name": "Laundry Room", "entities": []},
            {"id": "guest_room", "name": "Guest Room", "entities": []},
            {"id": "master_bath", "name": "Master Bath", "entities": []},
            {"id": "master", "name": "Master", "entities": []},
        ],
        "outdoor": [
            {"id": "frontyard", "name": "Frontyard", "entities": []},
            {"id": "backyard", "name": "Backyard", "entities": []},
        ],
    }

    metadata = {
        "walkthrough_adjacencies": [
            ["frontyard", "foyer"],
            ["foyer", "study"],
            ["foyer", "dining_room"],
            ["foyer", "great_room"],
            ["dining_room", "great_room"],
            ["great_room", "mudroom"],
            ["mudroom", "downstairs_bath"],
            ["mudroom", "garage"],
            ["mudroom", "backyard"],
            ["mudroom", "gym"],
            ["gym", "hallway"],
            ["hallway", "theater"],
            ["hallway", "amys_office"],
            ["hallway", "laundry_room"],
            ["hallway", "guest_room"],
            ["hallway", "master"],
            ["master", "master_bath"],
        ],
        "walkthrough_features": {
            "room_shapes": {
                "great_room": {"shape": "wide", "size": "large", "sub_zones": ["Living Area", "Kitchen", "Breakfast Nook"]},
                "downstairs_bath": {"shape": "square", "size": "small", "sub_zones": ["Powder Room"]},
                "garage": {"shape": "tall", "size": "large", "sub_zones": ["Large 2-Car Bay", "Small Bay"]},
                "hallway": {"shape": "corridor", "size": "large"},
                "master": {"shape": "square", "size": "large"},
            },
            "directional_connections": [
                {"from": "frontyard", "to": "foyer", "side": "top", "type": "door"},
                {"from": "foyer", "to": "study", "side": "right", "type": "door"},
                {"from": "foyer", "to": "dining_room", "side": "left", "type": "open"},
                {"from": "foyer", "to": "great_room", "side": "top", "type": "open"},
                {"from": "great_room", "to": "mudroom", "side": "right", "type": "door"},
                {"from": "mudroom", "to": "downstairs_bath", "side": "bottom", "type": "door"},
                {"from": "mudroom", "to": "garage", "side": "right", "type": "door"},
                {"from": "mudroom", "to": "backyard", "side": "top", "type": "door"},
                {"from": "mudroom", "to": "gym", "side": "top", "type": "stairs"},
            ],
            "stairs": [
                {"room": "mudroom", "direction": "up", "label": "Back Stairs (UP)", "paired_room": "gym"},
                {"room": "gym", "direction": "down", "label": "Stair Landing (DN)", "paired_room": "mudroom"},
            ],
        },
    }

    layout, verified_edges = solve_architectural_floorplan(zones, metadata)

    def _room_rects(r: dict) -> list[tuple[int, int, int, int]]:
        """Decompose a rect or 6-vertex L-polygon room into its exact non-overlapping rectangular sub-areas."""
        poly = r.get("polygon")
        if isinstance(poly, list) and len(poly) == 6:
            # Clockwise L-polygon with top-left notch: (x_main, y_top), (x_r, y_top), (x_r, y_bot), (x_l, y_bot), (x_l, y_notch), (x_main, y_notch)
            xs = sorted({int(p[0]) for p in poly})
            ys = sorted({int(p[1]) for p in poly})
            if len(xs) == 3 and len(ys) == 3:
                return [
                    (xs[1], ys[0], xs[2] - xs[1], ys[2] - ys[0]),  # full-height East leg
                    (xs[0], ys[1], xs[1] - xs[0], ys[2] - ys[1]),  # lower-West L-leg
                ]
        return [(int(r["x"]), int(r["y"]), int(r["width"]), int(r["height"]))]

    # 1. Verify zero true interior overlap among all placed rooms (including L-shaped polygons!) on the same plan
    for plan_rooms in ([*layout["main"], *layout["outdoor"]], layout["upper"]):
        for i in range(len(plan_rooms)):
            r1 = plan_rooms[i]
            for j in range(i + 1, len(plan_rooms)):
                r2 = plan_rooms[j]
                for ax, ay, aw, ah in _room_rects(r1):
                    for bx, by, bw, bh in _room_rects(r2):
                        overlaps = ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah
                        assert not overlaps, f"Overlap between {r1['id']} and {r2['id']}"

    main_by_id = {r["id"]: r for r in layout["main"]}
    out_by_id = {r["id"]: r for r in layout["outdoor"]}
    up_by_id = {r["id"]: r for r in layout["upper"]}

    # 2. Verify Backyard is North (top) and Frontyard is South (bottom)
    assert out_by_id["backyard"]["y"] < main_by_id["great_room"]["y"]
    assert out_by_id["frontyard"]["y"] >= main_by_id["foyer"]["y"] + main_by_id["foyer"]["height"]

    # 3. Standard rectangular home (no L-shape/between_rooms evidence) packs [Dining | Foyer | Study] horizontally flush along Great Room
    gr_bot = main_by_id["great_room"]["y"] + main_by_id["great_room"]["height"]
    assert main_by_id["dining_room"]["y"] == gr_bot
    assert main_by_id["foyer"]["y"] == gr_bot
    assert main_by_id["study"]["y"] == gr_bot
    assert not main_by_id["garage"].get("is_l_shape")
    assert not up_by_id["master"].get("is_l_shape")

    # 4. Verify Upper Back Stairs bay aligns closely over Ground Mudroom stairs
    mud_cx = main_by_id["mudroom"]["x"] + main_by_id["mudroom"]["width"] / 2.0
    u_back_sb = next(b for b in (up_by_id["hallway"].get("stairwell_bays") or []) if b.get("anchor") == "back")
    assert abs((u_back_sb["x"] + u_back_sb["width"] / 2.0) - mud_cx) <= 25
    assert up_by_id["gym"]["x"] == u_back_sb["x"] + u_back_sb["width"]

    # 5. Verify rectangular Garage received 2 bay doors and zero false double doors on Theater
    garage_doors = main_by_id["garage"].get("doors", [])
    assert sum(1 for d in garage_doors if (d.get("door_type") if isinstance(d, dict) else str(d[-1])).lower() == "garage") == 2
    assert not any((d.get("door_type") if isinstance(d, dict) else d[-1]) == "double" for d in (up_by_id["theater"].get("doors") or []))
    assert len(verified_edges) >= 15


@pytest.mark.asyncio
async def test_spatial_graph_passage_only_eliminates_false_wall_and_grid_edges():
    """Verify SpatialGraphManager connects only verified passages, never solid walls or 16px grid gaps."""
    from custom_components.otis_ai.spatial_manager import SpatialGraphManager

    areas = [
        SimpleNamespace(id=aid, name=aid.replace("_", " ").title())
        for aid in ("foyer", "study", "dining_room", "great_room", "mudroom", "downstairs_bath", "garage", "gym", "hallway")
    ]
    hass = SimpleNamespace(config=SimpleNamespace(path=lambda *p: "/tmp"))
    sm = SpatialGraphManager(hass)
    sm._loaded = True
    sm.async_save = AsyncMock()

    # Even if Study and Downstairs Bath touch along a solid wall, passage_connections has NO door between them
    room_bounds = {
        "study": {"zone": "main", "x": 600, "y": 355, "width": 160, "height": 90},
        "downstairs_bath": {"zone": "main", "x": 760, "y": 355, "width": 160, "height": 90},
        "mudroom": {"zone": "main", "x": 760, "y": 225, "width": 160, "height": 130},
        "foyer": {"zone": "main", "x": 460, "y": 355, "width": 140, "height": 140},
        "gym": {"zone": "upper", "x": 850, "y": 805, "width": 220, "height": 155},
        "hallway": {"zone": "upper", "x": 180, "y": 960, "width": 890, "height": 72},
    }
    passages = [
        {"area_1": "foyer", "area_2": "study", "type": "door"},
        {"area_1": "downstairs_bath", "area_2": "mudroom", "type": "door"},
        {"area_1": "gym", "area_2": "mudroom", "type": "stairs"},
        {"area_1": "gym", "area_2": "hallway", "type": "door"},
    ]

    fake_reg = SimpleNamespace(async_list_areas=lambda: areas)
    with patch("custom_components.otis_ai.spatial_manager.ar.async_get", return_value=fake_reg):
        graph = await sm.async_reevaluate_from_floorplan(room_bounds, passage_connections=passages)

    adj = graph["adjacencies"]
    assert "foyer" in adj["study"]
    assert "downstairs_bath" not in adj["study"]
    assert "mudroom" not in adj["foyer"]
    assert "gym" in adj["mudroom"]


def test_solver_odometry_facade_protrusion_dual_stairs_and_ensuite_endcap():
    """Verify odometry-driven ground facade ordering, front protrusion, dual stairs, across-hall side, and en-suite end-cap."""
    from custom_components.otis_ai.floorplan_solver import solve_architectural_floorplan

    zones = {
        "outdoor": [
            {"id": "frontyard", "name": "Frontyard", "entities": []},
            {"id": "backyard", "name": "Backyard", "entities": []},
        ],
        "main": [
            {"id": "foyer", "name": "Foyer", "entities": []},
            {"id": "study", "name": "Study", "entities": []},
            {"id": "dining_room", "name": "Dining Room", "entities": []},
            {"id": "great_room", "name": "Great Room", "entities": []},
            {"id": "mudroom", "name": "Mudroom", "entities": []},
            {"id": "downstairs_bath", "name": "Downstairs Bath", "entities": []},
            {"id": "garage", "name": "Garage", "entities": ["cover.garage_main", "cover.garage_small"]},
        ],
        "upper": [
            {"id": "gym", "name": "Gym", "entities": []},
            {"id": "hallway", "name": "Hallway", "entities": []},
            {"id": "theater", "name": "Theater", "entities": []},
            {"id": "office", "name": "Office", "entities": []},
            {"id": "laundry_room", "name": "Laundry Room", "entities": []},
            {"id": "guest_room", "name": "Guest Room", "entities": []},
            {"id": "master", "name": "Master", "entities": []},
            {"id": "master_bath", "name": "Master Bath", "entities": []},
        ],
    }
    metadata = {
        "transcripts": [
            "We have the guest bedroom. We're going to go across the hall into the master bedroom."
        ],
        "walkthrough_features": {
            "room_shapes": {
                "foyer": {"shape": "wide", "size": "large", "centroid_x_ft": 140.0, "centroid_y_ft": -43.0},
                "study": {"shape": "tall", "size": "medium", "centroid_x_ft": 120.0, "centroid_y_ft": -50.0},
                "dining_room": {"shape": "wide", "size": "medium", "centroid_x_ft": 150.0, "centroid_y_ft": -42.0},
                "great_room": {"shape": "wide", "size": "large", "centroid_x_ft": 160.0, "centroid_y_ft": -19.0},
                "hallway": {"shape": "corridor", "size": "large"},
                "garage": {"shape": "wide", "size": "large", "is_l_shape": True},
                "master": {"shape": "wide", "size": "large", "is_l_shape": True},
                "master_bath": {"shape": "tall", "size": "small"},
            },
            "topology_hints": {
                "l_shape_rooms": [
                    {"room": "garage", "notch": "top-left"},
                    {"room": "master", "notch": "top-left"},
                ],
                "between_rooms": [{"room": "dining_room", "between": ["study", "great_room"]}],
                "wrap_porch_rooms": ["study"],
                "double_doors": [{"from": "theater", "to": "hallway"}],
                "ensuite_subrooms": [
                    {"parent": "guest_room", "subrooms": [{"name": "Walk-In Closet", "side": "left"}, {"name": "Guest Bath", "side": "left"}]}
                ],
            },
            "stairs": [
                {"room": "mudroom", "direction": "up", "label": "Back Stairs (UP ↗)", "paired_room": "gym"},
                {"room": "gym", "direction": "down", "label": "Stair Landing (DN ↙)", "paired_room": "mudroom"},
            ],
            "directional_connections": [
                {"from": "frontyard", "to": "foyer", "side": "top", "type": "door"},
                {"from": "foyer", "to": "study", "side": "right", "type": "door"},  # noisy side overridden by odometry centroid_x
                {"from": "foyer", "to": "dining_room", "side": "left", "type": "door"},
                {"from": "dining_room", "to": "great_room", "side": "top", "type": "open"},
                {"from": "great_room", "to": "mudroom", "side": "right", "type": "door"},
                {"from": "mudroom", "to": "garage", "side": "right", "type": "door"},
                {"from": "mudroom", "to": "gym", "side": "top", "type": "stairs"},
                {"from": "gym", "to": "hallway", "side": "bottom", "type": "door"},
                {"from": "hallway", "to": "theater", "side": "left", "type": "door"},
                {"from": "hallway", "to": "office", "side": "right", "type": "door"},
                {"from": "hallway", "to": "laundry_room", "side": "top", "type": "door"},
                {"from": "hallway", "to": "guest_room", "side": "top", "type": "door"},
                {"from": "hallway", "to": "master", "side": "bottom", "type": "door"},
                {"from": "master", "to": "master_bath", "side": "left", "type": "door"},
            ],
        },
        "walkthrough_adjacencies": [],
    }

    layout, edges = solve_architectural_floorplan(zones, metadata)
    main_by_id = {r["id"]: r for r in layout["main"]}
    upper_by_id = {r["id"]: r for r in layout["upper"]}
    out_by_id = {r["id"]: r for r in layout["outdoor"]}

    # 1. Ground floor: Dining Room sits between Great Room (North) and Study (South); Foyer extends flush to Great Room;
    # Front Stairs sit East of Foyer; Study protrudes forward with Wrap-Around Covered Front Porch!
    gr_bot = main_by_id["great_room"]["y"] + main_by_id["great_room"]["height"]
    assert main_by_id["dining_room"]["y"] == gr_bot
    assert main_by_id["study"]["y"] == main_by_id["dining_room"]["y"] + main_by_id["dining_room"]["height"]
    assert main_by_id["foyer"]["y"] == gr_bot
    assert main_by_id["study"]["y"] + main_by_id["study"]["height"] > main_by_id["foyer"]["y"] + main_by_id["foyer"]["height"]
    assert len(main_by_id["foyer"].get("stairwell_bays") or []) == 1
    assert out_by_id["frontyard"].get("front_porch_polygon") is not None

    # 1b. L-Shaped Garage + Mudroom running from Backyard into L-leg + Back Stairs & Downstairs Bath between them
    assert main_by_id["garage"].get("is_l_shape") is True
    assert len(main_by_id["garage"].get("polygon") or []) == 6
    assert main_by_id["mudroom"]["y"] == main_by_id["great_room"]["y"]
    assert main_by_id["downstairs_bath"]["x"] == main_by_id["mudroom"]["x"] + main_by_id["mudroom"]["width"]
    assert len(main_by_id["mudroom"].get("stairwell_bays") or []) == 1

    # 2. Both staircases exist in verified passage edges
    stair_edges = {(e["area_1"], e["area_2"]) for e in edges if e["type"] == "stairs"}
    assert ("gym", "mudroom") in stair_edges
    assert ("foyer", "hallway") in stair_edges

    # 3. Upper floor: Guest Room & Laundry on North (above Hallway), Master on South (across from Guest Room!)
    hall_y = upper_by_id["hallway"]["y"]
    hall_h = upper_by_id["hallway"]["height"]
    assert upper_by_id["guest_room"]["y"] < hall_y
    assert upper_by_id["laundry_room"]["y"] < hall_y
    assert upper_by_id["office"]["y"] < hall_y
    assert upper_by_id["gym"]["y"] < hall_y
    assert upper_by_id["master"]["y"] > hall_y
    assert upper_by_id["theater"]["y"] > hall_y

    # 4. L-Shaped Master wraps around Master Bath, which extends halfway across the West end of Hallway and connects ONLY to Master
    assert upper_by_id["master"].get("is_l_shape") is True
    assert len(upper_by_id["master"].get("polygon") or []) == 6
    assert upper_by_id["master"]["label_x"] >= upper_by_id["hallway"]["x"] + 10
    mb = upper_by_id["master_bath"]
    assert mb["x"] + mb["width"] == upper_by_id["hallway"]["x"]
    assert mb["y"] == hall_y + hall_h // 2
    mb_edges = [e for e in edges if "master_bath" in (e["area_1"], e["area_2"])]
    assert len(mb_edges) == 1
    assert {"master", "master_bath"} == {mb_edges[0]["area_1"], mb_edges[0]["area_2"]}

    # 5. Theater has double doors into Hallway; Back & Front stairwell bays + Upper Balcony exist
    theater_doors = upper_by_id["theater"].get("doors") or []
    assert any((d.get("door_type") if isinstance(d, dict) else d[-1]) == "double" for d in theater_doors)
    bays = upper_by_id["hallway"].get("stairwell_bays") or []
    assert len(bays) == 2
    back_bay = next(b for b in bays if b["anchor"] == "back")
    assert upper_by_id["office"]["x"] + upper_by_id["office"]["width"] == back_bay["x"]
    assert back_bay["x"] + back_bay["width"] == upper_by_id["gym"]["x"]
    assert upper_by_id["gym"].get("suppress_internal_stairs") is True
    assert upper_by_id["hallway"].get("upper_porch_box") is not None


def test_svg_renderer_l_polygons_2pass_doors_no_bullets_and_visual_deck_spa():
    """Verify SVG renders L-polygons, 2-pass openings overlay, visual deck+hot tub+pool, subrooms, and zero bullet points."""
    from unittest.mock import MagicMock
    from custom_components.otis_ai.floorplan_parser import FloorplanParser
    from custom_components.otis_ai.floorplan_solver import solve_architectural_floorplan

    zones = {
        "outdoor": [
            {"id": "frontyard", "name": "Frontyard", "entities": []},
            {"id": "backyard", "name": "Backyard", "entities": ["switch.pool_pump"], "sub_zones": ["Hot Tub", "Deck & Grill"]},
        ],
        "main": [
            {"id": "foyer", "name": "Foyer", "entities": []},
            {"id": "study", "name": "Study", "entities": []},
            {"id": "dining_room", "name": "Dining Room", "entities": []},
            {"id": "great_room", "name": "Great Room", "entities": [], "sub_zones": ["Living Area", "Kitchen"]},
            {"id": "mudroom", "name": "Mudroom", "entities": []},
            {"id": "downstairs_bath", "name": "Downstairs Bath", "entities": []},
            {"id": "garage", "name": "Garage", "entities": ["cover.garage_large", "cover.garage_small"]},
        ],
        "upper": [
            {"id": "gym", "name": "Gym", "entities": []},
            {"id": "hallway", "name": "Hallway", "entities": []},
            {"id": "theater", "name": "Theater", "entities": []},
            {"id": "office", "name": "Office", "entities": []},
            {"id": "laundry_room", "name": "Laundry Room", "entities": []},
            {"id": "guest_room", "name": "Guest Room", "entities": [], "sub_zones": ["Ensuite Guest Bath"]},
            {"id": "master", "name": "Master", "entities": []},
            {"id": "master_bath", "name": "Master Bath", "entities": []},
        ],
    }
    metadata = {
        "transcripts": ["We have the guest bedroom. We're going to go across the hall into the master bedroom."],
        "walkthrough_features": {
            "room_shapes": {
                "foyer": {"shape": "wide", "size": "large", "centroid_x_ft": 140.0, "centroid_y_ft": -43.0},
                "study": {"shape": "tall", "size": "medium", "centroid_x_ft": 120.0, "centroid_y_ft": -50.0},
                "dining_room": {"shape": "wide", "size": "medium", "centroid_x_ft": 150.0, "centroid_y_ft": -42.0},
                "great_room": {"shape": "wide", "size": "large", "centroid_x_ft": 160.0, "centroid_y_ft": -19.0},
                "hallway": {"shape": "corridor", "size": "large"},
                "garage": {"shape": "wide", "size": "large", "is_l_shape": True},
                "master": {"shape": "wide", "size": "large", "is_l_shape": True},
                "master_bath": {"shape": "tall", "size": "small"},
            },
            "topology_hints": {
                "l_shape_rooms": [
                    {"room": "garage", "notch": "top-left"},
                    {"room": "master", "notch": "top-left"},
                ],
                "between_rooms": [{"room": "dining_room", "between": ["study", "great_room"]}],
                "wrap_porch_rooms": ["study"],
                "double_doors": [{"from": "theater", "to": "hallway"}],
                "ensuite_subrooms": [
                    {"parent": "guest_room", "subrooms": [{"name": "Walk-In Closet", "side": "left"}, {"name": "Guest Bath", "side": "left"}]}
                ],
            },
            "stairs": [
                {"room": "mudroom", "direction": "up", "label": "Back Stairs (UP ↗)", "paired_room": "gym"},
                {"room": "gym", "direction": "down", "label": "Stair Landing (DN ↙)", "paired_room": "mudroom"},
            ],
            "directional_connections": [
                {"from": "frontyard", "to": "foyer", "side": "top", "type": "door"},
                {"from": "foyer", "to": "study", "side": "left", "type": "door"},
                {"from": "foyer", "to": "dining_room", "side": "left", "type": "door"},
                {"from": "dining_room", "to": "great_room", "side": "top", "type": "open"},
                {"from": "great_room", "to": "mudroom", "side": "right", "type": "door"},
                {"from": "mudroom", "to": "downstairs_bath", "side": "right", "type": "door"},
                {"from": "mudroom", "to": "garage", "side": "right", "type": "door"},
                {"from": "mudroom", "to": "backyard", "side": "top", "type": "door"},
                {"from": "mudroom", "to": "gym", "side": "top", "type": "stairs"},
                {"from": "gym", "to": "hallway", "side": "bottom", "type": "door"},
                {"from": "hallway", "to": "theater", "side": "left", "type": "door"},
                {"from": "hallway", "to": "office", "side": "right", "type": "door"},
                {"from": "hallway", "to": "laundry_room", "side": "top", "type": "door"},
                {"from": "hallway", "to": "guest_room", "side": "top", "type": "door"},
                {"from": "hallway", "to": "master", "side": "bottom", "type": "door"},
                {"from": "master", "to": "master_bath", "side": "left", "type": "door"},
            ],
        },
        "walkthrough_adjacencies": [],
    }
    layout, _ = solve_architectural_floorplan(zones, metadata)
    parser = FloorplanParser(MagicMock())
    svg = parser._render_svg_markup(layout, entities=[], theme="cyberpunk")

    # 1. Zero bullet points rendered
    assert 'class="subzone-pill"' not in svg
    assert "▪ " not in svg
    # 2. L-shaped polygons rendered for Garage and Master
    assert svg.count("<polygon ") >= 3  # Garage L, Master L, Wrap-Around Front Porch
    # 3. 2-pass openings overlay renders doors AFTER room shells (tagged by zone for Outdoor Only dimming!)
    assert svg.count("openings-overlay") == 3
    assert svg.index('id="area-hallway"') < svg.rindex("openings-overlay")
    # 4. Visual Backyard Deck + Built-In Hot Tub + Pool + Attached Guest Bath & Walk-In Closet
    assert 'data-feature="deck"' in svg
    assert "HOT TUB" in svg
    assert 'data-feature="pool"' in svg
    assert "Guest Bath" in svg
    assert "Walk-In Closet" in svg
    assert "COVERED WRAP-AROUND FRONT PORCH" in svg
