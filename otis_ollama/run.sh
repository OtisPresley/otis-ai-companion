#!/bin/bash
set -e

mkdir -p /share/ollama/models /share/ollama/whisper
export OLLAMA_MODELS="/share/ollama/models"
export WHISPER_MODELS_DIR="/share/ollama/whisper"
export OLLAMA_HOST="0.0.0.0:11434"
export WHISPER_PORT="11435"
export OLLAMA_FLASH_ATTENTION="1"
export OLLAMA_KV_CACHE_TYPE="q8_0"
export OLLAMA_NO_CLOUD="1"

DEFAULT_MODEL="qwen2.5:3b"
DEFAULT_VISION_MODEL="qwen2.5vl:3b"
WHISPER_MODEL="small.en"
KEEP_ALIVE="30m"
NUM_PARALLEL="1"

if [ -f /data/options.json ]; then
    PARSED_MODEL=$(grep -o '"default_model"[[:space:]]*:[[:space:]]*"[^"]*"' /data/options.json | sed 's/.*"default_model"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/' || true)
    PARSED_VMODEL=$(grep -o '"default_vision_model"[[:space:]]*:[[:space:]]*"[^"]*"' /data/options.json | sed 's/.*"default_vision_model"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/' || true)
    PARSED_WMODEL=$(grep -o '"whisper_model"[[:space:]]*:[[:space:]]*"[^"]*"' /data/options.json | sed 's/.*"whisper_model"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/' || true)
    PARSED_KA=$(grep -o '"keep_alive"[[:space:]]*:[[:space:]]*"[^"]*"' /data/options.json | sed 's/.*"keep_alive"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/' || true)
    PARSED_NP=$(grep -o '"num_parallel"[[:space:]]*:[[:space:]]*[0-9]*' /data/options.json | sed 's/.*"num_parallel"[[:space:]]*:[[:space:]]*\([0-9]*\).*/\1/' || true)
    [ -n "$PARSED_MODEL" ] && DEFAULT_MODEL="$PARSED_MODEL"
    [ -n "$PARSED_VMODEL" ] && DEFAULT_VISION_MODEL="$PARSED_VMODEL"
    [ -n "$PARSED_WMODEL" ] && WHISPER_MODEL="$PARSED_WMODEL"
    [ -n "$PARSED_KA" ] && KEEP_ALIVE="$PARSED_KA"
    [ -n "$PARSED_NP" ] && NUM_PARALLEL="$PARSED_NP"
fi

export OLLAMA_KEEP_ALIVE="$KEEP_ALIVE"
export OLLAMA_NUM_PARALLEL="$NUM_PARALLEL"
export OTIS_WHISPER_MODEL="$WHISPER_MODEL"

# Dynamic Hardware Acceleration Detection (CUDA -> ROCm -> Vulkan iGPU/dGPU -> CPU)
ACCEL_DESC="CPU"
if ls /dev/nvidia[0-9]* >/dev/null 2>&1; then
    ACCEL_DESC="NVIDIA CUDA GPU"
elif [ -e /dev/kfd ]; then
    ACCEL_DESC="AMD ROCm GPU"
elif ls /dev/dri/renderD* >/dev/null 2>&1; then
    export OLLAMA_VULKAN="1"
    export OLLAMA_IGPU_ENABLE="1"
    ACCEL_DESC="Vulkan GPU/iGPU ($(ls /dev/dri/renderD* | tr '\n' ' '))"
fi

echo "[Otis Edge AI] Hardware Acceleration: ${ACCEL_DESC}"
echo "[Otis Edge AI] Starting Local Faster-Whisper STT sidecar on 0.0.0.0:${WHISPER_PORT} (Model: ${WHISPER_MODEL})..."
python3 /whisper_server.py &

echo "[Otis Edge AI] Starting Ollama Server on 0.0.0.0:11434 (Models: ${OLLAMA_MODELS}, Text: ${DEFAULT_MODEL}, Vision: ${DEFAULT_VISION_MODEL}, Keep-Alive: ${KEEP_ALIVE})..."
ollama serve &
SERVER_PID=$!

# Ensure default text model & local Whisper weights are cached on disk without occupying idle RAM
(
    for i in $(seq 1 30); do
        if ollama list >/dev/null 2>&1; then
            break
        fi
        sleep 1
    done
    if [ -n "$DEFAULT_MODEL" ]; then
        if ! ollama list 2>/dev/null | grep -q "^${DEFAULT_MODEL}"; then
            echo "[Otis Edge AI] Pulling default edge text model: ${DEFAULT_MODEL}..."
            ollama pull "$DEFAULT_MODEL" || true
        fi
    fi
    # Pre-cache Faster-Whisper weights once to /share/ollama/whisper so offline transcription starts instantly
    python3 -c "
import os
from faster_whisper.utils import download_model
m = os.environ.get('OTIS_WHISPER_MODEL', 'small.en')
d = os.environ.get('WHISPER_MODELS_DIR', '/share/ollama/whisper')
os.makedirs(d, exist_ok=True)
download_model(m, cache_dir=d)
print(f'[Otis Edge AI] Cached Faster-Whisper weights for {m} in {d}')
" || true
) &

wait "$SERVER_PID"
