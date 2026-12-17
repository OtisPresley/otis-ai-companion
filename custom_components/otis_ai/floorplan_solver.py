"""Constraint-Based 2D Architectural Floor Plan & Shared-Wall Layout Solver for Otis AI Companion.

Synthesizes non-overlapping, flush-wall 2D room footprints (x, y, width, height) per floor
from 100% local walkthrough telemetry (speech timestamps, 8-FPS optical-flow trajectory,
and multi-wall Vision VLM features) with:
- Zero hardcoded house/room coordinates
- Hub-and-wing & corridor-spine multi-room shared-wall packing (eliminating 4-column grid collisions)
- Cross-floor staircase vertical (X) registration & horizontal chirality alignment
- Reconciled shared-wall doorways/archways, multi-bay garage doors, and true exterior-only windows
"""
from __future__ import annotations

from collections import defaultdict
import re
from typing import Any

from .spatial_manager import normalize_area_key

CANVAS_WIDTH = 1300
MIN_MARGIN_X = 60
MAX_CANVAS_X = 1240


def _shift_box_x(box: dict[str, Any], dx: int) -> None:
    """Translate a placed room box, its label anchor, optional polygon, and attached subrooms horizontally."""
    if dx == 0:
        return
    box["x"] = int(box["x"]) + dx
    if box.get("label_x") is not None:
        box["label_x"] = int(box["label_x"]) + dx
    if isinstance(box.get("polygon"), list):
        box["polygon"] = [(int(px) + dx, int(py)) for px, py in box["polygon"]]
    if isinstance(box.get("attached_subrooms"), list):
        for sr in box["attached_subrooms"]:
            if isinstance(sr, dict) and "x" in sr:
                sr["x"] = int(sr["x"]) + dx
    if isinstance(box.get("stairwell_bays"), list):
        for sb in box["stairwell_bays"]:
            if isinstance(sb, dict) and "x" in sb:
                sb["x"] = int(sb["x"]) + dx
    if isinstance(box.get("upper_porch_box"), dict) and "x" in box["upper_porch_box"]:
        box["upper_porch_box"]["x"] = int(box["upper_porch_box"]["x"]) + dx


def _room_wall_segments(room: dict[str, Any]) -> list[tuple[str, int, int, int]]:
    """Return list of orthogonal wall segments (side, fixed_coord, start, end) for a rect or clockwise L-polygon."""
    poly = room.get("polygon")
    if isinstance(poly, list) and len(poly) >= 4:
        segs: list[tuple[str, int, int, int]] = []
        n = len(poly)
        for i in range(n):
            x1, y1 = int(poly[i][0]), int(poly[i][1])
            x2, y2 = int(poly[(i + 1) % n][0]), int(poly[(i + 1) % n][1])
            if y1 == y2 and x1 != x2:
                # Clockwise polygon: moving right -> top wall, moving left -> bottom wall
                side = "top" if x2 > x1 else "bottom"
                segs.append((side, y1, min(x1, x2), max(x1, x2)))
            elif x1 == x2 and y1 != y2:
                # Clockwise polygon: moving down -> right wall, moving up -> left wall
                side = "right" if y2 > y1 else "left"
                segs.append((side, x1, min(y1, y2), max(y1, y2)))
        return segs
    rx, ry, rw, rh = int(room["x"]), int(room["y"]), int(room["width"]), int(room["height"])
    return [
        ("top", ry, rx, rx + rw),
        ("right", rx + rw, ry, ry + rh),
        ("bottom", ry + rh, rx, rx + rw),
        ("left", rx, ry, ry + rh),
    ]


def _find_shared_wall_segment(
    host: dict[str, Any],
    guest: dict[str, Any],
    gap_tol: int = 8,
) -> tuple[str, int, int, int] | None:
    """Find the longest overlapping shared wall segment between host and guest (supporting L-polygons).

    Returns (host_side, fixed_wall_coord, overlap_start, overlap_end) or None.
    """
    opp = {"top": "bottom", "bottom": "top", "left": "right", "right": "left"}
    best: tuple[int, str, int, int, int] | None = None
    h_segs = _room_wall_segments(host)
    g_segs = _room_wall_segments(guest)
    for hs, hc, h1, h2 in h_segs:
        for gs, gc, g1, g2 in g_segs:
            if gs != opp[hs]:
                continue
            tol = gap_tol if hs in ("top", "bottom") else 8
            if abs(hc - gc) > tol:
                continue
            ov_start = max(h1, g1)
            ov_end = min(h2, g2)
            ov_len = ov_end - ov_start
            if ov_len >= 24:
                if best is None or ov_len > best[0]:
                    best = (ov_len, hs, hc, ov_start, ov_end)
    if best is None:
        return None
    return (best[1], best[2], best[3], best[4])


def _estimate_room_dims(
    room: dict[str, Any],
    shape_prof: dict[str, Any],
    degree: int,
    is_primary_hub: bool = False,
) -> tuple[int, int]:
    """Compute proportional pixel (width, height) from local VLM ft estimates, odometry shape, and sub-zones."""
    shape = str(shape_prof.get("shape") or "square").lower()
    size = str(shape_prof.get("size") or "medium").lower()
    sub_zones = shape_prof.get("sub_zones") or room.get("sub_zones") or []
    entities = room.get("entities") or []
    zone = str(room.get("zone") or "main").lower()

    if zone == "outdoor":
        return (560, 125)

    if shape == "corridor":
        return (440, 74)

    # Check VLM metric estimate first (13 px / ft architectural scale)
    w_ft = shape_prof.get("width_ft")
    d_ft = shape_prof.get("depth_ft")
    if isinstance(w_ft, (int, float)) and isinstance(d_ft, (int, float)) and w_ft >= 5 and d_ft >= 5:
        base_w = int(max(130, min(460, round(float(w_ft) * 12.5))))
        base_h = int(max(95, min(320, round(float(d_ft) * 11.5))))
    else:
        table = {
            ("wide", "large"): (380, 210),
            ("wide", "medium"): (270, 145),
            ("wide", "small"): (195, 110),
            ("tall", "large"): (240, 310),
            ("tall", "medium"): (175, 190),
            ("tall", "small"): (145, 145),
            ("square", "large"): (285, 205),
            ("square", "medium"): (205, 145),
            ("square", "small"): (155, 105),
        }
        base_w, base_h = table.get((shape, size), (210, 145))

    # Open-concept multi-zone spaces (e.g., living + kitchen + nook) need generous width for sub-zones & shared walls
    if is_primary_hub or len(sub_zones) >= 2:
        if size == "large":
            base_w = max(base_w, 420 if is_primary_hub else 260)
            base_h = max(base_h, 215)

    # Multi-bay garage spaces (exclude window shades/blinds cover.* entities that are not garage doors!)
    garage_cover_count = sum(
        1 for e in entities if isinstance(e, str) and e.startswith("cover.") and "garage" in e.lower()
    )
    if garage_cover_count >= 2 or any("bay" in str(s).lower() or "car" in str(s).lower() for s in sub_zones):
        base_w = max(base_w, 250)
        base_h = max(base_h, 340)

    if degree <= 1 and size == "small":
        base_w = min(base_w, 170)
        base_h = min(base_h, 105)

    return (int(base_w), int(base_h))


def _build_passage_lookup(
    dir_conns: list[dict[str, Any]],
    adjacencies: list[list[str]],
) -> tuple[dict[str, list[str]], dict[tuple[str, str], str], dict[tuple[str, str], str]]:
    """Build normalized neighbor list, connection type lookup, and directional side hint lookup."""
    nbrs: dict[str, list[str]] = defaultdict(list)
    conn_types: dict[tuple[str, str], str] = {}
    dir_sides: dict[tuple[str, str], str] = {}
    opposite = {"top": "bottom", "bottom": "top", "left": "right", "right": "left"}

    for dc in dir_conns or []:
        if not isinstance(dc, dict):
            continue
        a = normalize_area_key(str(dc.get("from") or ""))
        b = normalize_area_key(str(dc.get("to") or ""))
        if not a or not b or a == b:
            continue
        ctype = str(dc.get("type") or "door").lower()
        side = str(dc.get("side") or "").lower()
        if b not in nbrs[a]:
            nbrs[a].append(b)
        if a not in nbrs[b]:
            nbrs[b].append(a)
        pair = (min(a, b), max(a, b))
        if ctype == "stairs" or pair not in conn_types:
            conn_types[pair] = ctype
        if side in opposite:
            # Preserve the primary entry direction (first occurrence) so return-exit transitions do not overwrite it
            dir_sides.setdefault((a, b), side)
            dir_sides.setdefault((b, a), opposite[side])

    for pair_raw in adjacencies or []:
        if isinstance(pair_raw, (list, tuple)) and len(pair_raw) == 2:
            a = normalize_area_key(str(pair_raw[0]))
            b = normalize_area_key(str(pair_raw[1]))
            if a and b and a != b:
                if b not in nbrs[a]:
                    nbrs[a].append(b)
                if a not in nbrs[b]:
                    nbrs[b].append(a)
                pair = (min(a, b), max(a, b))
                conn_types.setdefault(pair, "door")

    return nbrs, conn_types, dir_sides


