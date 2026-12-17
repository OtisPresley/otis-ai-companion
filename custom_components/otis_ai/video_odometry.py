"""100% Local Hardware-Accelerated Full-Video Optical-Flow Odometry & Room Trajectory Engine.

Decodes walkthrough videos locally via FFmpeg hardware acceleration (VA-API / CUDA / QSV
with automatic software fallback) at 8 FPS across the entire recording, computing:
- Continuous sub-pixel camera compass heading theta(t) via 2D FFT phase correlation
- 4-quadrant radial optical-flow divergence & walking-gait cadence for 2D stride trajectory (x(t), y(t))
- Doorway/threshold crossing peaks (scene histogram shift + peripheral flow surge)
- Staircase ascent/descent intervals (vertical flow + horizontal tread gradient + step cadence)
- Exterior vs. interior photometric classification
- Sharpest multi-wall keyframe timestamp selection (North / East / South / West sectors with minimal motion blur)
"""
from __future__ import annotations

import logging
import math
import os
import re
import shutil
import subprocess
from typing import Any

import numpy as np

from .local_llm import get_ffmpeg_hwaccel_args_sync
from .spatial_manager import build_area_lookup_map, normalize_area_key, resolve_area_identifier

_LOGGER = logging.getLogger(__name__)

ODOMETRY_FPS = 8.0
ODOMETRY_W = 256
ODOMETRY_H = 144

# Common sub-zone / architectural callout terms that may not be standalone HA areas
SUBZONE_PHRASES: tuple[tuple[str, str], ...] = (
    ("breakfast nook", "Breakfast Nook"),
    ("reading nook", "Reading Nook"),
    ("living room", "Living Area"),
    ("kitchen island", "Kitchen Island"),
    ("kitchen area", "Kitchen Area"),
    ("kitchen", "Kitchen"),
    ("powder room", "Powder Room"),
    ("equipment closet", "Equipment Closet"),
    ("walk-in closet", "Walk-In Closet"),
    ("walk in closet", "Walk-In Closet"),
    ("guest bathroom", "Ensuite Guest Bath"),
    ("guest bath", "Ensuite Guest Bath"),
    ("hot tub", "Hot Tub"),
    ("pool equipment", "Pool Equipment"),
    ("swimming pool", "Pool"),
    ("pool", "Pool"),
    ("grill", "Deck & Grill"),
    ("deck", "Deck & Grill"),
    ("driveway", "Wrap-Around Driveway"),
    ("front porch", "Covered Front Porch"),
    ("three car garage", "3-Car Bay"),
    ("large garage", "Large 2-Car Bay"),
    ("small garage", "Small Bay"),
    ("water heater", "Water Heater"),
)


def compass_sector_from_deg(deg: float) -> str:
    """Map clockwise compass degrees (0=North/top, 90=East/right, 180=South/bottom, 270=West/left) to floorplan wall side."""
    norm = deg % 360.0
    if 45.0 <= norm < 135.0:
        return "right"
    if 135.0 <= norm < 225.0:
        return "bottom"
    if 225.0 <= norm < 315.0:
        return "left"
    return "top"


def compass_cardinal_label(side: str) -> str:
    """Return human-readable cardinal label for floorplan side."""
    return {"top": "North", "right": "East", "bottom": "South", "left": "West"}.get(side, "North")


def opposite_wall_side(side: str) -> str:
    """Return the opposite wall side."""
    return {"top": "bottom", "bottom": "top", "left": "right", "right": "left"}.get(side, "bottom")


def probe_video_metadata_sync(video_path: str) -> dict[str, Any]:
    """Probe duration, dimensions, and orientation of a local walkthrough video."""
    meta = {"duration_s": 0.0, "width": 1920, "height": 1080, "is_portrait": False}
    if not video_path or not os.path.isfile(video_path):
        return meta

    ffprobe_bin = shutil.which("ffprobe") or "/usr/bin/ffprobe"
    ffmpeg_bin = shutil.which("ffmpeg") or "/usr/bin/ffmpeg"

    if os.path.exists(ffprobe_bin):
        try:
            proc = subprocess.run(
                [
                    ffprobe_bin,
                    "-v",
                    "error",
                    "-select_streams",
                    "v:0",
                    "-show_entries",
                    "stream=width,height:stream_side_data=rotation:format=duration",
                    "-of",
                    "default=noprint_wrappers=1",
                    video_path,
                ],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            w_val, h_val, rot_val = 1920, 1080, 0
            for line in (proc.stdout or "").splitlines():
                if line.startswith("width="):
                    w_val = int(float(line.split("=", 1)[1]))
                elif line.startswith("height="):
                    h_val = int(float(line.split("=", 1)[1]))
                elif line.startswith("rotation="):
                    rot_val = int(float(line.split("=", 1)[1]))
                elif line.startswith("duration="):
                    try:
                        meta["duration_s"] = round(float(line.split("=", 1)[1]), 3)
                    except ValueError:
                        pass
            if abs(rot_val) in (90, 270):
                w_val, h_val = h_val, w_val
            meta["width"] = w_val
            meta["height"] = h_val
            meta["is_portrait"] = h_val > w_val
            if meta["duration_s"] > 0:
                return meta
        except Exception:
            pass

    if os.path.exists(ffmpeg_bin):
        try:
            proc = subprocess.run(
                [ffmpeg_bin, "-i", video_path],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr or "")
            if m:
                meta["duration_s"] = round(
                    int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)), 3
                )
        except Exception:
            pass

    return meta


