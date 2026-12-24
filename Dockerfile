# syntax=docker/dockerfile:1.7
# Translay: server (Python 3.12 + CTranslate2), OmniVoice voice engine (Python 3.11 + torch) and
# llama-server (llama.cpp with CUDA, for the agent) in one image with CUDA 12.8 and cuDNN 9.
# Needs an NVIDIA GPU and the NVIDIA Container Toolkit.
#
#   docker compose up -d            (see docker-compose.yml)
#   docker build -t translay .      (only the image)

ARG CUDA_IMAGE=nvidia/cuda:12.8.1-cudnn-runtime-ubuntu24.04
# llama.cpp: the same version as RELEASE in vt/llm.py (the build checks it). Without architectures, the ones
# ggml picks (with PTX for the newest); for a single GPU, e.g. GB10 / DGX Spark (sm_121, CUDA 12.9+):
#   --build-arg LLAMA_CUDA_IMAGE=nvidia/cuda:12.9.1-devel-ubuntu24.04 --build-arg LLAMA_CUDA_ARCHITECTURES=121a-real
ARG LLAMA_RELEASE=b12383
ARG LLAMA_CUDA_IMAGE=nvidia/cuda:12.8.1-devel-ubuntu24.04
ARG LLAMA_CUDA_ARCHITECTURES=

FROM ghcr.io/astral-sh/uv:0.13.0 AS uv
FROM node:22-bookworm-slim AS node

# llama-server with CUDA: the official releases Translay downloads are for Windows. A static binary
# (cudart and cuBLAS inside, libcuda comes from the driver), so it doesn't depend on the image's libraries.
FROM ${LLAMA_CUDA_IMAGE} AS llama
ARG LLAMA_RELEASE
ARG LLAMA_CUDA_ARCHITECTURES
RUN apt-get update \
 && apt-get install -y --no-install-recommends git cmake build-essential ca-certificates \
 && rm -rf /var/lib/apt/lists/*
RUN git clone --depth 1 --branch ${LLAMA_RELEASE} https://github.com/ggml-org/llama.cpp /llama
WORKDIR /llama
RUN cmake -S . -B build -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF -DGGML_STATIC=ON \
      -DGGML_CUDA=ON -DGGML_NATIVE=OFF -DLLAMA_CURL=OFF -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF \
      ${LLAMA_CUDA_ARCHITECTURES:+-DCMAKE_CUDA_ARCHITECTURES=$LLAMA_CUDA_ARCHITECTURES} \
 && cmake --build build -j"$(nproc)" --target llama-server \
 && install -m 755 build/bin/llama-server /usr/local/bin/llama-server

FROM ${CUDA_IMAGE}

ENV DEBIAN_FRONTEND=noninteractive \
    PYTHONUNBUFFERED=1 \
    PYTHONIOENCODING=utf-8 \
    UV_LINK_MODE=copy \
    UV_PYTHON_INSTALL_DIR=/opt/python \
    UV_COMPILE_BYTECODE=1 \
    HF_HOME=/models \
    HF_HUB_DISABLE_SYMLINKS_WARNING=1 \
    VIRTUAL_ENV=/opt/venv \
    PATH=/opt/venv/bin:$PATH

# ffmpeg: downloads, thumbnails and exporting · git: DeepFilterNet asks for it as it loads
# Node: YouTube's JS challenge (yt-dlp)
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg ca-certificates tini git \
 && rm -rf /var/lib/apt/lists/*
COPY --from=uv /uv /usr/local/bin/uv
COPY --from=node /usr/local/bin/node /usr/local/bin/node
COPY --from=llama /usr/local/bin/llama-server /usr/local/bin/llama-server

WORKDIR /app

# 1. voice engine in its own environment (vt/tts.py looks for it in .venvs/<engine>/bin/python)
RUN --mount=type=cache,target=/root/.cache/uv \
    uv venv -p 3.11 .venvs/omnivoice \
 && uv pip install -p .venvs/omnivoice/bin/python --torch-backend=cu128 omnivoice deepfilternet soundfile

# 2. server: the nvidia-* wheels of requirements.txt aren't needed, the image already has CUDA and cuDNN
COPY requirements.txt .
RUN --mount=type=cache,target=/root/.cache/uv \
    uv venv -p 3.12 /opt/venv \
 && grep -v '^nvidia-' requirements.txt > /tmp/req.txt \
 && uv pip install -p /opt/venv/bin/python -r /tmp/req.txt

# 3. code (data/ and the models go in volumes)
COPY run.py ./
COPY vt ./vt
COPY web ./web

# 4. the agent uses the llama-server above (vt/llm.py: installed())
ARG LLAMA_RELEASE
ENV TRANSLAY_LLAMA_SERVER=/usr/local/bin/llama-server
RUN grep -q "^RELEASE = \"${LLAMA_RELEASE}\"" vt/llm.py \
 || { echo "vt/llm.py uses another llama.cpp version: update LLAMA_RELEASE"; exit 1; }

VOLUME ["/app/data", "/models"]
EXPOSE 8765

HEALTHCHECK --interval=30s --timeout=5s --start-period=15m --retries=3 \
  CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/', timeout=4)" || exit 1

ENTRYPOINT ["/usr/bin/tini", "--", "python", "run.py"]
CMD ["--host", "0.0.0.0", "--no-browser"]