def _extract_across_hall_pairs(
    dir_conns: list[dict[str, Any]],
    transcripts: list[str] | None,
    by_key: dict[str, dict[str, Any]],
) -> list[tuple[str, str]]:
    """Extract room pairs explicitly described as 'across the hall' from each other."""
    pairs: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    for dc in dir_conns or []:
        if not isinstance(dc, dict):
            continue
        af = normalize_area_key(str(dc.get("across_from") or ""))
        to_k = normalize_area_key(str(dc.get("to") or ""))
        if af and to_k and af != to_k and af in by_key and to_k in by_key:
            key = (min(af, to_k), max(af, to_k))
            if key not in seen:
                seen.add(key)
                pairs.append((af, to_k))

    full_text = " ".join(str(t) for t in (transcripts or []) if t).lower()
    if full_text and any(kw in full_text for kw in ("across the hall", "across from", "other side of the hall")):
        # Build token aliases for each upper-floor room
        aliases: list[tuple[str, str]] = []
        for k, r in by_key.items():
            name_low = str(r.get("name") or k).lower().strip()
            for cand in {name_low, k.replace("_", " "), name_low.replace("room", "bedroom").strip()}:
                if len(cand) >= 4:
                    aliases.append((cand, k))
        aliases.sort(key=lambda x: -len(x[0]))

        for m in re.finditer(r"across\s+(?:the\s+hall|from)|other\s+side\s+of\s+the\s+hall", full_text):
            before = full_text[max(0, m.start() - 120) : m.start()]
            after = full_text[m.end() : min(len(full_text), m.end() + 90)]
            prev_hits: list[tuple[int, str]] = []
            next_hits: list[tuple[int, str]] = []
            for phrase, rk in aliases:
                p_idx = before.rfind(phrase)
                if p_idx >= 0:
                    prev_hits.append((p_idx + len(phrase), rk))
                n_idx = after.find(phrase)
                if n_idx >= 0:
                    next_hits.append((n_idx, rk))
            if prev_hits and next_hits:
                r_before = max(prev_hits, key=lambda x: x[0])[1]
                r_after = min(next_hits, key=lambda x: x[0])[1]
                if r_before != r_after:
                    key = (min(r_before, r_after), max(r_before, r_after))
                    if key not in seen:
                        seen.add(key)
                        pairs.append((r_before, r_after))
    return pairs