def _phase_corr_shift_2d(prev_patch: np.ndarray, curr_patch: np.ndarray, window: np.ndarray) -> tuple[float, float, float]:
    """Compute sub-pixel (dx, dy, peak_response) shift between two equal-sized grayscale patches via 2D FFT."""
    h, w = prev_patch.shape
    p0 = (prev_patch - float(np.mean(prev_patch))) * window
    p1 = (curr_patch - float(np.mean(curr_patch))) * window

    f0 = np.fft.rfft2(p0)
    f1 = np.fft.rfft2(p1)
    cross = f0 * np.conj(f1)
    denom = np.abs(cross) + 1e-8
    corr = np.fft.irfft2(cross / denom, s=(h, w))

    peak_idx = int(np.argmax(corr))
    py, px = divmod(peak_idx, w)
    peak_val = float(corr[py, px])

    # Parabolic 3-point sub-pixel refinement
    px_l = corr[py, (px - 1) % w]
    px_r = corr[py, (px + 1) % w]
    denom_x = 2.0 * (2.0 * peak_val - px_l - px_r)
    sub_x = float(px) + ((px_l - px_r) / denom_x if abs(denom_x) > 1e-6 else 0.0)

    py_u = corr[(py - 1) % h, px]
    py_d = corr[(py + 1) % h, px]
    denom_y = 2.0 * (2.0 * peak_val - py_u - py_d)
    sub_y = float(py) + ((py_u - py_d) / denom_y if abs(denom_y) > 1e-6 else 0.0)

    if sub_x > w / 2.0:
        sub_x -= float(w)
    if sub_y > h / 2.0:
        sub_y -= float(h)

    # Note: corr(prev, curr) peaks at (prev_pos - curr_pos), so scene displacement (curr - prev) is (-sub_x, -sub_y)
    return -sub_x, -sub_y, peak_val


