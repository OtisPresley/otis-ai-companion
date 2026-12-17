#!/usr/bin/env python3
"""100% Local Offline Faster-Whisper STT & Hardware Accelerator Sidecar for Otis Edge AI.

Provides word-timestamped speech transcription over local HTTP (port 11435) with
automatic GPU/AVX-VNNI selection, strict payload byte caps, and on-demand RAM
unloading so Vision VLM sweeps have maximum available memory.
"""
from __future__ import annotations

import gc
import glob
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
import subprocess
import tempfile
import threading
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

import numpy as np

logging.basicConfig(
    level=logging.INFO,
    format="[Otis Local Whisper] %(asctime)s %(levelname)s: %(message)s",
)
_LOGGER = logging.getLogger("otis_whisper")

MAX_UPLOAD_BYTES = 104_857_600  # 100 MiB strict upload cap
DEFAULT_MODEL = os.environ.get("OTIS_WHISPER_MODEL", "small.en")
MODELS_DIR = os.environ.get("WHISPER_MODELS_DIR", "/share/ollama/whisper")
PORT = int(os.environ.get("WHISPER_PORT", "11435"))
IDLE_UNLOAD_SECONDS = 90.0

_MODEL_LOCK = threading.Lock()
_LOADED_MODEL: Any = None
_LOADED_MODEL_NAME: str | None = None
_LAST_USED_TS: float = 0.0


def detect_hardware_accelerators() -> dict[str, Any]:
    """Detect local GPU, iGPU (Vulkan/VA-API), TPU, NPU/DPU, and CPU vector accelerators."""
    has_nvidia = bool(glob.glob("/dev/nvidia[0-9]*"))
    has_rocm = os.path.exists("/dev/kfd")
    dri_renders = sorted(glob.glob("/dev/dri/renderD*"))
    has_coral_pcie = bool(glob.glob("/dev/apex_*"))
    has_hailo = bool(glob.glob("/dev/hailo*"))
    has_npu_accel = bool(glob.glob("/dev/accel/accel*") or glob.glob("/dev/rknpu*"))

    cpu_flags: set[str] = set()
    cpu_model = ""
    try:
        with open("/proc/cpuinfo", encoding="utf-8", errors="ignore") as f:
            for line in f:
                low = line.lower()
                if not cpu_model and low.startswith("model name"):
                    cpu_model = line.split(":", 1)[-1].strip()
                elif low.startswith(("flags", "features")):
                    cpu_flags.update(line.split(":", 1)[-1].strip().split())
    except OSError:
        pass

    has_avx_vnni = "avx_vnni" in cpu_flags or "avx512_vnni" in cpu_flags
    has_avx2 = "avx2" in cpu_flags
    has_neon = "asimd" in cpu_flags or "neon" in cpu_flags

    whisper_device = "cuda" if has_nvidia else "cpu"
    whisper_compute = "float16" if has_nvidia else "int8"

    ollama_accel = (
        "cuda"
        if has_nvidia
        else "rocm"
        if has_rocm
        else "vulkan"
        if (dri_renders and os.environ.get("OLLAMA_VULKAN") == "1")
        else "cpu"
    )

    return {
        "ollama_backend": ollama_accel,
        "ollama_vulkan_enabled": os.environ.get("OLLAMA_VULKAN") == "1",
        "nvidia_cuda": has_nvidia,
        "amd_rocm": has_rocm,
        "dri_render_nodes": dri_renders,
        "vaapi_available": bool(dri_renders),
        "coral_edgetpu_pcie": has_coral_pcie,
        "hailo_npu": has_hailo,
        "npu_accel": has_npu_accel,
        "cpu_model": cpu_model,
        "cpu_threads": os.cpu_count() or 4,
        "cpu_avx_vnni": has_avx_vnni,
        "cpu_avx2": has_avx2,
        "cpu_arm_neon": has_neon,
        "whisper_device": whisper_device,
        "whisper_compute_type": whisper_compute,
    }


def _unload_model_locked() -> bool:
    """Unload Whisper model inside _MODEL_LOCK and reclaim memory."""
    global _LOADED_MODEL, _LOADED_MODEL_NAME
    if _LOADED_MODEL is not None:
        name = _LOADED_MODEL_NAME
        _LOADED_MODEL = None
        _LOADED_MODEL_NAME = None
        gc.collect()
        _LOGGER.info("Unloaded Faster-Whisper model '%s' from RAM.", name)
        return True
    return False