def _solve_corridor_floor(
    rooms: list[dict[str, Any]],
    shapes_map: dict[str, dict[str, Any]],
    nbrs: dict[str, list[str]],
    stair_room_keys: set[str],
    base_y: int,
    target_stair_center_x: float | None = None,
    dir_sides: dict[tuple[str, str], str] | None = None,
    across_pairs: list[tuple[str, str]] | None = None,
    front_stair_center_x: float | None = None,
    front_porch_span: tuple[int, int] | None = None,
    topology_hints: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Solve a floor organized around a central circulation corridor/hallway spine.

    Uses directional transitions, explicit 'across the hall' cues, evidence-driven
    L-shaped suite polygons (only when detected by VLM/odometry/Stage 3.5), en-suite
    leaf isolation, and cross-floor stairwell alignment.
    """
    by_key = {normalize_area_key(r["id"]): r for r in rooms}
    order_idx = {normalize_area_key(r["id"]): idx for idx, r in enumerate(rooms)}
    dir_sides = dir_sides or {}
    across_pairs = across_pairs or []
    topology_hints = topology_hints or {}

    # Identify corridor spine (explicit corridor shape or highest-degree circulation hub)
    corridor_key = next(
        (
            k
            for k, r in by_key.items()
            if str((shapes_map.get(k) or {}).get("shape") or "").lower() == "corridor"
            or "hall" in k
            or "corridor" in k
        ),
        None,
    )
    if corridor_key is None:
        corridor_key = max(by_key.keys(), key=lambda k: len([n for n in nbrs.get(k, []) if n in by_key]))

    other_keys = [k for k in by_key if k != corridor_key]
    other_keys.sort(key=lambda k: order_idx.get(k, 999))

    # Separate true en-suite leaf rooms that connect ONLY to a single non-corridor parent room
    # (never directly to the hallway — e.g. Master Bath entered exclusively from Master Bedroom).
    ensuite_of: dict[str, list[str]] = defaultdict(list)
    ensuite_leaves: set[str] = set()
    for k in other_keys:
        same_floor_nbrs = [n for n in nbrs.get(k, []) if n in by_key]
        if (
            len(same_floor_nbrs) == 1
            and same_floor_nbrs[0] != corridor_key
            and any(tag in k for tag in ("bath", "closet", "dressing", "ensuite", "suite"))
        ):
            parent_k = same_floor_nbrs[0]
            ensuite_of[parent_k].append(k)
            ensuite_leaves.add(k)

    corridor_rooms = [k for k in other_keys if k not in ensuite_leaves]

    # Build dimensions per room
    dims_by_key: dict[str, tuple[int, int]] = {}
    for k, r in by_key.items():
        prof = shapes_map.get(k) or shapes_map.get(r["id"]) or {}
        deg = len([n for n in nbrs.get(k, []) if n in by_key])
        w_px, h_px = _estimate_room_dims(r, prof, deg, is_primary_hub=False)
        if k != corridor_key:
            h_px = 155 if str(prof.get("size") or "") != "large" else 175
        dims_by_key[k] = (w_px, h_px)

    # Assign corridor-adjacent rooms to North (top) vs South (bot) side using directional signals + across-the-hall cues
    across_map: dict[str, list[str]] = defaultdict(list)
    for a, b in across_pairs:
        if a in by_key and b in by_key:
            across_map[a].append(b)
            across_map[b].append(a)

    side_choice: dict[str, str] = {}
    top_w_sum = 0
    bot_w_sum = 0
    for k in corridor_rooms:
        # 1. Stair-landing room anchors on North (rear) row to align with rear/mudroom stairs
        if k in stair_room_keys:
            chosen = "top"
        else:
            # 2. Explicit 'across the hall' constraint against an already-placed room
            opp_from_across = None
            for peer in across_map.get(k, []):
                if peer in side_choice:
                    opp_from_across = "bot" if side_choice[peer] == "top" else "top"
                    break
            if opp_from_across:
                chosen = opp_from_across
            else:
                # 3. Directional side from corridor -> room transition
                d_hint = dir_sides.get((corridor_key, k), "")
                if d_hint == "top":
                    chosen = "top"
                elif d_hint == "bottom":
                    chosen = "bot"
                elif d_hint == "right":
                    chosen = "top"
                elif d_hint == "left":
                    chosen = "bot"
                else:
                    chosen = "top" if top_w_sum <= bot_w_sum else "bot"

        side_choice[k] = chosen
        if chosen == "top":
            top_w_sum += dims_by_key[k][0]
        else:
            bot_w_sum += dims_by_key[k][0]

    top_keys = [k for k in corridor_rooms if side_choice.get(k) == "top"]
    bot_keys = [k for k in corridor_rooms if side_choice.get(k) == "bot"]

    # If Ground-floor stairs are on the East side of the house (target_stair_center_x > 620),
    # orient both rows so the stair-landing room sits at the East end (visit flow proceeds East -> West)!
    stair_in_top = next((k for k in top_keys if k in stair_room_keys), None)
    if stair_in_top and target_stair_center_x is not None:
        stair_idx = top_keys.index(stair_in_top)
        stair_is_left = stair_idx <= (len(top_keys) - 1) / 2.0
        if target_stair_center_x > 620 and stair_is_left:
            top_keys = list(reversed(top_keys))
            bot_keys = list(reversed(bot_keys))
        elif target_stair_center_x < 520 and not stair_is_left:
            top_keys = list(reversed(top_keys))
            bot_keys = list(reversed(bot_keys))

    top_h = max((dims_by_key[k][1] for k in top_keys), default=155)
    bot_h = max((dims_by_key[k][1] for k in bot_keys), default=155)
    corr_h = 72

    # Reserve dedicated stairwell bay widths when upper floor has back stairs (between landing & next room)
    # and/or front stairs (aligned vertically over ground front/foyer stairs on the South row).
    back_stair_bay_w = 56 if (stair_in_top and len(top_keys) >= 2) else 0
    front_stair_bay_w = 64 if (front_stair_center_x is not None and len(bot_keys) >= 2) else 0

    # Check if any en-suite leaf should cap the West or East end of the corridor
    west_cap_keys: list[str] = []
    east_cap_keys: list[str] = []
    inline_ensuites: list[tuple[str, str]] = []
    for parent_k, leaf_list in ensuite_of.items():
        p_is_west_end = (top_keys and top_keys[0] == parent_k) or (bot_keys and bot_keys[0] == parent_k)
        p_is_east_end = (top_keys and top_keys[-1] == parent_k) or (bot_keys and bot_keys[-1] == parent_k)
        if p_is_west_end:
            west_cap_keys.extend(leaf_list)
        elif p_is_east_end:
            east_cap_keys.extend(leaf_list)
        else:
            for lk in leaf_list:
                inline_ensuites.append((parent_k, lk))

    for parent_k, lk in inline_ensuites:
        if parent_k in top_keys:
            top_keys.insert(top_keys.index(parent_k), lk)
        elif parent_k in bot_keys:
            bot_keys.insert(bot_keys.index(parent_k), lk)

    west_cap_w = sum(max(120, min(165, dims_by_key[lk][0])) for lk in west_cap_keys)
    east_cap_w = sum(max(120, min(165, dims_by_key[lk][0])) for lk in east_cap_keys)

    raw_top_w = sum(dims_by_key[k][0] for k in top_keys) + back_stair_bay_w
    raw_bot_w = sum(dims_by_key[k][0] for k in bot_keys) + front_stair_bay_w
    max_row_w = max(raw_top_w, raw_bot_w, 360)

    avail_w = MAX_CANVAS_X - MIN_MARGIN_X - west_cap_w - east_cap_w
    scale_x = min(1.0, max(0.55, avail_w / float(max_row_w)))

    core_w = int(round(max_row_w * scale_x))
    start_x = max(MIN_MARGIN_X + west_cap_w, 220 + west_cap_w)
    if start_x + core_w + east_cap_w > MAX_CANVAS_X:
        start_x = max(MIN_MARGIN_X + west_cap_w, (CANVAS_WIDTH - core_w - east_cap_w + west_cap_w) // 2)

    placed_by_key: dict[str, dict[str, Any]] = {}
    stairwell_bays: list[dict[str, Any]] = []

    # 1. Place North row flush above corridor (inserting Back Stairs bay adjacent to landing room!)
    cur_x = start_x
    top_y = base_y
    back_bay_insert_idx = -1
    if back_stair_bay_w > 0 and stair_in_top in top_keys:
        s_idx = top_keys.index(stair_in_top)
        # Place stairwell bay BETWEEN the stair-landing room and its inner neighbor
        back_bay_insert_idx = s_idx if s_idx > 0 else 1

    for idx_t, k in enumerate(top_keys):
        if idx_t == back_bay_insert_idx and back_stair_bay_w > 0:
            bw = max(48, int(round(back_stair_bay_w * scale_x)))
            stairwell_bays.append(
                {
                    "id": "back_stairs_upper",
                    "label": "Back Stairs (DN ↙)",
                    "x": cur_x,
                    "y": top_y,
                    "width": bw,
                    "height": top_h,
                    "direction": "down",
                    "anchor": "back",
                }
            )
            cur_x += bw
        rw = max(120, int(round(dims_by_key[k][0] * scale_x)))
        placed_by_key[k] = {"x": cur_x, "y": top_y, "width": rw, "height": top_h}
        cur_x += rw
    top_end_x = cur_x

    # 2. Place South row flush below corridor (inserting Front Stairs bay if dual staircase!)
    cur_x = start_x
    bot_y = base_y + top_h + corr_h
    front_bay_insert_idx = 1 if (front_stair_bay_w > 0 and len(bot_keys) >= 2) else -1
    # Distribute South row widths cleanly across the corridor span
    raw_bot_rooms_w = sum(max(125, int(round(dims_by_key[k][0] * scale_x))) for k in bot_keys)
    fb_w = max(56, int(round(front_stair_bay_w * scale_x))) if front_stair_bay_w > 0 else 0
    target_bot_span = max(top_end_x - start_x, raw_bot_rooms_w + fb_w)
    bot_room_budget = max(240, target_bot_span - fb_w)

    for idx_b, k in enumerate(bot_keys):
        if idx_b == front_bay_insert_idx and fb_w > 0:
            stairwell_bays.append(
                {
                    "id": "front_stairs_upper",
                    "label": "Front Stairs (DN ↙)",
                    "x": cur_x,
                    "y": bot_y,
                    "width": fb_w,
                    "height": bot_h,
                    "direction": "down",
                    "anchor": "front",
                }
            )
            cur_x += fb_w
        base_rw = max(125, int(round(dims_by_key[k][0] * scale_x)))
        if idx_b == len(bot_keys) - 1 and bot_room_budget > raw_bot_rooms_w:
            rw = max(base_rw, (start_x + target_bot_span) - cur_x)
        else:
            rw = max(base_rw, int(round(bot_room_budget * (base_rw / float(max(1, raw_bot_rooms_w))))))
        placed_by_key[k] = {"x": cur_x, "y": bot_y, "width": rw, "height": bot_h}
        cur_x += rw
    bot_end_x = cur_x

    # 3. Span central corridor across both rows so every corridor room touches flush (0px gap!)
    corr_end_x = max(top_end_x, bot_end_x, start_x + 260)
    if top_keys and abs(top_end_x - corr_end_x) > 0 and abs(top_end_x - corr_end_x) <= 220:
        placed_by_key[top_keys[-1]]["width"] += corr_end_x - top_end_x
    if bot_keys and abs(bot_end_x - corr_end_x) > 0 and abs(bot_end_x - corr_end_x) <= 220:
        placed_by_key[bot_keys[-1]]["width"] += corr_end_x - bot_end_x

    placed_by_key[corridor_key] = {
        "x": start_x,
        "y": base_y + top_h,
        "width": corr_end_x - start_x,
        "height": corr_h,
    }

    # 4. Place West/East En-Suite End-Cap rooms!
    # ONLY shape the parent suite as an L-polygon wrapping around its en-suite bath when observed
    # evidence (VLM/odometry is_l_shape OR Stage 3.5 topology_hints["l_shape_rooms"]) confirms it!
    # Otherwise place the en-suite cleanly as a standard rectangular end-cap (still door ONLY to parent!).
    corr_y = base_y + top_h
    mid_hall_y = corr_y + corr_h // 2
    l_suite_parent_by_leaf: dict[str, str] = {}
    for pk, llist in ensuite_of.items():
        for lk in llist:
            l_suite_parent_by_leaf[lk] = pk

    l_hint_upper = {
        normalize_area_key(str(item.get("room") or ""))
        for item in (topology_hints.get("l_shape_rooms") or [])
        if isinstance(item, dict)
    }
    ensuite_sub_hints: dict[str, list[dict[str, Any]]] = {}
    for esh in topology_hints.get("ensuite_subrooms") or []:
        if isinstance(esh, dict) and esh.get("parent") and isinstance(esh.get("subrooms"), list):
            ensuite_sub_hints[normalize_area_key(str(esh["parent"]))] = [
                sr for sr in esh["subrooms"] if isinstance(sr, dict) and sr.get("name")
            ]

    if west_cap_keys:
        wcap_cur = start_x
        for lk in west_cap_keys:
            lw = max(125, min(160, dims_by_key[lk][0]))
            wcap_cur -= lw
            parent_k = l_suite_parent_by_leaf.get(lk)
            parent_box = placed_by_key.get(parent_k) if parent_k else None
            parent_prof = (shapes_map.get(parent_k) or shapes_map.get(by_key[parent_k]["id"]) or {}) if parent_k else {}
            parent_is_l = bool(parent_k and (parent_k in l_hint_upper or parent_prof.get("is_l_shape")))
            parent_in_bot = bool(parent_k and parent_k in bot_keys and parent_box is not None)
            if parent_in_bot and parent_box is not None and parent_is_l:
                # Evidence-backed L-shaped parent suite wrapping around inset en-suite bath!
                p_x = int(parent_box["x"])
                p_y = int(parent_box["y"])
                p_w = int(parent_box["width"])
                p_h = int(parent_box["height"])
                notch_bottom_y = p_y + max(72, int(round(p_h * 0.48)))
                placed_by_key[lk] = {
                    "x": wcap_cur,
                    "y": mid_hall_y,
                    "width": lw,
                    "height": notch_bottom_y - mid_hall_y,
                }
                parent_box["polygon"] = [
                    (p_x, p_y),
                    (p_x + p_w, p_y),
                    (p_x + p_w, p_y + p_h),
                    (wcap_cur, p_y + p_h),
                    (wcap_cur, notch_bottom_y),
                    (p_x, notch_bottom_y),
                ]
                parent_box["x"] = wcap_cur
                parent_box["width"] = (p_x + p_w) - wcap_cur
                parent_box["is_l_shape"] = True
                parent_box["label_x"] = p_x + 14
                parent_box["label_y"] = p_y + 22

                # Populate upper-West alcove ONLY with sub-rooms actually observed for the opposite room!
                if top_keys:
                    opp_top_k = top_keys[0]
                    opp_r = by_key[opp_top_k]
                    opp_prof = shapes_map.get(opp_top_k) or shapes_map.get(opp_r["id"]) or {}
                    hinted_srs = ensuite_sub_hints.get(opp_top_k) or []
                    if hinted_srs:
                        sub_names = [str(sr["name"]).strip() for sr in hinted_srs[:3]]
                    else:
                        raw_sz = list(dict.fromkeys([*(opp_r.get("sub_zones") or []), *(opp_prof.get("sub_zones") or [])]))
                        sub_names = [
                            str(s).strip()
                            for s in raw_sz
                            if any(tag in str(s).lower() for tag in ("bath", "closet", "dressing", "ensuite"))
                        ][:3]
                    if sub_names:
                        total_avail_h = mid_hall_y - top_y
                        each_h = max(48, total_avail_h // len(sub_names))
                        cur_sr_y = top_y
                        sr_boxes: list[dict[str, Any]] = []
                        for idx_sr, sname in enumerate(sub_names):
                            sh = (mid_hall_y - cur_sr_y) if idx_sr == len(sub_names) - 1 else each_h
                            sr_boxes.append(
                                {
                                    "name": sname,
                                    "x": wcap_cur,
                                    "y": cur_sr_y,
                                    "width": lw,
                                    "height": sh,
                                    "door_side": "right",
                                }
                            )
                            cur_sr_y += sh
                        placed_by_key[opp_top_k]["attached_subrooms"] = sr_boxes
            else:
                # Standard rectangular en-suite end-cap (flush with parent suite, never opens to corridor)
                placed_by_key[lk] = {
                    "x": wcap_cur,
                    "y": top_y,
                    "width": lw,
                    "height": top_h + corr_h + bot_h,
                }
    if east_cap_keys:
        ecap_cur = corr_end_x
        for lk in east_cap_keys:
            lw = max(120, min(160, dims_by_key[lk][0]))
            placed_by_key[lk] = {
                "x": ecap_cur,
                "y": top_y,
                "width": lw,
                "height": top_h + corr_h + bot_h,
            }
            ecap_cur += lw

    # 5. Shift entire Upper Floor horizontally so its Back Stairs bay (or landing) aligns over Ground stairs!
    align_cx: float | None = None
    back_bay = next((b for b in stairwell_bays if b.get("anchor") == "back"), None)
    if back_bay is not None:
        align_cx = back_bay["x"] + back_bay["width"] / 2.0
    elif target_stair_center_x is not None:
        up_stair_k = next((k for k in placed_by_key if k in stair_room_keys), None)
        if up_stair_k:
            ub = placed_by_key[up_stair_k]
            align_cx = ub["x"] + ub["width"] / 2.0

    if target_stair_center_x is not None and align_cx is not None:
        dx = int(round(target_stair_center_x - align_cx))
        min_cur_x = min(v["x"] for v in placed_by_key.values())
        max_cur_x = max(v["x"] + v["width"] for v in placed_by_key.values())
        if min_cur_x + dx < MIN_MARGIN_X:
            dx = MIN_MARGIN_X - min_cur_x
        if max_cur_x + dx > MAX_CANVAS_X:
            dx = MAX_CANVAS_X - max_cur_x
        for v in placed_by_key.values():
            _shift_box_x(v, dx)
        for sb in stairwell_bays:
            sb["x"] += dx

    # Fine-tune Front Stairs bay X position if it sits between two South rooms so it aligns closely over Ground Front Stairs!
    front_bay = next((b for b in stairwell_bays if b.get("anchor") == "front"), None)
    if front_bay is not None and front_stair_center_x is not None and len(bot_keys) >= 2:
        left_r = placed_by_key[bot_keys[0]]
        right_r = placed_by_key[bot_keys[1]]
        desired_x = int(round(front_stair_center_x - front_bay["width"] / 2.0))
        left_main_x = int(left_r["polygon"][0][0]) if isinstance(left_r.get("polygon"), list) else int(left_r["x"])
        min_x = left_main_x + 120
        max_x = (right_r["x"] + right_r["width"]) - 140 - front_bay["width"]
        if min_x <= max_x:
            clamped_x = max(min_x, min(max_x, desired_x))
            delta_fx = clamped_x - front_bay["x"]
            if delta_fx != 0:
                left_r["width"] += delta_fx
                if isinstance(left_r.get("polygon"), list) and len(left_r["polygon"]) == 6:
                    # Extend the East wall (vertices 1 and 2) of the L-shaped suite flush to front_bay
                    p = left_r["polygon"]
                    left_r["polygon"] = [
                        p[0],
                        (p[1][0] + delta_fx, p[1][1]),
                        (p[2][0] + delta_fx, p[2][1]),
                        p[3],
                        p[4],
                        p[5],
                    ]
                front_bay["x"] = clamped_x
                right_r["x"] += delta_fx
                right_r["width"] -= delta_fx

    # Attach dedicated stairwell bays & upper covered balcony/porch onto the corridor metadata for SVG rendering
    if stairwell_bays:
        placed_by_key[corridor_key]["stairwell_bays"] = stairwell_bays
    if front_porch_span is not None:
        px, pw = front_porch_span
        upper_min_x = min(v["x"] for v in placed_by_key.values())
        upper_max_x = max(v["x"] + v["width"] for v in placed_by_key.values())
        clamped_px = max(upper_min_x, min(upper_max_x - pw, px))
        placed_by_key[corridor_key]["upper_porch_box"] = {
            "x": clamped_px,
            "y": bot_y + bot_h,
            "width": min(pw, upper_max_x - clamped_px),
            "height": 24,
        }

    result: list[dict[str, Any]] = []
    for r in rooms:
        k = normalize_area_key(r["id"])
        box = placed_by_key[k]
        prof = shapes_map.get(k) or shapes_map.get(r["id"]) or {}
        sub_z = list(dict.fromkeys([*(r.get("sub_zones") or []), *(prof.get("sub_zones") or [])]))
        extra_keys = {ek: ev for ek, ev in box.items() if ek not in ("x", "y", "width", "height")}
        # If a dedicated stairwell bay handles the back stairs, avoid duplicating a stair stamp inside the neighbor room
        suppress_room_stair = bool(back_bay and k in stair_room_keys)
        result.append(
            {
                **r,
                "zone": "upper",
                "x": box["x"],
                "y": box["y"],
                "width": box["width"],
                "height": box["height"],
                **extra_keys,
                **({"suppress_internal_stairs": True} if suppress_room_stair else {}),
                **({"sub_zones": sub_z} if sub_z else {}),
            }
        )
    return result


def _solve_ground_and_outdoor_floor(
    main_rooms: list[dict[str, Any]],
    outdoor_rooms: list[dict[str, Any]],
    shapes_map: dict[str, dict[str, Any]],
    nbrs: dict[str, list[str]],
    dir_sides: dict[tuple[str, str], str],
    has_front_stairs: bool = False,
    has_back_stairs: bool = False,
    topology_hints: dict[str, Any] | None = None,
    outdoor_features: list[dict[str, Any]] | None = None,
    transcripts: list[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Solve Ground Floor + Outdoor Perimeter with L-shaped wings, stacked front rooms, wrap porches, and decks."""
    if not main_rooms:
        placed_out = []
        ox = 180
        for oroom in outdoor_rooms:
            placed_out.append({**oroom, "zone": "outdoor", "x": ox, "y": 85, "width": 440, "height": 130})
            ox += 460
        return [], placed_out

    topology_hints = topology_hints or {}
    main_by_key = {normalize_area_key(r["id"]): r for r in main_rooms}
    out_by_key = {normalize_area_key(r["id"]): r for r in outdoor_rooms}
    order_idx = {normalize_area_key(r["id"]): idx for idx, r in enumerate(main_rooms)}

    # 1. Identify Front Outdoor vs Rear Outdoor areas from connections & keywords
    front_out_keys: list[str] = []
    rear_out_keys: list[str] = []
    for ok, oroom in out_by_key.items():
        oname = str(oroom.get("name") or ok).lower()
        if any(w in ok or w in oname for w in ("front", "driveway", "entry", "porch")):
            front_out_keys.append(ok)
        else:
            rear_out_keys.append(ok)

    # 2. Identify Entry Room (first main room entered from front outdoor or first in visit order)
    entry_key: str | None = None
    for fk in front_out_keys:
        for cand in nbrs.get(fk, []):
            if cand in main_by_key and "garage" not in cand:
                entry_key = cand
                break
        if entry_key:
            break
    if not entry_key:
        entry_key = next((k for k in main_by_key if "foyer" in k or "entry" in k), None) or next(iter(main_by_key))

    # 3. Identify Primary Central Living Hub across all main-floor living rooms (even if reached via Dining/Foyer!)
    entry_indoor_nbrs = [n for n in nbrs.get(entry_key, []) if n in main_by_key]

    def _hub_score(k: str) -> tuple[int, int, int, int]:
        prof = shapes_map.get(k) or shapes_map.get(main_by_key[k]["id"]) or {}
        sz_cnt = len(prof.get("sub_zones") or [])
        is_living_hub = 1 if (any(w in k for w in ("great", "living", "family")) or sz_cnt >= 2) else 0
        is_large = 1 if str(prof.get("size") or "") == "large" else 0
        deg = len([n for n in nbrs.get(k, []) if n in main_by_key]) + (1 if k in entry_indoor_nbrs else 0)
        return (is_living_hub, is_large, sz_cnt * 2 + deg, -order_idx.get(k, 99))

    if len(main_by_key) == 1:
        central_key = entry_key
    else:
        candidates = [
            k
            for k in main_by_key
            if k != entry_key and not any(x in k for x in ("bath", "garage", "mudroom", "laundry", "closet"))
        ] or [k for k in main_by_key if k != entry_key]
        central_key = max(candidates, key=_hub_score)

    dims: dict[str, tuple[int, int]] = {}
    for k, r in main_by_key.items():
        prof = shapes_map.get(k) or shapes_map.get(r["id"]) or {}
        deg = len([n for n in nbrs.get(k, []) if n in main_by_key])
        dims[k] = _estimate_room_dims(r, prof, deg, is_primary_hub=(k == central_key))

    # Reserve top band (y=65..225, h=160) for Rear Outdoor (Backyard/Deck/Hot Tub/Pool) if present
    indoor_top_y = 225 if rear_out_keys else 95
    placed_main: dict[str, dict[str, Any]] = {}
    assigned: set[str] = set()
    protruding_front_key: str | None = None

    if central_key == entry_key:
        cw, ch = dims[central_key]
        placed_main[central_key] = {"x": 260, "y": indoor_top_y, "width": cw, "height": ch}
        assigned.add(central_key)
    else:
        flank_keys = [
            n
            for n in entry_indoor_nbrs
            if n != central_key and n not in assigned and "garage" not in n
        ]
        entry_prof = shapes_map.get(entry_key) or shapes_map.get(main_by_key[entry_key]["id"]) or {}
        entry_cx = entry_prof.get("centroid_x_ft")
        entry_cy = entry_prof.get("centroid_y_ft")
        central_prof = shapes_map.get(central_key) or shapes_map.get(main_by_key[central_key]["id"]) or {}
        central_cy = central_prof.get("centroid_y_ft")

        # ONLY stack [Mid Room] vertically above [Front Room] when observed evidence proves it:
        #   1) Stage 3.5 topology_hints["between_rooms"] explicitly states mid_room is between front_room and central_hub, OR
        #   2) 8-FPS odometry centroids show BOTH flanks sit on the SAME horizontal side of entry_key separated along Y!
        between_hints = topology_hints.get("between_rooms") or []
        wrap_hints = {normalize_area_key(str(x)) for x in (topology_hints.get("wrap_porch_rooms") or [])}
        stacked_mid_key: str | None = None
        stacked_front_key: str | None = None
        if len(flank_keys) == 2:
            f0, f1 = flank_keys[0], flank_keys[1]
            # 1. Explicit Stage 3.5 topology_hints["between_rooms"]
            for bh in between_hints:
                if isinstance(bh, dict):
                    mid_h = normalize_area_key(str(bh.get("room") or ""))
                    bt = {normalize_area_key(str(x)) for x in (bh.get("between") or [])}
                    if mid_h in (f0, f1) and central_key in bt:
                        other_f = f1 if mid_h == f0 else f0
                        if other_f in bt:
                            stacked_mid_key, stacked_front_key = mid_h, other_f
                            break
            # 2. Pure odometry evidence: both flanks lie on the SAME X-side of entry_key and separated in Y
            if stacked_mid_key is None and isinstance(entry_cx, (int, float)) and isinstance(central_cy, (int, float)):
                p0 = shapes_map.get(f0) or shapes_map.get(main_by_key[f0]["id"]) or {}
                p1 = shapes_map.get(f1) or shapes_map.get(main_by_key[f1]["id"]) or {}
                cx0, cy0 = p0.get("centroid_x_ft"), p0.get("centroid_y_ft")
                cx1, cy1 = p1.get("centroid_x_ft"), p1.get("centroid_y_ft")
                if all(isinstance(v, (int, float)) for v in (cx0, cy0, cx1, cy1)):
                    same_left = float(cx0) < float(entry_cx) - 1.5 and float(cx1) < float(entry_cx) - 1.5
                    same_right = float(cx0) > float(entry_cx) + 1.5 and float(cx1) > float(entry_cx) + 1.5
                    if (same_left or same_right) and abs(float(cy0) - float(cy1)) >= 3.0:
                        if abs(float(cy0) - float(central_cy)) < abs(float(cy1) - float(central_cy)):
                            stacked_mid_key, stacked_front_key = f0, f1
                        else:
                            stacked_mid_key, stacked_front_key = f1, f0

        base_x = 240
        central_h = max(210, dims[central_key][1])

        if stacked_mid_key and stacked_front_key:
            # West-stacked front wing:
            #   [         Central Hub (Great Room)         ]
            #   [ Mid (Dining) ][ Entry (Foyer) ][ Front   ]
            #   [ Front (Study)][               ][ Stairs  ]
            west_col_w = 185
            entry_col_w = 185
            front_stair_w = 135
            facade_total_w = max(dims[central_key][0], west_col_w + entry_col_w + front_stair_w)
            front_stair_w = facade_total_w - west_col_w - entry_col_w

            placed_main[central_key] = {
                "x": base_x,
                "y": indoor_top_y,
                "width": facade_total_w,
                "height": central_h,
            }
            assigned.add(central_key)

            facade_y = indoor_top_y + central_h
            mid_h = 105
            entry_h = 200
            # Front corner room protrudes cleanly into Frontyard when odometry or wrap_porch_rooms indicates it
            fk_cy = (shapes_map.get(stacked_front_key) or shapes_map.get(main_by_key[stacked_front_key]["id"]) or {}).get("centroid_y_ft")
            protrudes = stacked_front_key in wrap_hints
            if not protrudes and isinstance(entry_cy, (int, float)) and isinstance(central_cy, (int, float)) and isinstance(fk_cy, (int, float)):
                if (float(central_cy) > float(entry_cy) and float(fk_cy) < float(entry_cy) - 3.0) or (
                    float(central_cy) < float(entry_cy) and float(fk_cy) > float(entry_cy) + 3.0
                ):
                    protrudes = True
            front_h = (entry_h - mid_h) + (40 if protrudes else 0)
            if protrudes:
                protruding_front_key = stacked_front_key

            placed_main[stacked_mid_key] = {
                "x": base_x,
                "y": facade_y,
                "width": west_col_w,
                "height": mid_h,
            }
            placed_main[stacked_front_key] = {
                "x": base_x,
                "y": facade_y + mid_h,
                "width": west_col_w,
                "height": front_h,
            }
            placed_main[entry_key] = {
                "x": base_x + west_col_w,
                "y": facade_y,
                "width": entry_col_w,
                "height": entry_h,
                "suppress_internal_stairs": True,
                "stairwell_bays": [
                    {
                        "id": "front_stairs_ground",
                        "label": "Front Stairs (UP ↗)",
                        "x": base_x + west_col_w + entry_col_w,
                        "y": facade_y,
                        "width": front_stair_w,
                        "height": entry_h,
                        "direction": "up",
                        "anchor": "front",
                    }
                ],
            }
            assigned.update({stacked_mid_key, stacked_front_key, entry_key})
        else:
            left_flanks: list[str] = []
            right_flanks: list[str] = []
            for fk in flank_keys:
                fk_prof = shapes_map.get(fk) or shapes_map.get(main_by_key[fk]["id"]) or {}
                fk_cx = fk_prof.get("centroid_x_ft")
                odom_side = ""
                if isinstance(entry_cx, (int, float)) and isinstance(fk_cx, (int, float)) and abs(float(fk_cx) - float(entry_cx)) >= 2.0:
                    odom_side = "left" if float(fk_cx) < float(entry_cx) else "right"
                hint = odom_side or dir_sides.get((entry_key, fk), "")
                if hint == "left":
                    left_flanks.append(fk)
                elif hint == "right":
                    right_flanks.append(fk)
                elif not right_flanks:
                    right_flanks.append(fk)
                else:
                    left_flanks.append(fk)

            if isinstance(entry_cx, (int, float)):
                left_flanks.sort(key=lambda k: float((shapes_map.get(k) or {}).get("centroid_x_ft") or 0.0))
                right_flanks.sort(key=lambda k: float((shapes_map.get(k) or {}).get("centroid_x_ft") or 0.0))

            facade_h = 140
            entry_w = max(135, min(180, dims[entry_key][0]))
            left_w_total = sum(max(150, min(230, dims[k][0])) for k in left_flanks)
            right_w_total = sum(max(145, min(220, dims[k][0])) for k in right_flanks)
            facade_total_w = max(dims[central_key][0], left_w_total + entry_w + right_w_total, 460)

            remaining_keys = [k for k in main_by_key if k not in {central_key, entry_key, *left_flanks, *right_flanks}]
            open_partner = next(
                (rk for rk in remaining_keys if "kitchen" in rk and central_key in nbrs.get(rk, [])),
                None,
            )

            if open_partner:
                kw = max(180, min(220, dims[open_partner][0]))
                cw = max(280, facade_total_w - kw)
                facade_total_w = cw + kw
                placed_main[central_key] = {
                    "x": base_x,
                    "y": indoor_top_y,
                    "width": cw,
                    "height": central_h,
                    "open_right": True,
                    "container_bounds": (base_x, indoor_top_y, facade_total_w, central_h),
                }
                placed_main[open_partner] = {
                    "x": base_x + cw,
                    "y": indoor_top_y,
                    "width": kw,
                    "height": central_h,
                    "parent_container": main_by_key[central_key]["id"],
                    "open_left": True,
                }
                assigned.update({central_key, open_partner})
            else:
                placed_main[central_key] = {
                    "x": base_x,
                    "y": indoor_top_y,
                    "width": facade_total_w,
                    "height": central_h,
                }
                assigned.add(central_key)

            facade_y = indoor_top_y + central_h
            raw_facade_order = [*left_flanks, entry_key, *right_flanks]
            raw_widths = [
                entry_w if k == entry_key else max(145, min(230, dims[k][0]))
                for k in raw_facade_order
            ]
            w_sum = max(1, sum(raw_widths))
            cur_fx = base_x
            for idx_f, fk in enumerate(raw_facade_order):
                if idx_f == len(raw_facade_order) - 1:
                    fw = (base_x + facade_total_w) - cur_fx
                else:
                    fw = int(round(facade_total_w * (raw_widths[idx_f] / float(w_sum))))
                fh = facade_h
                if fk != entry_key and isinstance(entry_cy, (int, float)) and isinstance(central_cy, (int, float)):
                    fk_cy = (shapes_map.get(fk) or shapes_map.get(main_by_key[fk]["id"]) or {}).get("centroid_y_ft")
                    if isinstance(fk_cy, (int, float)):
                        if (float(central_cy) > float(entry_cy) and float(fk_cy) < float(entry_cy) - 3.5) or (
                            float(central_cy) < float(entry_cy) and float(fk_cy) > float(entry_cy) + 3.5
                        ):
                            fh = facade_h + 38
                            protruding_front_key = fk
                placed_main[fk] = {"x": cur_fx, "y": facade_y, "width": fw, "height": fh}
                assigned.add(fk)
                cur_fx += fw

    # 4. Pack East Side Wing rooms (e.g. Mudroom + Back Stairs + Downstairs Bath + L-Shaped 3-Car Garage)!
    unassigned = [k for k in main_by_key if k not in assigned]
    unassigned.sort(key=lambda k: order_idx.get(k, 999))

    core_right_x = max(
        max(
            v["x"] + v["width"],
            max((sb["x"] + sb["width"] for sb in (v.get("stairwell_bays") or [])), default=0),
        )
        for v in placed_main.values()
    )
    core_bottom_y = max(v["y"] + v["height"] for v in placed_main.values())
    central_h_ref = core_bottom_y - indoor_top_y

    bay_keys = [
        k
        for k in unassigned
        if "garage" in k
        or any(isinstance(e, str) and e.startswith("cover.") and "garage" in e.lower() for e in (main_by_key[k].get("entities") or []))
    ]
    non_bay_wing = [k for k in unassigned if k not in bay_keys]

    l_hint_rooms = {
        normalize_area_key(str(item.get("room") or ""))
        for item in (topology_hints.get("l_shape_rooms") or [])
        if isinstance(item, dict)
    }

    def _is_l_garage(gk: str) -> bool:
        """Return True ONLY when observed evidence (VLM, 8-FPS odometry 3-quadrant L-detection, or Stage 3.5) marks an L-shape."""
        gr = main_by_key[gk]
        gprof = shapes_map.get(gk) or shapes_map.get(gr["id"]) or {}
        return bool(gk in l_hint_rooms or gprof.get("is_l_shape"))

    cur_wing_x = core_right_x
    if len(non_bay_wing) >= 2 and len(bay_keys) == 1 and _is_l_garage(bay_keys[0]):
        # True L-Shaped Garage Wing:
        #   - Wing Hub (Mudroom) runs vertically from Backyard down into the L-leg of Garage
        #   - Back Stairs (top) + Pocket Room (Downstairs Bath) sit stacked strictly BETWEEN Mudroom and Garage
        #   - Garage wraps as a 6-vertex L-polygon (Large 2-Car Bay on East + Small Bay leg extending West under Bath!)
        wing_hub = non_bay_wing[0]
        p_key = non_bay_wing[1]
        extra_pockets = non_bay_wing[2:]
        gk = bay_keys[0]

        hub_w = 115
        between_w = 115
        main_bay_w = min(220, max(180, MAX_CANVAS_X - (cur_wing_x + hub_w + between_w)))
        wing_bottom_y = max(core_bottom_y, indoor_top_y + 425)

        back_stair_h = 140 if has_back_stairs else 0
        bath_h = 120
        notch_bottom_y = indoor_top_y + back_stair_h + bath_h

        # Mudroom runs from Backyard (indoor_top_y) down into the L-part of Garage!
        hub_h = max(notch_bottom_y - indoor_top_y + 115, wing_bottom_y - indoor_top_y - 35)
        placed_main[wing_hub] = {
            "x": cur_wing_x,
            "y": indoor_top_y,
            "width": hub_w,
            "height": hub_h,
            "suppress_internal_stairs": bool(has_back_stairs),
            **(
                {
                    "stairwell_bays": [
                        {
                            "id": "back_stairs_ground",
                            "label": "Back Stairs (UP ↗)",
                            "x": cur_wing_x + hub_w,
                            "y": indoor_top_y,
                            "width": between_w,
                            "height": back_stair_h,
                            "direction": "up",
                            "anchor": "back",
                        }
                    ]
                }
                if has_back_stairs
                else {}
            ),
        }
        # Downstairs Bath sits strictly between Mudroom and Garage, directly above Garage's L-leg!
        placed_main[p_key] = {
            "x": cur_wing_x + hub_w,
            "y": indoor_top_y + back_stair_h,
            "width": between_w,
            "height": bath_h,
        }
        # Garage is a true 6-vertex clockwise L-polygon!
        g_left_notch = cur_wing_x + hub_w
        g_main_left = g_left_notch + between_w
        g_right = g_main_left + main_bay_w
        placed_main[gk] = {
            "x": g_left_notch,
            "y": indoor_top_y,
            "width": g_right - g_left_notch,
            "height": wing_bottom_y - indoor_top_y,
            "is_l_shape": True,
            "l_small_bay_span": (g_left_notch, g_main_left),
            "l_main_bay_span": (g_main_left, g_right),
            "label_x": g_main_left + 14,
            "label_y": indoor_top_y + 22,
            "polygon": [
                (g_main_left, indoor_top_y),
                (g_right, indoor_top_y),
                (g_right, wing_bottom_y),
                (g_left_notch, wing_bottom_y),
                (g_left_notch, notch_bottom_y),
                (g_main_left, notch_bottom_y),
            ],
        }
        assigned.update({wing_hub, p_key, gk})
        cur_y_extra = indoor_top_y + hub_h
        for epk in extra_pockets:
            eph = max(90, min(120, dims[epk][1]))
            placed_main[epk] = {"x": cur_wing_x, "y": cur_y_extra, "width": hub_w, "height": eph}
            assigned.add(epk)
            cur_y_extra += eph
        cur_wing_x = g_right
    else:
        if non_bay_wing:
            wing_hub = non_bay_wing[0]
            pocket_rooms = non_bay_wing[1:]
            wing_w = max(155, min(195, dims[wing_hub][0]))
            if len(pocket_rooms) == 1:
                p_key = pocket_rooms[0]
                hub_h = max(125, int(round(220 * 0.60)))
                p_h = max(90, 220 - hub_h)
                placed_main[wing_hub] = {"x": cur_wing_x, "y": indoor_top_y, "width": wing_w, "height": hub_h}
                placed_main[p_key] = {"x": cur_wing_x, "y": indoor_top_y + hub_h, "width": wing_w, "height": p_h}
                assigned.update({wing_hub, p_key})
                cur_wing_x += wing_w
            else:
                hub_h = min(220, max(135, dims[wing_hub][1]))
                placed_main[wing_hub] = {"x": cur_wing_x, "y": indoor_top_y, "width": wing_w, "height": hub_h}
                assigned.add(wing_hub)
                cur_y_p = indoor_top_y + hub_h
                for pk in pocket_rooms:
                    ph = max(95, min(130, dims[pk][1]))
                    placed_main[pk] = {"x": cur_wing_x, "y": cur_y_p, "width": wing_w, "height": ph}
                    assigned.add(pk)
                    cur_y_p += ph
                cur_wing_x += wing_w

        for bk in bay_keys:
            bw = max(230, min(MAX_CANVAS_X - cur_wing_x, dims[bk][0]))
            bh = max(central_h_ref, min(370, dims[bk][1]))
            placed_main[bk] = {"x": cur_wing_x, "y": indoor_top_y, "width": bw, "height": bh}
            assigned.add(bk)
            cur_wing_x += bw

    # 5. Place Outdoor Perimeter Areas flush with North (rear) and South (front) facades!
    all_min_x = min(v["x"] for v in placed_main.values())
    all_max_x = max(
        max(
            v["x"] + v["width"],
            max((sb["x"] + sb["width"] for sb in (v.get("stairwell_bays") or [])), default=0),
        )
        for v in placed_main.values()
    )
    all_max_y = max(v["y"] + v["height"] for v in placed_main.values())

    placed_outdoor_list: list[dict[str, Any]] = []
    out_layout_hints = topology_hints.get("outdoor_layout") if isinstance(topology_hints.get("outdoor_layout"), dict) else {}
    if rear_out_keys:
        rear_span_w = max(520, all_max_x - all_min_x)
        each_w = max(260, rear_span_w // len(rear_out_keys))
        rx_cur = all_min_x
        rear_h = 160
        for idx_o, ok in enumerate(rear_out_keys):
            oroom = out_by_key[ok]
            prof = shapes_map.get(ok) or shapes_map.get(oroom["id"]) or {}
            sub_z = list(dict.fromkeys([*(oroom.get("sub_zones") or []), *(prof.get("sub_zones") or [])]))
            ow = (all_min_x + rear_span_w - rx_cur) if idx_o == len(rear_out_keys) - 1 else each_w
            is_water = "pool" in ok and len(rear_out_keys) > 1
            ry_top = indoor_top_y - rear_h

            # Synthesize visual Deck + Built-In Hot Tub/Spa + Pool geometry strictly from observed evidence
            # (Stage 3.5 outdoor_layout hints, 8-FPS odometry subzone_positions, or rear-door room anchor!)
            sz_low = " ".join(str(s).lower() for s in sub_z)
            ent_low = " ".join(str(e).lower() for e in (oroom.get("entities") or []))
            ohint = out_layout_hints.get(ok) if isinstance(out_layout_hints.get(ok), dict) else {}
            sub_pos = prof.get("subzone_positions") if isinstance(prof.get("subzone_positions"), dict) else {}
            has_deck = "deck" in sz_low or "deck" in ent_low or "grill" in sz_low or bool(ohint.get("deck"))
            has_spa = any(w in sz_low or w in ent_low for w in ("hot tub", "hot_tub", "spa")) or bool(
                (ohint.get("deck") or {}).get("has_hot_tub")
            )
            has_pool = "pool" in sz_low or "pool" in ent_low or bool(ohint.get("pool"))

            # Determine rear-door indoor room X center dynamically (for any house's back door!)
            rear_door_cx: float | None = None
            for cand_n in nbrs.get(ok, []):
                if cand_n in placed_main:
                    cb = placed_main[cand_n]
                    rear_door_cx = cb["x"] + cb["width"] / 2.0
                    break

            deck_box: dict[str, Any] | None = None
            if has_deck or has_spa:
                deck_w = min(280, max(180, int(ow * 0.28)))
                deck_h = 74
                deck_hint_side = str((ohint.get("deck") or {}).get("side") or "").lower()
                deck_odom_rx = next(
                    (
                        float(v["rel_x"])
                        for k_sp, v in sub_pos.items()
                        if isinstance(v, dict) and "rel_x" in v and any(w in k_sp.lower() for w in ("deck", "grill", "hot tub", "spa"))
                    ),
                    None,
                )
                if "left" in deck_hint_side:
                    deck_x = rx_cur + 24
                elif "right" in deck_hint_side:
                    deck_x = rx_cur + ow - deck_w - 140
                elif deck_odom_rx is not None:
                    deck_x = int(round(rx_cur + max(20.0, min(ow - deck_w - 20.0, deck_odom_rx * ow - deck_w / 2.0))))
                elif rear_door_cx is not None:
                    # Anchor Deck flush right outside whichever room actually has the back door!
                    deck_x = int(round(max(rx_cur + 24, min(rx_cur + ow - deck_w - 24, rear_door_cx - deck_w / 2.0))))
                else:
                    deck_x = rx_cur + (ow - deck_w) // 2
                deck_y = indoor_top_y - deck_h
                deck_box = {
                    "x": deck_x,
                    "y": deck_y,
                    "width": deck_w,
                    "height": deck_h,
                    "has_hot_tub": has_spa,
                    "has_grill": "grill" in sz_low or bool((ohint.get("deck") or {}).get("has_grill")),
                }

            pool_box: dict[str, Any] | None = None
            if has_pool and not is_water:
                pw = min(230, max(150, int(ow * 0.24)))
                ph = 86
                pool_side = str((ohint.get("pool") or {}).get("side") or "").lower()
                pool_odom_rx = next(
                    (
                        float(v["rel_x"])
                        for k_sp, v in sub_pos.items()
                        if isinstance(v, dict) and "rel_x" in v and "pool" in k_sp.lower()
                    ),
                    None,
                )
                if "right" in pool_side:
                    px = rx_cur + ow - pw - 24
                elif "left" in pool_side:
                    px = rx_cur + 40
                elif "center" in pool_side:
                    px = rx_cur + (ow - pw) // 2
                elif pool_odom_rx is not None:
                    px = int(round(rx_cur + max(20.0, min(ow - pw - 20.0, pool_odom_rx * ow - pw / 2.0))))
                elif deck_box is not None:
                    # Place Pool in the open yard half opposite the Deck so they never overlap
                    deck_cx = deck_box["x"] + deck_box["width"] / 2.0
                    px = (rx_cur + 44) if deck_cx >= (rx_cur + ow / 2.0) else (rx_cur + ow - pw - 44)
                else:
                    px = rx_cur + (ow - pw) // 2
                py = ry_top + 22
                pool_box = {"x": px, "y": py, "width": pw, "height": ph}

            placed_outdoor_list.append(
                {
                    **oroom,
                    "zone": "outdoor",
                    "x": rx_cur,
                    "y": ry_top,
                    "width": ow,
                    "height": rear_h,
                    **({"is_water": True} if is_water else {}),
                    **({"deck_box": deck_box} if deck_box else {}),
                    **({"pool_box": pool_box, "has_pool": True} if pool_box else {}),
                    **({"sub_zones": sub_z} if sub_z else {}),
                }
            )
            rx_cur += ow

    if front_out_keys:
        front_span_w = max(520, all_max_x - all_min_x)
        each_fw = max(260, front_span_w // len(front_out_keys))
        fx_cur = all_min_x
        entry_box = placed_main.get(entry_key)
        porch_x_default = entry_box["x"] if entry_box else all_min_x + 180
        porch_w_default = entry_box["width"] if entry_box else 180
        porch_y_default = (entry_box["y"] + entry_box["height"]) if entry_box else all_max_y

        # Build wrap-around Covered Front Porch polygon ONLY when VLM/outdoor_features, Stage 3.5 wrap_porch_rooms,
        # or transcript explicitly evidences a wrap-around porch!
        out_feat_keys = {str(f.get("feature") or "").lower() for f in (outdoor_features or []) if isinstance(f, dict)}
        tr_low = " ".join(str(t) for t in (transcripts or [])).lower()
        has_wrap_evidence = (
            "wrap_around_porch" in out_feat_keys
            or bool(protruding_front_key and protruding_front_key in wrap_hints)
            or ("wrap" in tr_low and "porch" in tr_low)
        )
        porch_polygon: list[tuple[int, int]] | None = None
        if has_wrap_evidence and protruding_front_key and protruding_front_key in placed_main and entry_box:
            pb = placed_main[protruding_front_key]
            px1, py1 = int(pb["x"]), int(pb["y"])
            px2, py2 = px1 + int(pb["width"]), py1 + int(pb["height"])
            ex1, ey2 = int(entry_box["x"]), int(entry_box["y"]) + int(entry_box["height"])
            ex2 = ex1 + int(entry_box["width"])
            wrap_t = 26
            if px2 <= ex1 + 4:
                # Study is West of Foyer: porch wraps West side of Study -> South side of Study -> East into Foyer alcove!
                porch_polygon = [
                    (px1 - wrap_t, py1 + 14),
                    (px1, py1 + 14),
                    (px1, py2),
                    (px2, py2),
                    (px2, ey2),
                    (ex2, ey2),
                    (ex2, py2 + wrap_t),
                    (px1 - wrap_t, py2 + wrap_t),
                ]

        for idx_f, fk in enumerate(front_out_keys):
            oroom = out_by_key[fk]
            prof = shapes_map.get(fk) or shapes_map.get(oroom["id"]) or {}
            sub_z = list(dict.fromkeys([*(oroom.get("sub_zones") or []), *(prof.get("sub_zones") or [])]))
            fw = (all_min_x + front_span_w - fx_cur) if idx_f == len(front_out_keys) - 1 else each_fw
            fy_top = all_max_y + (26 if porch_polygon else 0)
            placed_outdoor_list.append(
                {
                    **oroom,
                    "zone": "outdoor",
                    "x": fx_cur,
                    "y": fy_top,
                    "width": fw,
                    "height": 110,
                    "has_front_porch": True,
                    "front_porch_box": {
                        "x": porch_x_default,
                        "y": porch_y_default,
                        "width": max(150, porch_w_default),
                        "height": max(24, all_max_y - porch_y_default) if all_max_y > porch_y_default else 24,
                    },
                    **({"front_porch_polygon": porch_polygon} if porch_polygon else {}),
                    **({"sub_zones": sub_z} if sub_z else {}),
                }
            )
            fx_cur += fw

    placed_main_list: list[dict[str, Any]] = []
    for r in main_rooms:
        k = normalize_area_key(r["id"])
        box = placed_main[k]
        prof = shapes_map.get(k) or shapes_map.get(r["id"]) or {}
        sub_z = list(dict.fromkeys([*(r.get("sub_zones") or []), *(prof.get("sub_zones") or [])]))
        extra_keys = {ek: ev for ek, ev in box.items() if ek not in ("x", "y", "width", "height")}
        placed_main_list.append(
            {
                **r,
                "zone": "main",
                "x": box["x"],
                "y": box["y"],
                "width": box["width"],
                "height": box["height"],
                **extra_keys,
                **({"sub_zones": sub_z} if sub_z else {}),
            }
        )

    return placed_main_list, placed_outdoor_list


def reconcile_shared_wall_doors(
    layout: dict[str, list[dict[str, Any]]],
    conn_types: dict[tuple[str, str], str],
    detected_doors: list[dict[str, Any]] | None = None,
    topology_hints: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Place clean architectural doors/archways on verified shared walls (rects & L-polygons) and return passage edges."""
    all_rooms = [r for z_list in layout.values() for r in z_list]
    by_key = {normalize_area_key(r["id"]): r for r in all_rooms}
    verified_edges: list[dict[str, str]] = []
    seen_edges: set[tuple[str, str]] = set()
    topology_hints = topology_hints or {}

    # Identify room pairs with double/French doors from topology hints or VLM detections
    double_pairs: set[tuple[str, str]] = set()
    for dd in topology_hints.get("double_doors") or []:
        if isinstance(dd, dict) and dd.get("from") and dd.get("to"):
            a = normalize_area_key(str(dd["from"]))
            b = normalize_area_key(str(dd["to"]))
            if a and b:
                double_pairs.add((min(a, b), max(a, b)))

    vlm_double_rooms: set[str] = set()
    for d in detected_doors or []:
        if isinstance(d, dict) and d.get("room") and str(d.get("type") or "").lower() in ("double", "french"):
            vlm_double_rooms.add(normalize_area_key(str(d["room"])))

    for r in all_rooms:
        r["doors"] = []

    # 1. Place shared-wall doors/archways for every verified passage pair using true polygon wall segments!
    for (k1, k2), ctype in conn_types.items():
        r1 = by_key.get(k1)
        r2 = by_key.get(k2)
        if not r1 or not r2:
            continue
        pair_ids = (min(r1["id"], r2["id"]), max(r1["id"], r2["id"]))
        pair_keys = (min(k1, k2), max(k1, k2))
        if ctype == "stairs":
            if pair_ids not in seen_edges:
                seen_edges.add(pair_ids)
                verified_edges.append({"area_1": pair_ids[0], "area_2": pair_ids[1], "type": "stairs"})
            continue

        x1, _y1, w1, h1 = int(r1["x"]), int(r1["y"]), int(r1["width"]), int(r1["height"])
        x2, _y2, w2, h2 = int(r2["x"]), int(r2["y"]), int(r2["width"]), int(r2["height"])
        ox = min(x1 + w1, x2 + w2) - max(x1, x2)

        is_double = (
            pair_keys in double_pairs
            or k1 in vlm_double_rooms
            or k2 in vlm_double_rooms
        )
        if ctype == "open":
            style = "cased"
            door_len = 52
        elif is_double:
            style = "double"
            door_len = 46
        else:
            style = "swing"
            door_len = 34

        # Attach door symbol onto the indoor non-corridor (or smaller) room so doors swing cleanly into rooms, never blocking hallways!
        r1_is_corr = "hall" in k1 or "corridor" in k1
        r2_is_corr = "hall" in k2 or "corridor" in k2
        if r1.get("zone") == "outdoor" and r2.get("zone") != "outdoor":
            host, guest = r2, r1
        elif r2.get("zone") == "outdoor" and r1.get("zone") != "outdoor":
            host, guest = r1, r2
        elif r1_is_corr and not r2_is_corr:
            host, guest = r2, r1
        elif r2_is_corr and not r1_is_corr:
            host, guest = r1, r2
        elif w1 * h1 <= w2 * h2:
            host, guest = r1, r2
        else:
            host, guest = r2, r1
        # Allow a recessed/wrap covered porch gap (up to 76px) when an indoor room opens to an outdoor yard
        gap_tol = 76 if (host.get("zone") == "outdoor" or guest.get("zone") == "outdoor") else 8
        shared = _find_shared_wall_segment(host, guest, gap_tol=gap_tol)

        if shared is not None:
            side, wall_coord, ov_start, ov_end = shared
            ov_len = ov_end - ov_start
            eff_len = min(door_len, max(22, ov_len - 12))
            pos = int(ov_start + (ov_len - eff_len) / 2)
            host.setdefault("doors", []).append(
                {
                    "side": side,
                    "pos": pos,
                    "length": eff_len,
                    "label": f"To {guest.get('name', guest['id'])}",
                    "orientation": None,
                    "door_type": style,
                    "wall_coord": wall_coord,
                }
            )
            if pair_ids not in seen_edges:
                seen_edges.add(pair_ids)
                verified_edges.append({"area_1": pair_ids[0], "area_2": pair_ids[1], "type": ctype})
        elif ox > -500:
            if pair_ids not in seen_edges:
                seen_edges.add(pair_ids)
                verified_edges.append({"area_1": pair_ids[0], "area_2": pair_ids[1], "type": ctype})

    # 1b. Ensure primary entry foyer connects into central living hub when sharing a flush interior wall
    main_rooms = layout.get("main", [])
    foyer_r = next((r for r in main_rooms if any(w in normalize_area_key(r["id"]) for w in ("foyer", "entry"))), None)
    hub_r = next((r for r in main_rooms if any(w in normalize_area_key(r["id"]) for w in ("great", "living", "family"))), None)
    if foyer_r and hub_r and foyer_r["id"] != hub_r["id"]:
        pair_fh = (min(foyer_r["id"], hub_r["id"]), max(foyer_r["id"], hub_r["id"]))
        if pair_fh not in seen_edges:
            shared_fh = _find_shared_wall_segment(foyer_r, hub_r, gap_tol=8)
            if shared_fh is not None:
                side_fh, wc_fh, s_fh, e_fh = shared_fh
                dlen = min(56, max(36, (e_fh - s_fh) - 16))
                foyer_r.setdefault("doors", []).append(
                    {
                        "side": side_fh,
                        "pos": int(s_fh + ((e_fh - s_fh) - dlen) / 2),
                        "length": dlen,
                        "label": f"To {hub_r.get('name', hub_r['id'])}",
                        "orientation": None,
                        "door_type": "cased",
                        "wall_coord": wc_fh,
                    }
                )
                seen_edges.add(pair_fh)
                verified_edges.append({"area_1": pair_fh[0], "area_2": pair_fh[1], "type": "open"})

    # 2. Add multi-bay garage exterior doors ONLY on true garage rooms (aligned strictly to L-bays when present!)
    front_out_r = next(
        (r for r in layout.get("outdoor", []) if any(w in normalize_area_key(r["id"]) for w in ("front", "driveway"))),
        None,
    )
    for r in layout.get("main", []):
        rk = normalize_area_key(r["id"])
        garage_covers = [
            e for e in (r.get("entities") or []) if isinstance(e, str) and e.startswith("cover.") and "garage" in e.lower()
        ]
        is_garage = "garage" in rk or len(garage_covers) >= 1
        if is_garage:
            rx, ry, rw, rh = int(r["x"]), int(r["y"]), int(r["width"]), int(r["height"])
            sub_txt = " ".join(str(s).lower() for s in (r.get("sub_zones") or []))
            two_bays = len(garage_covers) >= 2 or ("large" in sub_txt and "small" in sub_txt) or "3-car" in sub_txt
            small_span = r.get("l_small_bay_span")
            main_span = r.get("l_main_bay_span")
            if small_span and main_span:
                sx1, sx2 = int(small_span[0]), int(small_span[1])
                mx1, mx2 = int(main_span[0]), int(main_span[1])
                sw = max(48, min(72, (sx2 - sx1) - 24))
                mw = max(84, min(130, (mx2 - mx1) - 36))
                r.setdefault("doors", []).append(
                    {"side": "bottom", "pos": sx1 + (sx2 - sx1 - sw) // 2, "length": sw, "label": "Small Bay Door", "orientation": "garage", "door_type": "garage", "wall_coord": ry + rh}
                )
                r.setdefault("doors", []).append(
                    {"side": "bottom", "pos": mx1 + (mx2 - mx1 - mw) // 2, "length": mw, "label": "Large Garage Door", "orientation": "garage", "door_type": "garage", "wall_coord": ry + rh}
                )
            elif two_bays and rw >= 210:
                r.setdefault("doors", []).append(("bottom", rx + 24, 96, "Large Garage Door", "garage", "garage"))
                r.setdefault("doors", []).append(("bottom", rx + 145, 58, "Small Bay Door", "garage", "garage"))
            else:
                r.setdefault("doors", []).append(("bottom", rx + max(20, (rw - 90) // 2), 90, "Garage Door", "garage", "garage"))
            if front_out_r and abs((ry + rh) - int(front_out_r["y"])) <= 48:
                pair_gf = (min(r["id"], front_out_r["id"]), max(r["id"], front_out_r["id"]))
                if pair_gf not in seen_edges:
                    seen_edges.add(pair_gf)
                    verified_edges.append({"area_1": pair_gf[0], "area_2": pair_gf[1], "type": "door"})

    return verified_edges


def solve_architectural_floorplan(
    zones: dict[str, list[dict[str, Any]]],
    metadata: dict[str, Any],
) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, str]]]:
    """Solve 2D floor plan layout & verified passage connections across Ground+Outdoor and Upper floors."""
    wf = (metadata.get("walkthrough_features") or {}) if isinstance(metadata, dict) else {}
    shapes_map = (wf.get("room_shapes") or {}) if isinstance(wf, dict) else {}
    dir_conns = (wf.get("directional_connections") or []) if isinstance(wf, dict) else []
    stairs_list = list(wf.get("stairs") or []) if isinstance(wf, dict) else []
    topology_hints = (wf.get("topology_hints") or {}) if isinstance(wf, dict) else {}
    adjacencies = (metadata.get("walkthrough_adjacencies") or []) if isinstance(metadata, dict) else []
    detected_doors = (metadata.get("detected_doors") or []) if isinstance(metadata, dict) else []
    transcripts = (metadata.get("transcripts") or []) if isinstance(metadata, dict) else []

    nbrs, conn_types, dir_sides = _build_passage_lookup(dir_conns, adjacencies)

    main_keys = {normalize_area_key(r["id"]) for r in (zones.get("main") or [])}
    upper_rooms = zones.get("upper", [])
    upper_by_key = {normalize_area_key(r["id"]): r for r in upper_rooms}

    # Filter out outdoor deck stairs from interior floor-to-floor stair anchors
    outdoor_keys = {normalize_area_key(r["id"]) for r in (zones.get("outdoor") or [])}
    interior_stairs = [
        s
        for s in stairs_list
        if isinstance(s, dict) and normalize_area_key(str(s.get("room") or "")) not in outdoor_keys
    ]

    stair_up_keys = {
        normalize_area_key(str(s.get("room") or ""))
        for s in interior_stairs
        if str(s.get("direction") or "up").lower() == "up"
    }
    stair_down_keys = {
        normalize_area_key(str(s.get("room") or ""))
        for s in interior_stairs
        if str(s.get("direction") or "").lower() == "down"
    }

    # If the home has an upper floor AND a ground-floor "back stairs" (implying a secondary staircase)
    # plus a ground-floor entry/foyer room without stairs yet, register the primary Front Stairs on the foyer!
    foyer_key = next((k for k in main_keys if "foyer" in k or "entry" in k), None)
    upper_corr_key = next((k for k in upper_by_key if "hall" in k or "corridor" in k), None)
    has_back_stairs = any("back" in str(s.get("label") or "").lower() for s in interior_stairs)
    if upper_rooms and foyer_key and has_back_stairs and foyer_key not in stair_up_keys:
        stair_up_keys.add(foyer_key)
        if upper_corr_key:
            conn_types[(min(foyer_key, upper_corr_key), max(foyer_key, upper_corr_key))] = "stairs"

    has_front_stairs = bool(upper_rooms and foyer_key and foyer_key in stair_up_keys)

    # Ensure explicit cross-floor stair pairs are present in conn_types
    for s in interior_stairs:
        if s.get("room") and s.get("paired_room"):
            a = normalize_area_key(str(s["room"]))
            b = normalize_area_key(str(s["paired_room"]))
            if a and b and a != b:
                conn_types[(min(a, b), max(a, b))] = "stairs"

    # 1. Solve Ground Floor & Outdoor Perimeter
    outdoor_features = (wf.get("outdoor_features") or []) if isinstance(wf, dict) else []
    placed_main, placed_outdoor = _solve_ground_and_outdoor_floor(
        zones.get("main", []),
        zones.get("outdoor", []),
        shapes_map,
        nbrs,
        dir_sides,
        has_front_stairs=has_front_stairs,
        has_back_stairs=has_back_stairs or bool(stair_up_keys - ({foyer_key} if foyer_key else set())),
        topology_hints=topology_hints,
        outdoor_features=outdoor_features,
        transcripts=transcripts,
    )

    # Mark inferred front staircase on ground foyer room only if it does not already have a dedicated stairwell bay
    if has_front_stairs and foyer_key:
        for mr in placed_main:
            if normalize_area_key(mr["id"]) == foyer_key and not mr.get("suppress_internal_stairs"):
                mr["has_stairs_up"] = True
                break

    # Find horizontal X centers of Ground-floor Back Stairs and Front Stairs (preferring dedicated stairwell bays!)
    ground_back_stair_cx: float | None = None
    ground_front_stair_cx: float | None = None
    for mr in placed_main:
        for sb in mr.get("stairwell_bays") or []:
            if isinstance(sb, dict):
                sb_cx = sb["x"] + sb["width"] / 2.0
                if sb.get("anchor") == "back":
                    ground_back_stair_cx = sb_cx
                elif sb.get("anchor") == "front":
                    ground_front_stair_cx = sb_cx

    for mr in placed_main:
        mk = normalize_area_key(mr["id"])
        if mk not in stair_up_keys:
            continue
        cx = mr["x"] + mr["width"] / 2.0
        if mk == foyer_key and ground_front_stair_cx is None:
            ground_front_stair_cx = cx
        elif mk != foyer_key and ground_back_stair_cx is None:
            ground_back_stair_cx = cx

    if ground_back_stair_cx is None and ground_front_stair_cx is not None:
        ground_back_stair_cx = ground_front_stair_cx

    front_porch_span: tuple[int, int] | None = None
    for oroom in placed_outdoor:
        fpb = oroom.get("front_porch_box")
        if isinstance(fpb, dict) and "x" in fpb and "width" in fpb:
            front_porch_span = (int(fpb["x"]), int(fpb["width"]))
            break

    ground_max_y = max(
        (r["y"] + r["height"] for r in [*placed_main, *placed_outdoor]),
        default=0,
    )
    upper_base_y = max(840, ground_max_y + 95) if ground_max_y > 0 else 85

    # 2. Solve Upper Level Floor Plan aligned vertically over Ground stairs
    if upper_rooms:
        across_pairs = _extract_across_hall_pairs(dir_conns, transcripts, upper_by_key)
        placed_upper = _solve_corridor_floor(
            upper_rooms,
            shapes_map,
            nbrs,
            stair_down_keys | (stair_up_keys & set(upper_by_key.keys())),
            base_y=upper_base_y,
            target_stair_center_x=ground_back_stair_cx,
            dir_sides=dir_sides,
            across_pairs=across_pairs,
            front_stair_center_x=ground_front_stair_cx if ground_front_stair_cx != ground_back_stair_cx else None,
            front_porch_span=front_porch_span,
            topology_hints=topology_hints,
        )
    else:
        placed_upper = []

    layout = {
        "main": placed_main,
        "upper": placed_upper,
        "outdoor": placed_outdoor,
    }

    # 3. Reconcile shared-wall doorways, double doors, open archways, and L-garage bays
    verified_edges = reconcile_shared_wall_doors(
        layout,
        conn_types,
        detected_doors=detected_doors,
        topology_hints=topology_hints,
    )
    return layout, verified_edges
