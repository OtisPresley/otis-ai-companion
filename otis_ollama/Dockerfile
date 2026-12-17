FROM ollama/ollama:latest

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    curl \
    ffmpeg \
    intel-media-va-driver \
    libgomp1 \
    libvulkan1 \
    mesa-va-drivers \
    mesa-vulkan-drivers \
    pciutils \
    python3 \
    python3-pip \
    && pip3 install --no-cache-dir --break-system-packages faster-whisper \
    && apt-get clean \
    && rm -rf /var/lib/apt/lists/*

COPY whisper_server.py /whisper_server.py
COPY run.sh /run.sh
RUN chmod a+x /run.sh /whisper_server.py

ENTRYPOINT ["/run.sh"]