def _get_or_load_model_locked(model_name: str) -> tuple[Any, dict[str, Any]]:
    """Load or reuse Faster-Whisper model with optimal hardware acceleration."""
    global _LOADED_MODEL, _LOADED_MODEL_NAME, _LAST_USED_TS
    from faster_whisper import WhisperModel

    hw = detect_hardware_accelerators()
    if _LOADED_MODEL is not None and _LOADED_MODEL_NAME == model_name:
        _LAST_USED_TS = time.monotonic()
        return _LOADED_MODEL, hw

    _unload_model_locked()
    os.makedirs(MODELS_DIR, exist_ok=True)
    device = hw["whisper_device"]
    compute_type = hw["whisper_compute_type"]
    cpu_threads = max(2, min(10, (os.cpu_count() or 4) - 2))
    slug = model_name.replace("/", "--")
    has_local_cache = bool(glob.glob(os.path.join(MODELS_DIR, f"*{slug}*", "snapshots", "*")))

    t0 = time.perf_counter()
    _LOGGER.info(
        "Loading Faster-Whisper '%s' (device=%s, compute_type=%s, threads=%d, local_only=%s)...",
        model_name,
        device,
        compute_type,
        cpu_threads,
        has_local_cache,
    )
    try:
        model = WhisperModel(
            model_name,
            device=device,
            compute_type=compute_type,
            cpu_threads=cpu_threads,
            download_root=MODELS_DIR,
            local_files_only=has_local_cache,
        )
    except Exception as err:
        if device != "cpu":
            _LOGGER.warning("GPU Whisper init failed (%s), falling back to CPU int8", err)
            model = WhisperModel(
                model_name,
                device="cpu",
                compute_type="int8",
                cpu_threads=cpu_threads,
                download_root=MODELS_DIR,
            )
            hw["whisper_device"] = "cpu"
            hw["whisper_compute_type"] = "int8"
        else:
            raise

    _LOADED_MODEL = model
    _LOADED_MODEL_NAME = model_name
    _LAST_USED_TS = time.monotonic()
    _LOGGER.info("Loaded Faster-Whisper '%s' in %.2fs", model_name, time.perf_counter() - t0)
    return model, hw


def _idle_watchdog() -> None:
    """Background daemon that frees Whisper RAM after IDLE_UNLOAD_SECONDS of inactivity."""
    while True:
        time.sleep(15.0)
        with _MODEL_LOCK:
            if _LOADED_MODEL is not None and (time.monotonic() - _LAST_USED_TS) > IDLE_UNLOAD_SECONDS:
                _unload_model_locked()