def compute_video_odometry_sync(
    video_path: str,
    fps: float = ODOMETRY_FPS,
    initial_heading_deg: float = 0.0,
    progress_cb: Any | None = None,
) -> dict[str, Any]:
    """Decode full walkthrough video at 8 FPS using hardware acceleration and compute continuous 2.5D odometry."""
    meta = probe_video_metadata_sync(video_path)
    duration_s = float(meta.get("duration_s") or 0.0)
    is_portrait = bool(meta.get("is_portrait"))

    w = 144 if is_portrait else ODOMETRY_W
    h = 256 if is_portrait else ODOMETRY_H
    hfov_deg = 46.0 if is_portrait else 68.0
    vfov_deg = 68.0 if is_portrait else 42.0

    ffmpeg_bin = shutil.which("ffmpeg") or "/usr/bin/ffmpeg"
    if not os.path.isfile(video_path) or not os.path.exists(ffmpeg_bin):
        return {
            "success": False,
            "duration_s": duration_s,
            "frames_analyzed": 0,
            "timeline": [],
            "doorway_peaks": [],
            "stair_intervals": [],
        }

    hw_args = get_ffmpeg_hwaccel_args_sync()
    frame_bytes_len = w * h * 3

    def _spawn_decoder(extra_hw: list[str]) -> subprocess.Popen[bytes]:
        cmd = [
            ffmpeg_bin,
            "-nostdin",
            "-v",
            "error",
            *extra_hw,
            "-i",
            video_path,
            "-vf",
            f"fps={fps:.3f},scale={w}:{h}",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ]
        return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    proc = _spawn_decoder(hw_args)
    first_buf = proc.stdout.read(frame_bytes_len) if proc.stdout else b""
    if len(first_buf) < frame_bytes_len and hw_args:
        # Seamless fallback to software decode if hardware decoder rejects pixel format/profile
        try:
            proc.kill()
            proc.wait(timeout=3)
        except Exception:
            pass
        proc = _spawn_decoder([])
        first_buf = proc.stdout.read(frame_bytes_len) if proc.stdout else b""

    if len(first_buf) < frame_bytes_len:
        try:
            proc.kill()
        except Exception:
            pass
        return {
            "success": False,
            "duration_s": duration_s,
            "frames_analyzed": 0,
            "timeline": [],
            "doorway_peaks": [],
            "stair_intervals": [],
        }

    win_full = np.outer(np.hanning(h), np.hanning(w)).astype(np.float32)
    qh, qw = h // 2, w // 2
    win_quad = np.outer(np.hanning(qh), np.hanning(qw)).astype(np.float32)

    heading_deg = float(initial_heading_deg)
    pos_x = 0.0
    pos_y = 0.0
    dt = 1.0 / max(fps, 1.0)
    est_total_frames = max(1, int(duration_s * fps)) if duration_s > 0 else 500

    timeline: list[dict[str, float]] = []
    prev_gray: np.ndarray | None = None
    prev_hist: np.ndarray | None = None
    dv_window: list[float] = []

    buf = first_buf
    frame_idx = 0
    try:
        while len(buf) == frame_bytes_len:
            rgb = np.frombuffer(buf, dtype=np.uint8).reshape((h, w, 3)).astype(np.float32)
            gray = 0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]

            # Photometric exterior score: upper-sky blue dominance + foliage green + high brightness
            top_band = rgb[: max(1, h // 3), :, :]
            sky_score = float(np.mean((top_band[:, :, 2] - top_band[:, :, 0] > 18.0) & (top_band[:, :, 2] > 135.0)))
            green_score = float(np.mean((rgb[:, :, 1] - rgb[:, :, 0] > 12.0) & (rgb[:, :, 1] - rgb[:, :, 2] > 10.0)))
            luma_mean = float(np.mean(gray)) / 255.0
            exterior_score = min(1.0, round(sky_score * 1.4 + green_score * 1.1 + max(0.0, luma_mean - 0.58), 3))

            # Horizontal tread edge ratio (stair treads have strong vertical gradient |dI/dy| vs |dI/dx|)
            gy = float(np.mean(np.abs(gray[1:, :] - gray[:-1, :])))
            gx = float(np.mean(np.abs(gray[:, 1:] - gray[:, :-1])))
            horiz_edge_ratio = round(gy / max(gx, 1.0), 3)

            # Coarse 24-bin RGB histogram for doorway/scene boundary detection
            r_h, _ = np.histogram(rgb[:, :, 0], bins=8, range=(0, 256))
            g_h, _ = np.histogram(rgb[:, :, 1], bins=8, range=(0, 256))
            b_h, _ = np.histogram(rgb[:, :, 2], bins=8, range=(0, 256))
            hist = np.concatenate([r_h, g_h, b_h]).astype(np.float32)
            hist /= max(float(np.sum(hist)), 1.0)

            du, dv, divergence, blur_motion, hist_diff, peak_conf = 0.0, 0.0, 0.0, 0.0, 0.0, 1.0
            if prev_gray is not None:
                du, dv, peak_conf = _phase_corr_shift_2d(prev_gray, gray, win_full)
                # 4-quadrant phase correlation for forward walking radial expansion
                du_tl, dv_tl, _ = _phase_corr_shift_2d(prev_gray[:qh, :qw], gray[:qh, :qw], win_quad)
                du_tr, dv_tr, _ = _phase_corr_shift_2d(prev_gray[:qh, qw : 2 * qw], gray[:qh, qw : 2 * qw], win_quad)
                du_bl, dv_bl, _ = _phase_corr_shift_2d(prev_gray[qh : 2 * qh, :qw], gray[qh : 2 * qh, :qw], win_quad)
                du_br, dv_br, _ = _phase_corr_shift_2d(prev_gray[qh : 2 * qh, qw : 2 * qw], gray[qh : 2 * qh, qw : 2 * qw], win_quad)

                div_x = 0.5 * ((du_tr - du_tl) + (du_br - du_bl))
                div_y = 0.5 * ((dv_bl - dv_tl) + (dv_br - dv_tr))
                divergence = 0.5 * (div_x + div_y)
                blur_motion = math.hypot(du, dv)

                # Camera pan right (clockwise) shifts image scene left (du < 0) -> d_theta > 0
                if abs(du) < w * 0.38 and peak_conf > 0.04:
                    d_theta = (-du / float(w)) * hfov_deg
                    heading_deg = (heading_deg + d_theta) % 360.0

                dv_window.append(dv)
                if len(dv_window) > int(fps * 1.5):
                    dv_window.pop(0)
                gait_osc = float(np.std(dv_window)) if len(dv_window) >= 4 else 0.0

                # Forward walking velocity: positive radial expansion + walking gait cadence, damped during rapid standing pans
                pan_rate = abs(du) / float(w)
                pan_damping = max(0.15, 1.0 - min(0.85, pan_rate * 4.5))
                raw_fwd = max(0.0, divergence * 0.45 + min(1.8, gait_osc * 0.28)) * pan_damping
                step_dist_ft = min(0.85, raw_fwd * 0.42)  # ~3.0-4.2 ft/sec typical indoor walking speed

                # Floorplan screen convention: North (0 deg) = -Y (top), East (90 deg) = +X (right), South (180 deg) = +Y (bottom), West (270 deg) = -X (left)
                rad = math.radians(heading_deg)
                pos_x += step_dist_ft * math.sin(rad)
                pos_y -= step_dist_ft * math.cos(rad)

                if prev_hist is not None:
                    hist_diff = float(0.5 * np.sum(np.abs(hist - prev_hist)))

            t_sec = round(frame_idx * dt, 3)
            timeline.append(
                {
                    "t": float(t_sec),
                    "heading_deg": round(float(heading_deg), 1),
                    "x_ft": round(float(pos_x), 2),
                    "y_ft": round(float(pos_y), 2),
                    "du": round(float(du), 2),
                    "dv": round(float(dv), 2),
                    "pitch_deg": round((float(dv) / float(h)) * vfov_deg, 2),
                    "divergence": round(float(divergence), 3),
                    "blur": round(float(blur_motion), 2),
                    "hist_diff": round(float(hist_diff), 3),
                    "exterior_score": float(exterior_score),
                    "horiz_edge_ratio": float(horiz_edge_ratio),
                }
            )

            prev_gray = gray
            prev_hist = hist
            frame_idx += 1

            if callable(progress_cb) and frame_idx % 80 == 0:
                try:
                    progress_cb(frame_idx, est_total_frames, t_sec)
                except Exception:
                    pass

            buf = proc.stdout.read(frame_bytes_len) if proc.stdout else b""
    finally:
        try:
            if proc.stdout:
                proc.stdout.close()
            if proc.stderr:
                proc.stderr.close()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    # Detect doorway / threshold transition peaks (local maxima of scene change + forward divergence)
    doorway_peaks: list[float] = []
    if len(timeline) >= 8:
        scores = [
            pt["hist_diff"] * 2.4 + max(0.0, pt["divergence"]) * 0.15
            for pt in timeline
        ]
        mean_s = float(np.mean(scores))
        std_s = float(np.std(scores))
        thresh = mean_s + max(0.08, 1.35 * std_s)
        last_peak_t = -99.0
        for i in range(2, len(scores) - 2):
            if scores[i] >= thresh and scores[i] >= max(scores[i - 2], scores[i - 1], scores[i + 1], scores[i + 2]):
                t_p = timeline[i]["t"]
                if (t_p - last_peak_t) >= 2.0:
                    doorway_peaks.append(t_p)
                    last_peak_t = t_p

    # Detect staircase traversal intervals (3s+ windows with high step oscillation + tread horizontal edges + vertical flow)
    stair_intervals: list[dict[str, Any]] = []
    win_n = max(12, int(fps * 2.5))
    if len(timeline) > win_n:
        in_stair = False
        st_start = 0.0
        dv_acc = 0.0
        for i in range(0, len(timeline) - win_n, max(2, win_n // 3)):
            chunk = timeline[i : i + win_n]
            dvs = [c["dv"] for c in chunk]
            dv_std = float(np.std(dvs))
            dv_mean = float(np.mean(dvs))
            tread_ratio = float(np.mean([c["horiz_edge_ratio"] for c in chunk]))
            # Ascending stairs: treads move downward in frame (dv > 0) + strong horizontal tread lines + rhythmic gait
            is_stair_win = dv_std >= 1.6 and tread_ratio >= 1.08 and abs(dv_mean) >= 0.25
            if is_stair_win and not in_stair:
                in_stair = True
                st_start = chunk[0]["t"]
                dv_acc = dv_mean
            elif is_stair_win and in_stair:
                dv_acc += dv_mean
            elif not is_stair_win and in_stair:
                st_end = chunk[0]["t"]
                if (st_end - st_start) >= 2.2:
                    stair_intervals.append(
                        {
                            "start_s": round(st_start, 2),
                            "end_s": round(st_end, 2),
                            "direction": "up" if dv_acc >= 0 else "down",
                        }
                    )
                in_stair = False

    return {
        "success": True,
        "duration_s": duration_s or (timeline[-1]["t"] if timeline else 0.0),
        "is_portrait": is_portrait,
        "frames_analyzed": len(timeline),
        "timeline": timeline,
        "doorway_peaks": doorway_peaks,
        "stair_intervals": stair_intervals,
    }


def _match_areas_in_timestamped_segments(
    segments: list[dict[str, Any]],
    area_list: list[dict[str, Any]],
    first_stair_climb_t: float | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Extract time-anchored HA area mentions and architectural sub-zone callouts from Whisper segments."""
    area_lookup = build_area_lookup_map(area_list)
    area_patterns: list[tuple[str, str, re.Pattern[str]]] = []

    # Determine first stair climb timestamp from speech if not provided by odometry
    if first_stair_climb_t is None:
        for seg in segments:
            if isinstance(seg, dict):
                stxt = str(seg.get("text") or "").lower()
                if any(k in stxt for k in ("i go upstairs", "going upstairs", "back stairs", "front stairs", "going up here")):
                    first_stair_climb_t = float(seg.get("start") or 0.0)
                    break

    # Sort longest area names first so 'master_bath' matches before 'master' and 'guest_room' before 'room'
    sorted_areas = sorted(
        area_list,
        key=lambda a: max(len(str(a.get("name") or "")), len(str(a.get("id") or ""))),
        reverse=True,
    )
    extra_synonyms: dict[str, tuple[str, ...]] = {
        "frontyard": ("front yard", "frontyard"),
        "backyard": ("back yard", "backyard"),
        "mudroom": ("mud room", "mudroom"),
        "downstairs_bath": ("powder room", "downstairs bath", "downstairs bathroom", "half bath"),
        "hallway": ("hallway", "the hall", "across the hall"),
        "master": ("master bedroom", "primary bedroom", "full bedroom"),
        "master_bath": ("master bathroom", "master bath"),
        "guest_room": ("guest bedroom", "guest room", "guest suite", "guestroom"),
        "laundry_room": ("laundry room", "laundry"),
        "dining_room": ("dining room", "formal dining"),
        "great_room": ("great room",),
        "theater": ("theater room", "home theater", "media room"),
        "amys_office": ("amy's office", "amys office"),
        "study": ("this study", "the study", "study"),
    }

    for area in sorted_areas:
        aid = str(area.get("id") or "")
        aname = str(area.get("name") or aid)
        norm_key = normalize_area_key(aid)
        variants = {aname.lower(), norm_key.replace("_", " ")}
        for syn_k, syn_vals in extra_synonyms.items():
            if syn_k == norm_key or syn_k == normalize_area_key(aname):
                variants.update(syn_vals)
        variants_sorted = sorted((v.strip() for v in variants if len(v.strip()) >= 3), key=len, reverse=True)
        if not variants_sorted:
            continue
        alt = "|".join(re.escape(v) for v in variants_sorted)
        area_patterns.append((aid, aname, re.compile(rf"\b(?:{alt})\b", re.IGNORECASE)))

    mentions: list[dict[str, Any]] = []
    subzone_hits: list[dict[str, Any]] = []
    prev_seg_tail = ""
    prev_seg_end = -99.0

    for seg in segments:
        if not isinstance(seg, dict):
            continue
        seg_text = str(seg.get("text") or "")
        if not seg_text.strip():
            continue
        seg_start = float(seg.get("start") or 0.0)
        seg_end = float(seg.get("end") or seg_start + 1.0)
        words = seg.get("words") if isinstance(seg.get("words"), list) else []
        carry_prefix = (prev_seg_tail + " ") if (seg_start - prev_seg_end) <= 2.5 else ""

        def _time_at_char(char_pos: int) -> float:
            if words:
                frac = max(0.0, min(1.0, char_pos / max(len(seg_text), 1)))
                w_idx = min(len(words) - 1, int(frac * len(words)))
                return float(words[w_idx].get("start", seg_start))
            frac = max(0.0, min(1.0, char_pos / max(len(seg_text), 1)))
            return round(seg_start + frac * max(0.1, seg_end - seg_start), 2)

        occupied_spans: list[tuple[int, int]] = []
        for aid, aname, pat in area_patterns:
            norm_aid = normalize_area_key(aid)
            for m in pat.finditer(seg_text):
                sp = (m.start(), m.end())
                if any(not (sp[1] <= os_s or sp[0] >= os_e) for os_s, os_e in occupied_spans):
                    continue
                matched_low = m.group(0).lower()
                # Never map "powder room" to downstairs_bath once upstairs (t >= first_stair_climb_t) or inside master bath!
                if norm_aid == "downstairs_bath" and matched_low == "powder room":
                    if (first_stair_climb_t is not None and seg_start >= first_stair_climb_t) or "master" in seg_text.lower():
                        continue

                full_before = carry_prefix + seg_text[: m.start()]
                prefix_ctx = full_before[max(0, len(full_before) - 96) :].lower()
                # If a sentence broke between "you can see the small garage, the large garage. We're going inside now..."
                if "." in prefix_ctx:
                    prefix_ctx = prefix_ctx.rsplit(".", 1)[-1]
                walking_through = any(
                    kw in prefix_ctx
                    for kw in ("through the", "going into", "walk into", "walking into", "go inside", "inside now")
                )
                is_pure_sighting = (not walking_through) and any(
                    kw in prefix_ctx for kw in ("you can see", "saw from the")
                )
                if is_pure_sighting:
                    occupied_spans.append(sp)
                    continue
                is_distant_sighting = (not walking_through) and any(
                    kw in prefix_ctx
                    for kw in (
                        "gate to the",
                        "has a door",
                        "there's a door",
                        "there is a door",
                        "then a door",
                    )
                )
                occupied_spans.append(sp)
                mentions.append(
                    {
                        "area_id": resolve_area_identifier(aid, area_lookup) or aid,
                        "area_name": aname,
                        "t": round(_time_at_char(m.start()), 2),
                        "is_transition_target": is_distant_sighting,
                        "context": seg_text.strip(),
                    }
                )

        low_seg = seg_text.lower()
        for phrase, label in SUBZONE_PHRASES:
            for pm in re.finditer(rf"\b{re.escape(phrase)}\b", low_seg):
                subzone_hits.append(
                    {
                        "phrase": phrase,
                        "label": label,
                        "t": round(_time_at_char(pm.start()), 2),
                        "context": seg_text.strip(),
                    }
                )
                break

        prev_seg_tail = seg_text.strip()[-90:]
        prev_seg_end = seg_end

    mentions.sort(key=lambda x: x["t"])
    return mentions, subzone_hits


def segment_walkthrough_room_visits(
    odometry: dict[str, Any],
    segments: list[dict[str, Any]],
    area_list: list[dict[str, Any]],
) -> dict[str, Any]:
    """Fuse word-timestamped speech + 8-FPS odometry into chronological RoomVisit windows & directional keyframes."""
    timeline = odometry.get("timeline") or []
    duration_s = float(odometry.get("duration_s") or (timeline[-1]["t"] if timeline else 0.0))
    doorway_peaks = odometry.get("doorway_peaks") or []
    stair_intervals = odometry.get("stair_intervals") or []

    # Determine primary indoor stair-climb timestamp (speech + odometry)
    first_stair_climb_t: float | None = None
    for seg in segments:
        if isinstance(seg, dict):
            stxt = str(seg.get("text") or "").lower()
            if any(k in stxt for k in ("i go upstairs", "going upstairs", "back stairs", "front stairs")):
                first_stair_climb_t = float(seg.get("start") or 0.0)
                break
    if first_stair_climb_t is None and stair_intervals and duration_s >= 45.0:
        first_stair_climb_t = float(stair_intervals[0]["start_s"])

    mentions, subzone_hits = _match_areas_in_timestamped_segments(
        segments, area_list, first_stair_climb_t=first_stair_climb_t
    )

    # Filter primary physical room visits (excluding distant lookaheads like "door to the backyard" while still inside mudroom)
    primary_visits_raw = [m for m in mentions if not m.get("is_transition_target")]
    explicit_door_mentions = [m for m in mentions if m.get("is_transition_target")]

    # Deduplicate consecutive mentions of the exact same room within the same dwell
    consolidated: list[dict[str, Any]] = []
    for m in primary_visits_raw:
        if consolidated and consolidated[-1]["area_id"] == m["area_id"]:
            consolidated[-1]["last_t"] = m["t"]
            consolidated[-1]["contexts"].append(m["context"])
        else:
            consolidated.append(
                {
                    "area_id": m["area_id"],
                    "area_name": m["area_name"],
                    "first_t": m["t"],
                    "last_t": m["t"],
                    "contexts": [m["context"]],
                }
            )

    visits: list[dict[str, Any]] = []
    for idx, item in enumerate(consolidated):
        if idx == 0:
            t_enter = 0.0 if item["first_t"] <= 8.0 else max(0.0, item["first_t"] - 2.0)
        else:
            prev_last = consolidated[idx - 1]["last_t"]
            curr_first = item["first_t"]
            # Snap boundary to nearest optical-flow doorway crossing peak between prev_last and curr_first + 1.0s
            cand_peaks = [p for p in doorway_peaks if (prev_last - 1.0) <= p <= (curr_first + 1.2)]
            if cand_peaks:
                t_enter = cand_peaks[-1]
            else:
                t_enter = round(max(prev_last + 0.2, curr_first - 1.2), 2)

        if idx + 1 < len(consolidated):
            next_first = consolidated[idx + 1]["first_t"]
            cand_next_peaks = [p for p in doorway_peaks if (item["last_t"] - 1.0) <= p <= (next_first + 1.2)]
            t_exit = cand_next_peaks[-1] if cand_next_peaks else round(max(item["last_t"] + 0.5, next_first - 1.2), 2)
            # Clamp pre-stair visit exit before staircase climb so upstairs callouts (e.g. Reading Nook) never bleed into downstairs
            if first_stair_climb_t is not None and item["first_t"] < first_stair_climb_t <= next_first:
                t_exit = min(t_exit, first_stair_climb_t)
        else:
            t_exit = max(duration_s, item["last_t"] + 2.0)

        t_exit = max(t_enter + 1.0, min(max(duration_s, t_enter + 1.0), t_exit))

        room_pts = [pt for pt in timeline if t_enter <= pt["t"] <= t_exit]
        if not room_pts and timeline:
            nearest = min(timeline, key=lambda pt: abs(pt["t"] - item["first_t"]))
            room_pts = [nearest]

        xs = [pt["x_ft"] for pt in room_pts] or [0.0]
        ys = [pt["y_ft"] for pt in room_pts] or [0.0]
        headings = [pt["heading_deg"] for pt in room_pts] or [0.0]
        ext_mean = float(np.mean([pt["exterior_score"] for pt in room_pts])) if room_pts else 0.0

        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        span_x = round(max_x - min_x, 2)
        span_y = round(max_y - min_y, 2)
        path_len = sum(
            math.hypot(room_pts[k]["x_ft"] - room_pts[k - 1]["x_ft"], room_pts[k]["y_ft"] - room_pts[k - 1]["y_ft"])
            for k in range(1, len(room_pts))
        )

        # 2x2 Quadrant L-shape trajectory detector: only trigger on genuinely large multi-wing rooms
        # where the camera traversed deep into 3 quadrants (two perpendicular wings) and left 1 corner empty.
        odom_l_shape = False
        odom_l_notch: str | None = None
        if span_x >= 16.0 and span_y >= 16.0 and path_len >= 38.0 and len(room_pts) >= 40:
            mid_x = (min_x + max_x) / 2.0
            mid_y = (min_y + max_y) / 2.0
            quad_counts = {"top-left": 0, "top-right": 0, "bottom-left": 0, "bottom-right": 0}
            for pt in room_pts:
                v_key = "top" if pt["y_ft"] >= mid_y else "bottom"
                h_key = "left" if pt["x_ft"] < mid_x else "right"
                quad_counts[f"{v_key}-{h_key}"] += 1
            total_q = float(len(room_pts))
            empty_q = [q for q, c in quad_counts.items() if (c / total_q) <= 0.01]
            active_q = [q for q, c in quad_counts.items() if (c / total_q) >= 0.16]
            if len(empty_q) == 1 and len(active_q) == 3:
                odom_l_shape = True
                odom_l_notch = empty_q[0]

        # Select dense sharp (low motion-blur) keyframes across all 8 compass octants proportional to room dwell time
        dwell_s = max(1.0, t_exit - t_enter)
        adaptive_frames = max(6, min(12, int(round(dwell_s / 2.5)) + 3))
        keyframes_meta = select_directional_keyframe_timestamps(room_pts, max_frames=adaptive_frames)

        # Collect sub-zones spoken during this visit window AND record their exact normalized (rel_x, rel_y) in the room!
        crossed_stairs_here = (
            first_stair_climb_t is not None
            and idx > 0
            and consolidated[idx - 1]["first_t"] < first_stair_climb_t <= item["first_t"]
        )
        sz_min_t = first_stair_climb_t if crossed_stairs_here else (t_enter - 0.6)
        sz_max_t = t_exit + 0.6
        visit_subzones: list[str] = []
        subzone_positions: dict[str, dict[str, float]] = {}
        for sz in subzone_hits:
            if sz_min_t <= sz["t"] <= sz_max_t:
                if sz["label"].lower() != item["area_name"].lower():
                    if sz["label"] not in visit_subzones:
                        visit_subzones.append(sz["label"])
                    if room_pts and sz["label"] not in subzone_positions:
                        nearest_pt = min(room_pts, key=lambda p: abs(p["t"] - sz["t"]))
                        rel_x = (nearest_pt["x_ft"] - min_x) / span_x if span_x >= 1.5 else 0.5
                        rel_y = (nearest_pt["y_ft"] - min_y) / span_y if span_y >= 1.5 else 0.5
                        subzone_positions[sz["label"]] = {
                            "rel_x": round(max(0.0, min(1.0, rel_x)), 2),
                            "rel_y": round(max(0.0, min(1.0, rel_y)), 2),
                        }

        # Assign explicit spoken door targets strictly to the single active room visit at dm["t"] (never bleeding into previous/next visit!)
        spoken_door_targets: list[str] = []
        for dm in explicit_door_mentions:
            if t_enter <= dm["t"] < t_exit or (idx == len(consolidated) - 1 and t_enter <= dm["t"] <= t_exit + 1.0):
                if dm["area_id"] != item["area_id"] and dm["area_id"] not in spoken_door_targets:
                    spoken_door_targets.append(dm["area_id"])

        visits.append(
            {
                "area_id": item["area_id"],
                "area_name": item["area_name"],
                "t_enter": round(t_enter, 2),
                "t_exit": round(t_exit, 2),
                "dwell_s": round(t_exit - t_enter, 2),
                "entry_heading_deg": headings[0],
                "exit_heading_deg": headings[-1],
                "centroid_x_ft": round(float(np.mean(xs)), 2),
                "centroid_y_ft": round(float(np.mean(ys)), 2),
                "traverse_span_x_ft": span_x,
                "traverse_span_y_ft": span_y,
                "walk_path_ft": round(path_len, 2),
                "exterior_score": round(ext_mean, 3),
                "odom_l_shape": odom_l_shape,
                "odom_l_notch": odom_l_notch,
                "sub_zones": visit_subzones,
                "subzone_positions": subzone_positions,
                "spoken_door_targets": spoken_door_targets,
                "narration": " ".join(dict.fromkeys(item["contexts"])),
                "keyframe_specs": keyframes_meta,
            }
        )

    # Compute directed transitions & spoken/odometry stair links between consecutive visits
    transitions: list[dict[str, Any]] = []
    stairs_detected: list[dict[str, Any]] = []
    hallway_aid = next(
        (str(a.get("id")) for a in area_list if "hall" in normalize_area_key(str(a.get("id") or a.get("name") or ""))),
        None,
    )

    for i in range(len(visits) - 1):
        v_from = visits[i]
        v_to = visits[i + 1]
        if v_from["area_id"] == v_to["area_id"]:
            continue

        dx = v_to["centroid_x_ft"] - v_from["centroid_x_ft"]
        dy = v_to["centroid_y_ft"] - v_from["centroid_y_ft"]
        disp_ft = math.hypot(dx, dy)
        if disp_ft >= 1.2:
            vec_deg = math.degrees(math.atan2(dx, -dy)) % 360.0
        else:
            vec_deg = v_to["entry_heading_deg"]

        # Include Whisper segments spanning the transition boundary between v_from exiting and v_to entering
        trans_win_start = max(v_from["t_enter"], v_from["t_exit"] - 3.0)
        trans_win_end = min(v_to["t_exit"], v_to["t_enter"] + 4.0)
        between_texts = [
            str(s.get("text") or "")
            for s in segments
            if isinstance(s, dict)
            and float(s.get("end") or 0.0) >= trans_win_start
            and float(s.get("start") or 0.0) <= trans_win_end
        ]
        nar_combined = (" ".join(between_texts) or v_to["narration"]).lower()
        v_to_low = v_to["narration"].lower()
        # Only fall back to egocentric spoken left/right relative to walker heading when odometry displacement is weak
        if disp_ft < 2.0:
            base_heading = float(v_from.get("exit_heading_deg") or 0.0)
            if "to the left" in v_to_low or "on the left" in v_to_low:
                vec_deg = (base_heading - 90.0) % 360.0
            elif "to the right" in v_to_low or "on the right" in v_to_low:
                vec_deg = (base_heading + 90.0) % 360.0

        wall_side = compass_sector_from_deg(vec_deg)

        has_stair_speech = any(
            kw in nar_combined
            for kw in ("i go upstairs", "going upstairs", "back stairs", "front stairs", "going up here")
        )
        has_stair_odom = any(
            not (st["end_s"] < trans_win_start or st["start_s"] > trans_win_end)
            for st in stair_intervals
        )

        is_stair_link = has_stair_speech or (has_stair_odom and "stairs" in nar_combined)
        if is_stair_link:
            # If the speaker stepped out of a dead-end bay/garage/bath ("walking through, I go upstairs, the back stairs"),
            # anchor the Ground-floor stairs to the indoor stair/mudroom/foyer hub rather than inside the garage!
            stair_origin_id = v_from["area_id"]
            norm_origin = normalize_area_key(stair_origin_id)
            if any(k in norm_origin for k in ("garage", "yard", "bath", "pool")):
                for prev_idx in range(i - 1, -1, -1):
                    cand_id = visits[prev_idx]["area_id"]
                    cand_norm = normalize_area_key(cand_id)
                    if not any(k in cand_norm for k in ("garage", "yard", "bath", "pool")):
                        stair_origin_id = cand_id
                        break

            transitions.append(
                {
                    "from": stair_origin_id,
                    "to": v_to["area_id"],
                    "side": wall_side,
                    "heading_deg": round(vec_deg, 1),
                    "type": "stairs",
                }
            )
            stairs_detected.append(
                {
                    "from_room": stair_origin_id,
                    "to_room": v_to["area_id"],
                    "direction": "up",
                    "ground_label": "Back Stairs (UP ↗)" if "back stairs" in nar_combined else "Stairs (UP ↗)",
                    "upper_label": "Stair Landing (DN ↙)",
                }
            )
            continue

        # On a corridor/upper floor, sibling rooms (e.g. laundry_room -> guest_room) connect via the hallway spine
        # unless one is an en-suite bath/closet of the other!
        both_post_stairs = first_stair_climb_t is not None and v_from["t_enter"] >= first_stair_climb_t and v_to["t_enter"] >= first_stair_climb_t
        n_from = normalize_area_key(v_from["area_id"])
        n_to = normalize_area_key(v_to["area_id"])
        is_ensuite_pair = ("master" in n_from and "master" in n_to) or ("guest" in n_from and "guest" in n_to)
        if both_post_stairs and hallway_aid and v_from["area_id"] != hallway_aid and v_to["area_id"] != hallway_aid and not is_ensuite_pair:
            is_across = any(
                kw in nar_combined
                for kw in ("across the hall", "across from", "other side of the hall", "opposite side")
            )
            transitions.append({"from": v_from["area_id"], "to": hallway_aid, "side": "bottom", "heading_deg": 180.0, "type": "door"})
            to_entry: dict[str, Any] = {
                "from": hallway_aid,
                "to": v_to["area_id"],
                "side": "bottom" if is_across else "top",
                "heading_deg": 180.0 if is_across else 0.0,
                "type": "door",
            }
            if is_across:
                to_entry["across_from"] = v_from["area_id"]
            transitions.append(to_entry)
            continue

        is_open = any(kw in v_to["narration"].lower() for kw in ("comprised of", "open to", "here is the great room"))
        conn_type = "open" if is_open else "door"

        transitions.append(
            {
                "from": v_from["area_id"],
                "to": v_to["area_id"],
                "side": wall_side,
                "heading_deg": round(vec_deg, 1),
                "type": conn_type,
            }
        )

    # Also emit explicit spoken door connections (e.g. Mudroom -> Powder Room / Downstairs Bath, Mudroom -> Backyard)
    seen_pairs = {(t["from"], t["to"]) for t in transitions} | {(t["to"], t["from"]) for t in transitions}
    for idx_v, v in enumerate(visits):
        base_h = v["entry_heading_deg"]
        for t_idx, target_aid in enumerate(v.get("spoken_door_targets") or []):
            if (v["area_id"], target_aid) in seen_pairs:
                continue
            seen_pairs.add((v["area_id"], target_aid))
            inferred_side = compass_sector_from_deg((base_h + 90.0 * (t_idx - 1)) % 360.0)
            transitions.append(
                {
                    "from": v["area_id"],
                    "to": target_aid,
                    "side": inferred_side,
                    "heading_deg": round((base_h + 90.0 * (t_idx - 1)) % 360.0, 1),
                    "type": "door",
                }
            )

    # Identify branch-only rooms (e.g. a powder room pointed out via "mudroom has a door, a powder room" without being entered)
    visited_set = {v["area_id"] for v in visits}
    branch_by_id: dict[str, dict[str, Any]] = {}
    for v in visits:
        v_is_outdoor = v.get("exterior_score", 0.0) >= 0.4 or "yard" in v["area_id"].lower()
        for target_aid in v.get("spoken_door_targets") or []:
            if target_aid in visited_set:
                continue
            existing = branch_by_id.get(target_aid)
            # Prefer indoor door hub (e.g. mudroom -> backyard) over exterior gate reference when anchoring
            if existing is None or (existing.get("hub_outdoor") and not v_is_outdoor):
                branch_by_id[target_aid] = {
                    "area_id": target_aid,
                    "hub_area_id": v["area_id"],
                    "hub_outdoor": v_is_outdoor,
                    "t_ref": v["t_enter"],
                }
    branch_only_rooms = list(branch_by_id.values())

    return {
        "visits": visits,
        "branch_only_rooms": branch_only_rooms,
        "transitions": transitions,
        "stairs": stairs_detected,
        "subzone_hits": subzone_hits,
    }


def select_directional_keyframe_timestamps(
    room_pts: list[dict[str, float]],
    max_frames: int = 8,
) -> list[dict[str, Any]]:
    """Pick sharpest (minimum motion-blur) timestamps spanning 8 compass octants (every 45°) and full dwell timeline."""
    if not room_pts:
        return []

    by_octant: dict[int, list[dict[str, float]]] = {i: [] for i in range(8)}
    for pt in room_pts:
        oct_idx = int(((pt["heading_deg"] + 22.5) % 360.0) // 45.0)
        by_octant[oct_idx].append(pt)

    chosen: list[dict[str, Any]] = []
    # 1. Pick the sharpest frame in each observed 45° compass octant (cardinals first, then diagonals)
    for oct_idx in (0, 2, 4, 6, 1, 3, 5, 7):
        if len(chosen) >= max_frames:
            break
        cands = by_octant[oct_idx]
        if not cands:
            continue
        best = min(cands, key=lambda p: p.get("blur", 0.0))
        sec = compass_sector_from_deg(best["heading_deg"])
        chosen.append(
            {
                "t": best["t"],
                "wall": sec,
                "cardinal": compass_cardinal_label(sec),
                "heading_deg": best["heading_deg"],
                "blur": best.get("blur", 0.0),
            }
        )

    # 2. Fill remaining slots up to max_frames across temporal buckets so start, middle, and end of every room are seen
    if len(chosen) < max_frames and len(room_pts) > len(chosen):
        min_gap = max(1.0, (room_pts[-1]["t"] - room_pts[0]["t"]) / float(max_frames + 1))
        for cand in sorted(room_pts, key=lambda p: p.get("blur", 0.0)):
            if len(chosen) >= max_frames:
                break
            if all(abs(cand["t"] - ex["t"]) >= min_gap for ex in chosen):
                sec = compass_sector_from_deg(cand["heading_deg"])
                chosen.append(
                    {
                        "t": cand["t"],
                        "wall": sec,
                        "cardinal": compass_cardinal_label(sec),
                        "heading_deg": cand["heading_deg"],
                        "blur": cand.get("blur", 0.0),
                    }
                )

    chosen.sort(key=lambda x: x["t"])
    return chosen


def extract_timestamped_keyframes_sync(
    video_path: str,
    output_dir: str,
    specs: list[dict[str, Any]],
    prefix: str = "room",
    scale_width: int = 672,
) -> list[dict[str, Any]]:
    """Extract sharp max-672px JPEG keyframes at exact timestamps using fast FFmpeg input-side -ss seek."""
    ffmpeg_bin = shutil.which("ffmpeg") or "/usr/bin/ffmpeg"
    if not os.path.isfile(video_path) or not os.path.exists(ffmpeg_bin) or not specs:
        return []

    os.makedirs(output_dir, exist_ok=True)
    hw_args = get_ffmpeg_hwaccel_args_sync()
    extracted: list[dict[str, Any]] = []
    max_dim = int(scale_width)

    for idx, sp in enumerate(specs):
        t_val = max(0.0, float(sp.get("t") or 0.0))
        out_path = os.path.join(output_dir, f"{prefix}_{idx:03d}_{int(t_val * 10):05d}.jpg")
        for extra_hw in ([hw_args, []] if hw_args else [[]]):
            cmd = [
                ffmpeg_bin,
                "-nostdin",
                "-v",
                "error",
                *extra_hw,
                "-ss",
                f"{t_val:.3f}",
                "-i",
                video_path,
                "-vf",
                f"scale={max_dim}:{max_dim}:force_original_aspect_ratio=decrease",
                "-frames:v",
                "1",
                "-q:v",
                "4",
                "-y",
                out_path,
            ]
            proc = subprocess.run(cmd, capture_output=True, timeout=20, check=False)
            if proc.returncode == 0 and os.path.isfile(out_path) and os.path.getsize(out_path) > 512:
                extracted.append({**sp, "path": out_path})
                break

    return extracted
