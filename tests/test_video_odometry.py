"""Unit tests for local 8-FPS video odometry, room visit segmentation, and hardware auto-tuning."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
import pytest


def test_phase_corr_subpixel_shift_accuracy():
    """Verify 2D FFT phase correlation measures exact camera pan shifts and sign convention."""
    from custom_components.otis_ai.video_odometry import _phase_corr_shift_2d

    h, w = 144, 256
    win = np.outer(np.hanning(h), np.hanning(w)).astype(np.float32)
    rng = np.random.default_rng(42)
    base = rng.uniform(20.0, 220.0, size=(h, w)).astype(np.float32)
    # Pan camera right -> scene shifts left by -12 px and up by -4 px
    shifted = np.roll(np.roll(base, -12, axis=1), -4, axis=0)

    dx, dy, conf = _phase_corr_shift_2d(base, shifted, win)
    assert abs(dx - (-12.0)) < 0.35
    assert abs(dy - (-4.0)) < 0.35
    assert conf > 0.25


def test_segment_walkthrough_room_visits_and_stair_floor_split():
    """Verify word-timestamped speech + odometry segmentation separates distant sightings, stairs, and multi-wall keyframes."""
    from custom_components.otis_ai.video_odometry import segment_walkthrough_room_visits

    area_list = [
        {"id": "frontyard", "name": "Frontyard"},
        {"id": "foyer", "name": "Foyer"},
        {"id": "study", "name": "Study"},
        {"id": "mudroom", "name": "Mudroom"},
        {"id": "downstairs_bath", "name": "Downstairs Bath"},
        {"id": "backyard", "name": "Backyard"},
        {"id": "gym", "name": "Gym"},
    ]

    timeline = []
    for i in range(120):
        t = round(i * 1.0, 2)
        heading = float((i * 18) % 360)
        timeline.append(
            {
                "t": t,
                "heading_deg": heading,
                "x_ft": round(i * 0.4, 2),
                "y_ft": round(-i * 0.3, 2),
                "du": 1.0,
                "dv": 0.5,
                "pitch_deg": 0.0,
                "divergence": 0.2,
                "blur": float(i % 5),
                "hist_diff": 0.35 if t in (15.0, 30.0, 50.0, 80.0) else 0.02,
                "exterior_score": 0.65 if t < 15.0 else 0.05,
                "horiz_edge_ratio": 1.2 if 75.0 <= t <= 85.0 else 0.9,
            }
        )

    odometry = {
        "duration_s": 120.0,
        "timeline": timeline,
        "doorway_peaks": [15.0, 30.0, 50.0, 80.0],
        "stair_intervals": [{"start_s": 76.0, "end_s": 83.0, "direction": "up"}],
    }
    segments = [
        {"start": 0.0, "end": 14.0, "text": "Okay, this is the front yard and you can see the gate to the backyard."},
        {"start": 15.5, "end": 28.0, "text": "Going through the front door to the foyer."},
        {"start": 31.0, "end": 45.0, "text": "Wrap around to the study."},
        {"start": 51.0, "end": 74.0, "text": "Into the mudroom. The mudroom has a door to the backyard and a powder room."},
        {"start": 75.0, "end": 83.0, "text": "Walking through, I go upstairs, the back stairs."},
        {"start": 84.0, "end": 105.0, "text": "Going up here. This is the reading nook. This is the gym."},
    ]

    seg = segment_walkthrough_room_visits(odometry, segments, area_list)
    visited_ids = [v["area_id"] for v in seg["visits"]]
    # Distant sightings ("gate to the backyard", "has a door to the backyard and a powder room")
    # must be tracked as branch door targets off Mudroom rather than linear visits!
    assert visited_ids == ["frontyard", "foyer", "study", "mudroom", "gym"]
    branch_map = {b["area_id"]: b["hub_area_id"] for b in seg["branch_only_rooms"]}
    assert branch_map == {"backyard": "mudroom", "downstairs_bath": "mudroom"}

    # Staircase transition detected between mudroom/downstairs_bath and gym
    assert len(seg["stairs"]) >= 1
    assert seg["stairs"][0]["to_room"] == "gym"

    # Mudroom recorded backyard as an explicit spoken door target
    mud_visit = next(v for v in seg["visits"] if v["area_id"] == "mudroom")
    assert "backyard" in mud_visit["spoken_door_targets"]
    # Keyframes span multiple distinct compass wall headings
    walls = {kf["wall"] for kf in mud_visit["keyframe_specs"]}
    assert len(walls) >= 3


@pytest.mark.asyncio
async def test_hardware_auto_tuning_options_gpu_and_p_cores():
    """Verify LocalLLMManager auto-discovers GPU + P-cores and tunes Ollama num_gpu, num_thread, num_batch, and num_ctx."""
    from custom_components.otis_ai.local_llm import LocalLLMManager

    hass = SimpleNamespace(async_add_executor_job=lambda fn, *a: fn(*a))
    mgr = LocalLLMManager(hass, url="http://local-otis-ollama:11434", model="qwen2.5:3b")

    # 1. Discrete GPU -> always full GPU offload (num_gpu=999)
    discrete_hw = {
        "gpu_detected": True,
        "gpu_type": "NVIDIA CUDA GPU",
        "optimal_compute_threads": 6,
        "physical_cores": 10,
        "accelerators": {"nvidia_cuda": True, "dri_renders": []},
    }
    with patch.object(LocalLLMManager, "_probe_host_hardware_sync", return_value=discrete_hw):
        mgr._cached_hw_profile = None
        opts_short = await mgr.async_get_hardware_tuning_options(prompt_chars=900, max_tokens=512, has_images=False)
        assert opts_short["num_gpu"] == 999
        assert opts_short["num_thread"] == 6
        assert opts_short["num_batch"] == 512
        assert opts_short["num_ctx"] == 4096

    # 2. Shared-memory iGPU + AVX-VNNI multi-core CPU -> physical AVX-VNNI cores for text, Vulkan iGPU for vision images
    igpu_hw = {
        "gpu_detected": True,
        "gpu_type": "Vulkan/VA-API GPU (/dev/dri/renderD128) + AVX-VNNI int8",
        "optimal_compute_threads": 6,
        "physical_cores": 10,
        "accelerators": {"nvidia_cuda": False, "amd_rocm": False, "dri_renders": ["/dev/dri/renderD128"], "avx_vnni": True},
    }
    with patch.object(LocalLLMManager, "_probe_host_hardware_sync", return_value=igpu_hw):
        mgr._cached_hw_profile = None
        opts_txt = await mgr.async_get_hardware_tuning_options(prompt_chars=900, max_tokens=512, has_images=False)
        assert opts_txt["num_gpu"] == 0
        assert opts_txt["num_thread"] == 10

        opts_vis = await mgr.async_get_hardware_tuning_options(prompt_chars=12000, max_tokens=2048, has_images=True)
        assert opts_vis["num_gpu"] == 999
        assert opts_vis["num_ctx"] == 8192
