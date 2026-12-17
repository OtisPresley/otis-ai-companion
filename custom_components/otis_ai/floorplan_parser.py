"""Multimodal video walkthrough parser and vector SVG floor plan engine for Otis AI Companion."""
from __future__ import annotations

import asyncio
import base64
import functools
import html
import json
import logging
import math
import os
import re
import shutil
import time
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .floorplan_solver import solve_architectural_floorplan
from .local_llm import get_ffmpeg_hwaccel_args_sync
from .spatial_manager import (
    build_area_lookup_map,
    classify_area_entities,
    normalize_area_key,
    resolve_area_identifier,
)
from .video_odometry import (
    compass_cardinal_label,
    compute_video_odometry_sync,
    extract_timestamped_keyframes_sync,
    segment_walkthrough_room_visits,
)

_LOGGER = logging.getLogger(__name__)

STORAGE_KEY = "otis_ai_floorplan"
STORAGE_VERSION = 1
DEFAULT_OUTPUT_SVG_PATH = ".storage/otis_ai/media/otis_floorplan.svg"

# Area keywords for floor & outdoor classification
OUTDOOR_KEYWORDS = {
    "yard", "backyard", "frontyard", "pool", "patio", "garden", "driveway", 
    "deck", "porch", "exterior", "perimeter", "lawn", "courtyard"
}

UPPER_KEYWORDS = {
    "upper", "upstairs", "second", "2nd", "attic", "loft", "balcony", 
    "master", "master_bath", "theater", "gym",
    "office", "laundry", "guest_room", "guest_bedroom", "hallway"
}

# Floor plan layouts are dynamically synthesized from Home Assistant areas and walkthrough features.
# Kept as empty dicts for backwards compatibility with callers/tests.
GROUND_AND_OUTDOOR_BLUEPRINT: dict[str, dict[str, Any]] = {}
UPPER_FLOOR_BLUEPRINT: dict[str, dict[str, Any]] = {}


def classify_area_zone(area_key: str, area_name: str) -> str:
    """Classify an area into 'outdoor', 'upper', or 'main' floor zone."""
    key = normalize_area_key(area_key)
    name = (area_name or "").lower()

    if any(k in key or k in name for k in OUTDOOR_KEYWORDS):
        return "outdoor"
    if any(k in key or k in name for k in UPPER_KEYWORDS):
        return "upper"
    return "main"


def detect_door_orientation(
    room: dict[str, Any],
    side: str,
    pos: float,
    length: float,
    all_rooms: list[dict[str, Any]] | None = None,
) -> str:
    """Automatically detect architectural door swing orientation (inward/outward, left/right hinge)."""
    rx = float(room.get("x", 0))
    ry = float(room.get("y", 0))
    rw = float(room.get("width", 200))
    rh = float(room.get("height", 140))
    rzone = room.get("zone", "main")
    rid = room.get("id", "")

    # Exterior boundaries and outdoor areas
    is_outward = False
    if room.get("is_water") or rzone == "outdoor":
        is_outward = False
    elif side == "top" and "mudroom" in rid:
        # Mudroom door opening out to backyard
        is_outward = True
    elif side == "bottom" and (ry + rh) >= 550 and rzone == "main":
        # Front door on main floor entrance swings inward into foyer
        is_outward = False

    # Standard corner clearance hinge calculation:
    # Hinge on the side closest to adjacent perpendicular corner wall
    if side in ("top", "bottom"):
        dist_to_left = pos - rx
        dist_to_right = (rx + rw) - (pos + length)
        hinge = "left" if dist_to_left <= dist_to_right else "right"
    else:
        dist_to_top = pos - ry
        dist_to_bottom = (ry + rh) - (pos + length)
        hinge = "top" if dist_to_top <= dist_to_bottom else "bottom"

    prefix = "outward" if is_outward else "inward"
    return f"{prefix}-{hinge}"