class WhisperRequestHandler(BaseHTTPRequestHandler):
    """HTTP handler for /health, /unload, and /transcribe."""

    def log_message(self, fmt: str, *args: Any) -> None:
        _LOGGER.debug(fmt, *args)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(raw)
        self.close_connection = True

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path in ("/health", "/"):
            hw = detect_hardware_accelerators()
            self._send_json(
                200,
                {
                    "status": "ok",
                    "service": "otis_edge_whisper",
                    "default_model": DEFAULT_MODEL,
                    "loaded_model": _LOADED_MODEL_NAME,
                    "models_dir": MODELS_DIR,
                    "hardware": hw,
                },
            )
            return
        self._send_json(404, {"error": "Not found"})

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)

        if parsed.path == "/unload":
            with _MODEL_LOCK:
                unloaded = _unload_model_locked()
            self._send_json(200, {"success": True, "unloaded": unloaded})
            return

        if parsed.path != "/transcribe":
            self._send_json(404, {"error": "Not found"})
            return

        content_len_str = self.headers.get("Content-Length")
        if not content_len_str:
            self._send_json(400, {"success": False, "error": "Missing Content-Length header"})
            return
        try:
            content_len = int(content_len_str)
        except ValueError:
            self._send_json(400, {"success": False, "error": "Invalid Content-Length"})
            return

        if content_len <= 0:
            self._send_json(400, {"success": False, "error": "Empty audio payload"})
            return
        if content_len > MAX_UPLOAD_BYTES:
            self._send_json(413, {"success": False, "error": "Audio payload exceeds 100 MiB cap"})
            return

        model_name = (query.get("model", [DEFAULT_MODEL])[0] or DEFAULT_MODEL).strip()
        word_ts = query.get("word_timestamps", ["1"])[0].lower() not in ("0", "false", "no")
        vad_filter = query.get("vad_filter", ["1"])[0].lower() not in ("0", "false", "no")
        unload_after = query.get("unload", ["1"])[0].lower() not in ("0", "false", "no")
        try:
            beam_size = max(1, min(10, int(query.get("beam_size", ["5"])[0])))
        except ValueError:
            beam_size = 5
        initial_prompt = (self.headers.get("X-Whisper-Prompt") or "").strip() or None

        suffix = ".mp3" if "mpeg" in (self.headers.get("Content-Type") or "").lower() else ".wav"
        tmp_path = None
        try:
            with tempfile.NamedTemporaryFile(prefix="otis_stt_", suffix=suffix, delete=False) as tf:
                tmp_path = tf.name
                remaining = content_len
                total_read = 0
                while remaining > 0:
                    chunk = self.rfile.read(min(65536, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    total_read += len(chunk)
                    if total_read > MAX_UPLOAD_BYTES:
                        self._send_json(413, {"success": False, "error": "Audio payload exceeds 100 MiB cap"})
                        return
                    tf.write(chunk)

            t0 = time.perf_counter()
            ff_proc = subprocess.run(
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-i",
                    tmp_path,
                    "-vn",
                    "-f",
                    "s16le",
                    "-acodec",
                    "pcm_s16le",
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-",
                ],
                capture_output=True,
                check=False,
                timeout=60,
            )
            if ff_proc.returncode != 0 or not ff_proc.stdout:
                err_detail = (ff_proc.stderr or b"").decode("utf-8", "ignore").strip()[:240]
                self._send_json(400, {"success": False, "error": f"FFmpeg audio decode failed: {err_detail}"})
                return
            audio_np = np.frombuffer(ff_proc.stdout, dtype=np.int16).astype(np.float32) / 32768.0

            with _MODEL_LOCK:
                model, hw = _get_or_load_model_locked(model_name)
                segments_gen, info = model.transcribe(
                    audio_np,
                    beam_size=beam_size,
                    word_timestamps=word_ts,
                    vad_filter=vad_filter,
                    vad_parameters={"min_silence_duration_ms": 350},
                    initial_prompt=initial_prompt,
                    condition_on_previous_text=True,
                )
                segments_out: list[dict[str, Any]] = []
                text_parts: list[str] = []
                for seg in segments_gen:
                    seg_txt = (seg.text or "").strip()
                    if seg_txt:
                        text_parts.append(seg_txt)
                    words_list: list[dict[str, Any]] = []
                    if word_ts and getattr(seg, "words", None):
                        for w in seg.words:
                            words_list.append(
                                {
                                    "start": round(float(w.start), 2),
                                    "end": round(float(w.end), 2),
                                    "word": str(w.word or "").strip(),
                                    "probability": round(float(getattr(w, "probability", 1.0)), 3),
                                }
                            )
                    segments_out.append(
                        {
                            "start": round(float(seg.start), 2),
                            "end": round(float(seg.end), 2),
                            "text": seg_txt,
                            "words": words_list,
                        }
                    )

                global _LAST_USED_TS
                _LAST_USED_TS = time.monotonic()
                if unload_after:
                    _unload_model_locked()

            elapsed = round(time.perf_counter() - t0, 2)
            full_text = " ".join(text_parts).strip()
            _LOGGER.info(
                "Transcribed %.1fs audio in %.2fs (%d segments, model=%s, device=%s/%s)",
                float(getattr(info, "duration", 0.0) or 0.0),
                elapsed,
                len(segments_out),
                model_name,
                hw["whisper_device"],
                hw["whisper_compute_type"],
            )
            self._send_json(
                200,
                {
                    "success": True,
                    "text": full_text,
                    "segments": segments_out,
                    "language": getattr(info, "language", "en"),
                    "duration_s": round(float(getattr(info, "duration", 0.0) or 0.0), 2),
                    "processing_time_s": elapsed,
                    "model": model_name,
                    "hardware": hw,
                },
            )
        except Exception as err:
            _LOGGER.exception("Local Whisper transcription failed: %s", err)
            self._send_json(500, {"success": False, "error": str(err)})
        finally:
            if tmp_path and os.path.exists(tmp_path):
                try:
                    os.remove(tmp_path)
                except OSError:
                    pass


def main() -> None:
    os.makedirs(MODELS_DIR, exist_ok=True)
    wd = threading.Thread(target=_idle_watchdog, daemon=True)
    wd.start()
    server = ThreadingHTTPServer(("0.0.0.0", PORT), WhisperRequestHandler)
    hw = detect_hardware_accelerators()
    _LOGGER.info(
        "Listening on 0.0.0.0:%d (default_model=%s, whisper=%s/%s, ollama_backend=%s, avx_vnni=%s)",
        PORT,
        DEFAULT_MODEL,
        hw["whisper_device"],
        hw["whisper_compute_type"],
        hw["ollama_backend"],
        hw["cpu_avx_vnni"],
    )
    server.serve_forever()


if __name__ == "__main__":
    main()
