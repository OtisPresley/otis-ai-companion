"""Privacy boundary and local hardware-acceleration tests for Otis AI Companion."""
from __future__ import annotations

from pathlib import Path
import re
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

FORBIDDEN_CLOUD_MEDIA_PATTERNS = (
    re.compile(r"generativelanguage\.googleapis\.com", re.IGNORECASE),
    re.compile(r"api\.openai\.com", re.IGNORECASE),
    re.compile(r"api\.anthropic\.com", re.IGNORECASE),
    re.compile(r"['\"]ai_task['\"]\s*,\s*['\"]generate_data['\"]", re.IGNORECASE),
    re.compile(r"def\s+_get_gemini_(?:credentials|api_key)\b"),
)


def _scan_source_text_for_boundary_violations(text: str) -> list[str]:
    """Return all forbidden cloud media/direct-API patterns found in source text."""
    hits: list[str] = []
    for pat in FORBIDDEN_CLOUD_MEDIA_PATTERNS:
        m = pat.search(text)
        if m:
            hits.append(m.group(0))
    return hits


def test_zero_exclusion_local_vs_cloud_privacy_boundaries():
    """Prove scan catches known-bad cloud leaks AND verify zero violations across all .py/.js files."""
    # 1. Prove the scanner catches every forbidden cloud media/direct-API pattern on synthetic bad inputs
    known_bad_samples = [
        'url = "https://generativelanguage.googleapis.com/v1beta/models/gemini:generateContent"',
        'endpoint = "https://api.openai.com/v1/chat/completions"',
        'endpoint = "https://api.anthropic.com/v1/messages"',
        'await hass.services.async_call("ai_task", "generate_data", payload)',
        "def _get_gemini_api_key(self):",
    ]
    for bad in known_bad_samples:
        assert _scan_source_text_for_boundary_violations(bad), f"Scanner failed to catch bad sample: {bad}"

    # 2. Scan every .py and .js file in custom_components/otis_ai with zero exclusions
    comp_root = Path(__file__).resolve().parents[1] / "custom_components" / "otis_ai"
    scanned_count = 0
    violations: list[str] = []
    for path in sorted(comp_root.rglob("*")):
        if not path.is_file() or path.suffix not in (".py", ".js"):
            continue
        scanned_count += 1
        content = path.read_text(encoding="utf-8")
        file_hits = _scan_source_text_for_boundary_violations(content)
        for h in file_hits:
            violations.append(f"{path.relative_to(comp_root)}: {h}")

    assert scanned_count >= 30
    assert violations == [], f"Privacy boundary violations found: {violations}"


@pytest.mark.asyncio
async def test_local_whisper_transcription_and_hardware_accelerators(tmp_path):
    """Verify LocalLLMManager probes accelerators and transcribes audio locally without cloud calls."""
    from custom_components.otis_ai.local_llm import LocalLLMManager, get_ffmpeg_hwaccel_args_sync

    with patch("custom_components.otis_ai.local_llm.glob.glob") as mock_glob:
        mock_glob.side_effect = lambda pat: ["/dev/dri/renderD128"] if "renderD" in pat else []
        assert get_ffmpeg_hwaccel_args_sync() == ["-hwaccel", "vaapi", "-hwaccel_device", "/dev/dri/renderD128"]

    audio_file = tmp_path / "clip.mp3"
    audio_file.write_bytes(b"FAKE_MP3_AUDIO_DATA")

    hass = SimpleNamespace(
        async_add_executor_job=lambda fn, *a: fn(*a),
        config_entries=SimpleNamespace(async_entries=lambda _d: []),
    )
    mgr = LocalLLMManager(hass, url="http://local-otis-ollama:11434", model="qwen2.5:3b")
    mgr.async_unload_models = AsyncMock(return_value=["qwen2.5:3b"])

    fake_resp = MagicMock()
    fake_resp.status = 200
    fake_resp.json = AsyncMock(
        return_value={
            "success": True,
            "text": "Entering the foyer and straight ahead into the great room.",
            "segments": [
                {
                    "start": 0.0,
                    "end": 3.4,
                    "text": "Entering the foyer and straight ahead into the great room.",
                    "words": [{"start": 0.0, "end": 0.6, "word": "Entering", "probability": 0.99}],
                }
            ],
        }
    )
    cm = MagicMock()
    cm.__aenter__ = AsyncMock(return_value=fake_resp)
    cm.__aexit__ = AsyncMock(return_value=False)

    mock_session = MagicMock()
    mock_session.post = MagicMock(return_value=cm)
    mgr._get_session = MagicMock(return_value=mock_session)

    res = await mgr.async_transcribe_audio_local(
        str(audio_file),
        initial_prompt="Foyer, Great Room",
        word_timestamps=True,
        unload_after=True,
    )
    assert res["success"] is True
    assert "foyer" in res["text"].lower()
    assert len(res["segments"]) == 1
    mgr.async_unload_models.assert_awaited_once()
    called_url = mock_session.post.call_args.args[0]
    assert called_url.startswith("http://local-otis-ollama:11435/transcribe")


@pytest.mark.asyncio
async def test_floorplan_regenerate_preserves_existing_layout_when_local_ai_unavailable(tmp_path):
    """Verify reanalyze_walkthrough refuses to wipe existing floorplan metadata when local AI is unavailable."""
    from custom_components.otis_ai.floorplan_parser import FloorplanParser

    media_dir = tmp_path / ".storage" / "otis_ai" / "media"
    media_dir.mkdir(parents=True)
    (media_dir / "walkthrough_upload.mp4").write_bytes(b"0000")

    hass = MagicMock()
    hass.config.path = lambda *parts: str(tmp_path.joinpath(*parts))
    hass.data = {"otis_ai": {}}
    hass.async_add_executor_job = AsyncMock(side_effect=lambda fn, *a: fn(*a))

    fp = FloorplanParser(hass)
    fp._initialized = True
    fp._metadata = {
        "custom_layout": {"rooms": [{"id": "foyer", "x": 470, "y": 445, "width": 140, "height": 140}], "badges": []},
        "walkthrough_features": {"stairs": [{"room": "mudroom", "direction": "up"}]},
    }

    res = await fp.async_generate_svg_floorplan(
        {"areas": {"foyer": {"name": "Foyer", "entities": []}}, "entities": []},
        reset_layout=True,
        reanalyze_walkthrough=True,
    )
    assert res["success"] is False
    assert len(fp._metadata["custom_layout"]["rooms"]) == 1
    assert len(fp._metadata["walkthrough_features"]["stairs"]) == 1