def normalize_door_spec(
    door: Any,
    room: dict[str, Any] | None = None,
    all_rooms: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Normalize a door definition (tuple or dict) into a consistent schema with detected orientation."""
    wall_coord: float | None = None
    if isinstance(door, dict):
        side = str(door.get("side", "bottom")).lower()
        pos = float(door.get("pos", 0))
        length = float(door.get("length", 36))
        label = str(door.get("label", "Door"))
        orientation = door.get("orientation")
        door_type = str(door.get("door_type") or door.get("type") or "swing").lower()
        if door.get("wall_coord") is not None:
            try:
                wall_coord = float(door["wall_coord"])
            except (TypeError, ValueError):
                wall_coord = None
    elif isinstance(door, (list, tuple)):
        side = str(door[0]).lower()
        pos = float(door[1])
        length = float(door[2])
        label = str(door[3]) if len(door) > 3 else "Door"
        orientation = str(door[4]) if len(door) > 4 else None
        door_type = str(door[5]) if len(door) > 5 else "swing"
    else:
        return {}

    lbl_lower = label.lower()
    if "garage" in lbl_lower:
        door_type = "garage"
    elif "sliding" in lbl_lower or "pocket" in lbl_lower:
        door_type = "sliding"
    elif "double" in lbl_lower or "french" in lbl_lower:
        door_type = "double"
    elif "open" in lbl_lower or "cased" in lbl_lower or orientation in ("open", "cased"):
        door_type = "cased"

    if orientation in ("cased", "open"):
        door_type = "cased"
        orientation = None
    elif orientation in ("garage",):
        door_type = "garage"
        orientation = None

    if not orientation and room and door_type in ("swing", "double"):
        orientation = detect_door_orientation(room, side, pos, length, all_rooms)
    elif not orientation and door_type in ("swing", "double"):
        orientation = "inward-left"

    out = {
        "side": side,
        "pos": pos,
        "length": length,
        "label": label,
        "orientation": orientation,
        "door_type": door_type,
    }
    if wall_coord is not None:
        out["wall_coord"] = wall_coord
    return out


def normalize_window_spec(
    window: Any,
    room: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Normalize a window definition (tuple or dict) into a consistent schema."""
    if isinstance(window, dict):
        side = str(window.get("side", "top")).lower()
        span = str(window.get("span") or "").lower()
        default_len = 66.0 if span in ("wide", "bay") else 48.0
        length = float(window.get("length", default_len))
        if "pos" in window and window.get("pos") is not None:
            pos = float(window["pos"])
        elif room is not None:
            off = max(0.15, min(0.85, float(window.get("offset", 0.5))))
            if side in ("top", "bottom"):
                pos = float(room.get("x", 0)) + off * float(room.get("width", 200)) - length / 2.0
            else:
                pos = float(room.get("y", 0)) + off * float(room.get("height", 140)) - length / 2.0
        else:
            pos = 0.0
        label = str(window.get("label", "Window"))
        orientation = str(window.get("orientation", "exterior"))
        window_type = str(window.get("type", span or "standard")).lower()
    elif isinstance(window, (list, tuple)):
        side = str(window[0]).lower()
        pos = float(window[1])
        length = float(window[2])
        label = str(window[3]) if len(window) > 3 else "Window"
        orientation = str(window[4]) if len(window) > 4 else "exterior"
        window_type = str(window[5]) if len(window) > 5 else "standard"
    else:
        return {}

    return {
        "side": side,
        "pos": pos,
        "length": length,
        "label": label,
        "orientation": orientation,
        "window_type": window_type,
    }


def detect_exterior_windows(
    room: dict[str, Any],
    all_rooms: list[dict[str, Any]],
    min_wall_span: float = 70.0,
) -> list[dict[str, Any]]:
    """Automatically detect exterior walls and place oriented architectural window symbols."""
    rx = float(room.get("x", 0))
    ry = float(room.get("y", 0))
    rw = float(room.get("width", 200))
    rh = float(room.get("height", 140))
    rzone = room.get("zone", "main")
    rid = room.get("id", "")

    if rzone == "outdoor" or room.get("is_water") or "hallway" in rid or "garage" in rid:
        return []

    existing_doors = [normalize_door_spec(d, room) for d in room.get("doors", [])]

    def _has_door_conflict(side: str, seg_pos: float, seg_len: float) -> bool:
        for d in existing_doors:
            if d.get("side") == side:
                d_pos = d.get("pos", 0)
                d_len = d.get("length", 36)
                if not (seg_pos + seg_len < d_pos - 8 or seg_pos > d_pos + d_len + 8):
                    return True
        return False

    # Include stairwell bays and attached unautomated sub-rooms as neighboring indoor volumes so windows
    # are NEVER placed on interior walls facing a stairwell shaft or an attached Guest Bath / Closet!
    neighbors_pool: list[dict[str, Any]] = list(all_rooms)
    for other in all_rooms:
        for sb in other.get("stairwell_bays") or []:
            if isinstance(sb, dict) and "x" in sb and "width" in sb:
                neighbors_pool.append(
                    {
                        "id": f"__sb_{sb.get('id', 'st')}",
                        "zone": other.get("zone", "main"),
                        "x": sb["x"],
                        "y": sb["y"],
                        "width": sb["width"],
                        "height": sb["height"],
                    }
                )
        for sr in other.get("attached_subrooms") or []:
            if isinstance(sr, dict) and "x" in sr and "width" in sr:
                neighbors_pool.append(
                    {
                        "id": f"__sr_{sr.get('name', 'sub')}",
                        "zone": other.get("zone", "main"),
                        "x": sr["x"],
                        "y": sr["y"],
                        "width": sr["width"],
                        "height": sr["height"],
                    }
                )

    top_shared = any(
        other.get("id") != rid
        and other.get("zone") != "outdoor"
        and abs((other.get("y", 0) + other.get("height", 0)) - ry) < 15
        and not (other.get("x", 0) + other.get("width", 0) <= rx or other.get("x", 0) >= rx + rw)
        for other in neighbors_pool
    )
    bottom_shared = any(
        other.get("id") != rid
        and other.get("zone") != "outdoor"
        and abs(other.get("y", 0) - (ry + rh)) < 15
        and not (other.get("x", 0) + other.get("width", 0) <= rx or other.get("x", 0) >= rx + rw)
        for other in neighbors_pool
    )
    left_shared = any(
        other.get("id") != rid
        and other.get("zone") != "outdoor"
        and abs((other.get("x", 0) + other.get("width", 0)) - rx) < 15
        and not (other.get("y", 0) + other.get("height", 0) <= ry or other.get("y", 0) >= ry + rh)
        for other in neighbors_pool
    )
    right_shared = any(
        other.get("id") != rid
        and other.get("zone") != "outdoor"
        and abs(other.get("x", 0) - (rx + rw)) < 15
        and not (other.get("y", 0) + other.get("height", 0) <= ry or other.get("y", 0) >= ry + rh)
        for other in neighbors_pool
    )
    # For L-shaped rooms (e.g., Master wrapping around inset Master Bath), avoid placing synthetic windows on notched top/left edges
    if room.get("is_l_shape"):
        top_shared = True
        left_shared = True
    shared_by_side = {"top": top_shared, "bottom": bottom_shared, "left": left_shared, "right": right_shared}

    if room.get("windows"):
        valid_explicit: list[dict[str, Any]] = []
        for w_raw in room["windows"]:
            nw = normalize_window_spec(w_raw, room)
            w_side = nw.get("side", "top")
            # Drop false interior-wall windows and door-conflicting windows unless explicitly passed with pixel pos
            has_explicit_px = isinstance(w_raw, (list, tuple)) or (isinstance(w_raw, dict) and "pos" in w_raw)
            if not has_explicit_px and shared_by_side.get(w_side, False):
                continue
            if not has_explicit_px and _has_door_conflict(w_side, float(nw.get("pos", 0)), float(nw.get("length", 48))):
                continue
            valid_explicit.append(nw)
        if valid_explicit:
            return valid_explicit

    windows: list[dict[str, Any]] = []

    # 1. Top wall
    if not top_shared and rw >= min_wall_span:
        w_len = min(60.0, rw * 0.4)
        w_pos = rx + (rw - w_len) / 2.0
        if not _has_door_conflict("top", w_pos, w_len):
            windows.append({
                "side": "top",
                "pos": w_pos,
                "length": w_len,
                "label": f"{room.get('name', rid)} North Window",
                "orientation": "exterior",
                "window_type": "standard",
            })

    # 2. Bottom wall
    if not bottom_shared and rw >= min_wall_span:
        w_len = min(60.0, rw * 0.4)
        w_pos = rx + (rw - w_len) / 2.0
        if not _has_door_conflict("bottom", w_pos, w_len):
            windows.append({
                "side": "bottom",
                "pos": w_pos,
                "length": w_len,
                "label": f"{room.get('name', rid)} South Window",
                "orientation": "exterior",
                "window_type": "standard",
            })

    # 3. Left wall
    if not left_shared and rh >= min_wall_span:
        w_len = min(50.0, rh * 0.4)
        w_pos = ry + (rh - w_len) / 2.0
        if not _has_door_conflict("left", w_pos, w_len):
            windows.append({
                "side": "left",
                "pos": w_pos,
                "length": w_len,
                "label": f"{room.get('name', rid)} West Window",
                "orientation": "exterior",
                "window_type": "standard",
            })

    # 4. Right wall
    if not right_shared and rh >= min_wall_span:
        w_len = min(50.0, rh * 0.4)
        w_pos = ry + (rh - w_len) / 2.0
        if not _has_door_conflict("right", w_pos, w_len):
            windows.append({
                "side": "right",
                "pos": w_pos,
                "length": w_len,
                "label": f"{room.get('name', rid)} East Window",
                "orientation": "exterior",
                "window_type": "standard",
            })

    return windows


def find_room_group_span(svg: str, area_id: str) -> tuple[int, int, str, str] | None:
    """Find the start index, end index, open tag header, and inner markup for a room group."""
    open_re = re.compile(
        rf'<g\b[^>]*class="[^"]*room-group[^"]*"[^>]*data-area-id="{re.escape(area_id)}"[^>]*>'
    )
    m = open_re.search(svg)
    if not m:
        open_re_alt = re.compile(
            rf'<g\b[^>]*data-area-id="{re.escape(area_id)}"[^>]*class="[^"]*room-group[^"]*"[^>]*>'
        )
        m = open_re_alt.search(svg)
        if not m:
            return None

    start_idx = m.start()
    header_end = m.end()
    header = svg[start_idx:header_end]

    depth = 1
    pos = header_end
    tag_re = re.compile(r'(<g\b|</g>)')
    while depth > 0:
        tag_m = tag_re.search(svg, pos)
        if not tag_m:
            break
        if tag_m.group(1).startswith('<g'):
            depth += 1
        else:
            depth -= 1
        pos = tag_m.end()

    if depth == 0:
        end_idx = pos
        inner = svg[header_end:end_idx - 4]
        return start_idx, end_idx, header, inner
    return None


def sanitize_corrupted_svg_text(svg: str) -> str:
    """Sanitize corrupted <text> elements where attributes leaked into inner content."""
    def _fix_text(m: re.Match) -> str:
        tag_str = m.group(0)
        cls_name = m.group(1)
        content = m.group(2)
        xm = re.search(r'x="([0-9.]+)"', tag_str)
        ym = re.search(r'y="([0-9.]+)"', tag_str)
        x_val = xm.group(1) if xm else "40"
        y_val = ym.group(1) if ym else "40"
        clean_txt = re.sub(r'^(?:\s*(?:x|y)="[^"]*"[>\s]*)+', '', content).strip()
        return f'<text x="{x_val}" y="{y_val}" class="{cls_name}">{clean_txt}</text>'

    return re.sub(
        r'<text\b[^>]*class="([^"]*(?:room-header|room-label|subzone-pill)[^"]*)"[^>]*>(.*?)</text>',
        _fix_text,
        svg,
    )


def select_intelligent_room_controls(
    room_ents: list[dict[str, Any]],
    valid_eids: set[str] | None = None,
    area_name: str = "",
    area_id: str = "",
    max_controls: int = 3,
    devices_map: dict[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Select up to max_controls high-utility, diverse controllable devices for a room."""
    reject_keywords = (
        "cleaning", "customized_cleaning", "clean_record", "mop", "water_box",
        "child_lock", "dnd", "carpet_boost", "gentle_mode", "auto_empty", "dock_led",
        "auto_dust_collecting", "cleaning_sequence", "resume_cleaning", "multi_floor_map",
        "sleep_pause", "super_sleep", "sleep_number", "responsive_air",
        "pause_mode", "smart_sleeper", "bed_presence", "sleep_tracker",
        "ice_maker", "ice_plus", "express_freeze", "sabbath", "door_alarm",
        "filter_reset", "fresh_air", "water_filter", "air_filter",
        "poe", "port_", "switch_port", "status_led", "led_ring", "night_vision",
        "screen_saver", "auto_update", "cloud_connection", "mesh_reboot",
        "restart", "reboot", "tamper", "pairing", "update", "firmware",
        "mute", "do_not_disturb", "beep", "buzzer", "indicator", "identify",
        "detect", "motion", "recordings", "snapshots", "review_alerts", "review_detections",
        "infra_red", "record_audio", "siren_on_event", "email_on_event", "ftp_upload",
        "push_notifications", "privacy_mode", "button_sound", "no_command_mode",
        "pure_direct", "party_mode", "enhancer", "amazon_kids", "_led",
    )
    noisy_switch_platforms = {"frigate", "reolink", "snmp_switch_manager", "unifi", "alexa_media"}

    native_media_platforms = {
        "androidtv_remote", "androidtv", "apple_tv", "webostv", "samsungtv",
        "braviatv", "roku", "lg_netcast", "firetv", "yamaha_musiccast",
        "yamaha_ynca", "denonavr", "onkyo", "marantz", "sonos", "heos",
        "bluesound", "kef", "control4_mediaplayer",
    }
    secondary_media_platforms = {"cast", "airplay", "plex"}
    assistant_media_platforms = {"alexa_media", "browser_mod"}
    wrapper_media_platforms = {"music_assistant", "dlna_dmr", "upnp"}

    domain_candidates: dict[str, list[tuple[float, dict[str, Any]]]] = {
        "light": [],
        "media_player": [],
        "fan": [],
        "switch": [],
        "cover": [],
        "lock": [],
        "climate": [],
        "vacuum": [],
    }

    aname_norm = area_name.lower()

    for e in room_ents:
        eid = e.get("entity_id", "")
        if not eid or (valid_eids and eid not in valid_eids):
            continue
        if e.get("entity_category") in ("config", "diagnostic"):
            continue
        if e.get("disabled_by") or e.get("hidden_by"):
            continue

        dom = e.get("domain") or (eid.split(".")[0] if "." in eid else "")
        if dom not in domain_candidates:
            continue

        fname = (e.get("name") or e.get("friendly_name") or eid).lower()
        ename_norm = eid.lower()
        plat = str(e.get("platform") or "").lower()
        if dom == "switch" and plat in noisy_switch_platforms:
            continue
        if any(rk in ename_norm or rk in fname for rk in reject_keywords):
            continue

        dev_id = e.get("device_id")
        dev_info = devices_map.get(dev_id) if isinstance(devices_map, dict) and dev_id else None
        dev_name = str((dev_info.get("name") if isinstance(dev_info, dict) else None) or e.get("device_name") or "")
        dev_model = str((dev_info.get("model") if isinstance(dev_info, dict) else None) or "").lower()

        base_score = 0.0
        if dom == "light":
            base_score = 100.0
            if aname_norm and aname_norm in fname:
                base_score += 40.0
            if any(k in fname or k in ename_norm for k in ("main", "ceiling", "overhead", "chandelier", "recessed", "downlight", "island", "table")):
                base_score += 30.0
            if any(k in fname or k in ename_norm for k in ("accent", "cabinet", "closet", "nightlight", "strip", "bias", "under_cabinet", "counter")):
                base_score -= 30.0
        elif dom == "media_player":
            base_score = 90.0
            if plat in native_media_platforms:
                base_score += 80.0
            elif plat in secondary_media_platforms:
                base_score += 20.0
            elif plat in assistant_media_platforms:
                base_score -= 40.0
            elif plat in wrapper_media_platforms:
                base_score -= 80.0
            if any(k in dev_model for k in ("dashboard display", "renderer", "universal group")):
                base_score -= 60.0
            if any(k in fname or k in ename_norm or k in dev_name.lower() for k in ("tv", "television", "apple_tv", "shield", "roku", "soundbar", "sonos", "receiver", "avr", "stereo")):
                base_score += 35.0
            if plat == "control4_mediaplayer":
                base_score += 20.0
        elif dom == "fan":
            base_score = 85.0
            if any(k in fname or k in ename_norm for k in ("ceiling", "fan", "exhaust", "vent")):
                base_score += 25.0
        elif dom == "climate":
            base_score = 80.0
            if any(k in fname or k in ename_norm for k in ("thermostat", "hvac", "ac", "furnace", "pool")):
                base_score += 20.0
        elif dom == "cover":
            base_score = 75.0
            if any(k in fname or k in ename_norm for k in ("garage", "shades", "blinds", "curtain", "door")):
                base_score += 25.0
        elif dom == "lock":
            base_score = 75.0
            if any(k in fname or k in ename_norm for k in ("front", "garage", "deadbolt", "entry")):
                base_score += 25.0
        elif dom == "switch":
            base_score = 60.0
            if any(k in fname or k in ename_norm for k in ("fan", "exhaust", "vent", "bath_fan", "fireplace", "heater", "fountain", "pump", "pool", "disposal", "lamp")):
                base_score += 35.0
            elif any(k in fname or k in ename_norm for k in ("plug", "outlet", "switch")):
                base_score += 15.0
        elif dom == "vacuum":
            base_score = 65.0

        raw_dedup = dev_name or (e.get("name") or e.get("friendly_name") or eid.split(".", 1)[-1])
        dedup_norm = re.sub(r"[^a-z0-9]+", " ", raw_dedup.lower()).strip()
        dedup_norm = re.sub(r"\s+\d+$", "", dedup_norm).strip()
        domain_candidates[dom].append((base_score, {
            "entity": eid,
            "domain": dom,
            "name": e.get("name") or e.get("friendly_name") or eid,
            "device_id": dev_id,
            "dedup_key": dedup_norm or eid,
        }))

    for dom in domain_candidates:
        domain_candidates[dom].sort(key=lambda x: x[0], reverse=True)

    # Deduplicate media_player entities that represent the same physical device across integrations
    if domain_candidates["media_player"]:
        deduped_media: list[tuple[float, dict[str, Any]]] = []
        seen_dev_ids: set[str] = set()
        seen_media_keys: set[str] = set()
        for score, cand in domain_candidates["media_player"]:
            did = cand.get("device_id")
            dkey = cand.get("dedup_key") or cand["entity"]
            if did and did in seen_dev_ids:
                continue
            if dkey in seen_media_keys:
                continue
            if did:
                seen_dev_ids.add(did)
            seen_media_keys.add(dkey)
            deduped_media.append((score, cand))
        domain_candidates["media_player"] = deduped_media

    selected: list[dict[str, Any]] = []
    cfg_map = {
        "light": {"color": "#38bdf8", "action": "toggle"},
        "switch": {"color": "#a855f7", "action": "toggle"},
        "media_player": {"color": "#ec4899", "action": "more-info"},
        "fan": {"color": "#06b6d4", "action": "toggle"},
        "climate": {"color": "#f97316", "action": "more-info"},
        "cover": {"color": "#eab308", "action": "toggle"},
        "lock": {"color": "#10b981", "action": "more-info"},
        "vacuum": {"color": "#8b5cf6", "action": "more-info"},
    }

    if domain_candidates["light"]:
        best = domain_candidates["light"].pop(0)[1]
        selected.append({"entity": best["entity"], "color": cfg_map["light"]["color"], "action": cfg_map["light"]["action"]})

    entertainment_or_comfort: list[tuple[float, dict[str, Any]]] = []
    for key in ("media_player", "fan", "climate"):
        if domain_candidates[key]:
            entertainment_or_comfort.append(domain_candidates[key][0])

    if entertainment_or_comfort:
        entertainment_or_comfort.sort(key=lambda x: x[0], reverse=True)
        best_ec = entertainment_or_comfort[0][1]
        domain_candidates[best_ec["domain"]] = [
            c for c in domain_candidates[best_ec["domain"]] if c[1]["entity"] != best_ec["entity"]
        ]
        selected.append({
            "entity": best_ec["entity"],
            "color": cfg_map[best_ec["domain"]]["color"],
            "action": cfg_map[best_ec["domain"]]["action"],
        })

    remaining_candidates: list[tuple[float, dict[str, Any]]] = []
    for cands in domain_candidates.values():
        remaining_candidates.extend(cands)
    remaining_candidates.sort(key=lambda x: x[0], reverse=True)

    while len(selected) < max_controls and remaining_candidates:
        media_selected = sum(1 for s in selected if s["entity"].startswith("media_player."))
        has_non_media_left = any(c[1]["domain"] != "media_player" for c in remaining_candidates)
        if media_selected >= 2 and has_non_media_left:
            idx = next((i for i, c in enumerate(remaining_candidates) if c[1]["domain"] != "media_player"), 0)
            cand = remaining_candidates.pop(idx)[1]
        else:
            cand = remaining_candidates.pop(0)[1]
        cdom = cand["domain"]
        selected.append({
            "entity": cand["entity"],
            "color": cfg_map[cdom]["color"],
            "action": cfg_map[cdom]["action"],
        })

    return selected


def compute_room_center_pin_positions(
    rx: float,
    ry: float,
    rw: float,
    rh: float,
    count: int = 0,
    sub_zones_count: int = 0,
    has_container: bool = False,
) -> tuple[int, list[tuple[float, float]]]:
    """Compute non-crowded room pin capacity and centered (x, y) positions avoiding room text.

    Returns (max_pins, positions) where positions has min(count, max_pins) coordinates
    situated outward from the center of the text-free interior of the room.
    """
    pin_spacing_x = 34.0
    pin_spacing_y = 32.0

    # Room header sits at y+22 (or y+34 inside container), subzone-pills stack 16px each below it
    header_offset = 34.0 if has_container else 22.0
    text_bottom_y = ry + header_offset + (sub_zones_count * 16.0) + 18.0
    if text_bottom_y > ry + rh - 24.0 and rw >= 360.0:
        # Wide, short rooms (e.g. Hallway, Frontyard): left-aligned text occupies only the left ~240px,
        # so place pins vertically centered in the open right-of-text interior instead of overflowing the bottom.
        safe_left = max(rx + 22.0, min(rx + rw * 0.35, rx + 240.0))
        safe_right = max(safe_left + 16.0, rx + rw - 22.0)
        safe_top = ry + 18.0
        safe_bottom = max(safe_top, ry + rh - 18.0)
    else:
        safe_left = rx + 22.0
        safe_right = max(safe_left + 16.0, rx + rw - 22.0)
        safe_bottom = max(ry + 24.0, ry + rh - 18.0)
        safe_top = min(safe_bottom, max(ry + 40.0, text_bottom_y))

    usable_w = max(0.0, safe_right - safe_left)
    usable_h = max(0.0, safe_bottom - safe_top)

    max_cols = max(1, int(usable_w // pin_spacing_x))
    max_rows = max(1, int(usable_h // pin_spacing_y))
    max_pins = max(1, min(8, max_cols * max_rows))

    n = min(max(0, count), max_pins)
    if n == 0:
        return max_pins, []

    center_x = (safe_left + safe_right) / 2.0
    center_y = (safe_top + safe_bottom) / 2.0

    if n <= max_cols and (n < 4 or max_rows == 1 or usable_w >= n * pin_spacing_x):
        cols = n
    else:
        cols = min(max_cols, max(2, math.ceil(n / max_rows)))
        if max_rows >= 2 and n >= 4:
            cols = min(max_cols, math.ceil(n / 2))
    rows = math.ceil(n / cols)

    positions: list[tuple[float, float]] = []
    for idx in range(n):
        row = idx // cols
        col = idx % cols
        row_items = cols if row < rows - 1 else (n - row * cols)
        px = center_x + (col - (row_items - 1) / 2.0) * pin_spacing_x
        py = center_y + (row - (rows - 1) / 2.0) * pin_spacing_y
        px = round(max(safe_left, min(safe_right, px)), 1)
        py = round(max(safe_top, min(safe_bottom, py)), 1)
        positions.append((px, py))

    return max_pins, positions


class FloorplanParser:
    """Parses video walkthroughs, audio callouts, and topological graphs into interactive SVG floorplans."""

    def __init__(
        self,
        hass: HomeAssistant,
        storage_key: str = STORAGE_KEY,
        local_llm_manager: Any | None = None,
    ) -> None:
        """Initialize the floorplan parser."""
        self.hass = hass
        self.local_llm_manager = local_llm_manager
        self._store = Store(hass, STORAGE_VERSION, storage_key)
        self._metadata: dict[str, Any] = {}
        self._initialized: bool = False
        self._cached_svg_room_bounds: dict[str, dict[str, float]] = {}
        self._floorplan_exists: bool = False
        self._regen_progress: dict[str, Any] = {
            "active": False,
            "percent": 0,
            "stage": "Idle",
            "discovered_areas": [],
            "error": None,
        }

    def get_regen_progress(self) -> dict[str, Any]:
        """Return live background floorplan regeneration progress."""
        return dict(self._regen_progress)

    def _set_regen_progress(
        self,
        percent: int,
        stage: str,
        active: bool = True,
        discovered_areas: list[str] | None = None,
        error: str | None = None,
    ) -> None:
        """Update live background floorplan regeneration progress."""
        self._regen_progress = {
            "active": active,
            "percent": max(0, min(100, int(percent))),
            "stage": stage,
            "discovered_areas": list(discovered_areas) if discovered_areas is not None else list(self._regen_progress.get("discovered_areas") or []),
            "error": error,
        }

    async def _async_run_in_executor(self, func: Any, *args: Any, **kwargs: Any) -> Any:
        """Execute a blocking function in the Home Assistant executor pool."""
        target = func if not kwargs else functools.partial(func, *args, **kwargs)
        actual_args = args if not kwargs else ()
        if hasattr(self.hass, "async_add_executor_job"):
            try:
                res = self.hass.async_add_executor_job(target, *actual_args)
                if asyncio.iscoroutine(res) or isinstance(res, asyncio.Future):
                    return await res
                elif res is not None and not hasattr(res, "_mock_return_value"):
                    return res
            except Exception:
                pass
        try:
            return await asyncio.to_thread(target, *actual_args)
        except Exception:
            return target(*actual_args)

    def _parse_svg_room_bounds_sync(self, svg_file_path: str) -> dict[str, dict[str, float]]:
        """Parse room coordinates from floorplan SVG synchronously in executor."""
        bounds: dict[str, dict[str, float]] = {}
        if not isinstance(svg_file_path, str) or not os.path.exists(svg_file_path):
            self._floorplan_exists = False
            return bounds
        self._floorplan_exists = True
        try:
            with open(svg_file_path, encoding="utf-8") as svg_f:
                svg_txt = svg_f.read()
            if not isinstance(svg_txt, str):
                return bounds
            for m in re.finditer(
                r'<g\b[^>]*class="[^"]*room-group[^"]*"[^>]*data-area-id="([^"]*)"[^>]*>[\s\S]*?<(?:rect|polygon)\b[^>]*\bx="([0-9.]+)"\s+y="([0-9.]+)"\s+width="([0-9.]+)"\s+height="([0-9.]+)"',
                svg_txt,
            ):
                aid_svg = m.group(1)
                z_m = re.search(r'\bdata-zone="([^"]*)"', m.group(0))
                zone_svg = z_m.group(1) if z_m else "main"
                bounds[aid_svg] = {
                    "id": aid_svg,
                    "zone": zone_svg,
                    "x": float(m.group(2)),
                    "y": float(m.group(3)),
                    "width": float(m.group(4)),
                    "height": float(m.group(5)),
                }
        except Exception as err:
            _LOGGER.debug("Error parsing SVG room bounds: %s", err)
        return bounds

    def _sanitize_svg_path(self, svg_relative_path: str | None) -> str:
        """Sanitize and confine SVG output path strictly to managed media storage."""
        if not svg_relative_path:
            return DEFAULT_OUTPUT_SVG_PATH
        cleaned = os.path.normpath(str(svg_relative_path))
        # Prevent directory traversal and prevent writing to www
        if ".." in cleaned or "www" in cleaned.split(os.sep):
            _LOGGER.warning(
                "Disallowed floor plan path '%s'; confining to managed storage",
                svg_relative_path,
            )
            return DEFAULT_OUTPUT_SVG_PATH
        return cleaned

    async def async_refresh_svg_cache(self, svg_relative_path: str = DEFAULT_OUTPUT_SVG_PATH) -> None:
        """Asynchronously refresh cached SVG room bounds in executor to avoid blocking event loop."""
        svg_relative_path = self._sanitize_svg_path(svg_relative_path)
        if hasattr(self.hass, "config") and hasattr(self.hass.config, "path"):
            full_path = self.hass.config.path(svg_relative_path)
        else:
            full_path = svg_relative_path
        if not isinstance(full_path, str):
            self._cached_svg_room_bounds = {}
            return
        if hasattr(self.hass, "async_add_executor_job"):
            res = self.hass.async_add_executor_job(
                self._parse_svg_room_bounds_sync, full_path
            )
            if hasattr(res, "__await__"):
                parsed = await res
            else:
                parsed = res
            self._cached_svg_room_bounds = parsed if isinstance(parsed, dict) else {}
        else:
            parsed = self._parse_svg_room_bounds_sync(full_path)
            self._cached_svg_room_bounds = parsed if isinstance(parsed, dict) else {}

    async def async_load(self) -> dict[str, Any]:
        """Load stored floorplan metadata."""
        if hasattr(self._store, "async_load"):
            try:
                res = self._store.async_load()
                if asyncio.iscoroutine(res) or isinstance(res, asyncio.Future):
                    data = await res
                elif isinstance(res, dict):
                    data = res
                else:
                    data = None
                if data and isinstance(data, dict):
                    self._metadata = data
            except Exception:
                pass
        self._initialized = True
        svg_p = self._metadata.get("svg_path") or DEFAULT_OUTPUT_SVG_PATH
        await self.async_refresh_svg_cache(svg_p)
        return self._metadata

    async def async_save_metadata(self, metadata: dict[str, Any]) -> None:
        """Persist floorplan metadata to storage."""
        self._metadata = metadata
        if hasattr(self._store, "async_save"):
            try:
                res = self._store.async_save(metadata)
                if asyncio.iscoroutine(res) or isinstance(res, asyncio.Future):
                    await res
            except Exception:
                pass

    def has_walkthrough(self) -> bool:
        """Check if a video walkthrough has been completed."""
        return bool(self._metadata.get("walkthrough_completed", False))

    def _read_svg_content_sync(self, full_path: str) -> str | None:
        """Read SVG content synchronously in executor."""
        if not os.path.isfile(full_path):
            return None
        try:
            with open(full_path, encoding="utf-8") as f:
                return f.read()
        except Exception as err:
            _LOGGER.debug("Could not read floorplan SVG content: %s", err)
            return None

    async def async_get_svg_content(self, svg_relative_path: str = DEFAULT_OUTPUT_SVG_PATH) -> str | None:
        """Asynchronously return raw SVG content from executor."""
        if hasattr(self.hass, "config") and hasattr(self.hass.config, "path"):
            full_path = self.hass.config.path(svg_relative_path)
        else:
            full_path = svg_relative_path
        return await self._async_run_in_executor(self._read_svg_content_sync, full_path)

    def floorplan_exists(self) -> bool:
        """Check if an interactive floorplan SVG already exists in managed storage."""
        if self._floorplan_exists or bool(self._cached_svg_room_bounds):
            return True
        if hasattr(self.hass, "config") and hasattr(self.hass.config, "path"):
            full_path = self.hass.config.path(DEFAULT_OUTPUT_SVG_PATH)
            try:
                asyncio.get_running_loop()
                return self._floorplan_exists
            except RuntimeError:
                return os.path.exists(full_path)
        return False

    def get_lovelace_yaml(self) -> str | None:
        """Return cached lovelace card YAML if available."""
        return self._metadata.get("lovelace_yaml")

    def cleanup_previous_uploads(self, upload_dir: str) -> int:
        """Remove any previously uploaded walkthrough video or audio files to conserve disk space."""
        if not os.path.isdir(upload_dir):
            return 0
        removed = 0
        for fname in os.listdir(upload_dir):
            if fname.startswith("walkthrough_upload") or fname.startswith("walkthrough_audio"):
                fpath = os.path.join(upload_dir, fname)
                if os.path.isfile(fpath):
                    try:
                        os.remove(fpath)
                        removed += 1
                    except Exception as err:
                        _LOGGER.warning("Could not remove old walkthrough file %s: %s", fpath, err)
        if removed:
            _LOGGER.info("Cleaned up %d previous walkthrough file(s) from %s", removed, upload_dir)
        return removed

    async def async_extract_audio_from_video(self, video_path: str, output_wav_path: str) -> bool:
        """Extract a 16kHz mono audio track from a walkthrough video using ffmpeg."""
        if not await self._async_run_in_executor(os.path.exists, video_path):
            _LOGGER.error("Walkthrough video file not found: %s", video_path)
            return False

        ffmpeg_bin = await self._async_run_in_executor(shutil.which, "ffmpeg") or "/usr/bin/ffmpeg"
        if not await self._async_run_in_executor(os.path.exists, ffmpeg_bin):
            _LOGGER.warning("ffmpeg binary not found in container path. Skipping audio extraction.")
            return False

        if output_wav_path.lower().endswith(".mp3"):
            cmd = [
                ffmpeg_bin,
                "-i", video_path,
                "-vn",
                "-acodec", "libmp3lame",
                "-ac", "1",
                "-ar", "16000",
                "-b:a", "32k",
                "-y",
                output_wav_path,
            ]
        else:
            cmd = [
                ffmpeg_bin,
                "-i", video_path,
                "-vn",
                "-acodec", "pcm_s16le",
                "-ac", "1",
                "-ar", "16000",
                "-y",
                output_wav_path,
            ]

        try:
            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await process.communicate()
            if process.returncode == 0 and await self._async_run_in_executor(os.path.exists, output_wav_path):
                _LOGGER.info("Successfully extracted walkthrough audio to %s", output_wav_path)
                return True
            else:
                _LOGGER.warning("ffmpeg audio extraction failed (code %s): %s", process.returncode, stderr.decode("utf-8", "ignore")[-300:])
                return False
        except Exception as err:
            _LOGGER.error("Error executing ffmpeg subprocess: %s", err)
            return False

    async def async_extract_audio_from_videos(
        self,
        video_paths: list[str],
        output_dir: str,
        preferred_format: str = "mp3",
    ) -> list[str]:
        """Extract audio tracks sequentially from a list of walkthrough video clips."""
        extracted_paths: list[str] = []
        await self._async_run_in_executor(os.makedirs, output_dir, exist_ok=True)
        for idx, vpath in enumerate(video_paths, start=1):
            if not await self._async_run_in_executor(os.path.exists, vpath):
                _LOGGER.warning("Video clip %s not found. Skipping.", vpath)
                continue
            ext = preferred_format.lower().lstrip(".")
            target_name = f"walkthrough_audio.{ext}" if idx == 1 else f"walkthrough_audio_{idx}.{ext}"
            target_path = os.path.join(output_dir, target_name)
            success = await self.async_extract_audio_from_video(vpath, target_path)
            if not success and ext == "mp3":
                target_path = os.path.join(
                    output_dir,
                    "walkthrough_audio.wav" if idx == 1 else f"walkthrough_audio_{idx}.wav",
                )
                success = await self.async_extract_audio_from_video(vpath, target_path)
            if success and await self._async_run_in_executor(os.path.exists, target_path):
                extracted_paths.append(target_path)
        return extracted_paths

    async def async_concatenate_audio_clips(
        self, audio_paths: list[str], output_path: str
    ) -> bool:
        """Concatenate multiple sequential audio clips into a unified audio track using ffmpeg."""
        if not audio_paths:
            return False
        if len(audio_paths) == 1:
            try:
                def _copy_single() -> None:
                    if os.path.abspath(audio_paths[0]) != os.path.abspath(output_path):
                        shutil.copyfile(audio_paths[0], output_path)

                await self._async_run_in_executor(_copy_single)
                return True
            except Exception as err:
                _LOGGER.warning("Could not copy single audio track to %s: %s", output_path, err)
                return False

        ffmpeg_bin = await self._async_run_in_executor(shutil.which, "ffmpeg") or "/usr/bin/ffmpeg"
        if not await self._async_run_in_executor(os.path.exists, ffmpeg_bin):
            _LOGGER.warning("ffmpeg binary not found. Skipping audio clip concatenation.")
            return False

        list_file = os.path.join(os.path.dirname(output_path), f"concat_manifest_{int(time.time())}.txt")
        try:
            def _write_manifest() -> None:
                with open(list_file, "w", encoding="utf-8") as f:
                    for a_path in audio_paths:
                        escaped = a_path.replace("'", "'\\''")
                        f.write(f"file '{escaped}'\n")

            await self._async_run_in_executor(_write_manifest)

            cmd = [
                ffmpeg_bin,
                "-f", "concat",
                "-safe", "0",
                "-i", list_file,
                "-c", "copy",
                "-y",
                output_path,
            ]
            process = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await process.communicate()
            if process.returncode == 0 and await self._async_run_in_executor(os.path.exists, output_path):
                _LOGGER.info("Successfully concatenated %d audio clips into %s", len(audio_paths), output_path)
                return True
            else:
                _LOGGER.debug("Direct concat copy failed, attempting re-encode concat: %s", stderr.decode("utf-8", "ignore")[-200:])
                filter_inputs = "".join(f"[{i}:a]" for i in range(len(audio_paths)))
                cmd_reencode = [ffmpeg_bin]
                for a_p in audio_paths:
                    cmd_reencode.extend(["-i", a_p])
                cmd_reencode.extend([
                    "-filter_complex", f"{filter_inputs}concat=n={len(audio_paths)}:v=0:a=1[outa]",
                    "-map", "[outa]",
                    "-y",
                    output_path,
                ])
                proc2 = await asyncio.create_subprocess_exec(
                    *cmd_reencode,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                )
                await proc2.communicate()
                return proc2.returncode == 0 and await self._async_run_in_executor(os.path.exists, output_path)
        except Exception as err:
            _LOGGER.warning("ffmpeg concatenation exception: %s", err)
            return False
        finally:
            def _cleanup_manifest() -> None:
                if os.path.exists(list_file):
                    try:
                        os.remove(list_file)
                    except Exception:
                        pass

            await self._async_run_in_executor(_cleanup_manifest)

    def _get_local_llm_manager(self) -> Any | None:
        """Resolve Otis AI's local Edge LLM/Vision/Whisper manager (zero cloud calls)."""
        if getattr(self, "local_llm_manager", None) is not None:
            return self.local_llm_manager
        if hasattr(self.hass, "data") and isinstance(self.hass.data, dict):
            otis_data = self.hass.data.get(DOMAIN, {})
            if isinstance(otis_data, dict):
                if otis_data.get("local_llm_manager") is not None:
                    return otis_data["local_llm_manager"]
                for val in otis_data.values():
                    if isinstance(val, dict) and val.get("local_llm_manager") is not None:
                        return val["local_llm_manager"]
        return None

    async def async_extract_keyframes_from_video(
        self,
        video_path: str,
        output_dir: str,
        prefix: str = "frame",
        max_frames: int = 36,
        scale_width: int = 1024,
    ) -> list[str]:
        """Extract sharp JPEG keyframes across the walkthrough video using local hardware-accelerated ffmpeg."""
        def _check_inputs() -> tuple[bool, str | None, list[str]]:
            if not os.path.exists(video_path):
                return False, None, []
            f_bin = shutil.which("ffmpeg") or "/usr/bin/ffmpeg"
            if not os.path.exists(f_bin):
                return False, None, []
            os.makedirs(output_dir, exist_ok=True)
            return True, f_bin, get_ffmpeg_hwaccel_args_sync()

        valid, ffmpeg_bin, hwaccel_args = await self._async_run_in_executor(_check_inputs)
        if not valid or not ffmpeg_bin:
            return []

        duration_sec = 0.0
        try:
            probe_proc = await asyncio.create_subprocess_exec(
                ffmpeg_bin, "-i", video_path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            _, probe_err = await probe_proc.communicate()
            m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", (probe_err or b"").decode("utf-8", "ignore"))
            if m:
                duration_sec = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        except Exception:
            duration_sec = 0.0

        fps_val = (
            max(0.03, min(2.0, max_frames / max(duration_sec, 1.0)))
            if duration_sec > 0
            else 0.25
        )
        pattern = os.path.join(output_dir, f"{prefix}_%03d.jpg")

        async def _run_extract(hw_args: list[str]) -> list[str]:
            cmd = [
                ffmpeg_bin,
                *hw_args,
                "-i", video_path,
                "-vf", f"fps={fps_val:.4f},scale={int(scale_width)}:-1",
                "-frames:v", str(max_frames),
                "-q:v", "3",
                "-y",
                pattern,
            ]
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            await proc.communicate()

            def _collect_frames() -> list[str]:
                if not os.path.exists(output_dir):
                    return []
                return sorted(
                    os.path.join(output_dir, f)
                    for f in os.listdir(output_dir)
                    if f.startswith(prefix) and f.endswith(".jpg")
                )

            return await self._async_run_in_executor(_collect_frames)

        try:
            frames = await _run_extract(hwaccel_args)
            if not frames and hwaccel_args:
                frames = await _run_extract([])
            return frames
        except Exception as err:
            _LOGGER.debug("Keyframe extraction skipped: %s", err)
            return []

    async def async_analyze_walkthrough_audio(
        self,
        audio_path: str,
        area_list: list[dict[str, Any]],
        frame_paths: list[str] | None = None,
    ) -> dict[str, Any]:
        """Transcribe walkthrough audio & frames 100% locally via Otis Edge AI (Whisper + Local Vision VLM)."""
        result: dict[str, Any] = {
            "transcript": "",
            "segments": [],
            "ordered_areas": [],
            "adjacencies": [],
            "contained_areas": {},
            "floor_assignments": {},
            "detected_doors": [],
            "detected_windows": [],
        }
        if not audio_path:
            return result

        llm_mgr = self._get_local_llm_manager()
        if llm_mgr is None:
            _LOGGER.warning("Local Edge AI manager unavailable; skipping walkthrough analysis (zero cloud fallback).")
            return result

        areas_desc = [{"id": a.get("id", ""), "name": a.get("name", "")} for a in area_list]
        area_names_csv = ", ".join(str(a.get("name") or a.get("id") or "") for a in area_list if a.get("name") or a.get("id"))
        whisper_hint = (
            f"Home architectural walkthrough visiting: {area_names_csv}. "
            "Doors, open archway, cased opening, windows, bay window, stairs going up, stairs going down, hallway, island, pool."
        )

        # 1. 100% Local Offline Faster-Whisper Transcription with Word Timestamps
        stt_res = await llm_mgr.async_transcribe_audio_local(
            audio_path,
            initial_prompt=whisper_hint,
            word_timestamps=True,
            unload_after=True,
        )
        transcript = str(stt_res.get("text") or "").strip()
        segments = stt_res.get("segments") if isinstance(stt_res.get("segments"), list) else []
        result["transcript"] = transcript
        result["segments"] = segments

        # 2. Local Vision VLM + Local Text Topology Parsing (100% local via Ollama)
        parsed: dict[str, Any] = {}
        try:
            def _load_frame_batches_sync() -> list[str]:
                out_b64: list[str] = []
                for fp in (frame_paths or [])[:12]:
                    if os.path.isfile(fp):
                        try:
                            with open(fp, "rb") as imgf:
                                out_b64.append(base64.b64encode(imgf.read()).decode("ascii"))
                        except Exception:
                            pass
                return out_b64

            sample_b64 = await self._async_run_in_executor(_load_frame_batches_sync) if frame_paths else []
            seg_lines = [
                f"[{s.get('start', 0):.1f}s-{s.get('end', 0):.1f}s] {s.get('text', '')}"
                for s in segments
                if isinstance(s, dict) and s.get("text")
            ]
            timed_transcript = "\n".join(seg_lines) if seg_lines else transcript

            struct_prompt = (
                "Analyze this local home walkthrough transcript (with timestamps) and visual observations.\n"
                f"Registered Home Assistant areas: {json.dumps(areas_desc)}\n"
                f"Timestamped Walkthrough Transcript:\n{timed_transcript or '(no speech detected)'}\n\n"
                "Extract ONLY valid JSON matching this exact schema:\n"
                '{"ordered_areas": ["area_id_1", "area_id_2"], '
                '"adjacencies": [["area_id_1", "area_id_2"]], '
                '"contained_areas": {"great_room": ["kitchen"]}, '
                '"floor_assignments": {"area_id_1": "outdoor", "area_id_2": "main"}, '
                '"doors": [{"room": "foyer", "wall": "bottom", "orientation": "inward-right", "label": "Front Door"}], '
                '"windows": [{"room": "dining_room", "wall": "bottom", "label": "Bay Window"}], '
                '"stairs": [{"room": "mudroom", "direction": "up", "label": "Stairs (UP)"}], '
                '"outdoor_features": [{"room": "backyard", "feature": "pool", "label": "Pool & Patio"}], '
                '"room_shapes": {"great_room": {"shape": "wide", "size": "large"}}, '
                '"directional_connections": [{"from": "foyer", "to": "great_room", "side": "top", "type": "open"}]}'
            )

            if sample_b64 and hasattr(llm_mgr, "async_query_vision_json"):
                # Inspect frames in compact 4-frame batches locally on Vulkan iGPU/CPU
                v_res = await llm_mgr.async_query_vision_json(
                    images_b64=sample_b64[:4],
                    prompt=struct_prompt,
                    max_tokens=1024,
                    timeout=180.0,
                )
                if v_res.get("success") and isinstance(v_res.get("data"), dict):
                    parsed = v_res["data"]

            if not parsed and transcript and hasattr(llm_mgr, "async_generate"):
                gen_res = await llm_mgr.async_generate(
                    prompt=struct_prompt,
                    system_prompt="Return strictly valid JSON only with no markdown prose.",
                    temperature=0.05,
                    max_tokens=1024,
                    timeout=120.0,
                )
                raw_txt = str(gen_res.get("response") or "").strip()
                cleaned_json = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_txt, flags=re.IGNORECASE | re.DOTALL).strip()
                m = re.search(r"\{[\s\S]*\}", cleaned_json)
                if m:
                    parsed = json.loads(m.group(0))
        except Exception as err:
            _LOGGER.warning("Local walkthrough multimodal struct extraction warning: %s", err)

        try:

            valid_ids = build_area_lookup_map(area_list)

            ordered: list[str] = []
            for raw_aid in parsed.get("ordered_areas") or []:
                resolved = resolve_area_identifier(str(raw_aid), valid_ids)
                if resolved and resolved not in ordered:
                    ordered.append(resolved)

            # Supplement with deterministic regex speech callouts on the transcript
            if transcript:
                regex_callouts = self.parse_speech_callouts(transcript, area_list)
                for c in regex_callouts:
                    cid = c.get("area_id")
                    if cid and cid not in ordered:
                        ordered.append(cid)

            result["ordered_areas"] = ordered

            adjacencies: list[list[str]] = []
            for pair in parsed.get("adjacencies") or []:
                if isinstance(pair, (list, tuple)) and len(pair) == 2:
                    a1 = resolve_area_identifier(str(pair[0]), valid_ids)
                    a2 = resolve_area_identifier(str(pair[1]), valid_ids)
                    if a1 and a2 and a1 != a2:
                        adjacencies.append([a1, a2])

            result["adjacencies"] = adjacencies

            contained: dict[str, list[str]] = {}
            raw_contained = parsed.get("contained_areas") or {}
            if isinstance(raw_contained, dict):
                for p_raw, c_list in raw_contained.items():
                    p_id = resolve_area_identifier(str(p_raw), valid_ids)
                    if p_id and isinstance(c_list, list):
                        resolved_children = []
                        for c_raw in c_list:
                            c_id = resolve_area_identifier(str(c_raw), valid_ids)
                            if c_id and c_id != p_id:
                                resolved_children.append(c_id)
                        if resolved_children:
                            contained[p_id] = resolved_children
            result["contained_areas"] = contained

            floors: dict[str, str] = {}
            raw_floors = parsed.get("floor_assignments") or {}
            if isinstance(raw_floors, dict):
                for a_raw, fl_val in raw_floors.items():
                    a_id = resolve_area_identifier(str(a_raw), valid_ids)
                    fl_norm = str(fl_val).lower().strip()
                    if fl_norm in ("ground", "main", "first", "1st"):
                        fl_norm = "main"
                    elif fl_norm in ("upper", "upstairs", "second", "2nd"):
                        fl_norm = "upper"
                    elif fl_norm in ("outdoor", "exterior", "yard"):
                        fl_norm = "outdoor"
                    if a_id and fl_norm in ("main", "upper", "outdoor"):
                        floors[a_id] = fl_norm
            result["floor_assignments"] = floors

            # Doors detection with orientation
            doors_out: list[dict[str, Any]] = []
            for raw_d in parsed.get("doors") or []:
                if isinstance(raw_d, dict):
                    r_id = resolve_area_identifier(str(raw_d.get("room") or raw_d.get("area_id") or ""), valid_ids)
                    wall = str(raw_d.get("wall") or raw_d.get("side") or "bottom").lower()
                    if r_id and wall in ("top", "bottom", "left", "right"):
                        doors_out.append({
                            "room": r_id,
                            "side": wall,
                            "orientation": str(raw_d.get("orientation") or "inward-left"),
                            "label": str(raw_d.get("label") or "Door"),
                            "type": str(raw_d.get("type") or "swing"),
                        })
            result["detected_doors"] = doors_out

            # Windows detection with orientation
            windows_out: list[dict[str, Any]] = []
            for raw_w in parsed.get("windows") or []:
                if isinstance(raw_w, dict):
                    r_id = resolve_area_identifier(str(raw_w.get("room") or raw_w.get("area_id") or ""), valid_ids)
                    wall = str(raw_w.get("wall") or raw_w.get("side") or "top").lower()
                    if r_id and wall in ("top", "bottom", "left", "right"):
                        windows_out.append({
                            "room": r_id,
                            "side": wall,
                            "label": str(raw_w.get("label") or "Window"),
                            "orientation": "exterior",
                        })
            result["detected_windows"] = windows_out

            # Stairs, outdoor features, room shapes, and directional connections
            stairs_out: list[dict[str, Any]] = []
            for raw_s in parsed.get("stairs") or []:
                if isinstance(raw_s, dict):
                    r_id = resolve_area_identifier(str(raw_s.get("room") or ""), valid_ids)
                    direction = str(raw_s.get("direction") or "up").lower()
                    if r_id and direction in ("up", "down"):
                        stairs_out.append({
                            "room": r_id,
                            "direction": direction,
                            "label": str(raw_s.get("label") or f"Stairs ({direction.upper()})"),
                        })
            result["stairs"] = stairs_out

            outdoor_out: list[dict[str, Any]] = []
            for raw_o in parsed.get("outdoor_features") or []:
                if isinstance(raw_o, dict):
                    r_id = resolve_area_identifier(str(raw_o.get("room") or ""), valid_ids)
                    feat = str(raw_o.get("feature") or "").lower()
                    if r_id and feat:
                        outdoor_out.append({
                            "room": r_id,
                            "feature": feat,
                            "label": str(raw_o.get("label") or feat.replace("_", " ").title()),
                        })
            result["outdoor_features"] = outdoor_out

            shapes_out: dict[str, dict[str, str]] = {}
            raw_shapes = parsed.get("room_shapes") or {}
            if isinstance(raw_shapes, dict):
                for raw_rk, sval in raw_shapes.items():
                    r_id = resolve_area_identifier(str(raw_rk), valid_ids)
                    if r_id and isinstance(sval, dict):
                        shape = str(sval.get("shape") or "square").lower()
                        size = str(sval.get("size") or "medium").lower()
                        if shape in ("wide", "tall", "square", "corridor") and size in ("large", "medium", "small"):
                            shapes_out[r_id] = {"shape": shape, "size": size}
            result["room_shapes"] = shapes_out

            dir_conns_out: list[dict[str, str]] = []
            for raw_c in parsed.get("directional_connections") or []:
                if isinstance(raw_c, dict):
                    f_id = resolve_area_identifier(str(raw_c.get("from") or ""), valid_ids)
                    t_id = resolve_area_identifier(str(raw_c.get("to") or ""), valid_ids)
                    side = str(raw_c.get("side") or "").lower()
                    ctype = str(raw_c.get("type") or "door").lower()
                    if f_id and t_id and f_id != t_id and side in ("top", "bottom", "left", "right"):
                        dir_conns_out.append({
                            "from": f_id,
                            "to": t_id,
                            "side": side,
                            "type": ctype if ctype in ("open", "door", "stairs") else "door",
                        })
            result["directional_connections"] = dir_conns_out

            _LOGGER.info(
                "Walkthrough audio analysis complete: %d areas ordered (%s), %d adjacencies, doors=%d, windows=%d",
                len(ordered),
                ordered,
                len(adjacencies),
                len(doors_out),
                len(windows_out),
            )
        except Exception as err:
            _LOGGER.warning("Local walkthrough audio/frame parsing failed: %s", err)

        return result

    async def _async_inspect_room_visit_vlm(
        self,
        llm_mgr: Any,
        vision_model: str,
        visit: dict[str, Any],
        extracted_frames: list[dict[str, Any]],
        area_list: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Inspect all directional wall keyframes of a single room visit locally via qwen2.5vl:3b."""
        out: dict[str, Any] = {
            "shape": None,
            "size": None,
            "width_ft": None,
            "depth_ft": None,
            "doors": [],
            "windows": [],
            "stairs": None,
            "sub_zones": [],
            "outdoor_features": [],
        }
        if not extracted_frames or llm_mgr is None or not hasattr(llm_mgr, "async_query_vision_json"):
            return out

        def _read_frames_b64_sync(items: list[dict[str, Any]]) -> list[tuple[dict[str, Any], str]]:
            pairs: list[tuple[dict[str, Any], str]] = []
            for item in items:
                fpath = item.get("path")
                if fpath and os.path.isfile(fpath):
                    try:
                        with open(fpath, "rb") as f:
                            pairs.append((item, base64.b64encode(f.read()).decode("ascii")))
                    except Exception:
                        pass
            return pairs

        loaded_pairs = await self._async_run_in_executor(_read_frames_b64_sync, extracted_frames)
        if not loaded_pairs:
            return out

        area_names = [str(a.get("name") or a.get("id") or "") for a in area_list]
        room_id = str(visit.get("area_id") or "")
        room_name = str(visit.get("area_name") or room_id)
        narration = str(visit.get("narration") or "").strip()
        walk_ft = float(visit.get("walk_path_ft") or 0.0)
        dwell_s = float(visit.get("dwell_s") or 0.0)

        # Split directional wall frames into compact 2-frame passes (max 672px) so every wall fits well within 8192 context
        for batch_start in range(0, len(loaded_pairs), 2):
            batch = loaded_pairs[batch_start : batch_start + 2]
            batch_imgs = [b64 for _, b64 in batch]
            frame_notes = ", ".join(
                f"Image {i + 1}: facing {meta.get('cardinal', 'North')} ({meta.get('wall', 'top')} wall) at t={meta.get('t', 0):.1f}s"
                for i, (meta, _) in enumerate(batch)
            )
            vlm_prompt = (
                f"Room being inspected: '{room_name}' (id='{room_id}').\n"
                f"Camera orientations in attached images: {frame_notes}.\n"
                f"Optical-flow traverse: {walk_ft:.1f} ft walked over {dwell_s:.1f}s.\n"
                f"Speaker narration during this room visit: \"{narration or 'none'}\"\n"
                f"Known home rooms: {', '.join(area_names)}\n\n"
                "Inspect EVERY wall, doorway (single swing, double/French, cased archway, sliding, garage bay), "
                "exterior window, staircase, L-shape corner/alcove, unautomated adjacent closet/bath/nook, "
                "and outdoor structure (pool, wooden deck, built-in hot tub/spa, grill, wrap-around front porch, upper balcony).\n"
                "Return ONLY valid JSON matching this schema:\n"
                "{\n"
                '  "shape": "wide|tall|square|corridor|l_shape",\n'
                '  "is_l_shape": false,\n'
                '  "l_notch_corner": "top-left|top-right|bottom-left|bottom-right|none",\n'
                '  "size": "large|medium|small",\n'
                '  "width_ft": 16,\n'
                '  "depth_ft": 14,\n'
                '  "doors": [{"wall": "top|right|bottom|left", "type": "swing|double|cased|sliding|garage", "offset": 0.5, "orientation": "inward-left|inward-right|outward-left|outward-right", "label": "Door"}],\n'
                '  "windows": [{"wall": "top|right|bottom|left", "span": "standard|wide|bay", "offset": 0.5, "label": "Window"}],\n'
                '  "has_stairs": false,\n'
                '  "stair_direction": "up|down|none",\n'
                '  "sub_rooms": [{"name": "Walk-In Closet", "wall": "left"}],\n'
                '  "outdoor_features": ["pool", "deck", "hot_tub", "grill", "front_porch", "wrap_around_porch", "upper_balcony"]\n'
                "}"
            )
            vres = await llm_mgr.async_query_vision_json(
                images_b64=batch_imgs,
                prompt=vlm_prompt,
                model=vision_model,
                max_tokens=720,
                timeout=120.0,
            )
            data = vres.get("data") if isinstance(vres, dict) else None
            if not isinstance(data, dict) or not data:
                continue

            shp = str(data.get("shape") or "").lower().strip()
            if shp in ("wide", "tall", "square", "corridor", "l_shape") and not out["shape"]:
                out["shape"] = "wide" if shp == "l_shape" else shp
            raw_l_flag = data.get("is_l_shape")
            is_l_bool = (raw_l_flag is True) or (
                isinstance(raw_l_flag, str) and raw_l_flag.strip().lower() in ("true", "yes", "1")
            )
            nc = str(data.get("l_notch_corner") or "").lower().strip()
            if (is_l_bool or shp == "l_shape") and nc in ("top-left", "top-right", "bottom-left", "bottom-right"):
                out["_l_shape_votes"] = int(out.get("_l_shape_votes") or 0) + 1
                out["l_notch_corner"] = nc
                # Require multi-batch VLM consensus (or large room confirmation) so single-frame noise never creates bogus L-shapes
                if out["_l_shape_votes"] >= 2:
                    out["is_l_shape"] = True
            sz = str(data.get("size") or "").lower().strip()
            if sz in ("large", "medium", "small") and not out["size"]:
                out["size"] = sz

            for dim_k in ("width_ft", "depth_ft"):
                try:
                    val = float(data.get(dim_k) or 0)
                    if 4.0 <= val <= 80.0 and out[dim_k] is None:
                        out[dim_k] = round(val, 1)
                except (TypeError, ValueError):
                    pass

            default_wall = str(batch[0][0].get("wall") or "top")
            for raw_d in data.get("doors") or []:
                if not isinstance(raw_d, dict):
                    continue
                wall = str(raw_d.get("wall") or default_wall).lower().strip()
                if wall not in ("top", "bottom", "left", "right"):
                    wall = default_wall
                dtype = str(raw_d.get("type") or "swing").lower().strip()
                if dtype not in ("swing", "double", "cased", "sliding", "garage"):
                    dtype = "swing"
                try:
                    offset = max(0.12, min(0.88, float(raw_d.get("offset", 0.5))))
                except (TypeError, ValueError):
                    offset = 0.5
                orient = str(raw_d.get("orientation") or "inward-left").lower().strip()
                lbl = str(raw_d.get("label") or "Door").strip()[:40]
                out["doors"].append(
                    {
                        "room": room_id,
                        "side": wall,
                        "type": dtype,
                        "offset": round(offset, 2),
                        "orientation": orient,
                        "label": lbl,
                    }
                )

            for raw_w in data.get("windows") or []:
                if not isinstance(raw_w, dict):
                    continue
                wall = str(raw_w.get("wall") or default_wall).lower().strip()
                if wall not in ("top", "bottom", "left", "right"):
                    wall = default_wall
                span = str(raw_w.get("span") or "standard").lower().strip()
                try:
                    offset = max(0.15, min(0.85, float(raw_w.get("offset", 0.5))))
                except (TypeError, ValueError):
                    offset = 0.5
                lbl = str(raw_w.get("label") or f"{room_name} {compass_cardinal_label(wall)} Window").strip()[:48]
                if not any(w["side"] == wall and abs(w.get("offset", 0.5) - offset) < 0.22 for w in out["windows"]):
                    out["windows"].append(
                        {
                            "room": room_id,
                            "side": wall,
                            "span": span if span in ("standard", "wide", "bay") else "standard",
                            "offset": round(offset, 2),
                            "label": lbl,
                            "orientation": "exterior",
                        }
                    )

            if data.get("has_stairs") and str(data.get("stair_direction") or "").lower() in ("up", "down"):
                sdir = str(data.get("stair_direction")).lower()
                out["stairs"] = {
                    "room": room_id,
                    "direction": sdir,
                    "label": f"Stairs ({sdir.upper()})",
                }

            for sr in data.get("sub_rooms") or []:
                if isinstance(sr, dict) and sr.get("name"):
                    sr_name = str(sr["name"]).strip()[:36]
                    if sr_name and sr_name not in out["sub_zones"]:
                        out["sub_zones"].append(sr_name)

            allowed_out = ("pool", "deck", "hot_tub", "spa", "grill", "front_porch", "wrap_around_porch", "upper_balcony")
            for ofeat in data.get("outdoor_features") or []:
                f_str = str(ofeat or "").lower().strip()
                if f_str == "spa":
                    f_str = "hot_tub"
                if f_str in allowed_out and f_str not in out["outdoor_features"]:
                    out["outdoor_features"].append(f_str)

        return out

    async def _async_synthesize_architectural_topology(
        self,
        llm_mgr: Any,
        transcripts: list[str],
        floor_assignments: dict[str, str],
        room_shapes: dict[str, dict[str, Any]],
        dir_connections: list[dict[str, Any]],
        stairs: list[dict[str, Any]],
        outdoor_features: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Stage 3.5: 100% local text-LLM topological synthesis fusing transcript + odometry + VLM features."""
        if llm_mgr is None or not hasattr(llm_mgr, "async_generate") or not room_shapes:
            return {}

        summary_rooms = []
        for aid, prof in room_shapes.items():
            summary_rooms.append(
                {
                    "id": aid,
                    "floor": floor_assignments.get(aid, "main"),
                    "shape": prof.get("shape"),
                    "is_l_shape": bool(prof.get("is_l_shape")),
                    "l_notch_corner": prof.get("l_notch_corner"),
                    "size": prof.get("size"),
                    "cx": prof.get("centroid_x_ft"),
                    "cy": prof.get("centroid_y_ft"),
                    "sub_zones": prof.get("sub_zones") or [],
                    "subzone_positions": prof.get("subzone_positions") or {},
                }
            )

        prompt = (
            "You are an architectural floor plan topology synthesizer. Given the walkthrough transcript, "
            "8-FPS optical-flow room centroids (cx, cy in ft), VLM observations, and room transitions, "
            "extract structural layout constraints as strict JSON.\n\n"
            f"TRANSCRIPT:\n{chr(10).join(transcripts)[:3500]}\n\n"
            f"ROOMS:\n{json.dumps(summary_rooms)}\n\n"
            f"TRANSITIONS:\n{json.dumps(dir_connections[:40])}\n\n"
            f"STAIRS:\n{json.dumps(stairs)}\n\n"
            f"OUTDOOR_FEATURES:\n{json.dumps(outdoor_features)}\n\n"
            "Return ONLY valid JSON with these keys (omit empty items):\n"
            "{\n"
            '  "l_shape_rooms": [{"room": "room_id", "notch": "top-left|top-right|bottom-left|bottom-right"}],\n'
            '  "between_rooms": [{"room": "middle_id", "between": ["room_a", "room_b"]}],\n'
            '  "stair_placements": [{"label": "Back Stairs", "ground_between": ["room_a", "room_b"], "upper_between": ["room_c", "room_d"]}],\n'
            '  "wrap_porch_rooms": ["front_protruding_room_id"],\n'
            '  "double_doors": [{"from": "room_a", "to": "room_b"}],\n'
            '  "ensuite_subrooms": [{"parent": "room_id", "subrooms": [{"name": "Guest Bath", "side": "left"}, {"name": "Walk-In Closet", "side": "top-left"}]}],\n'
            '  "outdoor_layout": {"backyard": {"deck": {"side": "bottom-right", "has_hot_tub": true, "has_grill": true}, "pool": {"side": "left-center"}}}\n'
            "}"
        )
        try:
            res = await llm_mgr.async_generate(
                prompt=prompt,
                temperature=0.05,
                max_tokens=900,
                timeout=120.0,
                options_override={"num_ctx": 8192},
                json_mode=True,
            )
            raw_txt = str((res or {}).get("response") or (res or {}).get("text") or "").strip()
            if not raw_txt:
                _LOGGER.warning("Stage 3.5 local topology synthesis returned empty response (err=%s)", (res or {}).get("error"))
                return {}
            cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_txt, flags=re.I | re.S).strip()
            m_obj = re.search(r"\{[\s\S]*\}", cleaned)
            parsed = json.loads(m_obj.group(0) if m_obj else cleaned)
            if isinstance(parsed, dict):
                _LOGGER.info("Stage 3.5 local topology synthesis extracted keys: %s", list(parsed.keys()))
                return parsed
        except Exception as err:
            _LOGGER.warning("Stage 3.5 local topology synthesis fallback: %s", err)
        return {}

    async def async_process_multiclip_walkthrough(
        self,
        clips: list[str] | list[dict[str, Any]],
        area_list: list[dict[str, Any]],
        upload_dir: str | None = None,
        progress_callback: Any | None = None,
    ) -> dict[str, Any]:
        """Process multi-clip video walkthroughs 100% locally via Whisper + 8-FPS Odometry + Multi-Wall Vision VLM."""
        if not upload_dir:
            upload_dir = "/tmp/walkthrough_processing"
        await self._async_run_in_executor(os.makedirs, upload_dir, exist_ok=True)

        async def _emit_progress(msg: str, names: list[str]) -> None:
            if callable(progress_callback):
                try:
                    res_coro = progress_callback(msg, list(names))
                    if asyncio.iscoroutine(res_coro):
                        await res_coro
                except Exception:
                    pass

        area_name_by_id = {a.get("id"): a.get("name", a.get("id")) for a in area_list}
        valid_ids = build_area_lookup_map(area_list)
        llm_mgr = self._get_local_llm_manager()

        # Pre-resolve clips and check whether we are running the full 5-stage local video pipeline
        # vs lightweight audio-only unit test dicts.
        clip_records: list[dict[str, Any]] = []
        has_real_videos = False
        for idx, clip in enumerate(clips, start=1):
            if isinstance(clip, dict):
                v_path = clip.get("video_path")
                a_path = clip.get("audio_path")
                f_paths = clip.get("frame_paths")
            else:
                v_path = str(clip)
                a_path = None
                f_paths = None
            v_exists = bool(v_path and await self._async_run_in_executor(os.path.isfile, v_path))
            if v_exists:
                has_real_videos = True
            clip_records.append(
                {
                    "orig_idx": idx,
                    "video_path": v_path if v_exists else None,
                    "audio_path": a_path,
                    "frame_paths": f_paths,
                }
            )

        # Fast-path backwards compatibility when unit tests supply audio_path dicts with no real video file
        if not has_real_videos:
            combined_ordered_areas: list[str] = []
            combined_adjacencies: list[list[str]] = []
            combined_transcripts: list[str] = []
            combined_floor_assignments: dict[str, str] = {}
            combined_contained_areas: dict[str, list[str]] = {}
            combined_detected_doors: list[dict[str, Any]] = []
            combined_detected_windows: list[dict[str, Any]] = []
            combined_stairs: list[dict[str, Any]] = []
            combined_outdoor_features: list[dict[str, Any]] = []
            combined_room_shapes: dict[str, dict[str, Any]] = {}
            combined_dir_connections: list[dict[str, str]] = []
            discovered_area_names: list[str] = []
            last_clip_last_area: str | None = None

            for rec in clip_records:
                idx = rec["orig_idx"]
                audio_path = rec["audio_path"]
                frame_paths = rec["frame_paths"]
                if audio_path and await self._async_run_in_executor(os.path.exists, audio_path):
                    analysis = await self.async_analyze_walkthrough_audio(
                        audio_path, area_list, frame_paths=frame_paths
                    )
                    t_text = (analysis.get("transcript") or "").strip()
                    if t_text:
                        combined_transcripts.append(f"[Clip {idx}] {t_text}")
                    seg_areas = analysis.get("ordered_areas") or []
                    for aid in seg_areas:
                        if aid not in combined_ordered_areas:
                            combined_ordered_areas.append(aid)
                            fname = area_name_by_id.get(aid, aid)
                            if fname not in discovered_area_names:
                                discovered_area_names.append(fname)
                            await _emit_progress(f"Clip {idx}: Discovered {fname}", discovered_area_names)

                    if last_clip_last_area and seg_areas:
                        first_area = seg_areas[0]
                        if last_clip_last_area != first_area and first_area not in combined_ordered_areas[:-len(seg_areas)]:
                            inter_pair = [last_clip_last_area, first_area]
                            if inter_pair not in combined_adjacencies and [first_area, last_clip_last_area] not in combined_adjacencies:
                                combined_adjacencies.append(inter_pair)
                    if seg_areas:
                        last_clip_last_area = seg_areas[-1]

                    for i in range(len(seg_areas) - 1):
                        pair = [seg_areas[i], seg_areas[i + 1]]
                        if pair[0] != pair[1] and pair not in combined_adjacencies and [pair[1], pair[0]] not in combined_adjacencies:
                            combined_adjacencies.append(pair)
                    for pair in analysis.get("adjacencies") or []:
                        if isinstance(pair, (list, tuple)) and len(pair) == 2 and pair[0] != pair[1]:
                            p_list = [pair[0], pair[1]]
                            if p_list not in combined_adjacencies and [pair[1], pair[0]] not in combined_adjacencies:
                                combined_adjacencies.append(p_list)

                    combined_floor_assignments.update(analysis.get("floor_assignments") or {})
                    for p_k, c_list in (analysis.get("contained_areas") or {}).items():
                        combined_contained_areas.setdefault(p_k, [])
                        for c_item in c_list:
                            if c_item not in combined_contained_areas[p_k]:
                                combined_contained_areas[p_k].append(c_item)
                    for d in analysis.get("detected_doors") or []:
                        if d not in combined_detected_doors:
                            combined_detected_doors.append(d)
                    for w in analysis.get("detected_windows") or []:
                        if w not in combined_detected_windows:
                            combined_detected_windows.append(w)
                    for st in analysis.get("stairs") or []:
                        if st not in combined_stairs:
                            combined_stairs.append(st)
                    for feat in analysis.get("outdoor_features") or []:
                        if feat not in combined_outdoor_features:
                            combined_outdoor_features.append(feat)
                    combined_room_shapes.update(analysis.get("room_shapes") or {})
                    for dc in analysis.get("directional_connections") or []:
                        if dc not in combined_dir_connections:
                            combined_dir_connections.append(dc)

            wf_legacy = {
                "stairs": combined_stairs,
                "outdoor_features": combined_outdoor_features,
                "room_shapes": combined_room_shapes,
                "directional_connections": combined_dir_connections,
            }
            if hasattr(self, "_metadata") and isinstance(self._metadata, dict):
                self._metadata["walkthrough_features"] = wf_legacy
                if combined_transcripts:
                    self._metadata["transcripts"] = combined_transcripts
                if combined_ordered_areas:
                    self._metadata["spoken_order"] = combined_ordered_areas
            return {
                "transcript": "\n".join(combined_transcripts),
                "transcripts": combined_transcripts,
                "ordered_areas": combined_ordered_areas,
                "adjacencies": combined_adjacencies,
                "contained_areas": combined_contained_areas,
                "floor_assignments": combined_floor_assignments,
                "detected_doors": combined_detected_doors,
                "detected_windows": combined_detected_windows,
                "walkthrough_features": wf_legacy,
                "discovered_names": discovered_area_names,
                "clips_processed": len(clips),
            }

        # =========================================================================
        # FULL 100% LOCAL MULTI-STAGE PIPELINE (Whisper STT + 8-FPS Odometry + VLM)
        # =========================================================================
        discovered_area_names = []
        area_names_csv = ", ".join(str(a.get("name") or a.get("id") or "") for a in area_list if a.get("name") or a.get("id"))
        whisper_hint = (
            f"Home architectural walkthrough visiting: {area_names_csv}. "
            "Covered porch, wrap-around porch, balcony, driveway, front door, double doors, French doors, "
            "sliding glass door, open archway, cased opening, bay window, L-shaped room, front stairs, back stairs, "
            "staircase landing, hallway, pantry, powder room, walk-in closet, linen closet, equipment closet, "
            "wooden deck, grill, hot tub, spa, swimming pool, patio."
        )

        # Stage 1: Extract audio & run 100% local offline Faster-Whisper word-timestamped transcription on every clip
        for rec in clip_records:
            idx = rec["orig_idx"]
            video_path = rec["video_path"]
            audio_path = rec["audio_path"]
            if not audio_path and video_path:
                await _emit_progress(f"Stage 1/4: Extracting audio track from Clip {idx}...", discovered_area_names)
                audio_target = os.path.join(upload_dir, f"walkthrough_clip_{idx}.mp3")
                extracted = await self.async_extract_audio_from_video(video_path, audio_target)
                if not extracted:
                    audio_target = os.path.join(upload_dir, f"walkthrough_clip_{idx}.wav")
                    extracted = await self.async_extract_audio_from_video(video_path, audio_target)
                if extracted:
                    audio_path = audio_target
                    rec["audio_path"] = audio_path

            rec["transcript"] = ""
            rec["segments"] = []
            if audio_path and llm_mgr is not None and hasattr(llm_mgr, "async_transcribe_audio_local"):
                await _emit_progress(
                    f"Stage 1/4: Local Faster-Whisper word-timestamp transcription (Clip {idx}/{len(clip_records)})...",
                    discovered_area_names,
                )
                stt_res = await llm_mgr.async_transcribe_audio_local(
                    audio_path,
                    initial_prompt=whisper_hint,
                    word_timestamps=True,
                    unload_after=(idx == len(clip_records)),
                )
                rec["transcript"] = str(stt_res.get("text") or "").strip()
                rec["segments"] = stt_res.get("segments") if isinstance(stt_res.get("segments"), list) else []

        # Order clips chronologically so a "starting here" main tour always precedes a "continuation" clip
        # regardless of which file finished uploading first!
        def _clip_chronological_key(rec: dict[str, Any]) -> tuple[int, int]:
            head_txt = str(rec.get("transcript") or "")[:180].lower()
            if "continuation" in head_txt:
                return (2, rec["orig_idx"])
            if "starting here" in head_txt or "start here" in head_txt:
                return (0, rec["orig_idx"])
            return (1, rec["orig_idx"])

        clip_records.sort(key=_clip_chronological_key)

        # Stage 2: Full-video 8-FPS Hardware-Accelerated Optical-Flow Odometry & Room Visit Segmentation
        for chrono_i, rec in enumerate(clip_records, start=1):
            video_path = rec["video_path"]
            if not video_path:
                rec["odometry"] = {"timeline": [], "doorway_peaks": [], "stair_intervals": []}
                rec["segmented"] = {"visits": [], "transitions": [], "stairs": [], "subzone_hits": []}
                continue

            await _emit_progress(
                f"Stage 2/4: Hardware-accelerated 8-FPS optical-flow odometry (Clip {chrono_i}/{len(clip_records)})...",
                discovered_area_names,
            )
            odom = await self._async_run_in_executor(
                compute_video_odometry_sync,
                video_path,
                8.0,
                0.0,
                None,
            )
            rec["odometry"] = odom
            seg_data = segment_walkthrough_room_visits(odom, rec.get("segments") or [], area_list)
            # Fallback if speech had no segments: use regex callouts across raw transcript
            if not seg_data["visits"] and rec.get("transcript"):
                fake_segs = [{"start": 0.0, "end": max(10.0, float(odom.get("duration_s") or 10.0)), "text": rec["transcript"]}]
                seg_data = segment_walkthrough_room_visits(odom, fake_segs, area_list)
            rec["segmented"] = seg_data

            for v in seg_data.get("visits") or []:
                fname = area_name_by_id.get(v["area_id"], v["area_name"])
                if fname not in discovered_area_names:
                    discovered_area_names.append(fname)
            await _emit_progress(
                f"Stage 2/4: Mapped {odom.get('frames_analyzed', 0)} frames & {len(seg_data.get('visits', []))} room visits in Clip {chrono_i}",
                discovered_area_names,
            )

        # Stage 3: Prepare Local Vision VLM (qwen2.5vl:3b on Vulkan/CUDA/CPU) and inspect 100+ directional wall keyframes
        vision_model_name: str | None = None
        if llm_mgr is not None and hasattr(llm_mgr, "async_ensure_vision_model"):
            await _emit_progress("Stage 3/4: Loading local Vision VLM (qwen2.5vl:3b) on GPU/iGPU...", discovered_area_names)
            v_ready = await llm_mgr.async_ensure_vision_model(unload_others=True)
            if v_ready.get("success"):
                vision_model_name = v_ready.get("model")

        combined_ordered_areas = []
        combined_adjacencies = []
        combined_transcripts = []
        combined_floor_assignments = {}
        combined_contained_areas = {}
        combined_detected_doors = []
        combined_detected_windows = []
        combined_stairs = []
        combined_outdoor_features = []
        combined_room_shapes = {}
        combined_dir_connections = []
        combined_room_visits: list[dict[str, Any]] = []
        total_vlm_frames = 0

        total_visits = sum(len((r.get("segmented") or {}).get("visits") or []) for r in clip_records)
        visit_counter = 0

        for chrono_i, rec in enumerate(clip_records, start=1):
            t_text = (rec.get("transcript") or "").strip()
            if t_text:
                combined_transcripts.append(f"[Clip {chrono_i}] {t_text}")

            seg_data = rec.get("segmented") or {}
            visits = seg_data.get("visits") or []
            clip_stairs = seg_data.get("stairs") or []
            video_path = rec.get("video_path")

            # Determine stair climb timestamp inside this clip from the FIRST UPPER-LEVEL LANDING ROOM's entry
            # (never pre-stair ground hub's earlier exit before visiting garage!)
            stair_transition_t: float | None = None
            if clip_stairs:
                first_stair_to = clip_stairs[0]["to_room"]
                for v in visits:
                    if v["area_id"] == first_stair_to:
                        stair_transition_t = v["t_enter"] - 0.1
                        break

            frame_dir = os.path.join(upload_dir, f"_frames_vlm_clip_{chrono_i}")
            try:
                for v in visits:
                    visit_counter += 1
                    aid = v["area_id"]
                    aname = area_name_by_id.get(aid, v["area_name"])
                    if aid not in combined_ordered_areas:
                        combined_ordered_areas.append(aid)

                    # Floor assignment grounded in physical stair climb timestamp + exterior photometry
                    norm_aid = normalize_area_key(aid)
                    is_outdoor_kw = classify_area_zone(aid, aname) == "outdoor"
                    if is_outdoor_kw or (v.get("exterior_score", 0.0) >= 0.42 and stair_transition_t is None and visit_counter == 1):
                        fl_zone = "outdoor"
                    elif "garage" in norm_aid:
                        fl_zone = "main"
                    elif stair_transition_t is not None:
                        fl_zone = "upper" if v["t_enter"] >= stair_transition_t else "main"
                    else:
                        fl_zone = combined_floor_assignments.get(aid) or classify_area_zone(aid, aname)
                    combined_floor_assignments[aid] = fl_zone

                    # Extract sharp 1024px directional wall keyframes for this room visit
                    extracted_frames: list[dict[str, Any]] = []
                    if video_path and v.get("keyframe_specs"):
                        extracted_frames = await self._async_run_in_executor(
                            extract_timestamped_keyframes_sync,
                            video_path,
                            frame_dir,
                            v["keyframe_specs"],
                            f"c{chrono_i}_{norm_aid}_{visit_counter}",
                            672,
                        )
                        total_vlm_frames += len(extracted_frames)

                    vlm_info: dict[str, Any] = {}
                    if vision_model_name and extracted_frames:
                        await _emit_progress(
                            f"Stage 3/4: Inspecting {aname} ({len(extracted_frames)} directional wall frames, visit {visit_counter}/{max(1, total_visits)})...",
                            discovered_area_names,
                        )
                        vlm_info = await self._async_inspect_room_visit_vlm(
                            llm_mgr,
                            vision_model_name,
                            v,
                            extracted_frames,
                            area_list,
                        )

                    # Fuse odometry traverse + VLM proportions + spoken cues into rich room_shapes profile
                    sx = float(v.get("traverse_span_x_ft") or 0.0)
                    sy = float(v.get("traverse_span_y_ft") or 0.0)
                    walk_ft = float(v.get("walk_path_ft") or 0.0)
                    nar_low = str(v.get("narration") or "").lower()

                    if "hallway" in norm_aid or "corridor" in norm_aid:
                        shape = "corridor"
                        size = "large"
                    elif vlm_info.get("shape"):
                        shape = vlm_info["shape"]
                        size = vlm_info.get("size") or ("large" if walk_ft >= 14.0 else ("small" if walk_ft <= 4.0 and v["dwell_s"] < 9.0 else "medium"))
                    else:
                        shape = "wide" if sx > sy * 1.3 else ("tall" if sy > sx * 1.3 else "square")
                        size = "large" if walk_ft >= 14.0 or v["dwell_s"] >= 16.0 else ("small" if v["dwell_s"] <= 7.5 else "medium")

                    if any(k in nar_low for k in ("three car garage", "comprised of a living room", "full bedroom", "pool, the deck")):
                        size = "large"
                    elif any(k in nar_low for k in ("powder room", "downstairs bath")):
                        size = "small"

                    prev_prof = combined_room_shapes.get(aid, {})
                    sub_z = list(
                        dict.fromkeys(
                            [
                                *(prev_prof.get("sub_zones") or []),
                                *(v.get("sub_zones") or []),
                                *(vlm_info.get("sub_zones") or []),
                            ]
                        )
                    )
                    prev_sub_pos = prev_prof.get("subzone_positions") if isinstance(prev_prof.get("subzone_positions"), dict) else {}
                    merged_sub_pos = {**prev_sub_pos, **(v.get("subzone_positions") or {})}
                    combined_room_shapes[aid] = {
                        "shape": shape,
                        "size": size if prev_prof.get("size") != "large" else "large",
                        "width_ft": vlm_info.get("width_ft") or prev_prof.get("width_ft"),
                        "depth_ft": vlm_info.get("depth_ft") or prev_prof.get("depth_ft"),
                        "is_l_shape": bool(vlm_info.get("is_l_shape") or v.get("odom_l_shape") or prev_prof.get("is_l_shape")),
                        "l_notch_corner": vlm_info.get("l_notch_corner") or v.get("odom_l_notch") or prev_prof.get("l_notch_corner"),
                        "centroid_x_ft": v["centroid_x_ft"],
                        "centroid_y_ft": v["centroid_y_ft"],
                        "sub_zones": sub_z,
                        **({"subzone_positions": merged_sub_pos} if merged_sub_pos else {}),
                    }

                    # Record open-concept containment when sub-areas like kitchen are spoken inside Great Room
                    for sz_lbl in sub_z:
                        sz_slug = normalize_area_key(sz_lbl)
                        resolved_child = resolve_area_identifier(sz_slug, valid_ids)
                        if resolved_child and resolved_child != aid:
                            combined_contained_areas.setdefault(aid, [])
                            if resolved_child not in combined_contained_areas[aid]:
                                combined_contained_areas[aid].append(resolved_child)
                        elif sz_slug in ("kitchen", "pool"):
                            combined_contained_areas.setdefault(aid, [])
                            if sz_slug not in combined_contained_areas[aid]:
                                combined_contained_areas[aid].append(sz_slug)
                        if sz_slug == "pool":
                            feat_entry = {"room": aid, "feature": "pool", "label": "Pool & Patio"}
                            if feat_entry not in combined_outdoor_features:
                                combined_outdoor_features.append(feat_entry)

                    for of_key in vlm_info.get("outdoor_features") or []:
                        if fl_zone == "outdoor":
                            feat_entry = {"room": aid, "feature": of_key, "label": of_key.replace("_", " ").title()}
                            if feat_entry not in combined_outdoor_features:
                                combined_outdoor_features.append(feat_entry)

                    if fl_zone != "outdoor":
                        for d_item in vlm_info.get("doors") or []:
                            if d_item not in combined_detected_doors:
                                combined_detected_doors.append(d_item)
                        for w_item in vlm_info.get("windows") or []:
                            if not any(ew["room"] == aid and ew["side"] == w_item["side"] for ew in combined_detected_windows):
                                combined_detected_windows.append(w_item)
                        if vlm_info.get("stairs"):
                            vst = vlm_info["stairs"]
                            if not any(
                                s.get("room") == vst.get("room") and s.get("direction") == vst.get("direction")
                                for s in combined_stairs
                            ):
                                combined_stairs.append(vst)

                    combined_room_visits.append(
                        {
                            "clip": chrono_i,
                            "area_id": aid,
                            "floor": fl_zone,
                            "t_enter": v["t_enter"],
                            "t_exit": v["t_exit"],
                            "centroid_x_ft": v["centroid_x_ft"],
                            "centroid_y_ft": v["centroid_y_ft"],
                            "sub_zones": sub_z,
                        }
                    )
            finally:
                if await self._async_run_in_executor(os.path.isdir, frame_dir):
                    await self._async_run_in_executor(shutil.rmtree, frame_dir, True)

            # Record verified intra-clip transitions & stair links (anchor-based stitching across clips!)
            for tr in seg_data.get("transitions") or []:
                f_id = tr["from"]
                t_id = tr["to"]
                if f_id == t_id:
                    continue
                pair = [f_id, t_id]
                if pair not in combined_adjacencies and [t_id, f_id] not in combined_adjacencies:
                    combined_adjacencies.append(pair)
                dc_entry = {
                    "from": f_id,
                    "to": t_id,
                    "side": tr["side"],
                    "type": tr["type"],
                }
                if not any(c["from"] == f_id and c["to"] == t_id for c in combined_dir_connections):
                    combined_dir_connections.append(dc_entry)

            for st in clip_stairs:
                up_st = {"room": st["from_room"], "direction": "up", "label": st["ground_label"], "paired_room": st["to_room"]}
                dn_st = {"room": st["to_room"], "direction": "down", "label": st["upper_label"], "paired_room": st["from_room"]}
                if not any(s.get("room") == up_st["room"] and s.get("direction") == "up" for s in combined_stairs):
                    combined_stairs.append(up_st)
                if not any(s.get("room") == dn_st["room"] and s.get("direction") == "down" for s in combined_stairs):
                    combined_stairs.append(dn_st)

            # Register branch-only rooms (e.g., Powder Room pointed out from Mudroom) onto their hub's floor & ordered_areas
            for br in seg_data.get("branch_only_rooms") or []:
                b_aid = br["area_id"]
                hub_aid = br["hub_area_id"]
                b_name = area_name_by_id.get(b_aid, b_aid)
                if b_aid not in combined_ordered_areas:
                    if hub_aid in combined_ordered_areas:
                        ins_idx = combined_ordered_areas.index(hub_aid) + 1
                        combined_ordered_areas.insert(ins_idx, b_aid)
                    else:
                        combined_ordered_areas.append(b_aid)
                if b_name not in discovered_area_names:
                    discovered_area_names.append(b_name)
                if b_aid not in combined_floor_assignments:
                    if classify_area_zone(b_aid, b_name) == "outdoor":
                        combined_floor_assignments[b_aid] = "outdoor"
                    else:
                        combined_floor_assignments[b_aid] = combined_floor_assignments.get(hub_aid, "main")
                combined_room_shapes.setdefault(b_aid, {"shape": "square", "size": "small"})

        # Unload heavy Vision VLM after sweep so normal fast text model (qwen2.5:3b) has full iGPU VRAM
        if vision_model_name and llm_mgr is not None and hasattr(llm_mgr, "async_unload_models"):
            await llm_mgr.async_unload_models()

        # Stage 3.5: 100% local text-LLM topological synthesis fusing transcript + odometry + VLM features
        topology_hints: dict[str, Any] = {}
        if llm_mgr is not None and combined_room_shapes:
            await _emit_progress(
                "Stage 3.5/4: Synthesizing architectural L-shapes, stairs, sub-rooms & outdoor layout locally...",
                discovered_area_names,
            )
            topology_hints = await self._async_synthesize_architectural_topology(
                llm_mgr=llm_mgr,
                transcripts=combined_transcripts,
                floor_assignments=combined_floor_assignments,
                room_shapes=combined_room_shapes,
                dir_connections=combined_dir_connections,
                stairs=combined_stairs,
                outdoor_features=combined_outdoor_features,
            )

        walkthrough_features = {
            "stairs": combined_stairs,
            "outdoor_features": combined_outdoor_features,
            "room_shapes": combined_room_shapes,
            "directional_connections": combined_dir_connections,
            "room_visits": combined_room_visits,
            "contained_areas": combined_contained_areas,
            "vlm_frames_inspected": total_vlm_frames,
            "topology_hints": topology_hints,
        }
        if hasattr(self, "_metadata") and isinstance(self._metadata, dict):
            self._metadata["walkthrough_features"] = walkthrough_features
            self._metadata["floor_assignments"] = combined_floor_assignments
            self._metadata["contained_areas"] = combined_contained_areas
            self._metadata["walkthrough_adjacencies"] = combined_adjacencies
            if combined_transcripts:
                self._metadata["transcripts"] = combined_transcripts
            if combined_ordered_areas:
                self._metadata["spoken_order"] = combined_ordered_areas

        _LOGGER.info(
            "Local 5-stage walkthrough extraction complete: %d areas, %d passages, %d doors, %d windows, %d VLM frames",
            len(combined_ordered_areas),
            len(combined_adjacencies),
            len(combined_detected_doors),
            len(combined_detected_windows),
            total_vlm_frames,
        )

        return {
            "transcript": "\n".join(combined_transcripts),
            "transcripts": combined_transcripts,
            "ordered_areas": combined_ordered_areas,
            "adjacencies": combined_adjacencies,
            "contained_areas": combined_contained_areas,
            "floor_assignments": combined_floor_assignments,
            "detected_doors": combined_detected_doors,
            "detected_windows": combined_detected_windows,
            "walkthrough_features": walkthrough_features,
            "discovered_names": discovered_area_names,
            "clips_processed": len(clips),
        }

    def parse_speech_callouts(self, transcript_or_text: str, area_list: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Parse spoken room callouts from speech transcription to order the walkthrough path."""
        if not transcript_or_text:
            return []

        callouts: list[dict[str, Any]] = []
        cleaned_text = transcript_or_text.lower()

        # Build name to area mapping
        for area in area_list:
            aid = area.get("id", "")
            aname = (area.get("name") or aid).lower()
            norm_phrase = normalize_area_key(aname).replace("_", " ")
            name_options = rf"(?:{re.escape(aname)}|{re.escape(norm_phrase)})"
            
            # Search for occurrences of room name or phrases (e.g. "foyer", "in the kitchen", "into great room")
            pattern = re.compile(rf"\b(?:in(?:to)?|entering|this is(?: the)?|now in(?: the)?|here is(?: the)?|moving to)?\s*{name_options}\b", re.IGNORECASE)
            for match in pattern.finditer(cleaned_text):
                callouts.append({
                    "area_id": aid,
                    "area_name": area.get("name") or aid,
                    "char_position": match.start(),
                    "matched_text": match.group(0),
                })

        callouts.sort(key=lambda x: x["char_position"])
        # Deduplicate consecutive identical room mentions
        deduped: list[dict[str, Any]] = []
        for c in callouts:
            if not deduped or deduped[-1]["area_id"] != c["area_id"]:
                deduped.append(c)

        _LOGGER.info("Parsed %d sequential room callouts from walkthrough transcript", len(deduped))
        return deduped

    async def async_generate_svg_floorplan(
        self,
        capability_map: dict[str, Any],
        output_relative_path: str = DEFAULT_OUTPUT_SVG_PATH,
        theme: str = "cyberpunk",
        video_path: str | None = None,
        spoken_order: list[str] | str | None = None,
        walkthrough_completed: bool | None = None,
        reset_layout: bool = False,
        reanalyze_walkthrough: bool = False,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Synthesize interactive vector SVG floor plan with multi-floor zones and active entities."""
        output_relative_path = self._sanitize_svg_path(output_relative_path)
        areas_map = capability_map.get("areas", {})
        entities = capability_map.get("entities", [])
        spatial_graph = capability_map.get("spatial_graph", {})
        adjacencies = spatial_graph.get("adjacencies", {})

        if not self._initialized:
            await self.async_load()

        wt_res: dict[str, Any] | None = None
        if reanalyze_walkthrough and not video_path and getattr(self, "hass", None):
            media_dir = self.hass.config.path(".storage", DOMAIN, "media")

            def _find_stored_walkthrough_clips() -> list[str]:
                if not os.path.isdir(media_dir):
                    return []
                return sorted(
                    os.path.join(media_dir, f)
                    for f in os.listdir(media_dir)
                    if f.startswith("walkthrough_upload") and f.lower().endswith((".mp4", ".mov", ".webm", ".mkv"))
                )

            stored_clips = await self._async_run_in_executor(_find_stored_walkthrough_clips)
            if stored_clips:
                llm_mgr = self._get_local_llm_manager()
                if llm_mgr is None:
                    err_msg = "Local Otis Edge AI (Ollama + Whisper) is not available. Refusing to wipe existing floor plan."
                    self._set_regen_progress(0, "Failed", active=False, error=err_msg)
                    return {"success": False, "error": err_msg}

                self._set_regen_progress(12, f"Analyzing {len(stored_clips)} walkthrough video(s) 100% locally...", active=True, discovered_areas=[])
                area_list = [
                    {"id": aid, "name": (ainfo.get("name") if isinstance(ainfo, dict) else None) or aid}
                    for aid, ainfo in areas_map.items()
                ]

                def _on_wt_progress(stage_msg: str, disc_list: list[str]) -> None:
                    self._set_regen_progress(
                        min(78, 20 + len(disc_list) * 3),
                        stage_msg,
                        active=True,
                        discovered_areas=disc_list,
                    )

                wt_res = await self.async_process_multiclip_walkthrough(
                    stored_clips, area_list, upload_dir=media_dir, progress_callback=_on_wt_progress
                )
                has_meaningful_wt = bool(
                    wt_res.get("ordered_areas")
                    or wt_res.get("transcript")
                    or (wt_res.get("walkthrough_features") or {}).get("directional_connections")
                )
                if not has_meaningful_wt:
                    err_msg = (
                        "Local walkthrough analysis returned no rooms or speech (verify Otis Edge AI add-on is running). "
                        "Existing floor plan preserved."
                    )
                    self._set_regen_progress(0, "Failed", active=False, error=err_msg)
                    return {"success": False, "error": err_msg}

                if reset_layout:
                    self._cached_svg_room_bounds = {}
                    self._metadata["custom_layout"] = {"rooms": [], "badges": []}
                    self._metadata["deleted_rooms"] = []
                    self._metadata["custom_features"] = []
                    self._metadata["detected_doors"] = {}
                    self._metadata["detected_windows"] = {}
                    self._metadata["contained_areas"] = {}
                    self._metadata["floor_assignments"] = {}
                    self._metadata["walkthrough_adjacencies"] = {}
                    self._metadata["walkthrough_features"] = {}
                    self._metadata["passage_connections"] = []
                    self._metadata["spoken_order"] = []
                    self._metadata["transcripts"] = []
                    self._metadata.pop("blueprint_geometry", None)

                if wt_res.get("ordered_areas"):
                    spoken_order = wt_res["ordered_areas"]
                if wt_res.get("detected_doors"):
                    kwargs["detected_doors"] = wt_res["detected_doors"]
                    self._metadata["detected_doors"] = wt_res["detected_doors"]
                if wt_res.get("detected_windows"):
                    kwargs["detected_windows"] = wt_res["detected_windows"]
                    self._metadata["detected_windows"] = wt_res["detected_windows"]
                if wt_res.get("contained_areas"):
                    self._metadata["contained_areas"] = wt_res["contained_areas"]
                if wt_res.get("floor_assignments"):
                    self._metadata["floor_assignments"] = wt_res["floor_assignments"]
                if wt_res.get("adjacencies"):
                    self._metadata["walkthrough_adjacencies"] = wt_res["adjacencies"]
                if wt_res.get("walkthrough_features"):
                    self._metadata["walkthrough_features"] = wt_res["walkthrough_features"]
                if wt_res.get("transcripts"):
                    kwargs["transcripts"] = wt_res["transcripts"]
                walkthrough_completed = True
            elif reset_layout:
                self._cached_svg_room_bounds = {}
                self._metadata["custom_layout"] = {"rooms": [], "badges": []}
                self._metadata["deleted_rooms"] = []
                self._metadata["custom_features"] = []
                self._metadata["detected_doors"] = {}
                self._metadata["detected_windows"] = {}
                self._metadata["contained_areas"] = {}
                self._metadata["floor_assignments"] = {}
                self._metadata["walkthrough_adjacencies"] = {}
                self._metadata["walkthrough_features"] = {}
                self._metadata["passage_connections"] = []
                self._metadata["spoken_order"] = []
                self._metadata["transcripts"] = []
                self._metadata.pop("blueprint_geometry", None)
        elif reset_layout:
            self._cached_svg_room_bounds = {}
            self._metadata["custom_layout"] = {"rooms": [], "badges": []}
            self._metadata["deleted_rooms"] = []
            self._metadata["custom_features"] = []
            self._metadata["detected_doors"] = {}
            self._metadata["detected_windows"] = {}
            self._metadata["contained_areas"] = {}
            self._metadata["floor_assignments"] = {}
            self._metadata["walkthrough_adjacencies"] = {}
            self._metadata["walkthrough_features"] = {}
            self._metadata["passage_connections"] = []
            self._metadata["spoken_order"] = []
            self._metadata["transcripts"] = []
            self._metadata.pop("blueprint_geometry", None)

        if reset_layout or reanalyze_walkthrough:
            self._set_regen_progress(84, "Synthesizing vector SVG floor plan & placing room pins...", active=True)

        # Normalize spoken order if provided, or fall back to previously stored spoken_order
        order_list: list[str] = []
        if isinstance(spoken_order, str):
            order_list = [normalize_area_key(x.strip()) for x in spoken_order.split(",") if x.strip()]
        elif isinstance(spoken_order, (list, tuple)):
            order_list = [normalize_area_key(str(x).strip()) for x in spoken_order if str(x).strip()]
        elif self._metadata.get("spoken_order"):
            order_list = [normalize_area_key(str(x).strip()) for x in self._metadata["spoken_order"] if str(x).strip()]

        # Determine walkthrough completion state
        if walkthrough_completed is not None:
            is_walkthrough = bool(walkthrough_completed)
        elif video_path or order_list:
            is_walkthrough = True
        else:
            is_walkthrough = bool(self._metadata.get("walkthrough_completed", False))

        # Group areas into floor zones (preferring custom_layout room zones, then walkthrough floor_assignments)
        deleted_set = set(self._metadata.get("deleted_rooms", []))
        persisted_floors = self._metadata.get("floor_assignments") if isinstance(self._metadata.get("floor_assignments"), dict) else {}
        custom_layout_meta = self._metadata.get("custom_layout") if isinstance(self._metadata.get("custom_layout"), dict) else {}
        custom_rooms_by_id: dict[str, dict[str, Any]] = {
            str(cr["id"]): cr
            for cr in (custom_layout_meta.get("rooms") or [])
            if isinstance(cr, dict) and cr.get("id") and not (cr.get("delete") or cr.get("deleted"))
        }
        zones: dict[str, list[dict[str, Any]]] = {
            "main": [],
            "upper": [],
            "outdoor": [],
        }

        seen_area_ids: set[str] = set()
        for aid, ainfo in areas_map.items():
            if aid in deleted_set:
                continue
            seen_area_ids.add(aid)
            aname = ainfo.get("name", aid)
            custom_zone = str((custom_rooms_by_id.get(aid) or {}).get("zone") or "").lower()
            assigned_zone = (
                custom_zone
                if custom_zone in ("main", "upper", "outdoor")
                else (persisted_floors.get(aid) or persisted_floors.get(normalize_area_key(aid)))
            )
            if "garage" in normalize_area_key(aid) and assigned_zone == "upper" and custom_zone != "upper":
                assigned_zone = "main"
            zone_type = assigned_zone if assigned_zone in ("main", "upper", "outdoor") else classify_area_zone(aid, aname)
            zones[zone_type].append({
                "id": aid,
                "name": aname,
                "entities": ainfo.get("entities", []),
                "adjacent_areas": adjacencies.get(aid, []),
            })

        # Preserve any user-added custom rooms not present in areas_map
        for cr_id, cr_obj in custom_rooms_by_id.items():
            if cr_id in seen_area_ids or cr_id in deleted_set:
                continue
            cr_zone = str(cr_obj.get("zone") or "main").lower()
            if cr_zone not in ("main", "upper", "outdoor"):
                cr_zone = "main"
            zones[cr_zone].append({
                "id": cr_id,
                "name": str(cr_obj.get("name") or cr_id.replace("_", " ").title()),
                "entities": [],
                "adjacent_areas": adjacencies.get(cr_id, []),
            })

        # Order rooms within each zone based on walkthrough spoken order if available
        if order_list:
            for _z, r_list in zones.items():
                def _sort_key(room: dict[str, Any]) -> int:
                    key = normalize_area_key(room["id"])
                    name_key = normalize_area_key(room["name"])
                    for idx, target in enumerate(order_list):
                        if target in (key, name_key):
                            return idx
                    return 999
                r_list.sort(key=_sort_key)

        # Attach detected doors and windows (passed via kwargs or persisted from walkthrough metadata)
        detected_doors = kwargs.get("detected_doors") or self._metadata.get("detected_doors") or []
        detected_windows = kwargs.get("detected_windows") or self._metadata.get("detected_windows") or []
        if detected_doors or detected_windows:
            for z_key, r_list in zones.items():
                if z_key == "outdoor":
                    continue
                for r in r_list:
                    rid = r["id"]
                    for d in detected_doors:
                        if d.get("room") == rid:
                            if "doors" not in r:
                                r["doors"] = []
                            r["doors"].append(d)
                    for w in detected_windows:
                        if w.get("room") == rid:
                            if "windows" not in r:
                                r["windows"] = []
                            r["windows"].append(w)

        # Calculate layout coordinates for each room
        layout_by_zone = self._calculate_orthogonal_layout(zones)
        # Calculate stacked multi-floor 3D isometric layout coordinates
        iso_layout_by_zone = self._calculate_isometric_layout(layout_by_zone)

        # Render complete SVG markup
        svg_content = self._render_svg_markup(
            layout_by_zone, entities, theme, iso_layout_by_zone=iso_layout_by_zone
        )

        # Write SVG file to destination
        output_full_path = (
            self.hass.config.path(output_relative_path)
            if hasattr(self.hass, "config") and hasattr(self.hass.config, "path")
            else output_relative_path
        )
        output_dir = os.path.dirname(output_full_path)
        base_name = os.path.basename(output_full_path)
        name_no_ext, ext = os.path.splitext(base_name)
        output_3d_rel = (
            f"{os.path.dirname(output_relative_path)}/{name_no_ext}_3d{ext}".lstrip("/")
            if os.path.dirname(output_relative_path)
            else f"{name_no_ext}_3d{ext}"
        )
        output_3d_full = os.path.join(output_dir, f"{name_no_ext}_3d{ext}")
        svg_3d_content = self._make_3d_primary_svg(svg_content)

        def write_sync():
            os.makedirs(output_dir, exist_ok=True)
            with open(output_full_path, "w", encoding="utf-8") as f:
                f.write(svg_content)
            with open(output_3d_full, "w", encoding="utf-8") as f_3d:
                f_3d.write(svg_3d_content)

        await self._async_run_in_executor(write_sync)
        await self.async_refresh_svg_cache(output_relative_path)
        _LOGGER.info(
            "Generated vector SVG floor plans saved to %s and %s (walkthrough=%s)",
            output_full_path,
            output_3d_full,
            is_walkthrough,
        )

        # Generate Lovelace Picture-Elements Card YAML snippet
        lovelace_card_yaml = self._generate_lovelace_card_yaml(output_relative_path, layout_by_zone)

        # Save metadata to storage while preserving custom_layout, walkthrough_features, doors/windows, and blueprint geometry
        transcripts = kwargs.get("transcripts") or self._metadata.get("transcripts", [])
        meta = {
            **(self._metadata if isinstance(self._metadata, dict) else {}),
            "version": STORAGE_VERSION,
            "svg_path": output_relative_path,
            "svg_path_3d": output_3d_rel,
            "theme": theme,
            "zones": {z: [a["name"] for a in room_list] for z, room_list in zones.items()},
            "room_count": len(areas_map),
            "walkthrough_completed": is_walkthrough,
            "spoken_order": order_list,
            "transcripts": transcripts,
            "lovelace_yaml": lovelace_card_yaml,
        }
        await self.async_save_metadata(meta)

        return {
            "success": True,
            "svg_path": output_relative_path,
            "svg_path_3d": output_3d_rel,
            "url": f"/api/otis_ai/media/{os.path.basename(output_relative_path)}",
            "url_3d": f"/api/otis_ai/media/{os.path.basename(output_3d_rel)}",
            "room_count": len(areas_map),
            "zones": meta["zones"],
            "walkthrough_completed": is_walkthrough,
            "spoken_order": order_list,
            "transcripts": transcripts,
            "lovelace_yaml": lovelace_card_yaml,
        }

    async def async_update_floorplan_layout(
        self,
        badges: list[dict[str, Any]] | None = None,
        rooms: list[dict[str, Any]] | None = None,
        deleted_rooms: list[str] | None = None,
        custom_features: list[dict[str, Any]] | None = None,
        canvas_size: dict[str, Any] | None = None,
        svg_relative_path: str = DEFAULT_OUTPUT_SVG_PATH,
    ) -> dict[str, Any]:
        """Update SVG floorplan device marker coordinates and area boundary geometry, or delete rooms."""
        svg_relative_path = self._sanitize_svg_path(svg_relative_path)
        if os.path.isabs(svg_relative_path):
            output_full_path = svg_relative_path
        elif hasattr(self.hass, "config") and hasattr(self.hass.config, "path"):
            p = self.hass.config.path(svg_relative_path)
            output_full_path = p if isinstance(p, str) else svg_relative_path
        else:
            output_full_path = svg_relative_path

        def read_sync() -> str | None:
            if not os.path.exists(output_full_path):
                return None
            with open(output_full_path, encoding="utf-8") as f:
                return f.read()

        svg_content = await self._async_run_in_executor(read_sync)
        if svg_content is None:
            return {
                "success": False,
                "error": f"Floorplan SVG not found at {output_full_path}. Generate floor plan first.",
            }

        # Sanitize any existing corrupted <text> elements in the SVG
        svg_content = sanitize_corrupted_svg_text(svg_content)

        # 0. Delete requested rooms/areas from SVG markup
        to_delete = set(deleted_rooms or [])
        if rooms:
            for r in rooms:
                if r.get("delete") or r.get("deleted"):
                    if r.get("id"):
                        to_delete.add(r["id"])

        deleted_rooms_count = 0
        for del_id in to_delete:
            while True:
                span = find_room_group_span(svg_content, del_id)
                if not span:
                    break
                s_idx, e_idx, _, _ = span
                svg_content = svg_content[:s_idx] + svg_content[e_idx:]
                deleted_rooms_count += 1

        # 1. Update device marker badges
        updated_badges = 0
        deleted_badges_count = 0
        explicit_badge_ids = set()
        if badges:
            for b in badges:
                eid = b.get("entity_id")
                if not eid:
                    continue
                if b.get("delete") or b.get("deleted"):
                    pattern = rf'<g\b[^>]*class="[^"]*(?:entity-badge|iso-marker-badge)[^"]*"[^>]*data-entity-id="{re.escape(eid)}"[^>]*>[\s\S]*?</g>'
                    new_svg, count = re.subn(pattern, "", svg_content)
                    if count > 0:
                        svg_content = new_svg
                        deleted_badges_count += 1
                    pattern_alt = rf'<g\b[^>]*data-entity-id="{re.escape(eid)}"[^>]*class="[^"]*(?:entity-badge|iso-marker-badge)[^"]*"[^>]*>[\s\S]*?</g>'
                    new_svg, count = re.subn(pattern_alt, "", svg_content)
                    if count > 0:
                        svg_content = new_svg
                        if deleted_badges_count == 0:
                            deleted_badges_count += 1
                    continue

                if "x" not in b or "y" not in b:
                    continue
                explicit_badge_ids.add(eid)
                bx = round(float(b["x"]), 1)
                by = round(float(b["y"]), 1)
                # Match <g ... class="entity-badge" ... data-entity-id="eid" ... transform="...">
                pattern = rf'(<g\b[^>]*class="[^"]*entity-badge[^"]*"[^>]*data-entity-id="{re.escape(eid)}"[^>]*?)(\s+transform="translate\([^)]*\)")?'

                def _badge_sub(match: re.Match, _bx: float = bx, _by: float = by) -> str:
                    prefix = match.group(1)
                    prefix = re.sub(r'\s+transform="[^"]*"', '', prefix)
                    return f'{prefix} transform="translate({_bx}, {_by})"'

                new_svg, count = re.subn(pattern, _badge_sub, svg_content)
                if count > 0:
                    svg_content = new_svg
                    updated_badges += count
                else:
                    # Also try pattern if data-entity-id came before class
                    pattern_alt = rf'(<g\b[^>]*data-entity-id="{re.escape(eid)}"[^>]*class="[^"]*entity-badge[^"]*"[^>]*?)(\s+transform="translate\([^)]*\)")?'
                    new_svg, count = re.subn(pattern_alt, _badge_sub, svg_content)
                    if count > 0:
                        svg_content = new_svg
                        updated_badges += count
                    else:
                        # Insert as new badge before closing of plan-ground or </svg>
                        domain = eid.split(".")[0] if "." in eid else "unknown"
                        icon_char = "💡" if domain == "light" else "🚶" if domain == "binary_sensor" else "🌡️" if domain == "climate" else "📺" if domain == "media_player" else "📹" if domain == "camera" else "⚡"
                        eid_esc = html.escape(str(eid), quote=True)
                        badge_markup = (
                            f'    <g class="entity-badge" data-entity-id="{eid_esc}" transform="translate({bx}, {by})">\n'
                            f'      <circle cx="0" cy="0" r="9" class="badge-circle" />\n'
                            f'      <text class="badge-icon">{icon_char}</text>\n'
                            f'    </g>\n'
                        )
                        if '</g>\n</svg>' in svg_content:
                            svg_content = svg_content.replace('</g>\n</svg>', f'{badge_markup}  </g>\n</svg>', 1)
                        elif '</svg>' in svg_content:
                            svg_content = svg_content.replace('</svg>', f'{badge_markup}</svg>', 1)
                        updated_badges += 1

        # 2. Update room boundaries & geometry
        updated_rooms = 0
        if rooms:
            vb_bounds_m = re.search(r'<svg\b[^>]*\bviewBox="0 0 (\d+) (\d+)"', svg_content)
            max_canvas_w = float(vb_bounds_m.group(1)) if vb_bounds_m else 1300.0
            max_canvas_h = float(vb_bounds_m.group(2)) if vb_bounds_m else 1400.0
            if isinstance(canvas_size, dict):
                try:
                    if canvas_size.get("width") is not None:
                        max_canvas_w = max(max_canvas_w, float(canvas_size["width"]))
                    if canvas_size.get("height") is not None:
                        max_canvas_h = max(max_canvas_h, float(canvas_size["height"]))
                except (TypeError, ValueError):
                    pass
            max_room_right = max(1260.0, min(3160.0, max_canvas_w - 40.0))
            max_room_bottom = max(1400.0, min(3160.0, max_canvas_h - 40.0))
            for r in rooms:
                rid = r.get("id")
                if not rid or "x" not in r or "y" not in r:
                    continue
                rx = max(40.0, min(round(float(r["x"]), 1), max_room_right - 60.0))
                ry = max(30.0, min(round(float(r["y"]), 1), max_room_bottom - 50.0))
                rw = max(60.0, min(round(float(r.get("width", 160)), 1), max_room_right - rx))
                rh = max(50.0, min(round(float(r.get("height", 120)), 1), max_room_bottom - ry))
                poly_list = r.get("polygon")
                points = r.get("points")
                if not points and isinstance(poly_list, list) and len(poly_list) >= 3:
                    pts_pairs = []
                    for pt in poly_list:
                        if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                            try:
                                pts_pairs.append(f"{round(float(pt[0]), 1)},{round(float(pt[1]), 1)}")
                            except (TypeError, ValueError):
                                pass
                    if len(pts_pairs) >= 3:
                        points = " ".join(pts_pairs)
                rname = r.get("name")
                custom_lx = r.get("label_x")
                custom_ly = r.get("label_y")

                # Match room group by data-area-id using depth-aware parsing
                span = find_room_group_span(svg_content, rid)
                if span:
                    s_idx, e_idx, header, inner = span
                    if points:
                        points_esc = html.escape(str(points), quote=True)

                        def _poly_sub(
                            pmatch: re.Match,
                            _pts: str = points_esc,
                            _rx: float = rx,
                            _ry: float = ry,
                            _rw: float = rw,
                            _rh: float = rh,
                        ) -> str:
                            cls_m = re.search(r'class="([^"]*)"', pmatch.group(0))
                            cls_val = cls_m.group(1) if cls_m else "room-box"
                            return f'<polygon points="{_pts}" x="{_rx}" y="{_ry}" width="{_rw}" height="{_rh}" class="{cls_val}" />'

                        inner = re.sub(
                            r'<(?:rect|polygon)\b[^>]*class="[^"]*(?:room-box|room-rect|room-polygon)[^"]*"[^>]*/>',
                            _poly_sub,
                            inner,
                            count=1,
                        )
                    else:
                        def _rect_sub(rmatch: re.Match, _rx: float = rx, _ry: float = ry, _rw: float = rw, _rh: float = rh) -> str:
                            tag = rmatch.group(0)
                            tag = re.sub(r'\s+(?:x|y|width|height)="[^"]*"', '', tag)
                            return f'<rect x="{_rx}" y="{_ry}" width="{_rw}" height="{_rh}"' + tag[5:]

                        inner = re.sub(
                            r'<rect\b[^>]*class="[^"]*(?:room-box|room-rect)[^"]*"[^>]*/>',
                            _rect_sub,
                            inner,
                        )

                    # Preserve header offset (34px inside multi-zone containers, 22px otherwise)
                    has_container_offset = (
                        "container-shell" in inner
                        or "container-banner" in inner
                        or "has-container" in header
                    )
                    hdr_y_off = 34 if has_container_offset else 22
                    lbl_x_val = round(float(custom_lx), 1) if custom_lx is not None else round(rx + 14, 1)
                    lbl_y_val = round(float(custom_ly), 1) if custom_ly is not None else round(ry + hdr_y_off, 1)

                    # Update text label position cleanly inside attributes
                    def _text_sub(
                        tmatch: re.Match,
                        _lx: float = lbl_x_val,
                        _ly: float = lbl_y_val,
                        _rname: Any = rname,
                        _rid: str = rid,
                    ) -> str:
                        orig_content = tmatch.group(1)
                        cleaned_txt = re.sub(r'^(?:\s*(?:x|y)="[^"]*"[>\s]*)+', '', orig_content).strip()
                        display_name = _rname.strip() if (_rname and str(_rname).strip()) else cleaned_txt
                        if not display_name:
                            display_name = _rid.replace('_', ' ').title()
                        return f'<text x="{_lx}" y="{_ly}" class="room-header">{html.escape(html.unescape(display_name))}</text>'

                    inner = re.sub(
                        r'<text\b[^>]*class="[^"]*(?:room-header|room-label)[^"]*"[^>]*>(.*?)</text>',
                        _text_sub,
                        inner,
                    )

                    # Update internal architectural subzone pills in sync with room coordinates (or replace if sub_zones supplied)
                    if "sub_zones" in r and isinstance(r.get("sub_zones"), list):
                        new_pills = []
                        for _pill_i, sz_item in enumerate(r["sub_zones"]):
                            sz_clean = str(sz_item or "").strip()
                            if not sz_clean:
                                continue
                            py = round(ry + hdr_y_off + 18 + len(new_pills) * 16, 1)
                            new_pills.append(
                                f'    <text x="{round(rx + 16, 1)}" y="{py}" class="subzone-pill">▪ {html.escape(sz_clean)}</text>'
                            )
                        inner = re.sub(
                            r'\n?\s*<text\b[^>]*class="[^"]*subzone-pill[^"]*"[^>]*>.*?</text>',
                            "",
                            inner,
                        )
                        if new_pills:
                            pill_block = "\n" + "\n".join(new_pills)
                            inner, replaced_hdr = re.subn(
                                r'(<text\b[^>]*class="[^"]*(?:room-header|room-label)[^"]*"[^>]*>.*?</text>)',
                                lambda m, _pb=pill_block: m.group(1) + _pb,
                                inner,
                                count=1,
                            )
                            if not replaced_hdr:
                                inner = pill_block + "\n" + inner
                    else:
                        pill_idx = 0

                        def _pill_sub(
                            pmatch: re.Match,
                            _rx: float = rx,
                            _ry: float = ry,
                            _hdr_y_off: int = hdr_y_off,
                        ) -> str:
                            nonlocal pill_idx
                            orig_txt = pmatch.group(1)
                            clean_pill = re.sub(r'^(?:\s*(?:x|y)="[^"]*"[>\s]*)+', '', orig_txt).strip()
                            py = round(_ry + _hdr_y_off + 18 + pill_idx * 16, 1)
                            pill_idx += 1
                            return f'<text x="{round(_rx + 16, 1)}" y="{py}" class="subzone-pill">{html.escape(html.unescape(clean_pill))}</text>'

                        inner = re.sub(
                            r'<text\b[^>]*class="[^"]*subzone-pill[^"]*"[^>]*>(.*?)</text>',
                            _pill_sub,
                            inner,
                        )

                    # Update internal entity badges in sync with room coordinates
                    b_idx = 0

                    def _badge_sub(bmatch: re.Match, _rx: float = rx, _ry: float = ry, _rh: float = rh) -> str:
                        nonlocal b_idx
                        badge_full = bmatch.group(0)
                        eid_match = re.search(r'data-entity-id="([^"]*)"', badge_full)
                        if eid_match and eid_match.group(1) in explicit_badge_ids:
                            b_idx += 1
                            return badge_full
                        bx = round(_rx + 16 + b_idx * 24, 1)
                        by = round(_ry + _rh - 18, 1)
                        b_idx += 1
                        badge_no_tr = re.sub(r'\s+transform="[^"]*"', '', badge_full)
                        return re.sub(r'^(<g\b[^>]*?)>', rf'\1 transform="translate({bx}, {by})">', badge_no_tr, count=1)

                    inner = re.sub(
                        r'<g\b[^>]*class="[^"]*entity-badge[^"]*"[^>]*>[\s\S]*?</g>',
                        _badge_sub,
                        inner,
                    )

                    # Update internal stairs / stairwell in sync with room coordinates or explicit feature geometry
                    r_features = r.get("features") if isinstance(r.get("features"), dict) else {}
                    for stair_key in ("stairs", "stairwell"):
                        stairs_feat = r_features.get(stair_key) if isinstance(r_features.get(stair_key), dict) else None
                        if stair_key == "stairwell" and not stairs_feat:
                            continue
                        stair_pat = rf'<g\b[^>]*class="[^"]*room-feature[^"]*"[^>]*data-feature="{stair_key}"[^>]*>[\s\S]*?</g>'
                        if not re.search(stair_pat, inner):
                            continue
                        sx = round(float(stairs_feat["x"]), 1) if (stairs_feat and "x" in stairs_feat) else round(rx + rw - 58, 1)
                        sy = round(float(stairs_feat["y"]), 1) if (stairs_feat and "y" in stairs_feat) else round(ry + rh - 42, 1)
                        sw = round(max(24.0, float(stairs_feat["width"])), 1) if (stairs_feat and "width" in stairs_feat) else (56.0 if stair_key == "stairwell" else 44.0)
                        sh = round(max(20.0, float(stairs_feat["height"])), 1) if (stairs_feat and "height" in stairs_feat) else (175.0 if stair_key == "stairwell" else 28.0)
                        srot = int(round(float(stairs_feat.get("rotation", 90 if stair_key == "stairwell" else 0)) / 90.0) * 90) % 360 if stairs_feat else (90 if stair_key == "stairwell" else 0)
                        stair_body = self._render_stairs_svg_inner(sx, sy, sw, sh, srot)
                        stair_markup = (
                            f'<g class="room-feature" data-feature="{stair_key}" data-x="{sx}" data-y="{sy}" data-width="{sw}" data-height="{sh}" data-rotation="{srot}">\n'
                            f'{stair_body}'
                            f'    </g>'
                        )
                        inner = re.sub(stair_pat, lambda _m, mk=stair_markup: mk, inner, count=1)

                    # Update or delete pool / deck / front_porch / upper_porch room features
                    for feat_key in ("pool", "deck", "front_porch", "upper_porch", "stairs", "stairwell"):
                        f_pos = r_features.get(feat_key) if isinstance(r_features.get(feat_key), dict) else None
                        if not f_pos:
                            continue
                        feat_pat = rf'\n?\s*<g\b[^>]*class="[^"]*room-feature[^"]*"[^>]*data-feature="{feat_key}"[^>]*>([\s\S]*?)</g>'
                        if f_pos.get("delete") or f_pos.get("deleted"):
                            inner = re.sub(feat_pat, "", inner, count=1)
                            continue
                        if feat_key in ("stairs", "stairwell"):
                            continue
                        if "x" not in f_pos or "y" not in f_pos:
                            continue
                        fx = round(float(f_pos["x"]), 1)
                        fy = round(float(f_pos["y"]), 1)
                        req_w = round(float(f_pos["width"]), 1) if f_pos.get("width") is not None else None
                        req_h = round(float(f_pos["height"]), 1) if f_pos.get("height") is not None else None

                        def _feat_sub(
                            fmatch: re.Match,
                            _feat_key: str = feat_key,
                            _fx: float = fx,
                            _fy: float = fy,
                            _req_w: float | None = req_w,
                            _req_h: float | None = req_h,
                        ) -> str:
                            full_g = fmatch.group(0)
                            f_body = fmatch.group(1)
                            ox_m = re.search(r'data-x="([^"]+)"', full_g)
                            oy_m = re.search(r'data-y="([^"]+)"', full_g)
                            old_x = float(ox_m.group(1)) if ox_m else _fx
                            old_y = float(oy_m.group(1)) if oy_m else _fy
                            dx = _fx - old_x
                            dy = _fy - old_y

                            # Translate polygon points (e.g. wrap-around front_porch)
                            def _shift_poly(pm: re.Match) -> str:
                                raw_pts = pm.group(1).strip().split()
                                shifted = []
                                for pair in raw_pts:
                                    parts = pair.split(",")
                                    if len(parts) == 2:
                                        shifted.append(f"{round(float(parts[0]) + dx, 1)},{round(float(parts[1]) + dy, 1)}")
                                return f'points="{" ".join(shifted)}"'

                            if "<polygon" in f_body:
                                f_body = re.sub(r'points="([^"]+)"', _shift_poly, f_body)
                                # Shift all <text> elements by (dx, dy)
                                f_body = re.sub(
                                    r'(<text\b[^>]*?)\s+x="([^"]+)"\s+y="([^"]+)"',
                                    lambda tm: f'{tm.group(1)} x="{round(float(tm.group(2)) + dx, 1)}" y="{round(float(tm.group(3)) + dy, 1)}"',
                                    f_body,
                                )
                                return f'\n    <g class="room-feature" data-feature="{_feat_key}" data-x="{_fx}" data-y="{_fy}">{f_body}</g>'

                            # Shift all rects, lines, and texts by (dx, dy), and apply width/height to primary rect if resized
                            w_m = re.search(r'<rect\b[^>]*\swidth="([^"]+)"', f_body)
                            h_m = re.search(r'<rect\b[^>]*\sheight="([^"]+)"', f_body)
                            old_w = float(w_m.group(1)) if w_m else (170.0 if _feat_key == "pool" else 200.0)
                            old_h = float(h_m.group(1)) if h_m else (64.0 if _feat_key == "pool" else 24.0)
                            fw = max(24.0, _req_w) if _req_w is not None else old_w
                            fh = max(16.0, _req_h) if _req_h is not None else old_h
                            sx = fw / max(1.0, old_w)
                            sy = fh / max(1.0, old_h)

                            first_rect_done = False

                            def _shift_rect(rm: re.Match) -> str:
                                nonlocal first_rect_done
                                rx0, ry0, rw0, rh0 = float(rm.group(2)), float(rm.group(3)), float(rm.group(4)), float(rm.group(5))
                                if not first_rect_done:
                                    first_rect_done = True
                                    return f'{rm.group(1)} x="{_fx}" y="{_fy}" width="{fw}" height="{fh}"'
                                nrx = round(_fx + (rx0 - old_x) * sx, 1)
                                nry = round(_fy + (ry0 - old_y) * sy, 1)
                                return f'{rm.group(1)} x="{nrx}" y="{nry}" width="{round(rw0 * sx, 1)}" height="{round(rh0 * sy, 1)}"'

                            f_body = re.sub(
                                r'(<rect\b[^>]*?)\s+x="([^"]+)"\s+y="([^"]+)"\s+width="([^"]+)"\s+height="([^"]+)"',
                                _shift_rect,
                                f_body,
                            )
                            f_body = re.sub(
                                r'(<line\b[^>]*?)\s+x1="([^"]+)"\s+y1="([^"]+)"\s+x2="([^"]+)"\s+y2="([^"]+)"',
                                lambda lm: (
                                    f'{lm.group(1)} x1="{round(_fx + (float(lm.group(2)) - old_x) * sx, 1)}" '
                                    f'y1="{round(_fy + (float(lm.group(3)) - old_y) * sy, 1)}" '
                                    f'x2="{round(_fx + (float(lm.group(4)) - old_x) * sx, 1)}" '
                                    f'y2="{round(_fy + (float(lm.group(5)) - old_y) * sy, 1)}"'
                                ),
                                f_body,
                            )
                            f_body = re.sub(
                                r'(<text\b[^>]*?)\s+x="([^"]+)"\s+y="([^"]+)"',
                                lambda tm: f'{tm.group(1)} x="{round(_fx + (float(tm.group(2)) - old_x) * sx, 1)}" y="{round(_fy + (float(tm.group(3)) - old_y) * sy, 1)}"',
                                f_body,
                            )
                            return f'\n    <g class="room-feature" data-feature="{_feat_key}" data-x="{_fx}" data-y="{_fy}" data-width="{fw}" data-height="{fh}">{f_body}</g>'

                        inner = re.sub(feat_pat, _feat_sub, inner, count=1)

                    # Update or delete indexed subroom features (e.g. subroom:0 = Ensuite Guest Bath, subroom:1 = Walk-In Closet)
                    subroom_ops: list[tuple[int, dict[str, Any]]] = []
                    for fk_raw, f_pos in r_features.items():
                        if not isinstance(f_pos, dict):
                            continue
                        if fk_raw == "subroom":
                            subroom_ops.append((0, f_pos))
                        elif isinstance(fk_raw, str) and fk_raw.startswith("subroom:"):
                            try:
                                subroom_ops.append((int(fk_raw.split(":", 1)[1]), f_pos))
                            except ValueError:
                                continue
                    if subroom_ops:
                        sub_pat = re.compile(r'\n?\s*<g\b[^>]*class="[^"]*room-feature[^"]*"[^>]*data-feature="subroom"[^>]*>([\s\S]*?)</g>')
                        # Apply in descending index order so deletions never shift earlier indices
                        for target_idx, f_pos in sorted(subroom_ops, key=lambda item: item[0], reverse=True):
                            matches = list(sub_pat.finditer(inner))
                            if target_idx < 0 or target_idx >= len(matches):
                                continue
                            m_sub = matches[target_idx]
                            if f_pos.get("delete") or f_pos.get("deleted"):
                                inner = inner[:m_sub.start()] + inner[m_sub.end():]
                                continue
                            if "x" not in f_pos or "y" not in f_pos:
                                continue
                            fx = round(float(f_pos["x"]), 1)
                            fy = round(float(f_pos["y"]), 1)
                            full_g = m_sub.group(0)
                            f_body = m_sub.group(1)
                            ox_m = re.search(r'data-x="([^"]+)"', full_g)
                            oy_m = re.search(r'data-y="([^"]+)"', full_g)
                            old_x = float(ox_m.group(1)) if ox_m else fx
                            old_y = float(oy_m.group(1)) if oy_m else fy
                            w_m = re.search(r'<rect\b[^>]*\swidth="([^"]+)"', f_body)
                            h_m = re.search(r'<rect\b[^>]*\sheight="([^"]+)"', f_body)
                            old_w = float(w_m.group(1)) if w_m else 145.0
                            old_h = float(h_m.group(1)) if h_m else 95.0
                            fw = round(max(24.0, float(f_pos["width"])), 1) if f_pos.get("width") is not None else old_w
                            fh = round(max(16.0, float(f_pos["height"])), 1) if f_pos.get("height") is not None else old_h
                            sx = fw / max(1.0, old_w)
                            sy = fh / max(1.0, old_h)
                            f_body = re.sub(
                                r'(<rect\b[^>]*?)\s+x="[^"]+"\s+y="[^"]+"\s+width="[^"]+"\s+height="[^"]+"',
                                rf'\1 x="{fx}" y="{fy}" width="{fw}" height="{fh}"',
                                f_body,
                                count=1,
                            )
                            f_body = re.sub(
                                r'(<line\b[^>]*?)\s+x1="([^"]+)"\s+y1="([^"]+)"\s+x2="([^"]+)"\s+y2="([^"]+)"',
                                lambda lm, _fx=fx, _fy=fy, _ox=old_x, _oy=old_y, _sx=sx, _sy=sy: (
                                    f'{lm.group(1)} x1="{round(_fx + (float(lm.group(2)) - _ox) * _sx, 1)}" '
                                    f'y1="{round(_fy + (float(lm.group(3)) - _oy) * _sy, 1)}" '
                                    f'x2="{round(_fx + (float(lm.group(4)) - _ox) * _sx, 1)}" '
                                    f'y2="{round(_fy + (float(lm.group(5)) - _oy) * _sy, 1)}"'
                                ),
                                f_body,
                            )
                            f_body = re.sub(
                                r'(<text\b[^>]*?)\s+x="([^"]+)"\s+y="([^"]+)"',
                                lambda tm, _fx=fx, _fy=fy, _ox=old_x, _oy=old_y, _sx=sx, _sy=sy: (
                                    f'{tm.group(1)} x="{round(_fx + (float(tm.group(2)) - _ox) * _sx, 1)}" '
                                    f'y="{round(_fy + (float(tm.group(3)) - _oy) * _sy, 1)}"'
                                ),
                                f_body,
                            )
                            repl = f'\n    <g class="room-feature" data-feature="subroom" data-x="{fx}" data-y="{fy}" data-width="{fw}" data-height="{fh}">{f_body}</g>'
                            inner = inner[:m_sub.start()] + repl + inner[m_sub.end():]

                    svg_content = svg_content[:s_idx] + header + inner + "</g>" + svg_content[e_idx:]
                    updated_rooms += 1
                elif r.get("is_new"):
                    rid_esc = html.escape(str(rid), quote=True)
                    rzone = str(r.get("zone") or "main").lower()
                    if rzone not in ("main", "upper", "outdoor"):
                        rzone = "main"
                    rname_esc = html.escape(str(rname or rid))
                    box_cls = "room-box outdoor-box" if rzone == "outdoor" else "room-box"
                    if points:
                        pts_esc = html.escape(str(points), quote=True)
                        shape_tag = f'    <polygon points="{pts_esc}" x="{rx}" y="{ry}" width="{rw}" height="{rh}" class="{box_cls}" />\n'
                    else:
                        shape_tag = f'    <rect x="{rx}" y="{ry}" width="{rw}" height="{rh}" class="{box_cls}" />\n'
                    lx_val = round(float(custom_lx), 1) if custom_lx is not None else round(rx + 14.0, 1)
                    ly_val = round(float(custom_ly), 1) if custom_ly is not None else round(ry + 22.0, 1)
                    sub_markup = ""
                    if isinstance(r.get("sub_zones"), list):
                        for s_idx_i, sz_txt in enumerate(r["sub_zones"]):
                            clean_sz = str(sz_txt or "").strip()
                            if clean_sz:
                                sub_markup += f'    <text x="{round(rx + 16.0, 1)}" y="{round(ry + 40.0 + s_idx_i * 16.0, 1)}" class="subzone-pill">▪ {html.escape(clean_sz)}</text>\n'
                    new_room_markup = (
                        f'  <g class="room room-group" id="area-{rid_esc}" data-area-id="{rid_esc}" data-zone="{rzone}">\n'
                        f'{shape_tag}'
                        f'    <text x="{lx_val}" y="{ly_val}" class="room-header">{rname_esc}</text>\n'
                        f'{sub_markup}'
                        f'  </g>\n'
                    )
                    if rzone == "upper":
                        anchor_pat = r'(<g\b[^>]*id="plan-upper"[^>]*>[\s\S]*?)(\s*<g\b[^>]*class="openings-overlay|  </g>\s*\n\s*</g>\s*<!-- /view-mode-2d -->)'
                    else:
                        anchor_pat = r'(<g\b[^>]*id="plan-ground"[^>]*>[\s\S]*?)(\s*<g\b[^>]*class="openings-overlay|  </g>\s*\n\s*(?:<!-- PLAN 2|</g>\s*<!-- /view-mode-2d -->))'
                    svg_content, inserted = re.subn(
                        anchor_pat,
                        lambda m, mk=new_room_markup: f"{m.group(1)}\n{mk}{m.group(2)}",
                        svg_content,
                        count=1,
                    )
                    if inserted:
                        updated_rooms += 1

        # 3. Persist updated layout coordinates to metadata storage
        if not self._initialized:
            await self.async_load()

        custom_layout = self._metadata.setdefault("custom_layout", {})
        if badges:
            existing_badges = {b["entity_id"]: b for b in custom_layout.get("badges", []) if isinstance(b, dict) and b.get("entity_id")}
            for b in badges:
                if isinstance(b, dict) and b.get("entity_id"):
                    if b.get("delete") or b.get("deleted"):
                        existing_badges.pop(b["entity_id"], None)
                    else:
                        b_copy = dict(b)
                        b_copy.setdefault("custom", True)
                        existing_badges[b["entity_id"]] = b_copy
            custom_layout["badges"] = list(existing_badges.values())

        if rooms:
            existing_rooms = {r["id"]: r for r in custom_layout.get("rooms", []) if isinstance(r, dict) and r.get("id")}
            del_list_existing = self._metadata.get("deleted_rooms")
            for r in rooms:
                if isinstance(r, dict):
                    rid = r.get("id")
                    if rid and rid not in to_delete and not r.get("delete") and not r.get("deleted"):
                        # If a previously deleted room is re-added, remove it from deleted_rooms
                        if isinstance(del_list_existing, list) and rid in del_list_existing:
                            del_list_existing[:] = [did for did in del_list_existing if did != rid]
                        merged_r = dict(existing_rooms.get(rid, {}))
                        for k, v in r.items():
                            if k == "features" and isinstance(v, dict) and isinstance(merged_r.get("features"), dict):
                                merged_f = dict(merged_r["features"])
                                merged_f.update(v)
                                merged_r["features"] = merged_f
                            else:
                                merged_r[k] = v
                        existing_rooms[rid] = merged_r
            custom_layout["rooms"] = [r for r in existing_rooms.values() if r.get("id") not in to_delete]

        if to_delete:
            del_list = self._metadata.setdefault("deleted_rooms", [])
            for did in to_delete:
                if did not in del_list:
                    del_list.append(did)
            if "rooms" in custom_layout and isinstance(custom_layout["rooms"], list):
                custom_layout["rooms"] = [r for r in custom_layout["rooms"] if r.get("id") not in to_delete]

        # 3b. Persist & apply independent custom features (stairs, labeled boxes, doors, windows)
        if custom_features:
            existing_cf = {
                cf["id"]: cf
                for cf in (custom_layout.get("custom_features") or [])
                if isinstance(cf, dict) and cf.get("id")
            }
            deleted_openings = [
                str(x)
                for x in (custom_layout.get("deleted_openings") or [])
                if isinstance(x, str) and x
            ]
            for cf in custom_features:
                if not isinstance(cf, dict) or not cf.get("id"):
                    continue
                fid = str(cf["id"])
                cf_pat = rf'\n?\s*<g\b[^>]*data-custom-id="{re.escape(fid)}"[^>]*>[\s\S]*?</g>'
                svg_content = re.sub(cf_pat, "", svg_content)
                if fid.startswith(("op_door_", "op_win_")):
                    svg_content = self._remove_bare_opening_from_svg(svg_content, fid)
                if cf.get("delete") or cf.get("deleted"):
                    existing_cf.pop(fid, None)
                    if fid.startswith(("op_door_", "op_win_")) and fid not in deleted_openings:
                        deleted_openings.append(fid)
                    continue
                if fid in deleted_openings:
                    deleted_openings = [x for x in deleted_openings if x != fid]
                merged_cf = dict(existing_cf.get(fid, {}))
                merged_cf.update(cf)
                existing_cf[fid] = merged_cf
                cf_markup = self._render_custom_feature_svg(merged_cf)
                target_zone = str(merged_cf.get("zone") or "main").lower()
                if target_zone == "upper":
                    anchor_re = r'(<g\b[^>]*id="plan-upper"[^>]*>[\s\S]*?)(  </g>\s*\n\s*</g>\s*<!-- /view-mode-2d -->)'
                else:
                    anchor_re = r'(<g\b[^>]*id="plan-ground"[^>]*>[\s\S]*?)(  </g>\s*\n\s*(?:<!-- PLAN 2|</g>\s*<!-- /view-mode-2d -->))'
                svg_content, inserted = re.subn(
                    anchor_re,
                    lambda m, mk=cf_markup: f"{m.group(1)}{mk}{m.group(2)}",
                    svg_content,
                    count=1,
                )
                if not inserted:
                    if '</g>  <!-- /view-mode-2d -->' in svg_content:
                        svg_content = svg_content.replace('</g>  <!-- /view-mode-2d -->', f'{cf_markup}  </g>  <!-- /view-mode-2d -->', 1)
                    elif '</svg>' in svg_content:
                        svg_content = svg_content.replace('</svg>', f'{cf_markup}</svg>', 1)
            custom_layout["custom_features"] = list(existing_cf.values())
            custom_layout["deleted_openings"] = deleted_openings

        # 3c. Persist & apply custom SVG canvas dimensions (width/height)
        if isinstance(canvas_size, dict):
            try:
                raw_w = canvas_size.get("width")
                raw_h = canvas_size.get("height")
                prev_cs = custom_layout.get("canvas_size") if isinstance(custom_layout.get("canvas_size"), dict) else {}
                vb_m = re.search(r'<svg\b[^>]*\bviewBox="0 0 (\d+) (\d+)"', svg_content)
                cur_w = int(vb_m.group(1)) if vb_m else int(prev_cs.get("width") or 1300)
                cur_h = int(vb_m.group(2)) if vb_m else int(prev_cs.get("height") or 1080)
                new_w = max(900, min(3200, int(round(float(raw_w))))) if raw_w is not None else cur_w
                new_h = max(600, min(3200, int(round(float(raw_h))))) if raw_h is not None else cur_h
                custom_layout["canvas_size"] = {"width": new_w, "height": new_h}

                # Update root <svg> viewBox, data-full-viewbox, width, and height
                def _patch_root_svg(m: re.Match[str]) -> str:
                    tag = m.group(0)
                    tag = re.sub(r'viewBox="0 0 \d+ \d+"', f'viewBox="0 0 {new_w} {new_h}"', tag, count=1)
                    tag = re.sub(r'data-full-viewbox="0 0 \d+ \d+"', f'data-full-viewbox="0 0 {new_w} {new_h}"', tag, count=1)
                    tag = re.sub(r'\swidth="\d+"', f' width="{new_w}"', tag, count=1)
                    tag = re.sub(r'\sheight="\d+"', f' height="{new_h}"', tag, count=1)
                    return tag

                svg_content = re.sub(r'<svg\b[^>]*>', _patch_root_svg, svg_content, count=1)
                # Update background grid rect
                svg_content = re.sub(
                    r'<rect\s+width="\d+"\s+height="\d+"\s+fill="url\(#grid\)"',
                    f'<rect width="{new_w}" height="{new_h}" fill="url(#grid)"',
                    svg_content,
                    count=1,
                )
                # Update #plan-ground and #plan-upper data-viewbox (width & proportional height) and .plan-frame
                frame_w = max(820, new_w - 80)
                existing_frame_heights = [
                    float(m.group(1))
                    for m in re.finditer(
                        r'<rect\s+x="40"\s+y="[^"]+"\s+width="\d+"\s+height="([\d.]+)"[^>]*class="plan-frame"',
                        svg_content,
                    )
                ]
                if len(existing_frame_heights) >= 2:
                    sum_fh = sum(existing_frame_heights)
                    target_total_fh = max(520.0, float(new_h) - 120.0)
                    scale_y = target_total_fh / max(1.0, sum_fh)
                elif len(existing_frame_heights) == 1:
                    target_single_fh = max(260.0, float(new_h) - 80.0)
                    scale_y = target_single_fh / max(1.0, existing_frame_heights[0])
                else:
                    scale_y = float(new_h) / float(max(1, cur_h))

                def _patch_plan_frame(m: re.Match[str]) -> str:
                    old_fh = float(m.group(2))
                    new_fh = max(260, int(round(old_fh * scale_y)))
                    u_fy_m = re.search(
                        r'<g\b[^>]*id="plan-upper"[\s\S]*?<rect\s+x="40"\s+y="([\d.]+)"[^>]*class="plan-frame"',
                        svg_content,
                    )
                    g_fy_m = re.search(
                        r'<g\b[^>]*id="plan-ground"[\s\S]*?<rect\s+x="40"\s+y="([\d.]+)"[^>]*class="plan-frame"',
                        svg_content,
                    )
                    max_g_fh = (
                        max(260.0, float(u_fy_m.group(1)) - float(g_fy_m.group(1)) - 24.0)
                        if (u_fy_m and g_fy_m)
                        else None
                    )
                    if "plan-ground" in m.group(0) and max_g_fh is not None:
                        new_fh = min(new_fh, int(round(max_g_fh)))
                    return f'{m.group(1)}{frame_w}" height="{new_fh}"{m.group(3)}'

                svg_content = re.sub(
                    r'(<rect\s+x="40"\s+y="[^"]+"\s+width=")\d+"\s+height="([\d.]+)"([^>]*class="plan-frame")',
                    _patch_plan_frame,
                    svg_content,
                )

                # Sync each plan's data-viewbox width and height (supporting decimal viewBox values like 790.0 / 534.0)
                # and guarantee viewBox height is always >= its .plan-frame height + 36px so content never clips!
                for pid in ("plan-ground", "plan-upper"):
                    pm = re.search(
                        rf'(<g\b[^>]*id="{pid}"[^>]*data-viewbox="0\s+([\d.]+)\s+)([\d.]+)\s+([\d.]+)"([\s\S]*?<rect\s+x="40"\s+y="[\d.]+"\s+width="\d+"\s+height="([\d.]+)"[^>]*class="plan-frame")',
                        svg_content,
                    )
                    if pm:
                        frame_h = float(pm.group(6))
                        new_vh = max(300, int(round(frame_h + 36)))
                        svg_content = re.sub(
                            rf'(<g\b[^>]*id="{pid}"[^>]*data-viewbox="0\s+[\d.]+\s+)[\d.]+\s+[\d.]+"',
                            rf'\g<1>{new_w} {new_vh}"',
                            svg_content,
                            count=1,
                        )
                    else:
                        svg_content = re.sub(
                            rf'(<g\b[^>]*id="{pid}"[^>]*data-viewbox="0\s+[\d.]+\s+)[\d.]+\s+([\d.]+)"',
                            lambda m: f'{m.group(1)}{new_w} {max(300, int(round(float(m.group(2)) * scale_y)))}"',
                            svg_content,
                            count=1,
                        )
            except (TypeError, ValueError) as cs_err:
                _LOGGER.debug("Ignoring invalid canvas_size %s: %s", canvas_size, cs_err)

        self._metadata["last_layout_update"] = int(time.time())
        await self.async_save_metadata(self._metadata)

        def write_sync():
            with open(output_full_path, "w", encoding="utf-8") as f:
                f.write(svg_content)

        await self._async_run_in_executor(write_sync)
        await self.async_refresh_svg_cache(svg_relative_path)
        _LOGGER.info(
            "Updated floorplan layout in %s (badges=%d, rooms=%d, deleted=%d)",
            output_full_path,
            updated_badges,
            updated_rooms,
            deleted_rooms_count,
        )

        return {
            "success": True,
            "message": f"Updated floor plan layout ({updated_badges} badges, {updated_rooms} rooms, {deleted_rooms_count} deleted)",
            "svg_path": svg_relative_path,
            "url": f"/api/otis_ai/media/{os.path.basename(svg_relative_path)}?v={int(time.time())}",
            "updated_badges": updated_badges,
            "updated_rooms": updated_rooms,
            "deleted_rooms": deleted_rooms_count,
        }

    async def async_pin_entity(
        self,
        entity_id: str,
        area_id: str | None = None,
        x: float | None = None,
        y: float | None = None,
        svg_relative_path: str = DEFAULT_OUTPUT_SVG_PATH,
    ) -> dict[str, Any]:
        """Pin or reposition an entity badge on the floorplan (by room area or explicit coordinates)."""
        await self.async_load()
        svg_relative_path = self._sanitize_svg_path(svg_relative_path)
        if os.path.isabs(svg_relative_path):
            svg_full_path = svg_relative_path
        elif hasattr(self.hass, "config") and hasattr(self.hass.config, "path"):
            p = self.hass.config.path(svg_relative_path)
            svg_full_path = p if isinstance(p, str) else svg_relative_path
        else:
            svg_full_path = svg_relative_path

        target_x = x
        target_y = y
        target_area = area_id

        # If explicit coordinates not supplied, resolve via area bounds
        if target_x is None or target_y is None:
            room_bounds = await self._async_run_in_executor(
                self._parse_svg_room_bounds_sync, svg_full_path
            )
            matched_room = None
            if target_area:
                norm_area = str(target_area).lower().replace(" ", "_").strip()
                for rid, rdata in room_bounds.items():
                    if rid.lower() == norm_area or rid.lower() == f"area_{norm_area}":
                        matched_room = rdata
                        break
                    if norm_area in rid.lower():
                        matched_room = rdata
                        break

            if matched_room:
                rx = float(matched_room.get("x", 100.0))
                ry = float(matched_room.get("y", 100.0))
                rw = float(matched_room.get("width", 200.0))
                rh = float(matched_room.get("height", 140.0))
                target_x = round(rx + (rw / 2.0), 1)
                target_y = round(ry + (rh / 2.0), 1)
            else:
                target_x = 400.0
                target_y = 300.0

        # Check existing badges to avoid exact stacking
        custom_layout = self._metadata.get("custom_layout", {})
        existing_badges = custom_layout.get("badges", [])
        stacked_count = sum(
            1 for b in existing_badges
            if isinstance(b, dict)
            and abs(float(b.get("x", 0)) - target_x) < 8
            and abs(float(b.get("y", 0)) - target_y) < 8
            and b.get("entity_id") != entity_id
        )
        if stacked_count > 0:
            target_x += (stacked_count * 24.0)

        badge_payload = {
            "entity_id": entity_id,
            "x": target_x,
            "y": target_y,
        }
        res = await self.async_update_floorplan_layout(
            badges=[badge_payload],
            svg_relative_path=svg_relative_path,
        )
        res["entity_id"] = entity_id
        res["area_id"] = target_area
        res["x"] = target_x
        res["y"] = target_y
        return res

    async def async_unpin_entity(
        self,
        entity_id: str,
        svg_relative_path: str = DEFAULT_OUTPUT_SVG_PATH,
    ) -> dict[str, Any]:
        """Remove a pinned entity badge from the floorplan."""
        svg_relative_path = self._sanitize_svg_path(svg_relative_path)
        res = await self.async_update_floorplan_layout(
            badges=[{"entity_id": entity_id, "delete": True}],
            svg_relative_path=svg_relative_path,
        )
        res["entity_id"] = entity_id
        return res

    async def async_recalculate_floorplan(
        self,
        capability_map: dict[str, Any],
        preserve_custom_pins: bool = True,
        output_relative_path: str = DEFAULT_OUTPUT_SVG_PATH,
    ) -> dict[str, Any]:
        """Force recalculation of floorplan SVG layout and auto-placed room entity pins."""
        if not self._initialized:
            await self.async_load()

        custom_layout = self._metadata.setdefault("custom_layout", {})
        if not isinstance(custom_layout, dict):
            custom_layout = {}
            self._metadata["custom_layout"] = custom_layout

        old_badges = custom_layout.get("badges", []) if isinstance(custom_layout.get("badges"), list) else []
        if preserve_custom_pins:
            kept_badges = [
                dict(b)
                for b in old_badges
                if isinstance(b, dict) and b.get("entity_id") and b.get("custom") and not (b.get("delete") or b.get("deleted"))
            ]
        else:
            kept_badges = []

        cleared_count = max(0, len(old_badges) - len(kept_badges))
        custom_layout["badges"] = kept_badges
        if not preserve_custom_pins or (not custom_layout.get("rooms") and not custom_layout.get("custom_features")):
            self._cached_svg_room_bounds = {}

        res = await self.async_generate_svg_floorplan(
            capability_map,
            output_relative_path=output_relative_path,
        )
        await self.async_save_metadata(self._metadata)
        return {
            "status": "ok",
            "badges_cleared": cleared_count,
            "badges_preserved": len(kept_badges),
            "svg_path": res.get("svg_path", output_relative_path),
            "room_count": res.get("room_count", 0),
        }

    def build_effective_badges(
        self,
        areas_map: dict[str, Any] | None,
        entities_list: list[dict[str, Any]] | None,
        devices_map: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Return custom_layout badges augmented with centered default room pins for uncustomized rooms."""
        meta = getattr(self, "_metadata", {}) or {}
        c_layout = meta.get("custom_layout", {}) if isinstance(meta, dict) else {}
        if not isinstance(c_layout, dict):
            c_layout = {}
        deleted_rooms = set(meta.get("deleted_rooms", [])) if isinstance(meta, dict) else set()

        raw_badges = c_layout.get("badges", []) if isinstance(c_layout.get("badges"), list) else []

        if not areas_map or not entities_list:
            return [
                dict(b)
                for b in raw_badges
                if isinstance(b, dict) and b.get("entity_id") and not (b.get("delete") or b.get("deleted"))
            ]

        valid_eids = {
            e["entity_id"]
            for e in entities_list
            if isinstance(e, dict)
            and e.get("entity_id")
            and not e.get("disabled_by")
            and not e.get("hidden_by")
            and e.get("state") not in ("unknown", "unavailable", None, "")
        }
        entities_by_area: dict[str, list[dict[str, Any]]] = {}
        entity_area_map: dict[str, str] = {}
        for e in entities_list:
            if not isinstance(e, dict) or not e.get("entity_id"):
                continue
            aid = e.get("area_id")
            if aid:
                entities_by_area.setdefault(str(aid), []).append(e)
                entity_area_map[str(e["entity_id"])] = str(aid)

        # Build live room bounds from SVG cache + custom_layout rooms, falling back to orthogonal layout
        rooms_by_id: dict[str, dict[str, Any]] = {}
        cached_svg_bounds = getattr(self, "_cached_svg_room_bounds", None)
        if isinstance(cached_svg_bounds, dict):
            for aid_svg, b_val in cached_svg_bounds.items():
                if isinstance(b_val, dict):
                    rooms_by_id[str(aid_svg)] = dict(b_val)

        if isinstance(c_layout.get("rooms"), list):
            for cr in c_layout["rooms"]:
                if isinstance(cr, dict) and cr.get("id"):
                    rid = str(cr["id"])
                    entry = rooms_by_id.setdefault(rid, {})
                    for k in ("x", "y", "width", "height", "name"):
                        if k in cr and cr[k] is not None:
                            entry[k] = cr[k]

        # If no cached SVG bounds exist yet, compute orthogonal layout from areas_map
        if not rooms_by_id:
            zones_in: dict[str, list[dict[str, Any]]] = {"main": [], "upper": [], "outdoor": []}
            for aid, ainfo in areas_map.items():
                aname = (ainfo.get("name") if isinstance(ainfo, dict) else None) or str(aid)
                z = classify_area_zone(str(aid), str(aname))
                zones_in.setdefault(z, []).append({
                    "id": str(aid),
                    "name": str(aname),
                    "zone": z,
                    "entities": entities_by_area.get(str(aid), []),
                })
            layout = self._calculate_orthogonal_layout(zones_in)
            for rlist in layout.values():
                for r in rlist:
                    rooms_by_id[str(r["id"])] = dict(r)

        def _is_legacy_bottom_auto_badge(badge: dict[str, Any]) -> bool:
            """Detect unflagged legacy auto-generated bottom-row badges so rooms upgrade to center-outward pins."""
            if badge.get("custom"):
                return False
            bx, by = badge.get("x"), badge.get("y")
            if bx is None or by is None:
                return False
            try:
                fx, fy = float(bx), float(by)
            except (TypeError, ValueError):
                return False
            for r in rooms_by_id.values():
                rx = float(r.get("x", 0))
                ry = float(r.get("y", 0))
                rw = float(r.get("width", 0))
                rh = float(r.get("height", 0))
                if rx <= fx <= rx + rw and ry <= fy <= ry + rh:
                    if abs((ry + rh - 23.8) - fy) <= 1.5:
                        return True
            return False

        custom_badges: list[dict[str, Any]] = []
        deleted_eids: set[str] = set()
        custom_eids: set[str] = set()
        for b in raw_badges:
            if not isinstance(b, dict) or not b.get("entity_id"):
                continue
            eid = str(b["entity_id"])
            if b.get("delete") or b.get("deleted"):
                deleted_eids.add(eid)
            elif not _is_legacy_bottom_auto_badge(b):
                custom_badges.append(dict(b))
                custom_eids.add(eid)

        control_domains = {"light", "switch", "media_player", "fan", "climate", "cover", "lock", "vacuum"}

        # Determine which rooms already have user-placed controllable pins
        customized_rooms: set[str] = set()
        for b in custom_badges:
            eid = str(b["entity_id"])
            dom = eid.split(".")[0] if "." in eid else ""
            if dom not in control_domains:
                continue
            if eid in entity_area_map:
                customized_rooms.add(entity_area_map[eid])
                continue
            bx = b.get("x")
            by = b.get("y")
            if bx is not None and by is not None:
                try:
                    fx, fy = float(bx), float(by)
                    for rid, r in rooms_by_id.items():
                        rx = float(r.get("x", 0))
                        ry = float(r.get("y", 0))
                        rw = float(r.get("width", 0))
                        rh = float(r.get("height", 0))
                        if rx <= fx <= rx + rw and ry <= fy <= ry + rh:
                            customized_rooms.add(rid)
                except (TypeError, ValueError):
                    pass

        effective_badges = list(custom_badges)
        for rid, r in rooms_by_id.items():
            if rid in deleted_rooms or rid in customized_rooms:
                continue
            room_ents = entities_by_area.get(rid, [])
            if not room_ents:
                continue
            rx = float(r.get("x", 0))
            ry = float(r.get("y", 0))
            rw = float(r.get("width", 0))
            rh = float(r.get("height", 0))
            if rw <= 0 or rh <= 0:
                continue

            ainfo = areas_map.get(rid, {})
            rname = str(r.get("name") or (ainfo.get("name") if isinstance(ainfo, dict) else None) or rid)
            bp = GROUND_AND_OUTDOOR_BLUEPRINT.get(rid) or UPPER_FLOOR_BLUEPRINT.get(rid) or {}
            # Bullet points are no longer rendered inside rooms; keep full clean interior space for centered pins!
            sub_zones_count = 0
            has_container = bool(r.get("container_bounds") or r.get("parent_container") or bp.get("container_bounds") or bp.get("parent_container"))
            # For L-shaped rooms, center entity pins inside the main rectangular leg (not the L-notch!)
            # For outdoor areas with visual deck/pool boxes, place pins in the clear upper/open band so they never overlap Deck or Pool!
            pin_rx, pin_ry, pin_rw, pin_rh = rx, ry, rw, rh
            if r.get("is_l_shape") and r.get("label_x") is not None:
                main_leg_x = max(rx, float(r["label_x"]) - 14.0)
                if (rx + rw) - main_leg_x >= 70.0:
                    pin_rx = main_leg_x
                    pin_rw = (rx + rw) - main_leg_x
            elif r.get("zone") == "outdoor" and (isinstance(r.get("deck_box"), dict) or isinstance(r.get("pool_box"), dict)):
                dbox = r.get("deck_box") if isinstance(r.get("deck_box"), dict) else None
                pbox = r.get("pool_box") if isinstance(r.get("pool_box"), dict) else None
                # Prefer open top strip above deck if deck sits along bottom, and avoid pool X range
                if dbox and float(dbox["y"]) - ry >= 58.0:
                    pin_ry = ry
                    pin_rh = float(dbox["y"]) - ry
                if pbox:
                    p_right = float(pbox["x"]) + float(pbox["width"])
                    if p_right < rx + rw * 0.55 and (rx + rw - p_right) >= 160.0:
                        pin_rx = p_right + 12.0
                        pin_rw = (rx + rw) - pin_rx
                    elif float(pbox["x"]) - rx >= 160.0:
                        pin_rw = float(pbox["x"]) - rx - 12.0

            max_pins, _ = compute_room_center_pin_positions(
                pin_rx, pin_ry, pin_rw, pin_rh, count=0, sub_zones_count=sub_zones_count, has_container=has_container
            )
            ctrls = [
                c for c in select_intelligent_room_controls(
                    room_ents, valid_eids, area_name=rname, area_id=rid, max_controls=max_pins, devices_map=devices_map
                )
                if c["entity"] not in deleted_eids and c["entity"] not in custom_eids
            ]
            if not ctrls:
                continue

            _, positions = compute_room_center_pin_positions(
                pin_rx, pin_ry, pin_rw, pin_rh, count=len(ctrls), sub_zones_count=sub_zones_count, has_container=has_container
            )
            for ctrl, (px, py) in zip(ctrls, positions, strict=False):
                effective_badges.append({
                    "entity_id": ctrl["entity"],
                    "x": px,
                    "y": py,
                    "area_id": rid,
                    "auto_default": True,
                })

        return effective_badges

    def _place_zone_rooms(
        self,
        rooms: list[dict[str, Any]],
        zone_key: str,
        blueprint_map: dict[str, dict[str, Any]],
        base_y: int,
        y_shift: int,
        used_boxes: list[tuple[int, int, int, int]],
    ) -> list[dict[str, Any]]:
        """Place rooms for a given zone using architectural blueprints or non-overlapping grid fallback."""
        def _overlaps(x: int, y: int, w: int, h: int) -> bool:
            for ux, uy, uw, uh in used_boxes:
                if (x < ux + uw) and (ux < x + w) and (y < uy + uh) and (uy < y + h):
                    return True
            return False

        placed: list[dict[str, Any]] = []
        unmapped_idx = 0
        for room in rooms:
            norm_id = normalize_area_key(room["id"])
            norm_name = normalize_area_key(room["name"])
            bp = blueprint_map.get(norm_id) or blueprint_map.get(norm_name)
            if not bp:
                for bp_key, bp_val in blueprint_map.items():
                    if (
                        norm_id.endswith(f"_{bp_key}")
                        or norm_name.endswith(f"_{bp_key}")
                        or norm_id.startswith(f"{bp_key}_")
                        or norm_name.startswith(f"{bp_key}_")
                    ):
                        bp = bp_val
                        break

            if bp and not _overlaps(bp["x"], bp["y"] + y_shift, bp["width"], bp["height"]):
                x = bp["x"]
                y = bp["y"] + y_shift
                w = bp["width"]
                h = bp["height"]
                extra_meta = {
                    k: v
                    for k, v in bp.items()
                    if k not in ("x", "y", "width", "height")
                }
                if y_shift and "container_bounds" in extra_meta:
                    cb = extra_meta["container_bounds"]
                    extra_meta["container_bounds"] = (cb[0], cb[1] + y_shift, cb[2], cb[3])
                if y_shift and "doors" in extra_meta:
                    shifted_doors = []
                    for d_entry in extra_meta["doors"]:
                        norm_d = normalize_door_spec(d_entry)
                        if norm_d.get("side") in ("left", "right"):
                            norm_d["pos"] = norm_d.get("pos", 0) + y_shift
                        shifted_doors.append(norm_d)
                    extra_meta["doors"] = shifted_doors
                if y_shift and "windows" in extra_meta:
                    shifted_windows = []
                    for w_entry in extra_meta["windows"]:
                        norm_w = normalize_window_spec(w_entry)
                        if norm_w.get("side") in ("left", "right"):
                            norm_w["pos"] = norm_w.get("pos", 0) + y_shift
                        shifted_windows.append(norm_w)
                    extra_meta["windows"] = shifted_windows
            else:
                # Size from walkthrough room_shapes if available
                wf = (getattr(self, "_metadata", {}) or {}).get("walkthrough_features") or {}
                shapes_map = wf.get("room_shapes", {}) if isinstance(wf, dict) else {}
                dir_conns = wf.get("directional_connections", []) if isinstance(wf, dict) else []
                shape_info = shapes_map.get(norm_id) or shapes_map.get(room["id"]) or {}
                shape_kind = str(shape_info.get("shape", "square")).lower()
                size_kind = str(shape_info.get("size", "medium")).lower()
                dim_table = {
                    ("wide", "large"): (340, 170),
                    ("wide", "medium"): (280, 130),
                    ("wide", "small"): (210, 105),
                    ("tall", "large"): (180, 240),
                    ("tall", "medium"): (150, 200),
                    ("tall", "small"): (120, 160),
                    ("corridor", "large"): (380, 75),
                    ("corridor", "medium"): (300, 70),
                    ("corridor", "small"): (220, 65),
                    ("square", "large"): (260, 200),
                    ("square", "medium"): (210, 150),
                    ("square", "small"): (140, 110),
                }
                room_w, room_h = dim_table.get((shape_kind, size_kind), (250, 140))

                # Try placing flush against a connected already-placed room on the video-observed side
                placed_by_id = {normalize_area_key(p["id"]): p for p in placed}
                opposite_side = {"top": "bottom", "bottom": "top", "left": "right", "right": "left"}
                cand_coords: list[tuple[int, int]] = []
                for dc in dir_conns:
                    if not isinstance(dc, dict):
                        continue
                    f_key = normalize_area_key(str(dc.get("from", "")))
                    t_key = normalize_area_key(str(dc.get("to", "")))
                    side = str(dc.get("side", "")).lower()
                    anchor = None
                    place_side = None
                    if t_key == norm_id and f_key in placed_by_id:
                        anchor = placed_by_id[f_key]
                        place_side = side
                    elif f_key == norm_id and t_key in placed_by_id:
                        anchor = placed_by_id[t_key]
                        place_side = opposite_side.get(side)
                    if anchor and place_side:
                        ax, ay, aw, ah = int(anchor["x"]), int(anchor["y"]), int(anchor["width"]), int(anchor["height"])
                        if place_side == "right":
                            cand_coords.append((ax + aw, ay))
                        elif place_side == "left":
                            cand_coords.append((ax - room_w, ay))
                        elif place_side == "bottom":
                            cand_coords.append((ax, ay + ah))
                        elif place_side == "top":
                            cand_coords.append((ax, ay - room_h))

                chosen_xy = None
                for cx, cy in cand_coords:
                    if cx >= 20 and cy >= 40 and not _overlaps(cx, cy, room_w, room_h):
                        chosen_xy = (cx, cy)
                        break

                if chosen_xy:
                    x, y = chosen_xy
                else:
                    col = unmapped_idx % 4
                    row = unmapped_idx // 4
                    x = 60 + col * (room_w + 16)
                    y = base_y + row * (room_h + 16)
                    while _overlaps(x, y, room_w, room_h):
                        y += room_h + 16
                    unmapped_idx += 1
                w, h = room_w, room_h
                extra_meta = {}

            used_boxes.append((x, y, w, h))
            placed.append({
                "id": room["id"],
                "name": room["name"],
                "zone": zone_key,
                "x": x,
                "y": y,
                "width": w,
                "height": h,
                "entities": room.get("entities", []),
                "adjacent_areas": room.get("adjacent_areas", []),
                **extra_meta,
            })
        return placed

    def _apply_walkthrough_features(self, layout: dict[str, list[dict[str, Any]]]) -> None:
        """Enrich placed rooms with walkthrough-detected stairs, pool/deck, and covered front porch."""
        meta = getattr(self, "_metadata", {}) or {}
        if not isinstance(meta, dict):
            return
        walkthrough_completed = bool(meta.get("walkthrough_completed", False))
        spoken_order = {str(s).lower() for s in (meta.get("spoken_order") or [])}
        wf = meta.get("walkthrough_features") or {}
        stairs_list = wf.get("stairs", []) if isinstance(wf, dict) else []
        outdoor_list = wf.get("outdoor_features", []) if isinstance(wf, dict) else []
        dir_conns_check = wf.get("directional_connections", []) if isinstance(wf, dict) else []

        if not (walkthrough_completed or spoken_order or stairs_list or outdoor_list or dir_conns_check):
            return

        placed_outdoor_ids = {str(r.get("id", "")).lower() for r in layout.get("outdoor", [])}
        all_rooms = [r for r_list in layout.values() for r in r_list]
        room_by_id = {str(r.get("id", "")).lower(): r for r in all_rooms}

        for st in stairs_list:
            if not isinstance(st, dict):
                continue
            rid = str(st.get("room", "")).lower()
            target = room_by_id.get(rid)
            if not target or rid in placed_outdoor_ids:
                continue
            if target.get("suppress_internal_stairs"):
                continue
            direction = str(st.get("direction", "up")).lower()
            if direction == "down":
                target["has_stairs_down"] = True
            else:
                target["has_stairs_up"] = True
            label = str(st.get("label") or "").strip()
            if label and not target.get("_custom_sub_zones"):
                sz = list(target.get("sub_zones") or [])
                if label not in sz:
                    sz.append(label)
                target["sub_zones"] = sz

        for feat in outdoor_list:
            if not isinstance(feat, dict):
                continue
            rid = str(feat.get("room", "")).lower()
            ftype = str(feat.get("feature", "")).lower()
            target = room_by_id.get(rid)
            if not target:
                continue
            if ftype == "pool" and "pool" not in placed_outdoor_ids:
                target["has_pool"] = True
            elif ftype == "front_porch" and any(w in rid for w in ("front", "driveway", "entry", "porch")):
                target["has_front_porch"] = True

        # Also infer outdoor pool feature if an outdoor area contains pool entities or a Pool sub-zone
        for out_r in layout.get("outdoor", []):
            if "pool" not in placed_outdoor_ids and not out_r.get("has_pool"):
                ent_has_pool = any("pool" in str(e).lower() for e in (out_r.get("entities") or []))
                sz_has_pool = any("pool" in str(s).lower() for s in (out_r.get("sub_zones") or []))
                if ent_has_pool or sz_has_pool:
                    out_r["has_pool"] = True

        # Ensure directional_connections from video analysis have shared-wall doorways/openings
        dir_conns = wf.get("directional_connections", []) if isinstance(wf, dict) else []
        for dc in dir_conns:
            if not isinstance(dc, dict):
                continue
            r1 = room_by_id.get(str(dc.get("from", "")).lower())
            r2 = room_by_id.get(str(dc.get("to", "")).lower())
            if not r1 or not r2:
                continue
            ctype = str(dc.get("type", "door")).lower()
            style = "cased" if ctype == "open" else "swing"
            x1, y1, w1, h1 = int(r1["x"]), int(r1["y"]), int(r1["width"]), int(r1["height"])
            x2, y2, w2, h2 = int(r2["x"]), int(r2["y"]), int(r2["width"]), int(r2["height"])

            shared_side = None
            door_pos = None
            # Horizontal shared wall (top/bottom)
            ox = min(x1 + w1, x2 + w2) - max(x1, x2)
            oy = min(y1 + h1, y2 + h2) - max(y1, y2)
            if ox >= 28:
                if abs((y1 + h1) - y2) <= 6:
                    shared_side = "bottom"
                    door_pos = int(max(x1, x2) + ox / 2 - 18)
                elif abs((y2 + h2) - y1) <= 6:
                    shared_side = "top"
                    door_pos = int(max(x1, x2) + ox / 2 - 18)
            elif oy >= 28:
                if abs((x1 + w1) - x2) <= 6:
                    shared_side = "right"
                    door_pos = int(max(y1, y2) + oy / 2 - 18)
                elif abs((x2 + w2) - x1) <= 6:
                    shared_side = "left"
                    door_pos = int(max(y1, y2) + oy / 2 - 18)

            if shared_side and door_pos is not None:
                existing_doors = [normalize_door_spec(d, r1) for d in (r1.get("doors") or [])]
                if not any(d.get("side") == shared_side for d in existing_doors):
                    r1_doors = list(r1.get("doors") or [])
                    r1_doors.append((shared_side, door_pos, 36, f"To {r2.get('name', r2.get('id'))}", "inward-left", style))
                    r1["doors"] = r1_doors

        # Bind unmatched walkthrough callouts (e.g., "kitchen", "pool") as sub-zones on parent rooms
        raw_spoken = [
            normalize_area_key(str(s))
            for s in (meta.get("spoken_order") or [])
            if str(s).strip()
        ]
        contained_raw = (
            (wf.get("contained_areas") if isinstance(wf, dict) else None)
            or meta.get("contained_areas")
            or {}
        )
        # Normalize contained_areas into child_slug -> parent_slug
        child_to_parent: dict[str, str] = {}
        if isinstance(contained_raw, dict):
            for k, v in contained_raw.items():
                kn = normalize_area_key(str(k))
                if isinstance(v, str) and v.strip():
                    vn = normalize_area_key(v)
                    if kn in room_by_id and vn not in room_by_id:
                        child_to_parent[vn] = kn
                    else:
                        child_to_parent[kn] = vn
                elif isinstance(v, list):
                    for item in v:
                        inorm = normalize_area_key(str(item))
                        if inorm:
                            child_to_parent[inorm] = kn

        placed_name_keys = {
            normalize_area_key(str(r.get("name", ""))): r for r in all_rooms if r.get("name")
        }
        room_zone_by_id: dict[str, str] = {}
        for z_key, r_list in layout.items():
            for r in r_list:
                room_zone_by_id[str(r.get("id", "")).lower()] = z_key

        def _attach_sub_zone(parent: dict[str, Any], callout_slug: str) -> None:
            if parent.get("_custom_sub_zones"):
                return
            label = callout_slug.replace("_", " ").strip().title()
            if not label:
                return
            existing = list(parent.get("sub_zones") or [])
            if not any(str(sz).strip().lower() == label.lower() for sz in existing):
                existing.append(label)
                parent["sub_zones"] = existing
            if callout_slug == "pool" and "pool" not in placed_outdoor_ids:
                parent["has_pool"] = True

        # Combine ordered spoken callouts + any explicit contained children
        candidate_callouts: list[str] = list(raw_spoken)
        for ch_slug in child_to_parent:
            if ch_slug not in candidate_callouts:
                candidate_callouts.append(ch_slug)

        for idx, callout in enumerate(candidate_callouts):
            if not callout or callout in room_by_id or callout in placed_name_keys:
                continue
            target_parent: dict[str, Any] | None = None

            # 1. Explicit containment mapping
            explicit_parent = child_to_parent.get(callout)
            if explicit_parent:
                target_parent = room_by_id.get(explicit_parent) or placed_name_keys.get(explicit_parent)

            # 2. Nearest same-zone placed neighbor in spoken_order
            callout_zone = classify_area_zone(callout, callout.replace("_", " "))
            if target_parent is None and idx < len(raw_spoken):
                for offset in range(1, len(raw_spoken)):
                    for nbr_idx in (idx - offset, idx + offset):
                        if 0 <= nbr_idx < len(raw_spoken):
                            nbr = raw_spoken[nbr_idx]
                            cand = room_by_id.get(nbr) or placed_name_keys.get(nbr)
                            if cand and room_zone_by_id.get(str(cand.get("id", "")).lower()) == callout_zone:
                                target_parent = cand
                                break
                    if target_parent is not None:
                        break

            # 3. Fallback: largest room in the same floor zone (e.g., Great Room for kitchen, Backyard/Patio for pool)
            if target_parent is None:
                same_zone_rooms = layout.get(callout_zone) or []
                if same_zone_rooms:
                    target_parent = max(
                        same_zone_rooms,
                        key=lambda r: float(r.get("width", 0)) * float(r.get("height", 0)),
                    )

            if target_parent is not None:
                _attach_sub_zone(target_parent, callout)

    def _calculate_orthogonal_layout(
        self, zones: dict[str, list[dict[str, Any]]]
    ) -> dict[str, list[dict[str, Any]]]:
        """Compute architectural floorplan coordinates (x, y, width, height) for Ground+Outdoor and Upper floors."""
        layout: dict[str, list[dict[str, Any]]] = {
            "main": [],
            "upper": [],
            "outdoor": [],
        }

        meta_dict = getattr(self, "_metadata", None) if isinstance(getattr(self, "_metadata", None), dict) else {}
        wf_meta = meta_dict.get("walkthrough_features") if isinstance(meta_dict.get("walkthrough_features"), dict) else {}
        has_solved_topology = bool(
            not GROUND_AND_OUTDOOR_BLUEPRINT
            and not UPPER_FLOOR_BLUEPRINT
            and (
                wf_meta.get("directional_connections")
                or meta_dict.get("walkthrough_adjacencies")
                or (meta_dict.get("walkthrough_completed") and len(meta_dict.get("spoken_order") or []) >= 4)
            )
        )

        if has_solved_topology:
            # If only spoken_order exists without explicit walkthrough_adjacencies yet, seed sequential pairs
            solve_meta = dict(meta_dict)
            if not solve_meta.get("walkthrough_adjacencies") and not wf_meta.get("directional_connections"):
                sp = [str(x) for x in (solve_meta.get("spoken_order") or []) if str(x).strip()]
                solve_meta["walkthrough_adjacencies"] = [[sp[i], sp[i + 1]] for i in range(len(sp) - 1) if sp[i] != sp[i + 1]]
            layout, verified_edges = solve_architectural_floorplan(zones, solve_meta)
            if isinstance(getattr(self, "_metadata", None), dict) and verified_edges:
                self._metadata["passage_connections"] = verified_edges
        else:
            used_boxes: list[tuple[int, int, int, int]] = []

            # 1. Ground Floor & Outdoor Plan (Combined into one contiguous architectural floorplan at the top)
            for zone_key in ("outdoor", "main"):
                base_y = 85 if zone_key == "main" else 585
                layout[zone_key] = self._place_zone_rooms(
                    zones.get(zone_key, []),
                    zone_key,
                    GROUND_AND_OUTDOOR_BLUEPRINT,
                    base_y=base_y,
                    y_shift=0,
                    used_boxes=used_boxes,
                )

            # Compute bottom of Ground + Outdoor plan so Upper Level is always drawn separately below
            ground_max_y = 0
            for z_k in ("main", "outdoor"):
                for r in layout[z_k]:
                    ground_max_y = max(ground_max_y, r["y"] + r["height"])

            upper_base_offset = max(805, ground_max_y + 95) if ground_max_y > 0 else 85
            bp_shift_y = upper_base_offset - 805

            # 2. Upper Level Floor Plan (Drawn Separately below Ground + Outdoor Plan)
            layout["upper"] = self._place_zone_rooms(
                zones.get("upper", []),
                "upper",
                UPPER_FLOOR_BLUEPRINT,
                base_y=upper_base_offset,
                y_shift=bp_shift_y,
                used_boxes=used_boxes,
            )

        # 3. Apply custom layout room coordinates from metadata and SVG
        custom_rooms_map = {}
        if hasattr(self, "_metadata") and isinstance(self._metadata, dict):
            c_layout = self._metadata.get("custom_layout", {})
            if isinstance(c_layout, dict) and "rooms" in c_layout:
                for cr in c_layout["rooms"]:
                    if isinstance(cr, dict) and cr.get("id"):
                        custom_rooms_map[cr["id"]] = dict(cr)

        # Apply room bounds from in-memory SVG cache ONLY when matching the room's current floor zone
        room_zone_lookup = {
            r.get("id"): z_k for z_k, r_list in layout.items() for r in r_list if r.get("id")
        }
        cached_svg_bounds = getattr(self, "_cached_svg_room_bounds", None)
        if isinstance(cached_svg_bounds, dict):
            for aid_svg, b_val in cached_svg_bounds.items():
                if not isinstance(b_val, dict):
                    continue
                if b_val.get("zone") and room_zone_lookup.get(aid_svg) and b_val.get("zone") != room_zone_lookup.get(aid_svg):
                    continue
                if aid_svg not in custom_rooms_map:
                    custom_rooms_map[aid_svg] = dict(b_val)
                else:
                    custom_rooms_map[aid_svg]["x"] = b_val["x"]
                    custom_rooms_map[aid_svg]["y"] = b_val["y"]
                    custom_rooms_map[aid_svg]["width"] = b_val["width"]
                    custom_rooms_map[aid_svg]["height"] = b_val["height"]

        for room_list in layout.values():
            for r in room_list:
                rid = r.get("id")
                if rid in custom_rooms_map:
                    cr = custom_rooms_map[rid]
                    if "x" in cr and "y" in cr:
                        r["x"] = cr["x"]
                        r["y"] = cr["y"]
                    if "width" in cr:
                        r["width"] = cr["width"]
                    if "height" in cr:
                        r["height"] = cr["height"]
                    if cr.get("name"):
                        r["name"] = cr["name"]
                    if cr.get("points") and isinstance(cr["points"], str):
                        r["points"] = cr["points"]
                    if isinstance(cr.get("polygon"), list) and len(cr["polygon"]) >= 3:
                        r["polygon"] = [list(pt) for pt in cr["polygon"] if isinstance(pt, (list, tuple)) and len(pt) >= 2]
                    if cr.get("label_x") is not None:
                        r["label_x"] = cr["label_x"]
                    if cr.get("label_y") is not None:
                        r["label_y"] = cr["label_y"]
                    if "sub_zones" in cr and isinstance(cr["sub_zones"], list):
                        r["sub_zones"] = list(cr["sub_zones"])
                        r["_custom_sub_zones"] = True
                    if isinstance(cr.get("features"), dict):
                        r["features"] = dict(cr["features"])

        # Filter out deleted rooms
        deleted_rooms = set()
        if hasattr(self, "_metadata") and isinstance(self._metadata, dict):
            deleted_rooms = set(self._metadata.get("deleted_rooms", []))

        for zone_k in list(layout.keys()):
            layout[zone_k] = [r for r in layout[zone_k] if r.get("id") not in deleted_rooms]

        # Automatically enrich layout from walkthrough analysis, spoken_order, and spatial graph
        self._apply_walkthrough_features(layout)

        # Automatic exterior window placement for rooms that don't have windows defined
        all_placed = [r for r_list in layout.values() for r in r_list]
        for _z_key, r_list in layout.items():
            for r in r_list:
                if not r.get("windows"):
                    detected_wins = detect_exterior_windows(r, all_placed)
                    if detected_wins:
                        r["windows"] = detected_wins

        return layout

    def _calculate_isometric_layout(
        self, layout_by_zone: dict[str, list[dict[str, Any]]]
    ) -> dict[str, list[dict[str, Any]]]:
        """Project 2D orthogonal room layouts into stacked 2.5D isometric spatial coordinates."""
        iso_layout: dict[str, list[dict[str, Any]]] = {
            "main": [],
            "upper": [],
            "outdoor": [],
        }

        origin_x = 650.0
        origin_y = 640.0
        scale = 0.58
        cx = 680.0
        cy = 385.0
        cos30 = 0.866025
        sin30 = 0.500000
        slab_thickness = 12.0

        def project(x: float, y: float, z: float) -> tuple[float, float]:
            dx = (x - cx) * scale
            dy = (y - cy) * scale
            ix = origin_x + (dx - dy) * cos30
            iy = origin_y + (dx + dy) * sin30 - z
            return round(ix, 1), round(iy, 1)

        # 1. Main & Outdoor (z = 0.0, Outdoor z = -6.0)
        for zone_k in ("outdoor", "main"):
            z_elevation = -6.0 if zone_k == "outdoor" else 0.0
            for r in layout_by_zone.get(zone_k, []):
                rx = float(r["x"])
                ry = float(r["y"])
                rw = float(r["width"])
                rh = float(r["height"])

                p1 = project(rx, ry, z_elevation)
                p2 = project(rx + rw, ry, z_elevation)
                p3 = project(rx + rw, ry + rh, z_elevation)
                p4 = project(rx, ry + rh, z_elevation)

                center = project(rx + rw / 2.0, ry + rh / 2.0, z_elevation)

                south_facet = [
                    p4,
                    p3,
                    (p3[0], round(p3[1] + slab_thickness, 1)),
                    (p4[0], round(p4[1] + slab_thickness, 1)),
                ]
                east_facet = [
                    p3,
                    p2,
                    (p2[0], round(p2[1] + slab_thickness, 1)),
                    (p3[0], round(p3[1] + slab_thickness, 1)),
                ]

                iso_r = dict(r)
                iso_r["iso_points"] = [p1, p2, p3, p4]
                iso_r["iso_points_str"] = f"{p1[0]},{p1[1]} {p2[0]},{p2[1]} {p3[0]},{p3[1]} {p4[0]},{p4[1]}"
                iso_r["iso_center"] = center
                iso_r["iso_south_facet"] = " ".join(f"{pt[0]},{pt[1]}" for pt in south_facet)
                iso_r["iso_east_facet"] = " ".join(f"{pt[0]},{pt[1]}" for pt in east_facet)
                iso_r["elevation"] = z_elevation
                iso_layout[zone_k].append(iso_r)

        # 2. Upper Level Floor (Suspended above ground floor at z = 320.0)
        upper_rooms = layout_by_zone.get("upper", [])
        if upper_rooms:
            min_u_y = min(float(r["y"]) for r in upper_rooms)
            y_shift = min_u_y - 85.0
            z_elevation_upper = 320.0

            for r in upper_rooms:
                rx = float(r["x"])
                ry_loc = float(r["y"]) - y_shift
                rw = float(r["width"])
                rh = float(r["height"])

                p1 = project(rx, ry_loc, z_elevation_upper)
                p2 = project(rx + rw, ry_loc, z_elevation_upper)
                p3 = project(rx + rw, ry_loc + rh, z_elevation_upper)
                p4 = project(rx, ry_loc + rh, z_elevation_upper)

                center = project(rx + rw / 2.0, ry_loc + rh / 2.0, z_elevation_upper)

                south_facet = [
                    p4,
                    p3,
                    (p3[0], round(p3[1] + slab_thickness, 1)),
                    (p4[0], round(p4[1] + slab_thickness, 1)),
                ]
                east_facet = [
                    p3,
                    p2,
                    (p2[0], round(p2[1] + slab_thickness, 1)),
                    (p3[0], round(p3[1] + slab_thickness, 1)),
                ]

                iso_r = dict(r)
                iso_r["iso_points"] = [p1, p2, p3, p4]
                iso_r["iso_points_str"] = f"{p1[0]},{p1[1]} {p2[0]},{p2[1]} {p3[0]},{p3[1]} {p4[0]},{p4[1]}"
                iso_r["iso_center"] = center
                iso_r["iso_south_facet"] = " ".join(f"{pt[0]},{pt[1]}" for pt in south_facet)
                iso_r["iso_east_facet"] = " ".join(f"{pt[0]},{pt[1]}" for pt in east_facet)
                iso_r["elevation"] = z_elevation_upper
                iso_layout["upper"].append(iso_r)

        return iso_layout

    def _render_isometric_svg_markup(
        self,
        iso_layout: dict[str, list[dict[str, Any]]],
        accent_color: str,
        outdoor_accent: str,
    ) -> str:
        """Render stacked 2.5D multi-floor architectural isometric view SVG group."""
        parts: list[str] = []

        main_rooms = iso_layout.get("main", [])
        outdoor_rooms = iso_layout.get("outdoor", [])
        upper_rooms = iso_layout.get("upper", [])

        # 1. Multi-Floor Structural Connectors
        parts.append('    <!-- ISO: MULTI-FLOOR STRUCTURAL CONNECTORS & VERTICAL RISERS -->\n')
        parts.append('    <g id="iso-connectors" data-connector="multi-floor">\n')

        origin_x = 650.0
        origin_y = 640.0
        scale = 0.58
        cx = 680.0
        cy = 385.0
        cos30 = 0.866025
        sin30 = 0.500000

        def project(x: float, y: float, z: float) -> tuple[float, float]:
            dx = (x - cx) * scale
            dy = (y - cy) * scale
            ix = origin_x + (dx - dy) * cos30
            iy = origin_y + (dx + dy) * sin30 - z
            return round(ix, 1), round(iy, 1)

        corners = [(180.0, 85.0), (1140.0, 85.0), (180.0, 465.0), (1140.0, 465.0)]
        for cx_pt, cy_pt in corners:
            g_pt = project(cx_pt, cy_pt, 0.0)
            u_pt = project(cx_pt, cy_pt, 320.0)
            parts.append(
                f'      <line x1="{g_pt[0]}" y1="{g_pt[1]}" x2="{u_pt[0]}" y2="{u_pt[1]}" class="iso-structural-pillar" />\n'
            )

        stair_g = project(840.0, 290.0, 0.0)
        stair_u = project(960.0, 160.0, 320.0)
        parts.append(
            '      <!-- Multi-Floor Staircase Connector -->\n'
            f'      <path d="M {stair_g[0]} {stair_g[1]} L {stair_g[0] + 25} {stair_g[1] - 80} '
            f'L {stair_u[0] - 25} {stair_u[1] + 80} L {stair_u[0]} {stair_u[1]}" '
            'class="iso-stairs-step" fill="none" stroke-dasharray="6 3" />\n'
        )
        parts.append('    </g>\n')

        # 2. Ground & Outdoor Slab (z = 0, z = -6)
        if main_rooms or outdoor_rooms:
            parts.append('    <!-- ISO FLOOR: GROUND & OUTDOOR SLAB -->\n')
            parts.append('    <g id="iso-ground" data-floor="ground">\n')
            parts.append('      <text x="65" y="470" class="iso-floor-badge">Ground &amp; Outdoor</text>\n')
            parts.append('      <text x="65" y="492" class="iso-floor-subbadge">Level 1 • Elevation 0.0m</text>\n')

            for r in outdoor_rooms + main_rooms:
                parts.append(self._render_iso_room(r, accent_color, outdoor_accent))
            parts.append('    </g>\n')

        # 3. Upper Level Floor Slab (z = 320)
        if upper_rooms:
            parts.append('    <!-- ISO FLOOR: UPPER LEVEL SLAB -->\n')
            parts.append('    <g id="iso-upper" data-floor="upper">\n')
            parts.append('      <text x="65" y="125" class="iso-floor-badge">Upper Level</text>\n')
            parts.append('      <text x="65" y="147" class="iso-floor-subbadge">Level 2 • Elevation +3.2m</text>\n')

            for r in upper_rooms:
                parts.append(self._render_iso_room(r, accent_color, outdoor_accent))
            parts.append('    </g>\n')

        return "".join(parts)

    def _render_iso_room(
        self,
        room: dict[str, Any],
        accent_color: str,
        outdoor_accent: str,
    ) -> str:
        """Render a single 3D isometric room slab with facets, headers, and device badges."""
        rid = html.escape(str(room.get("id", "room")), quote=True)
        rname = html.escape(str(room.get("name", room.get("id", "room"))))
        rzone = html.escape(str(room.get("zone", "main")), quote=True)
        pts_str = html.escape(str(room.get("iso_points_str", "")), quote=True)
        south_facet = html.escape(str(room.get("iso_south_facet", "")), quote=True)
        east_facet = html.escape(str(room.get("iso_east_facet", "")), quote=True)
        center = room.get("iso_center", (650.0, 500.0))
        entities = room.get("entities", [])
        buckets = classify_area_entities(entities)

        box_classes = ["iso-floor-slab"]
        if room.get("zone") == "outdoor":
            if room.get("is_water"):
                box_classes.append("water-box")
            else:
                box_classes.append("outdoor-box")

        sub_zones = room.get("sub_zones", [])
        subzone_preview = html.escape(str(sub_zones[0]), quote=True) if sub_zones else ""

        room_parts = [
            f'      <g class="room-group iso-room-group" data-area-id="{rid}" data-zone="{rzone}" data-iso-cx="{center[0]}" data-iso-cy="{center[1]}">\n',
        ]
        if south_facet:
            room_parts.append(f'        <polygon points="{south_facet}" class="iso-slab-facet south-facet" />\n')
        if east_facet:
            room_parts.append(f'        <polygon points="{east_facet}" class="iso-slab-facet east-facet" />\n')
        room_parts.extend([
            f'        <polygon points="{pts_str}" class="{" ".join(box_classes)}" />\n',
            f'        <text x="{center[0]}" y="{center[1] - 4}" class="iso-room-header" text-anchor="middle">{rname}</text>\n',
        ])
        if subzone_preview:
            room_parts.append(
                f'        <text x="{center[0]}" y="{center[1] + 11}" class="iso-subzone-pill" text-anchor="middle">{subzone_preview}</text>\n'
            )

        # Entity badges in 3D
        badge_spacing = 22
        active_badges = []
        for domain_key, icon_char in (
            ("lights", "💡"),
            ("media", "📺"),
            ("fans", "🌀"),
            ("vacuums", "🧹"),
            ("covers", "🚪"),
            ("switches", "🔌"),
            ("climates", "🌡️"),
            ("motion", "🚶"),
            ("cameras", "📹"),
            ("locks", "🔒"),
        ):
            domain_entities = buckets.get(domain_key, [])
            if domain_entities:
                active_badges.append((domain_entities[0], icon_char))

        total_b = len(active_badges)
        for idx, (raw_eid, icon_char) in enumerate(active_badges[:4]):
            eid = html.escape(str(raw_eid), quote=True)
            offset_x = (idx - (min(total_b, 4) - 1) / 2.0) * badge_spacing
            bx = round(center[0] + offset_x, 1)
            by = round(center[1] + 25.0, 1)
            room_parts.append(
                f'        <g class="iso-marker-badge" data-entity-id="{eid}" transform="translate({bx}, {by})">\n'
                f'          <circle cx="0" cy="0" r="9" class="badge-circle" />\n'
                f'          <text class="badge-icon">{icon_char}</text>\n'
                f'        </g>\n'
            )

        room_parts.append('      </g>\n')
        return "".join(room_parts)

    def _make_3d_primary_svg(self, svg_content: str) -> str:
        """Create a standalone 3D isometric SVG where 3D is active and 2D is hidden."""
        res = re.sub(
            r'viewBox="0 0 1300 \d+"',
            'viewBox="0 0 1300 1080"',
            svg_content,
            count=1,
        )
        res = re.sub(
            r'height="\d+"',
            'height="1080"',
            res,
            count=1,
        )
        res = res.replace('<g id="view-mode-2d">', '<g id="view-mode-2d" style="display: none;">', 1)
        res = res.replace('<g id="view-mode-3d" style="display: none;">', '<g id="view-mode-3d">', 1)
        return res

    def _get_canvas_width(self, layout_by_zone: dict[str, list[dict[str, Any]]]) -> int:
        """Compute total SVG canvas width required to fit all rooms and any custom canvas_size."""
        max_right = 0
        for rooms in layout_by_zone.values():
            for r in rooms:
                right = float(r.get("x", 0)) + float(r.get("width", 0))
                if right > max_right:
                    max_right = right
        custom_w = 0
        meta = getattr(self, "_metadata", None)
        if isinstance(meta, dict):
            cl = meta.get("custom_layout")
            if isinstance(cl, dict) and isinstance(cl.get("canvas_size"), dict):
                try:
                    custom_w = max(900, min(3200, int(round(float(cl["canvas_size"].get("width") or 0)))))
                except (TypeError, ValueError):
                    custom_w = 0
        return max(1300, int(round(max_right + 65)), custom_w)

    def _get_canvas_height(self, layout_by_zone: dict[str, list[dict[str, Any]]]) -> int:
        """Compute total SVG canvas height required to fit all positioned rooms and any custom canvas_size."""
        max_bottom = 0
        for rooms in layout_by_zone.values():
            for r in rooms:
                bottom = float(r.get("y", 0)) + float(r.get("height", 0))
                if bottom > max_bottom:
                    max_bottom = bottom
        custom_h = 0
        meta = getattr(self, "_metadata", None)
        if isinstance(meta, dict):
            cl = meta.get("custom_layout")
            if isinstance(cl, dict) and isinstance(cl.get("canvas_size"), dict):
                try:
                    custom_h = max(600, min(3200, int(round(float(cl["canvas_size"].get("height") or 0)))))
                except (TypeError, ValueError):
                    custom_h = 0
        return max(880, int(round(max_bottom + 65)), custom_h)

    def _render_svg_markup(
        self,
        layout_by_zone: dict[str, list[dict[str, Any]]],
        entities: list[dict[str, Any]],
        theme: str = "cyberpunk",
        iso_layout_by_zone: dict[str, list[dict[str, Any]]] | None = None,
    ) -> str:
        """Render architectural vector SVG floor plans (Ground+Outdoor combined, Upper Level separate, and 3D Isometric)."""
        accent_color = "#0ea5e9"  # Sky Cyan
        accent_secondary = "#a855f7"  # Lavender Purple
        outdoor_accent = "#10b981"  # Emerald Perimeter
        bg_color = "#070b14"
        card_bg = "#0f172a"
        wall_color = "#38bdf8"
        text_color = "#f8fafc"

        if theme == "blueprint":
            accent_color = "#38bdf8"
            wall_color = "#7dd3fc"
            bg_color = "#0b192c"
            card_bg = "#1e3e62"
        elif theme == "emerald":
            accent_color = "#10b981"
            wall_color = "#34d399"
            bg_color = "#022c22"
            card_bg = "#064e3b"

        entity_by_id = {e["entity_id"]: e for e in entities}
        canvas_width = self._get_canvas_width(layout_by_zone)
        canvas_height = self._get_canvas_height(layout_by_zone)
        plan_frame_w = max(820, canvas_width - 80)

        svg_parts = [
            f'''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {canvas_width} {canvas_height}" data-full-viewbox="0 0 {canvas_width} {canvas_height}" data-iso-viewbox="0 0 1300 1080" width="{canvas_width}" height="{canvas_height}" class="otis-floorplan {theme}">
  <defs>
    <style>
      .otis-floorplan {{
        background: {bg_color};
        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Helvetica, Arial, sans-serif;
        user-select: none;
      }}
      .floor-zone {{
        transition: opacity 0.25s ease, filter 0.25s ease;
      }}
      .plan-frame {{
        fill: rgba(15, 23, 42, 0.38);
        stroke: rgba(56, 189, 248, 0.24);
        stroke-width: 1.5;
        rx: 14px;
        pointer-events: none;
      }}
      .room-box {{
        fill: {card_bg};
        fill-opacity: 0.9;
        stroke: {wall_color};
        stroke-width: 2.5;
        rx: 3px;
        transition: all 0.25s ease;
        cursor: pointer;
        pointer-events: all;
      }}
      .room-box.outdoor-box {{
        fill: rgba(6, 78, 59, 0.28);
        stroke: {outdoor_accent};
        stroke-width: 2;
        stroke-dasharray: 6 3;
      }}
      .room-box.water-box {{
        fill: rgba(14, 165, 233, 0.22);
        stroke: #38bdf8;
        stroke-width: 2.2;
      }}
      .room-box.open-sub-box {{
        fill: rgba(30, 41, 59, 0.55);
        stroke: rgba(56, 189, 248, 0.45);
        stroke-width: 1.5;
        stroke-dasharray: 6 4;
      }}
      .room-box:hover {{
        fill-opacity: 1;
        stroke: {accent_color};
        filter: drop-shadow(0 0 10px {accent_color});
      }}
      .container-shell {{
        fill: none;
        stroke: {accent_color};
        stroke-width: 3.5;
        rx: 4px;
        pointer-events: none;
      }}
      .container-banner {{
        font-size: 10.5px;
        font-weight: 800;
        fill: #38bdf8;
        letter-spacing: 0.9px;
        text-transform: uppercase;
        pointer-events: none;
      }}
      .room-header {{
        font-size: 13px;
        font-weight: 700;
        fill: {text_color};
        letter-spacing: 0.3px;
        pointer-events: none;
      }}
      .subzone-pill {{
        font-size: 10px;
        font-weight: 600;
        fill: #94a3b8;
        pointer-events: none;
      }}
      .zone-title {{
        font-size: 15px;
        font-weight: 800;
        text-transform: uppercase;
        letter-spacing: 1.5px;
        fill: {accent_color};
      }}
      .zone-subtitle {{
        font-size: 11px;
        font-weight: 600;
        fill: #94a3b8;
        letter-spacing: 0.6px;
      }}
      .entity-badge, .iso-marker-badge {{
        display: inline;
        cursor: pointer;
        transition: transform 0.2s ease;
      }}
      .entity-badge:hover, .iso-marker-badge:hover {{
        transform: scale(1.2);
      }}
      .badge-circle {{ fill: rgba(15, 23, 42, 0.92); stroke: {accent_color}; stroke-width: 1.5; }}
      .badge-icon {{ fill: {text_color}; font-size: 10px; text-anchor: middle; dominant-baseline: middle; }}
      .door-cut, .door-leaf, .door-swing, .door-garage, .door-sliding, .window-cut, .window-sill, .window-pane, .window-cap {{
        pointer-events: none;
      }}
      .room-feature, .room-feature * {{
        pointer-events: all;
      }}
      .door-cut {{ stroke: {accent_secondary}; stroke-width: 4; stroke-linecap: round; }}
      .door-leaf {{ stroke: {accent_color}; stroke-width: 2.2; stroke-linecap: round; }}
      .door-swing {{ stroke: {accent_color}; stroke-width: 1.2; stroke-dasharray: 3 3; fill: none; opacity: 0.80; }}
      .door-garage {{ stroke: #94a3b8; stroke-width: 2.5; stroke-dasharray: 4 2; opacity: 0.85; }}
      .door-sliding {{ stroke: {accent_secondary}; stroke-width: 2.0; stroke-linecap: round; }}
      .window-cut {{ stroke: {bg_color}; stroke-width: 4; stroke-linecap: square; }}
      .window-sill {{ stroke: #64748b; stroke-width: 3.5; stroke-linecap: square; }}
      .window-pane {{ stroke: #38bdf8; stroke-width: 1.4; opacity: 0.90; }}
      .window-cap {{ stroke: #64748b; stroke-width: 2; }}
      .stairs-step {{ stroke: #38bdf8; stroke-width: 1.2; opacity: 0.65; }}
      /* 3D Isometric Styles */
      .iso-room-group {{
        cursor: pointer;
        transition: transform 0.25s ease, filter 0.25s ease;
      }}
      .iso-room-group:hover .iso-floor-slab {{
        fill-opacity: 1;
        stroke: {accent_color};
        filter: drop-shadow(0 0 12px {accent_color});
      }}
      .iso-floor-slab {{
        fill: {card_bg};
        fill-opacity: 0.88;
        stroke: {wall_color};
        stroke-width: 2.0;
        transition: all 0.25s ease;
      }}
      .iso-floor-slab.outdoor-box {{
        fill: rgba(6, 78, 59, 0.32);
        stroke: {outdoor_accent};
        stroke-width: 1.8;
        stroke-dasharray: 6 3;
      }}
      .iso-floor-slab.water-box {{
        fill: rgba(14, 165, 233, 0.28);
        stroke: #38bdf8;
        stroke-width: 2.0;
      }}
      .iso-slab-facet {{
        transition: all 0.25s ease;
      }}
      .iso-slab-facet.south-facet {{
        fill: rgba(15, 23, 42, 0.95);
        stroke: rgba(56, 189, 248, 0.45);
        stroke-width: 1.2;
      }}
      .iso-slab-facet.east-facet {{
        fill: rgba(30, 41, 59, 0.85);
        stroke: rgba(56, 189, 248, 0.35);
        stroke-width: 1.2;
      }}
      .iso-room-header {{
        font-size: 12px;
        font-weight: 700;
        fill: {text_color};
        letter-spacing: 0.4px;
        pointer-events: none;
      }}
      .iso-subzone-pill {{
        font-size: 9px;
        font-weight: 600;
        fill: #94a3b8;
        letter-spacing: 0.2px;
        pointer-events: none;
      }}
      .iso-structural-pillar {{
        stroke: rgba(56, 189, 248, 0.40);
        stroke-width: 1.5;
        stroke-dasharray: 4 4;
      }}
      .iso-floor-badge {{
        font-size: 13px;
        font-weight: 800;
        letter-spacing: 1.2px;
        text-transform: uppercase;
        fill: {accent_color};
      }}
      .iso-floor-subbadge {{
        font-size: 10px;
        font-weight: 600;
        fill: #94a3b8;
        letter-spacing: 0.4px;
      }}
      .iso-stairs-step {{
        stroke: #38bdf8;
        stroke-width: 2.0;
        fill: rgba(56, 189, 248, 0.25);
      }}
    </style>
  </defs>

  <!-- Architectural Blueprint Grid Texture -->
  <g opacity="0.10" style="pointer-events: none;">
    <pattern id="grid" width="30" height="30" patternUnits="userSpaceOnUse">
      <path d="M 30 0 L 0 0 0 30" fill="none" stroke="{accent_color}" stroke-width="0.8" />
    </pattern>
    <rect width="{canvas_width}" height="{canvas_height}" fill="url(#grid)" style="pointer-events: none;" />
  </g>
'''
        ]

        main_rooms = layout_by_zone.get("main", [])
        outdoor_rooms = layout_by_zone.get("outdoor", [])
        upper_rooms = layout_by_zone.get("upper", [])

        c_layout_render = (
            self._metadata.get("custom_layout", {})
            if isinstance(getattr(self, "_metadata", None), dict)
            else {}
        )
        if not isinstance(c_layout_render, dict):
            c_layout_render = {}
        custom_feats_all = [
            cf
            for cf in (c_layout_render.get("custom_features") or [])
            if isinstance(cf, dict) and cf.get("id") and not (cf.get("delete") or cf.get("deleted"))
        ]
        suppressed_openings: list[str] = list(
            dict.fromkeys(
                [
                    str(x)
                    for x in (c_layout_render.get("deleted_openings") or [])
                    if isinstance(x, str) and x.startswith(("op_door_", "op_win_"))
                ]
                + [
                    str(cf["id"])
                    for cf in custom_feats_all
                    if str(cf.get("id") or "").startswith(("op_door_", "op_win_"))
                ]
            )
        )

        def _filter_openings_block(openings_markup: str) -> str:
            if not openings_markup or not suppressed_openings:
                return openings_markup
            filtered = openings_markup
            for oid in suppressed_openings:
                filtered = self._remove_bare_opening_from_svg(filtered, oid)
            return filtered

        # Wrap 2D orthogonal views
        svg_parts.append('  <!-- 2D ORTHOGONAL BLUEPRINT VIEW -->\n')
        svg_parts.append('  <g id="view-mode-2d">\n')

        ground_cfs = [
            cf
            for cf in custom_feats_all
            if str(cf.get("zone") or "main").lower() != "upper"
        ]
        upper_cfs = [
            cf
            for cf in custom_feats_all
            if str(cf.get("zone") or "main").lower() == "upper"
        ]

        custom_cs_render = (
            c_layout_render.get("canvas_size")
            if isinstance(c_layout_render.get("canvas_size"), dict)
            else {}
        )
        custom_canvas_h: float | None = None
        if custom_cs_render.get("height") is not None:
            try:
                custom_canvas_h = float(max(600, min(3200, int(round(float(custom_cs_render["height"]))))))
            except (TypeError, ValueError):
                custom_canvas_h = None

        has_ground_plan = bool(main_rooms or outdoor_rooms or ground_cfs)
        has_upper_plan = bool(upper_rooms or upper_cfs)

        # Precompute natural frame bounds for ground & upper plans so custom canvas_size.height scales both proportionally
        frame_y = 33.0
        frame_h = 600.0
        if has_ground_plan:
            all_ground = main_rooms + outdoor_rooms
            g_min_candidates = [r["y"] for r in all_ground] + [
                float(cf.get("y", 85.0)) for cf in ground_cfs
            ]
            g_max_candidates = [r["y"] + r["height"] for r in all_ground] + [
                float(cf.get("y", 85.0)) + float(cf.get("height", 56.0)) for cf in ground_cfs
            ]
            min_y = min(g_min_candidates) if g_min_candidates else 85.0
            max_y = max(g_max_candidates) if g_max_candidates else 600.0
            frame_y = max(20.0, min_y - 52.0)
            frame_h = (max_y - frame_y) + 24.0

        u_frame_y = 753.0
        u_frame_h = 400.0
        if has_upper_plan:
            u_min_candidates = [r["y"] for r in upper_rooms] + [
                float(cf.get("y", 805.0)) for cf in upper_cfs
            ]
            u_max_candidates = [
                max(
                    r["y"] + r["height"],
                    (r["upper_porch_box"]["y"] + r["upper_porch_box"]["height"])
                    if isinstance(r.get("upper_porch_box"), dict)
                    else 0,
                )
                for r in upper_rooms
            ] + [
                float(cf.get("y", 805.0)) + float(cf.get("height", 56.0)) for cf in upper_cfs
            ]
            min_u_y = min(u_min_candidates) if u_min_candidates else 805.0
            max_u_y = max(u_max_candidates) if u_max_candidates else 1100.0
            u_frame_y = max(20.0, min_u_y - 52.0)
            u_frame_h = (max_u_y - u_frame_y) + 24.0

        if custom_canvas_h is not None:
            if has_ground_plan and has_upper_plan:
                natural_total = frame_h + u_frame_h
                target_total = max(520.0, custom_canvas_h - 120.0)
                if target_total > natural_total:
                    scale_c = target_total / max(1.0, natural_total)
                    max_ground_fh = max(frame_h, u_frame_y - frame_y - 24.0)
                    frame_h = round(min(max_ground_fh, max(frame_h, frame_h * scale_c)), 1)
                    u_frame_h = round(max(u_frame_h, custom_canvas_h - u_frame_y - 24.0), 1)
            elif has_ground_plan:
                frame_h = round(max(frame_h, custom_canvas_h - frame_y - 24.0), 1)
            elif has_upper_plan:
                u_frame_h = round(max(u_frame_h, custom_canvas_h - u_frame_y - 24.0), 1)

        # PLAN 1: GROUND FLOOR & OUTDOOR PERIMETER (Combined Architectural Plan)
        if has_ground_plan:
            g_vb_y = max(0, frame_y - 16)
            g_vb_h = frame_h + 32

            svg_parts.append('  <!-- PLAN 1: GROUND FLOOR & OUTDOOR PERIMETER -->\n')
            svg_parts.append(f'  <g id="plan-ground" data-plan="ground" data-viewbox="0 {g_vb_y} {canvas_width} {g_vb_h}">\n')
            svg_parts.append(f'    <rect x="40" y="{frame_y}" width="{plan_frame_w}" height="{frame_h}" class="plan-frame" />\n')

            if main_rooms:
                svg_parts.append('    <!-- ZONE: MAIN FLOOR -->\n')
                svg_parts.append('    <g class="floor-zone" data-zone="main">\n')
                svg_parts.append(
                    f'      <text x="65" y="{frame_y + 28}" class="zone-title">Ground / Main Floor</text>\n'
                )
                svg_parts.append(
                    f'      <text x="275" y="{frame_y + 28}" class="zone-subtitle">'
                    '• Architectural Plan with Great Room (Living, Kitchen &amp; Nook) &amp; Outdoor Perimeter</text>\n'
                )
                for r in main_rooms:
                    svg_parts.append(self._render_room_svg(r, entity_by_id, accent_color))
                svg_parts.append('    </g>\n')

            if outdoor_rooms:
                svg_parts.append('    <!-- ZONE: OUTDOOR PERIMETER -->\n')
                svg_parts.append('    <g class="floor-zone" data-zone="outdoor">\n')
                svg_parts.append(
                    f'      <text x="980" y="{frame_y + 28}" class="zone-title" style="fill: {outdoor_accent}; font-size: 13px;">'
                    'Outdoor &amp; Perimeter</text>\n'
                )
                for r in outdoor_rooms:
                    svg_parts.append(self._render_room_svg(r, entity_by_id, accent_color))
                svg_parts.append('    </g>\n')
            # Pass 2: Render all doors & windows on top of room walls, tagged by zone so 'Outdoor Only' dims indoor doors too!
            if main_rooms:
                svg_parts.append('    <g class="openings-overlay floor-zone" data-zone="main">\n')
                main_openings = "".join(self._render_room_openings_svg(r) for r in main_rooms)
                svg_parts.append(_filter_openings_block(main_openings))
                svg_parts.append('    </g>\n')
            if outdoor_rooms:
                svg_parts.append('    <g class="openings-overlay floor-zone" data-zone="outdoor">\n')
                outdoor_openings = "".join(self._render_room_openings_svg(r) for r in outdoor_rooms)
                svg_parts.append(_filter_openings_block(outdoor_openings))
                svg_parts.append('    </g>\n')
            if ground_cfs:
                svg_parts.append('    <g class="room-features-overlay">\n')
                for cf in ground_cfs:
                    svg_parts.append(self._render_custom_feature_svg(cf))
                svg_parts.append('    </g>\n')
            svg_parts.append('  </g>\n')

        # PLAN 2: UPPER LEVEL FLOOR PLAN (Drawn Separately)
        if has_upper_plan:
            upper_shift_y = 0.0
            if has_ground_plan:
                ground_bottom = frame_y + frame_h
                if u_frame_y < ground_bottom + 24.0:
                    upper_shift_y = round((ground_bottom + 24.0) - u_frame_y, 1)
            u_vb_y = max(0, u_frame_y - 16) + upper_shift_y
            u_vb_h = u_frame_h + 32
            upper_tr = f' transform="translate(0, {upper_shift_y})"' if upper_shift_y > 0 else ""
            if upper_shift_y > 0:
                needed_h = int(round(u_frame_y + upper_shift_y + u_frame_h + 24.0))
                if needed_h > canvas_height:
                    canvas_height = needed_h
                    svg_parts[0] = re.sub(
                        r'viewBox="0 0 \d+ \d+"',
                        f'viewBox="0 0 {canvas_width} {canvas_height}"',
                        svg_parts[0],
                        count=1,
                    )
                    svg_parts[0] = re.sub(
                        r'data-full-viewbox="0 0 \d+ \d+"',
                        f'data-full-viewbox="0 0 {canvas_width} {canvas_height}"',
                        svg_parts[0],
                        count=1,
                    )
                    svg_parts[0] = re.sub(
                        r'\sheight="\d+"',
                        f' height="{canvas_height}"',
                        svg_parts[0],
                        count=1,
                    )
                    svg_parts[0] = re.sub(
                        r'<rect width="\d+" height="\d+" fill="url\(#grid\)"',
                        f'<rect width="{canvas_width}" height="{canvas_height}" fill="url(#grid)"',
                        svg_parts[0],
                        count=1,
                    )

            svg_parts.append('  <!-- PLAN 2: UPPER LEVEL -->\n')
            svg_parts.append('  <!-- ZONE: UPPER LEVEL -->\n')
            svg_parts.append(
                f'  <g id="plan-upper" data-plan="upper" data-viewbox="0 {u_vb_y} {canvas_width} {u_vb_h}" class="floor-zone" data-zone="upper"{upper_tr}>\n'
            )
            svg_parts.append(f'    <rect x="40" y="{u_frame_y}" width="{plan_frame_w}" height="{u_frame_h}" class="plan-frame" />\n')
            svg_parts.append(
                f'    <text x="65" y="{u_frame_y + 28}" class="zone-title">Upper Level &amp; Suites</text>\n'
            )
            svg_parts.append(
                f'    <text x="295" y="{u_frame_y + 28}" class="zone-subtitle">'
                '• Separate Second-Floor Architectural Plan (Stair Landing, Upper Hallway, Suites &amp; Theater)</text>\n'
            )
            for r in upper_rooms:
                svg_parts.append(self._render_room_svg(r, entity_by_id, accent_color))
            # Pass 2: Render all Upper Level doors & windows on top of all room walls (fixes Gym -> Hallway door cut!)
            svg_parts.append('    <g class="openings-overlay">\n')
            upper_openings = "".join(self._render_room_openings_svg(r) for r in upper_rooms)
            svg_parts.append(_filter_openings_block(upper_openings))
            svg_parts.append('    </g>\n')
            if upper_cfs:
                svg_parts.append('    <g class="room-features-overlay">\n')
                for cf in upper_cfs:
                    svg_parts.append(self._render_custom_feature_svg(cf))
                svg_parts.append('    </g>\n')
            svg_parts.append('  </g>\n')

        svg_parts.append('  </g>  <!-- /view-mode-2d -->\n\n')

        # 3D MULTI-FLOOR ISOMETRIC VIEW
        if iso_layout_by_zone:
            svg_parts.append('  <!-- 3D MULTI-FLOOR ISOMETRIC VIEW -->\n')
            svg_parts.append('  <g id="view-mode-3d" style="display: none;">\n')
            svg_parts.append(
                self._render_isometric_svg_markup(
                    iso_layout_by_zone, accent_color, outdoor_accent
                )
            )
            svg_parts.append('  </g>  <!-- /view-mode-3d -->\n')

        svg_parts.append('</svg>\n')
        return "".join(svg_parts)

    def _render_stairs_svg_inner(
        self, fx: float, fy: float, fw: float, fh: float, rotation: int = 0
    ) -> str:
        """Render the rect + tread lines for a rotatable, resizable staircase."""
        rot = int(round(float(rotation or 0) / 90.0) * 90) % 360
        w = round(max(24.0, float(fw)), 1)
        h = round(max(20.0, float(fh)), 1)
        lines = [
            f'      <rect x="{fx}" y="{fy}" width="{w}" height="{h}" fill="rgba(56, 189, 248, 0.12)" stroke="#38bdf8" stroke-width="1.1" rx="2" class="stairs-step" />\n',
        ]
        if rot % 180 == 90:
            count = max(3, min(24, int(h // 9)))
            step = h / (count + 1)
            for step_i in range(1, count + 1):
                ly = round(fy + step_i * step, 1)
                lines.append(
                    f'      <line x1="{fx}" y1="{ly}" x2="{round(fx + w, 1)}" y2="{ly}" class="stairs-step" />\n'
                )
        else:
            count = max(3, min(24, int(w // 9)))
            step = w / (count + 1)
            for step_i in range(1, count + 1):
                lx = round(fx + step_i * step, 1)
                lines.append(
                    f'      <line x1="{lx}" y1="{fy}" x2="{lx}" y2="{round(fy + h, 1)}" class="stairs-step" />\n'
                )
        return "".join(lines)

    def _remove_bare_opening_from_svg(self, svg_content: str, fid: str) -> str:
        """Remove a bare (unwrapped) door or window cluster from .openings-overlay by geometry ID."""
        m = re.match(r"^op_(door|win)_(-?\d+)_(-?\d+)_(-?\d+)_(-?\d+)$", fid)
        if not m:
            return svg_content
        kind, tx1, ty1, tx2, ty2 = m.group(1), int(m.group(2)), int(m.group(3)), int(m.group(4)), int(m.group(5))
        cut_cls = "door-cut" if kind == "door" else "window-cut"
        follow_classes = (
            {"door-leaf", "door-swing", "door-sliding", "door-garage", "garage-door"}
            if kind == "door"
            else {"window-sill", "window-pane", "window-cap"}
        )
        lines = svg_content.splitlines(keepends=True)
        out: list[str] = []
        i = 0
        removed = False
        while i < len(lines):
            line = lines[i]
            if not removed and f'class="{cut_cls}"' in line and "<line" in line:
                xm1 = re.search(r'\bx1="([^"]+)"', line)
                ym1 = re.search(r'\by1="([^"]+)"', line)
                xm2 = re.search(r'\bx2="([^"]+)"', line)
                ym2 = re.search(r'\by2="([^"]+)"', line)
                if xm1 and ym1 and xm2 and ym2:
                    try:
                        x1, y1, x2, y2 = float(xm1.group(1)), float(ym1.group(1)), float(xm2.group(1)), float(ym2.group(1))
                        if (
                            abs(x1 - tx1) <= 1.5
                            and abs(y1 - ty1) <= 1.5
                            and abs(x2 - tx2) <= 1.5
                            and abs(y2 - ty2) <= 1.5
                        ):
                            removed = True
                            i += 1
                            while i < len(lines):
                                nxt = lines[i]
                                cm = re.search(r'class="([^"]+)"', nxt)
                                if cm and any(c in follow_classes for c in cm.group(1).split()):
                                    i += 1
                                else:
                                    break
                            continue
                    except ValueError:
                        pass
            out.append(line)
            i += 1
        return "".join(out)

    def _render_custom_feature_svg(self, feat: dict[str, Any]) -> str:
        """Render an independent draggable stairs, door, window, or labeled box SVG group."""
        fid = html.escape(str(feat.get("id") or "custom"), quote=True)
        ftype = str(feat.get("type") or "box").lower()
        zone = html.escape(str(feat.get("zone") or "main").lower(), quote=True)
        fx = round(float(feat.get("x", 400.0)), 1)
        fy = round(float(feat.get("y", 250.0)), 1)
        if ftype in ("door", "window"):
            is_win = ftype == "window"
            length = round(max(20.0, min(180.0, float(feat.get("width", 48.0 if is_win else 34.0)))), 1)
            rot = int(round(float(feat.get("rotation", 0)) / 90.0) * 90) % 360
            fh = 12.0 if is_win else length
            parts = [
                f'    <g class="room-feature custom-feature opening-feature" data-custom-id="{fid}" data-feature="{ftype}" data-zone="{zone}" data-x="{fx}" data-y="{fy}" data-width="{length}" data-height="{fh}" data-rotation="{rot}">\n'
            ]
            if is_win:
                if rot % 180 == 90:
                    parts.append(f'      <rect class="opening-hitbox" x="{round(fx - 8, 1)}" y="{round(fy - 4, 1)}" width="16" height="{round(length + 8, 1)}" fill="transparent" stroke="none" />\n')
                    parts.append(f'      <line x1="{fx}" y1="{fy}" x2="{fx}" y2="{round(fy + length, 1)}" class="window-cut" />\n')
                    parts.append(f'      <line x1="{round(fx + 2, 1)}" y1="{fy}" x2="{round(fx + 2, 1)}" y2="{round(fy + length, 1)}" class="window-sill" />\n')
                    parts.append(f'      <line x1="{round(fx - 1, 1)}" y1="{fy}" x2="{round(fx - 1, 1)}" y2="{round(fy + length, 1)}" class="window-pane" />\n')
                    parts.append(f'      <line x1="{round(fx + 1, 1)}" y1="{fy}" x2="{round(fx + 1, 1)}" y2="{round(fy + length, 1)}" class="window-pane" />\n')
                    parts.append(f'      <line x1="{round(fx - 3, 1)}" y1="{fy}" x2="{round(fx + 3, 1)}" y2="{fy}" class="window-cap" />\n')
                    parts.append(f'      <line x1="{round(fx - 3, 1)}" y1="{round(fy + length, 1)}" x2="{round(fx + 3, 1)}" y2="{round(fy + length, 1)}" class="window-cap" />\n')
                else:
                    parts.append(f'      <rect class="opening-hitbox" x="{round(fx - 4, 1)}" y="{round(fy - 8, 1)}" width="{round(length + 8, 1)}" height="16" fill="transparent" stroke="none" />\n')
                    parts.append(f'      <line x1="{fx}" y1="{fy}" x2="{round(fx + length, 1)}" y2="{fy}" class="window-cut" />\n')
                    parts.append(f'      <line x1="{fx}" y1="{round(fy + 2, 1)}" x2="{round(fx + length, 1)}" y2="{round(fy + 2, 1)}" class="window-sill" />\n')
                    parts.append(f'      <line x1="{fx}" y1="{round(fy - 1, 1)}" x2="{round(fx + length, 1)}" y2="{round(fy - 1, 1)}" class="window-pane" />\n')
                    parts.append(f'      <line x1="{fx}" y1="{round(fy + 1, 1)}" x2="{round(fx + length, 1)}" y2="{round(fy + 1, 1)}" class="window-pane" />\n')
                    parts.append(f'      <line x1="{fx}" y1="{round(fy - 3, 1)}" x2="{fx}" y2="{round(fy + 3, 1)}" class="window-cap" />\n')
                    parts.append(f'      <line x1="{round(fx + length, 1)}" y1="{round(fy - 3, 1)}" x2="{round(fx + length, 1)}" y2="{round(fy + 3, 1)}" class="window-cap" />\n')
            else:
                if rot == 90:
                    parts.append(f'      <rect class="opening-hitbox" x="{round(fx - 4, 1)}" y="{round(fy - 4, 1)}" width="{round(length + 10, 1)}" height="{round(length + 8, 1)}" fill="transparent" stroke="none" />\n')
                    parts.append(f'      <line x1="{fx}" y1="{fy}" x2="{fx}" y2="{round(fy + length, 1)}" class="door-cut" />\n')
                    parts.append(f'      <line x1="{fx}" y1="{fy}" x2="{round(fx + length, 1)}" y2="{fy}" class="door-leaf" />\n')
                    parts.append(f'      <path d="M {fx} {round(fy + length, 1)} A {length} {length} 0 0 0 {round(fx + length, 1)} {fy}" class="door-swing" />\n')
                elif rot == 180:
                    parts.append(f'      <rect class="opening-hitbox" x="{round(fx - 4, 1)}" y="{round(fy - 6, 1)}" width="{round(length + 8, 1)}" height="{round(length + 10, 1)}" fill="transparent" stroke="none" />\n')
                    parts.append(f'      <line x1="{fx}" y1="{fy}" x2="{round(fx + length, 1)}" y2="{fy}" class="door-cut" />\n')
                    parts.append(f'      <line x1="{fx}" y1="{fy}" x2="{fx}" y2="{round(fy + length, 1)}" class="door-leaf" />\n')
                    parts.append(f'      <path d="M {round(fx + length, 1)} {fy} A {length} {length} 0 0 1 {fx} {round(fy + length, 1)}" class="door-swing" />\n')
                elif rot == 270:
                    parts.append(f'      <rect class="opening-hitbox" x="{round(fx - length - 6, 1)}" y="{round(fy - 4, 1)}" width="{round(length + 10, 1)}" height="{round(length + 8, 1)}" fill="transparent" stroke="none" />\n')
                    parts.append(f'      <line x1="{fx}" y1="{fy}" x2="{fx}" y2="{round(fy + length, 1)}" class="door-cut" />\n')
                    parts.append(f'      <line x1="{fx}" y1="{fy}" x2="{round(fx - length, 1)}" y2="{fy}" class="door-leaf" />\n')
                    parts.append(f'      <path d="M {fx} {round(fy + length, 1)} A {length} {length} 0 0 1 {round(fx - length, 1)} {fy}" class="door-swing" />\n')
                else:
                    parts.append(f'      <rect class="opening-hitbox" x="{round(fx - 4, 1)}" y="{round(fy - length - 4, 1)}" width="{round(length + 8, 1)}" height="{round(length + 10, 1)}" fill="transparent" stroke="none" />\n')
                    parts.append(f'      <line x1="{fx}" y1="{fy}" x2="{round(fx + length, 1)}" y2="{fy}" class="door-cut" />\n')
                    parts.append(f'      <line x1="{fx}" y1="{fy}" x2="{fx}" y2="{round(fy - length, 1)}" class="door-leaf" />\n')
                    parts.append(f'      <path d="M {round(fx + length, 1)} {fy} A {length} {length} 0 0 0 {fx} {round(fy - length, 1)}" class="door-swing" />\n')
            parts.append("    </g>\n")
            return "".join(parts)
        if ftype == "stairs":
            sw = round(max(24.0, float(feat.get("width", 44.0))), 1)
            sh = round(max(20.0, float(feat.get("height", 28.0))), 1)
            rot = int(round(float(feat.get("rotation", 0)) / 90.0) * 90) % 360
            body = self._render_stairs_svg_inner(fx, fy, sw, sh, rot)
            return (
                f'    <g class="room-feature custom-feature" data-custom-id="{fid}" data-feature="stairs" data-zone="{zone}" data-x="{fx}" data-y="{fy}" data-width="{sw}" data-height="{sh}" data-rotation="{rot}">\n'
                f'{body}'
                f'    </g>\n'
            )
        fw = round(max(60.0, float(feat.get("width", 150.0))), 1)
        fh = round(max(24.0, float(feat.get("height", 56.0))), 1)
        label = html.escape(str(feat.get("label") or "CUSTOM ZONE").upper())
        label_attr = html.escape(str(feat.get("label") or "CUSTOM ZONE"), quote=True)
        raw_color = str(feat.get("color") or "#22d3ee").strip()
        if not re.match(r"^#[0-9a-fA-F]{3,8}$", raw_color):
            raw_color = "#22d3ee"
        border_style = str(feat.get("border_style") or "dashed").lower()
        dash_attr = ' stroke-dasharray="4 2"' if border_style == "dashed" else (' stroke-dasharray="1.5 2.5"' if border_style == "dotted" else "")
        pts_raw = feat.get("points")
        if not pts_raw and isinstance(feat.get("polygon"), list) and len(feat["polygon"]) >= 3:
            pts_pairs = [
                f"{round(float(pt[0]), 1)},{round(float(pt[1]), 1)}"
                for pt in feat["polygon"]
                if isinstance(pt, (list, tuple)) and len(pt) >= 2
            ]
            if len(pts_pairs) >= 3:
                pts_raw = " ".join(pts_pairs)
        lx = round(float(feat["label_x"]), 1) if feat.get("label_x") is not None else round(fx + fw / 2.0, 1)
        ly = round(float(feat["label_y"]), 1) if feat.get("label_y") is not None else round(fy + fh / 2.0 + 4.0, 1)
        if pts_raw:
            pts_esc = html.escape(str(pts_raw), quote=True)
            shape_el = f'      <polygon points="{pts_esc}" x="{fx}" y="{fy}" width="{fw}" height="{fh}" fill="{raw_color}" fill-opacity="0.16" stroke="{raw_color}" stroke-width="1.4"{dash_attr} />\n'
        else:
            shape_el = f'      <rect x="{fx}" y="{fy}" width="{fw}" height="{fh}" rx="6" fill="{raw_color}" fill-opacity="0.16" stroke="{raw_color}" stroke-width="1.4"{dash_attr} />\n'
        return (
            f'    <g class="room-feature custom-feature" data-custom-id="{fid}" data-feature="box" data-zone="{zone}" data-x="{fx}" data-y="{fy}" data-width="{fw}" data-height="{fh}" data-label="{label_attr}" data-color="{raw_color}" data-border-style="{html.escape(border_style, quote=True)}">\n'
            f'{shape_el}'
            f'      <text x="{lx}" y="{ly}" text-anchor="middle" fill="{raw_color}" font-size="9" font-weight="700" letter-spacing="1.2">{label}</text>\n'
            f'    </g>\n'
        )

    def _render_room_svg(
        self, room: dict[str, Any], entity_by_id: dict[str, Any], accent_color: str
    ) -> str:
        """Render an architectural room polygon/footprint with sub-zones, doors, stairs, and entity badges."""
        x = room["x"]
        y = room["y"]
        w = room["width"]
        h = room["height"]
        rid = room["id"]
        rname = room["name"]
        rzone = room.get("zone", "main")
        entities = room.get("entities", [])

        buckets = classify_area_entities(entities)

        box_classes = ["room-box"]
        if rzone == "outdoor":
            if room.get("is_water"):
                box_classes.append("water-box")
            else:
                box_classes.append("outdoor-box")
        elif room.get("parent_container") or room.get("open_right") or room.get("open_left"):
            box_classes.append("open-sub-box")

        rid_esc = html.escape(str(rid), quote=True)
        rzone_esc = html.escape(str(rzone), quote=True)
        parts = [
            f'  <g class="room room-group" id="area-{rid_esc}" data-area-id="{rid_esc}" data-zone="{rzone_esc}">\n',
        ]
        raw_points_str = room.get("points")
        poly_pts = room.get("polygon")
        if isinstance(raw_points_str, str) and len(raw_points_str.strip().split()) >= 3:
            pts_esc = html.escape(raw_points_str.strip(), quote=True)
            parts.append(
                f'    <polygon points="{pts_esc}" x="{x}" y="{y}" width="{w}" height="{h}" class="{" ".join(box_classes)}" />\n'
            )
        elif isinstance(poly_pts, list) and len(poly_pts) >= 3:
            pts_str = " ".join(f"{round(float(p[0]), 1)},{round(float(p[1]), 1)}" for p in poly_pts)
            parts.append(
                f'    <polygon points="{pts_str}" x="{x}" y="{y}" width="{w}" height="{h}" class="{" ".join(box_classes)}" />\n'
            )
        else:
            parts.append(f'    <rect x="{x}" y="{y}" width="{w}" height="{h}" class="{" ".join(box_classes)}" />\n')

        # If this room is the anchor of a unified multi-zone container (e.g., Great Room or Master Suite),
        # draw the outer unified architectural shell and container banner
        if room.get("container_bounds"):
            cx, cy, cw, ch = room["container_bounds"]
            parts.append(
                f'    <rect x="{cx}" y="{cy}" width="{cw}" height="{ch}" class="container-shell" />\n'
            )
            if room.get("container_title"):
                parts.append(
                    f'    <text x="{cx + 14}" y="{cy + 16}" class="container-banner">{html.escape(str(room["container_title"]))}</text>\n'
                )

        header_x = round(float(room["label_x"]), 1) if room.get("label_x") is not None else (x + 14)
        header_y = (
            round(float(room["label_y"]), 1)
            if room.get("label_y") is not None
            else (y + 34 if (room.get("container_bounds") or room.get("parent_container")) else y + 22)
        )
        parts.append(f'    <text x="{header_x}" y="{header_y}" class="room-header">{html.escape(str(rname))}</text>\n')

        # Bullet-point subzone text is intentionally omitted; structural sub-spaces are rendered visually below!
        room_features = room.get("features") if isinstance(room.get("features"), dict) else {}

        # Render staircase steps if room contains inline stairs (when no dedicated stairwell bay represents them)
        st_pos = room_features.get("stairs") if isinstance(room_features.get("stairs"), dict) else {}
        if (
            (room.get("has_stairs_up") or room.get("has_stairs_down"))
            and not room.get("suppress_internal_stairs")
            and not (st_pos.get("delete") or st_pos.get("deleted"))
        ):
            sx = round(float(st_pos["x"]), 1) if "x" in st_pos else round(float(x + w - 58), 1)
            sy = round(float(st_pos["y"]), 1) if "y" in st_pos else round(float(y + h - 42), 1)
            sw = round(max(24.0, float(st_pos["width"])), 1) if st_pos.get("width") is not None else 44.0
            sh = round(max(20.0, float(st_pos["height"])), 1) if st_pos.get("height") is not None else 28.0
            srot = int(round(float(st_pos.get("rotation", 0)) / 90.0) * 90) % 360
            parts.append(
                f'    <g class="room-feature" data-feature="stairs" data-x="{sx}" data-y="{sy}" data-width="{sw}" data-height="{sh}" data-rotation="{srot}">\n'
            )
            parts.append(self._render_stairs_svg_inner(sx, sy, sw, sh, srot))
            parts.append("    </g>\n")

        # Render Attached Unautomated Architectural Sub-Rooms (e.g., Guest Bath & Walk-In Closet entered from Guest Room)
        for sr_idx, sr in enumerate(room.get("attached_subrooms") or []):
            if not isinstance(sr, dict):
                continue
            sr_override = (
                room_features.get(f"subroom:{sr_idx}")
                if isinstance(room_features.get(f"subroom:{sr_idx}"), dict)
                else (room_features.get("subroom") if sr_idx == 0 and isinstance(room_features.get("subroom"), dict) else {})
            )
            if sr_override.get("delete") or sr_override.get("deleted"):
                continue
            srx = round(float(sr_override["x"]), 1) if "x" in sr_override else round(float(sr.get("x", 0)), 1)
            sry = round(float(sr_override["y"]), 1) if "y" in sr_override else round(float(sr.get("y", 0)), 1)
            srw = round(max(24.0, float(sr_override["width"])), 1) if sr_override.get("width") is not None else round(float(sr.get("width", 120)), 1)
            srh = round(max(16.0, float(sr_override["height"])), 1) if sr_override.get("height") is not None else round(float(sr.get("height", 70)), 1)
            srname = html.escape(str(sr.get("name") or "Sub-Room"))
            parts.append(f'    <g class="room-feature" data-feature="subroom" data-x="{srx}" data-y="{sry}" data-width="{srw}" data-height="{srh}">\n')
            parts.append(
                f'      <rect x="{srx}" y="{sry}" width="{srw}" height="{srh}" fill="rgba(30, 41, 59, 0.55)" stroke="rgba(148, 163, 184, 0.65)" stroke-width="1.3" stroke-dasharray="4 2" />\n'
            )
            parts.append(
                f'      <text x="{round(srx + srw / 2, 1)}" y="{round(sry + srh / 2 + 3, 1)}" text-anchor="middle" fill="#94a3b8" font-size="9.5" font-weight="600">{srname}</text>\n'
            )
            if sr.get("door_side") == "right":
                dy_sr = round(sry + max(10.0, (srh - 24.0) / 2.0), 1)
                parts.append(f'      <line x1="{round(srx + srw, 1)}" y1="{dy_sr}" x2="{round(srx + srw, 1)}" y2="{round(dy_sr + 24.0, 1)}" class="door-cut" />\n')
            parts.append("    </g>\n")

        # Render Visual Backyard Wood Deck with Built-In Hot Tub / Spa & Grill!
        dbox = room.get("deck_box") if isinstance(room.get("deck_box"), dict) else None
        deck_pos = room_features.get("deck") if isinstance(room_features.get("deck"), dict) else {}
        if dbox and float(dbox.get("width") or 0) >= 80 and not (deck_pos.get("delete") or deck_pos.get("deleted")):
            dx_d = round(float(deck_pos["x"]), 1) if "x" in deck_pos else round(float(dbox["x"]), 1)
            dy_d = round(float(deck_pos["y"]), 1) if "y" in deck_pos else round(float(dbox["y"]), 1)
            dw_d = round(max(24.0, float(deck_pos["width"])), 1) if deck_pos.get("width") is not None else round(float(dbox["width"]), 1)
            dh_d = round(max(16.0, float(deck_pos["height"])), 1) if deck_pos.get("height") is not None else round(float(dbox["height"]), 1)
            parts.append(f'    <g class="room-feature" data-feature="deck" data-x="{dx_d}" data-y="{dy_d}" data-width="{dw_d}" data-height="{dh_d}">\n')
            parts.append(
                f'      <rect x="{dx_d}" y="{dy_d}" width="{dw_d}" height="{dh_d}" rx="4" fill="rgba(180, 118, 60, 0.22)" stroke="#d97706" stroke-width="1.2" />\n'
            )
            plank_y = dy_d + 12.0
            while plank_y < dy_d + dh_d - 6.0:
                parts.append(
                    f'      <line x1="{round(dx_d + 3, 1)}" y1="{round(plank_y, 1)}" x2="{round(dx_d + dw_d - 3, 1)}" y2="{round(plank_y, 1)}" stroke="rgba(217, 119, 6, 0.22)" stroke-width="0.8" />\n'
                )
                plank_y += 12.0
            deck_lbl = "DECK &amp; GRILL" if dbox.get("has_grill") else "DECK"
            parts.append(
                f'      <text x="{round(dx_d + 10, 1)}" y="{round(dy_d + 16, 1)}" fill="#fbbf24" font-size="8.5" font-weight="700" letter-spacing="0.8">{deck_lbl}</text>\n'
            )
            if dbox.get("has_hot_tub"):
                spaw = min(68.0, dw_d * 0.30)
                spah = min(48.0, dh_d - 16.0)
                spax = round(dx_d + dw_d - spaw - 12.0, 1)
                spay = round(dy_d + (dh_d - spah) / 2.0, 1)
                parts.append(
                    f'      <rect x="{spax}" y="{spay}" width="{round(spaw, 1)}" height="{round(spah, 1)}" rx="8" fill="rgba(6, 182, 212, 0.28)" stroke="#22d3ee" stroke-width="1.3" />\n'
                )
                parts.append(
                    f'      <text x="{round(spax + spaw / 2.0, 1)}" y="{round(spay + spah / 2.0 + 3.0, 1)}" text-anchor="middle" fill="#67e8f9" font-size="7.5" font-weight="700" letter-spacing="0.6">HOT TUB</text>\n'
                )
            parts.append("    </g>\n")

        # Render Pool inside Backyard at solved pool_box (or default open yard corner)
        pl_pos = room_features.get("pool") if isinstance(room_features.get("pool"), dict) else {}
        if room.get("has_pool") and w >= 240 and not (pl_pos.get("delete") or pl_pos.get("deleted")):
            pbox = room.get("pool_box") if isinstance(room.get("pool_box"), dict) else {}
            pw = round(max(24.0, float(pl_pos["width"])), 1) if pl_pos.get("width") is not None else round(float(pbox.get("width") or min(190, int(w * 0.26))), 1)
            ph = round(max(16.0, float(pl_pos["height"])), 1) if pl_pos.get("height") is not None else round(float(pbox.get("height") or max(54, min(90, int(h - 36)))), 1)
            px = round(float(pl_pos["x"]), 1) if "x" in pl_pos else round(float(pbox.get("x", x + 52)), 1)
            py = round(float(pl_pos["y"]), 1) if "y" in pl_pos else round(float(pbox.get("y", y + (h - ph) // 2)), 1)
            parts.append(f'    <g class="room-feature" data-feature="pool" data-x="{px}" data-y="{py}" data-width="{pw}" data-height="{ph}">\n')
            parts.append(
                f'      <rect x="{px}" y="{py}" width="{pw}" height="{ph}" rx="10" fill="rgba(6, 182, 212, 0.20)" stroke="#22d3ee" stroke-width="1.4" stroke-dasharray="5 2" />\n'
            )
            parts.append(
                f'      <text x="{round(px + pw / 2, 1)}" y="{round(py + ph / 2 + 4, 1)}" text-anchor="middle" fill="#67e8f9" font-size="9.5" font-weight="700" letter-spacing="1.4">POOL</text>\n'
            )
            parts.append("    </g>\n")

        # Render dedicated architectural stairwell bays (Ground Front/Back Stairs & Upper Front/Back Stairs)
        sw_override = room_features.get("stairwell") if isinstance(room_features.get("stairwell"), dict) else {}
        if not (sw_override.get("delete") or sw_override.get("deleted")):
            for sb_idx, sb in enumerate(room.get("stairwell_bays") or []):
                if not isinstance(sb, dict):
                    continue
                use_ov = sw_override if sb_idx == 0 and sw_override else {}
                sbx = round(float(use_ov["x"]), 1) if "x" in use_ov else round(float(sb.get("x", 0)), 1)
                sby = round(float(use_ov["y"]), 1) if "y" in use_ov else round(float(sb.get("y", 0)), 1)
                sbw = max(24.0, round(float(use_ov["width"]), 1)) if use_ov.get("width") is not None else max(36.0, round(float(sb.get("width", 54)), 1))
                sbh = max(20.0, round(float(use_ov["height"]), 1)) if use_ov.get("height") is not None else max(48.0, round(float(sb.get("height", 140)), 1))
                if use_ov.get("rotation") is not None:
                    srot = int(round(float(use_ov["rotation"]) / 90.0) * 90) % 360
                    parts.append(
                        f'    <g class="room-feature" data-feature="stairwell" data-x="{sbx}" data-y="{sby}" data-width="{sbw}" data-height="{sbh}" data-rotation="{srot}">\n'
                    )
                    parts.append(self._render_stairs_svg_inner(sbx, sby, sbw, sbh, srot))
                    parts.append("    </g>\n")
                    continue
                raw_lbl = str(sb.get("label") or "STAIRS").upper()
                line1 = "BACK" if "BACK" in raw_lbl else ("FRONT" if "FRONT" in raw_lbl else "STAIR")
                arrow = "↗" if "UP" in raw_lbl else "↙"
                parts.append(f'    <g class="room-feature" data-feature="stairwell" data-x="{sbx}" data-y="{sby}" data-width="{sbw}" data-height="{sbh}" data-rotation="90">\n')
                parts.append(
                    f'      <rect x="{sbx}" y="{sby}" width="{sbw}" height="{sbh}" fill="rgba(56, 189, 248, 0.10)" stroke="#38bdf8" stroke-width="1.3" rx="2" class="stairs-step" />\n'
                )
                step_count = max(5, min(11, int(sbh // 16)))
                step_gap = sbh / float(step_count + 1)
                for si in range(1, step_count + 1):
                    ly = round(sby + si * step_gap, 1)
                    parts.append(
                        f'      <line x1="{round(sbx + 4, 1)}" y1="{ly}" x2="{round(sbx + sbw - 4, 1)}" y2="{ly}" class="stairs-step" />\n'
                    )
                cx_sb = round(sbx + sbw / 2.0, 1)
                cy_sb = round(sby + sbh / 2.0, 1)
                pill_w = min(sbw - 6.0, 48.0)
                parts.append(
                    f'      <rect x="{round(cx_sb - pill_w / 2.0, 1)}" y="{round(cy_sb - 13.0, 1)}" width="{round(pill_w, 1)}" height="26" rx="3" fill="rgba(15, 23, 42, 0.88)" stroke="rgba(56, 189, 248, 0.45)" stroke-width="0.8" />\n'
                )
                parts.append(
                    f'      <text x="{cx_sb}" y="{round(cy_sb - 2.0, 1)}" text-anchor="middle" fill="#7dd3fc" font-size="7.5" font-weight="700" letter-spacing="0.4">{html.escape(line1)}</text>\n'
                )
                parts.append(
                    f'      <text x="{cx_sb}" y="{round(cy_sb + 9.0, 1)}" text-anchor="middle" fill="#7dd3fc" font-size="7.2" font-weight="700">STAIRS {arrow}</text>\n'
                )
                parts.append("    </g>\n")

        # Render Wrap-Around Covered Front Porch polygon (or recessed porch box)
        fp_pos = room_features.get("front_porch") if isinstance(room_features.get("front_porch"), dict) else {}
        if room.get("has_front_porch") and w >= 240 and not (fp_pos.get("delete") or fp_pos.get("deleted")):
            fp_poly = room.get("front_porch_polygon")
            fpb = room.get("front_porch_box") if isinstance(room.get("front_porch_box"), dict) else {}
            if isinstance(fp_poly, list) and len(fp_poly) >= 4:
                min_px = min(float(p[0]) for p in fp_poly)
                max_px = max(float(p[0]) for p in fp_poly)
                max_py = max(float(p[1]) for p in fp_poly)
                orig_x = round(min_px, 1)
                orig_y = round(max_py - 26, 1)
                dx_fp = (round(float(fp_pos["x"]), 1) - orig_x) if "x" in fp_pos else 0.0
                dy_fp = (round(float(fp_pos["y"]), 1) - orig_y) if "y" in fp_pos else 0.0
                pts_p = " ".join(
                    f"{round(float(p[0]) + dx_fp, 1)},{round(float(p[1]) + dy_fp, 1)}"
                    for p in fp_poly
                )
                parts.append(
                    f'    <g class="room-feature" data-feature="front_porch" data-x="{round(orig_x + dx_fp, 1)}" data-y="{round(orig_y + dy_fp, 1)}">\n'
                )
                parts.append(
                    f'      <polygon points="{pts_p}" fill="rgba(56, 189, 248, 0.12)" stroke="rgba(56, 189, 248, 0.60)" stroke-width="1.2" stroke-dasharray="4 2" />\n'
                )
                parts.append(
                    f'      <text x="{round((min_px + max_px) / 2.0 + dx_fp, 1)}" y="{round(max_py - 9.0 + dy_fp, 1)}" text-anchor="middle" fill="#7dd3fc" font-size="8" font-weight="700" letter-spacing="1">COVERED WRAP-AROUND FRONT PORCH</text>\n'
                )
                parts.append("    </g>\n")
            else:
                porch_w = round(max(24.0, float(fp_pos["width"])), 1) if fp_pos.get("width") is not None else round(float(fpb.get("width") or min(200, int(w * 0.24))), 1)
                porch_h = round(max(16.0, float(fp_pos["height"])), 1) if fp_pos.get("height") is not None else max(20.0, round(float(fpb.get("height") or 22), 1))
                porch_x = round(float(fp_pos["x"]), 1) if "x" in fp_pos else round(float(fpb.get("x", x + 220)), 1)
                porch_y = round(float(fp_pos["y"]), 1) if "y" in fp_pos else round(float(fpb.get("y", y + 6)), 1)
                parts.append(f'    <g class="room-feature" data-feature="front_porch" data-x="{porch_x}" data-y="{porch_y}" data-width="{porch_w}" data-height="{porch_h}">\n')
                parts.append(
                    f'      <rect x="{porch_x}" y="{porch_y}" width="{porch_w}" height="{porch_h}" rx="3" fill="rgba(56, 189, 248, 0.12)" stroke="rgba(56, 189, 248, 0.55)" stroke-width="1.1" stroke-dasharray="3 2" />\n'
                )
                parts.append(
                    f'      <text x="{round(porch_x + porch_w / 2, 1)}" y="{round(porch_y + porch_h / 2 + 3, 1)}" text-anchor="middle" fill="#7dd3fc" font-size="8" font-weight="700" letter-spacing="1">COVERED FRONT PORCH</text>\n'
                )
                parts.append("    </g>\n")

        # Render Covered Upper Porch / Balcony strip along the Upper Level South facade
        upb = room.get("upper_porch_box") if isinstance(room.get("upper_porch_box"), dict) else None
        up_pos = room_features.get("upper_porch") if isinstance(room_features.get("upper_porch"), dict) else {}
        if upb and float(upb.get("width") or 0) >= 80 and not (up_pos.get("delete") or up_pos.get("deleted")):
            upx = round(float(up_pos["x"]), 1) if "x" in up_pos else round(float(upb["x"]), 1)
            upy = round(float(up_pos["y"]), 1) if "y" in up_pos else round(float(upb["y"]), 1)
            upw = round(max(24.0, float(up_pos["width"])), 1) if up_pos.get("width") is not None else round(float(upb["width"]), 1)
            uph = round(max(16.0, float(up_pos["height"])), 1) if up_pos.get("height") is not None else max(20.0, round(float(upb.get("height") or 24), 1))
            parts.append(f'    <g class="room-feature" data-feature="upper_porch" data-x="{upx}" data-y="{upy}" data-width="{upw}" data-height="{uph}">\n')
            parts.append(
                f'      <rect x="{upx}" y="{upy}" width="{upw}" height="{uph}" rx="3" fill="rgba(56, 189, 248, 0.12)" stroke="rgba(56, 189, 248, 0.55)" stroke-width="1.1" stroke-dasharray="3 2" />\n'
            )
            parts.append(
                f'      <text x="{round(upx + upw / 2, 1)}" y="{round(upy + uph / 2 + 3, 1)}" text-anchor="middle" fill="#7dd3fc" font-size="8" font-weight="700" letter-spacing="1">COVERED UPPER PORCH &amp; BALCONY</text>\n'
            )
            parts.append("    </g>\n")

        # Render interactive entity badges along bottom of room footprint (kept inside main leg for L-shaped rooms)
        badge_start_x = (round(float(room["label_x"]), 1) + 2) if room.get("label_x") is not None else (x + 16)
        badge_y = y + h - 18
        badge_spacing = 24
        badge_idx = 0

        for domain_key, icon_char in (
            ("lights", "💡"),
            ("media", "📺"),
            ("fans", "🌀"),
            ("vacuums", "🧹"),
            ("covers", "🚪"),
            ("switches", "🔌"),
            ("climates", "🌡️"),
            ("motion", "🚶"),
            ("cameras", "📹"),
            ("locks", "🔒"),
        ):
            domain_entities = buckets.get(domain_key, [])
            if domain_entities:
                eid_esc = html.escape(str(domain_entities[0]), quote=True)
                parts.append(
                    f'    <g class="entity-badge" data-entity-id="{eid_esc}" transform="translate({badge_start_x + badge_idx * badge_spacing}, {badge_y})">'
                    f'<circle cx="0" cy="0" r="10" class="badge-circle" />'
                    f'<text class="badge-icon">{icon_char}</text></g>\n'
                )
                badge_idx += 1

        parts.append('  </g>\n')
        return "".join(parts)

    def _render_room_openings_svg(self, room: dict[str, Any]) -> str:
        """Pass 2: Render all doors (swing, double, cased, sliding, garage) and windows above all room walls."""
        x = float(room["x"])
        y = float(room["y"])
        w = float(room["width"])
        h = float(room["height"])
        parts: list[str] = []

        raw_doors = room.get("doors", [])
        doors = [normalize_door_spec(d, room) for d in raw_doors] if raw_doors else []
        if not doors and room.get("adjacent_areas"):
            door_x = x + w - 34
            doors.append(normalize_door_spec(("bottom", door_x, 22, "Passage", "inward-right", "swing"), room))

        for d in doors:
            side = d.get("side", "bottom")
            pos = float(d.get("pos", 0))
            length = float(d.get("length", 36))
            orientation = d.get("orientation") or "inward-left"
            door_type = d.get("door_type", "swing")
            wc = d.get("wall_coord")

            if side == "top":
                wy_c = float(wc) if wc is not None else y
                dx = max(x + 6, min(pos, x + w - length - 6))
                parts.append(f'      <line x1="{dx}" y1="{wy_c}" x2="{dx + length}" y2="{wy_c}" class="door-cut" />\n')
                if door_type == "double":
                    hl = length / 2.0
                    parts.append(f'      <line x1="{dx}" y1="{wy_c}" x2="{dx}" y2="{wy_c + hl}" class="door-leaf" />\n')
                    parts.append(f'      <path d="M {dx + hl} {wy_c} A {hl} {hl} 0 0 1 {dx} {wy_c + hl}" class="door-swing" />\n')
                    parts.append(f'      <line x1="{dx + length}" y1="{wy_c}" x2="{dx + length}" y2="{wy_c + hl}" class="door-leaf" />\n')
                    parts.append(f'      <path d="M {dx + hl} {wy_c} A {hl} {hl} 0 0 0 {dx + length} {wy_c + hl}" class="door-swing" />\n')
                elif door_type == "swing":
                    if orientation == "inward-left":
                        parts.append(f'      <line x1="{dx}" y1="{wy_c}" x2="{dx}" y2="{wy_c + length}" class="door-leaf" />\n')
                        parts.append(f'      <path d="M {dx + length} {wy_c} A {length} {length} 0 0 1 {dx} {wy_c + length}" class="door-swing" />\n')
                    elif orientation == "inward-right":
                        parts.append(f'      <line x1="{dx + length}" y1="{wy_c}" x2="{dx + length}" y2="{wy_c + length}" class="door-leaf" />\n')
                        parts.append(f'      <path d="M {dx} {wy_c} A {length} {length} 0 0 0 {dx + length} {wy_c + length}" class="door-swing" />\n')
                    elif orientation == "outward-left":
                        parts.append(f'      <line x1="{dx}" y1="{wy_c}" x2="{dx}" y2="{wy_c - length}" class="door-leaf" />\n')
                        parts.append(f'      <path d="M {dx + length} {wy_c} A {length} {length} 0 0 0 {dx} {wy_c - length}" class="door-swing" />\n')
                    elif orientation == "outward-right":
                        parts.append(f'      <line x1="{dx + length}" y1="{wy_c}" x2="{dx + length}" y2="{wy_c - length}" class="door-leaf" />\n')
                        parts.append(f'      <path d="M {dx} {wy_c} A {length} {length} 0 0 1 {dx + length} {wy_c - length}" class="door-swing" />\n')
                elif door_type == "garage":
                    for off_y in (-2, 0, 2):
                        parts.append(f'      <line x1="{dx}" y1="{wy_c + off_y}" x2="{dx + length}" y2="{wy_c + off_y}" class="door-garage" />\n')
                elif door_type == "sliding":
                    parts.append(f'      <line x1="{dx}" y1="{wy_c - 2}" x2="{dx + length * 0.55}" y2="{wy_c - 2}" class="door-sliding" />\n')
                    parts.append(f'      <line x1="{dx + length * 0.45}" y1="{wy_c + 2}" x2="{dx + length}" y2="{wy_c + 2}" class="door-sliding" />\n')
            elif side == "bottom":
                wy_c = float(wc) if wc is not None else (y + h)
                dx = max(x + 6, min(pos, x + w - length - 6))
                parts.append(f'      <line x1="{dx}" y1="{wy_c}" x2="{dx + length}" y2="{wy_c}" class="door-cut" />\n')
                if door_type == "double":
                    hl = length / 2.0
                    parts.append(f'      <line x1="{dx}" y1="{wy_c}" x2="{dx}" y2="{wy_c - hl}" class="door-leaf" />\n')
                    parts.append(f'      <path d="M {dx + hl} {wy_c} A {hl} {hl} 0 0 0 {dx} {wy_c - hl}" class="door-swing" />\n')
                    parts.append(f'      <line x1="{dx + length}" y1="{wy_c}" x2="{dx + length}" y2="{wy_c - hl}" class="door-leaf" />\n')
                    parts.append(f'      <path d="M {dx + hl} {wy_c} A {hl} {hl} 0 0 1 {dx + length} {wy_c - hl}" class="door-swing" />\n')
                elif door_type == "swing":
                    if orientation == "inward-left":
                        parts.append(f'      <line x1="{dx}" y1="{wy_c}" x2="{dx}" y2="{wy_c - length}" class="door-leaf" />\n')
                        parts.append(f'      <path d="M {dx + length} {wy_c} A {length} {length} 0 0 0 {dx} {wy_c - length}" class="door-swing" />\n')
                    elif orientation == "inward-right":
                        parts.append(f'      <line x1="{dx + length}" y1="{wy_c}" x2="{dx + length}" y2="{wy_c - length}" class="door-leaf" />\n')
                        parts.append(f'      <path d="M {dx} {wy_c} A {length} {length} 0 0 1 {dx + length} {wy_c - length}" class="door-swing" />\n')
                    elif orientation == "outward-left":
                        parts.append(f'      <line x1="{dx}" y1="{wy_c}" x2="{dx}" y2="{wy_c + length}" class="door-leaf" />\n')
                        parts.append(f'      <path d="M {dx + length} {wy_c} A {length} {length} 0 0 1 {dx} {wy_c + length}" class="door-swing" />\n')
                    elif orientation == "outward-right":
                        parts.append(f'      <line x1="{dx + length}" y1="{wy_c}" x2="{dx + length}" y2="{wy_c + length}" class="door-leaf" />\n')
                        parts.append(f'      <path d="M {dx} {wy_c} A {length} {length} 0 0 0 {dx + length} {wy_c + length}" class="door-swing" />\n')
                elif door_type == "garage":
                    for off_y in (-2, 0, 2):
                        parts.append(f'      <line x1="{dx}" y1="{wy_c + off_y}" x2="{dx + length}" y2="{wy_c + off_y}" class="door-garage" />\n')
                elif door_type == "sliding":
                    parts.append(f'      <line x1="{dx}" y1="{wy_c - 2}" x2="{dx + length * 0.55}" y2="{wy_c - 2}" class="door-sliding" />\n')
                    parts.append(f'      <line x1="{dx + length * 0.45}" y1="{wy_c + 2}" x2="{dx + length}" y2="{wy_c + 2}" class="door-sliding" />\n')
            elif side == "left":
                wx_c = float(wc) if wc is not None else x
                dy = max(y + 6, min(pos, y + h - length - 6))
                parts.append(f'      <line x1="{wx_c}" y1="{dy}" x2="{wx_c}" y2="{dy + length}" class="door-cut" />\n')
                if door_type == "double":
                    hl = length / 2.0
                    parts.append(f'      <line x1="{wx_c}" y1="{dy}" x2="{wx_c + hl}" y2="{dy}" class="door-leaf" />\n')
                    parts.append(f'      <path d="M {wx_c} {dy + hl} A {hl} {hl} 0 0 0 {wx_c + hl} {dy}" class="door-swing" />\n')
                    parts.append(f'      <line x1="{wx_c}" y1="{dy + length}" x2="{wx_c + hl}" y2="{dy + length}" class="door-leaf" />\n')
                    parts.append(f'      <path d="M {wx_c} {dy + hl} A {hl} {hl} 0 0 1 {wx_c + hl} {dy + length}" class="door-swing" />\n')
                elif door_type == "swing":
                    if orientation in ("inward-top", "inward-left"):
                        parts.append(f'      <line x1="{wx_c}" y1="{dy}" x2="{wx_c + length}" y2="{dy}" class="door-leaf" />\n')
                        parts.append(f'      <path d="M {wx_c} {dy + length} A {length} {length} 0 0 0 {wx_c + length} {dy}" class="door-swing" />\n')
                    elif orientation in ("inward-bottom", "inward-right"):
                        parts.append(f'      <line x1="{wx_c}" y1="{dy + length}" x2="{wx_c + length}" y2="{dy + length}" class="door-leaf" />\n')
                        parts.append(f'      <path d="M {wx_c} {dy} A {length} {length} 0 0 1 {wx_c + length} {dy + length}" class="door-swing" />\n')
                    elif orientation in ("outward-top", "outward-left"):
                        parts.append(f'      <line x1="{wx_c}" y1="{dy}" x2="{wx_c - length}" y2="{dy}" class="door-leaf" />\n')
                        parts.append(f'      <path d="M {wx_c} {dy + length} A {length} {length} 0 0 1 {wx_c - length} {dy}" class="door-swing" />\n')
                    elif orientation in ("outward-bottom", "outward-right"):
                        parts.append(f'      <line x1="{wx_c}" y1="{dy + length}" x2="{wx_c - length}" y2="{dy + length}" class="door-leaf" />\n')
                        parts.append(f'      <path d="M {wx_c} {dy} A {length} {length} 0 0 0 {wx_c - length} {dy + length}" class="door-swing" />\n')
                elif door_type == "sliding":
                    parts.append(f'      <line x1="{wx_c - 2}" y1="{dy}" x2="{wx_c - 2}" y2="{dy + length * 0.55}" class="door-sliding" />\n')
                    parts.append(f'      <line x1="{wx_c + 2}" y1="{dy + length * 0.45}" x2="{wx_c + 2}" y2="{dy + length}" class="door-sliding" />\n')
            elif side == "right":
                wx_c = float(wc) if wc is not None else (x + w)
                dy = max(y + 6, min(pos, y + h - length - 6))
                parts.append(f'      <line x1="{wx_c}" y1="{dy}" x2="{wx_c}" y2="{dy + length}" class="door-cut" />\n')
                if door_type == "double":
                    hl = length / 2.0
                    parts.append(f'      <line x1="{wx_c}" y1="{dy}" x2="{wx_c - hl}" y2="{dy}" class="door-leaf" />\n')
                    parts.append(f'      <path d="M {wx_c} {dy + hl} A {hl} {hl} 0 0 1 {wx_c - hl} {dy}" class="door-swing" />\n')
                    parts.append(f'      <line x1="{wx_c}" y1="{dy + length}" x2="{wx_c - hl}" y2="{dy + length}" class="door-leaf" />\n')
                    parts.append(f'      <path d="M {wx_c} {dy + hl} A {hl} {hl} 0 0 0 {wx_c - hl} {dy + length}" class="door-swing" />\n')
                elif door_type == "swing":
                    if orientation in ("inward-top", "inward-left"):
                        parts.append(f'      <line x1="{wx_c}" y1="{dy}" x2="{wx_c - length}" y2="{dy}" class="door-leaf" />\n')
                        parts.append(f'      <path d="M {wx_c} {dy + length} A {length} {length} 0 0 1 {wx_c - length} {dy}" class="door-swing" />\n')
                    elif orientation in ("inward-bottom", "inward-right"):
                        parts.append(f'      <line x1="{wx_c}" y1="{dy + length}" x2="{wx_c - length}" y2="{dy + length}" class="door-leaf" />\n')
                        parts.append(f'      <path d="M {wx_c} {dy} A {length} {length} 0 0 0 {wx_c - length} {dy + length}" class="door-swing" />\n')
                    elif orientation in ("outward-top", "outward-left"):
                        parts.append(f'      <line x1="{wx_c}" y1="{dy}" x2="{wx_c + length}" y2="{dy}" class="door-leaf" />\n')
                        parts.append(f'      <path d="M {wx_c} {dy + length} A {length} {length} 0 0 0 {wx_c + length} {dy}" class="door-swing" />\n')
                    elif orientation in ("outward-bottom", "outward-right"):
                        parts.append(f'      <line x1="{wx_c}" y1="{dy + length}" x2="{wx_c + length}" y2="{dy + length}" class="door-leaf" />\n')
                        parts.append(f'      <path d="M {wx_c} {dy} A {length} {length} 0 0 1 {wx_c + length} {dy + length}" class="door-swing" />\n')
                elif door_type == "sliding":
                    parts.append(f'      <line x1="{wx_c - 2}" y1="{dy}" x2="{wx_c - 2}" y2="{dy + length * 0.55}" class="door-sliding" />\n')
                    parts.append(f'      <line x1="{wx_c + 2}" y1="{dy + length * 0.45}" x2="{wx_c + 2}" y2="{dy + length}" class="door-sliding" />\n')

        # Render architectural windows along exterior/specified walls
        raw_windows = room.get("windows", [])
        windows = [normalize_window_spec(w, room) for w in raw_windows] if raw_windows else []
        for w_item in windows:
            side = w_item.get("side", "top")
            pos = float(w_item.get("pos", 0))
            length = float(w_item.get("length", 48))
            if side == "top":
                wx = max(x + 8, min(pos, x + w - length - 8))
                parts.append(f'      <line x1="{wx}" y1="{y}" x2="{wx + length}" y2="{y}" class="window-cut" />\n')
                parts.append(f'      <line x1="{wx}" y1="{y - 2}" x2="{wx + length}" y2="{y - 2}" class="window-sill" />\n')
                parts.append(f'      <line x1="{wx}" y1="{y - 1}" x2="{wx + length}" y2="{y - 1}" class="window-pane" />\n')
                parts.append(f'      <line x1="{wx}" y1="{y + 1}" x2="{wx + length}" y2="{y + 1}" class="window-pane" />\n')
                parts.append(f'      <line x1="{wx}" y1="{y - 3}" x2="{wx}" y2="{y + 3}" class="window-cap" />\n')
                parts.append(f'      <line x1="{wx + length}" y1="{y - 3}" x2="{wx + length}" y2="{y + 3}" class="window-cap" />\n')
            elif side == "bottom":
                wx = max(x + 8, min(pos, x + w - length - 8))
                parts.append(f'      <line x1="{wx}" y1="{y + h}" x2="{wx + length}" y2="{y + h}" class="window-cut" />\n')
                parts.append(f'      <line x1="{wx}" y1="{y + h + 2}" x2="{wx + length}" y2="{y + h + 2}" class="window-sill" />\n')
                parts.append(f'      <line x1="{wx}" y1="{y + h - 1}" x2="{wx + length}" y2="{y + h - 1}" class="window-pane" />\n')
                parts.append(f'      <line x1="{wx}" y1="{y + h + 1}" x2="{wx + length}" y2="{y + h + 1}" class="window-pane" />\n')
                parts.append(f'      <line x1="{wx}" y1="{y + h - 3}" x2="{wx}" y2="{y + h + 3}" class="window-cap" />\n')
                parts.append(f'      <line x1="{wx + length}" y1="{y + h - 3}" x2="{wx + length}" y2="{y + h + 3}" class="window-cap" />\n')
            elif side == "left":
                wy = max(y + 8, min(pos, y + h - length - 8))
                parts.append(f'      <line x1="{x}" y1="{wy}" x2="{x}" y2="{wy + length}" class="window-cut" />\n')
                parts.append(f'      <line x1="{x - 2}" y1="{wy}" x2="{x - 2}" y2="{wy + length}" class="window-sill" />\n')
                parts.append(f'      <line x1="{x - 1}" y1="{wy}" x2="{x - 1}" y2="{wy + length}" class="window-pane" />\n')
                parts.append(f'      <line x1="{x + 1}" y1="{wy}" x2="{x + 1}" y2="{wy + length}" class="window-pane" />\n')
                parts.append(f'      <line x1="{x - 3}" y1="{wy}" x2="{x + 3}" y2="{wy}" class="window-cap" />\n')
                parts.append(f'      <line x1="{x - 3}" y1="{wy + length}" x2="{x + 3}" y2="{wy + length}" class="window-cap" />\n')
            elif side == "right":
                wy = max(y + 8, min(pos, y + h - length - 8))
                parts.append(f'      <line x1="{x + w}" y1="{wy}" x2="{x + w}" y2="{wy + length}" class="window-cut" />\n')
                parts.append(f'      <line x1="{x + w + 2}" y1="{wy}" x2="{x + w + 2}" y2="{wy + length}" class="window-sill" />\n')
                parts.append(f'      <line x1="{x + w - 1}" y1="{wy}" x2="{x + w - 1}" y2="{wy + length}" class="window-pane" />\n')
                parts.append(f'      <line x1="{x + w + 1}" y1="{wy}" x2="{x + w + 1}" y2="{wy + length}" class="window-pane" />\n')
                parts.append(f'      <line x1="{x + w - 3}" y1="{wy}" x2="{x + w + 3}" y2="{wy}" class="window-cap" />\n')
                parts.append(f'      <line x1="{x + w - 3}" y1="{wy + length}" x2="{x + w + 3}" y2="{wy + length}" class="window-cap" />\n')

        return "".join(parts)

    def _generate_lovelace_card_yaml(
        self, svg_relative_path: str, layout_by_zone: dict[str, list[dict[str, Any]]]
    ) -> str:
        """Generate ready-to-use Lovelace picture-elements YAML configuration."""
        card_def = {
            "type": "picture-elements",
            "image": f"/api/otis_ai/media/{os.path.basename(svg_relative_path)}?v={int(time.time())}",
            "title": "Interactive Home Floor Plan",
            "elements": [],
        }

        canvas_h = float(self._get_canvas_height(layout_by_zone))

        # Embed click elements for primary room lights
        for _zone, rooms in layout_by_zone.items():
            for r in rooms:
                lights = [e for e in r.get("entities", []) if e.startswith("light.")]
                if lights:
                    top_pct = round(((r["y"] + r["height"] - 24) / canvas_h) * 100)
                    left_pct = round(((r["x"] + 16) / 1300.0) * 100)
                    card_def["elements"].append({
                        "type": "state-icon",
                        "entity": lights[0],
                        "style": {
                            "top": f"{top_pct}%",
                            "left": f"{left_pct}%",
                            "--paper-item-icon-active-color": "#38bdf8",
                        },
                        "tap_action": {"action": "toggle"},
                    })

        import yaml
        from .const import SafeNoAliasDumper
        if SafeNoAliasDumper is not None:
            return yaml.dump(card_def, Dumper=SafeNoAliasDumper, default_flow_style=False, sort_keys=False)
        return yaml.dump(card_def, default_flow_style=False, sort_keys=False)
