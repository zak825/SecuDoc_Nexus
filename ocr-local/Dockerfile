# syntax=docker/dockerfile:1
# ローカル OCR サービス。ビルド対象（target）でエンジンを選ぶ。
#   docker build --target yomitoku  -t secudoc/ocr-local:yomitoku  .   # 精度重視（CC BY-NC-SA 4.0：非商用）
#   docker build --target tesseract -t secudoc/ocr-local:tesseract .   # 軽量（Apache 2.0）
# モデルの重みはビルド時に取得してイメージに含め、実行時はネットワークに出ない（HF_HUB_OFFLINE=1）。

ARG PYTHON_IMAGE=python:3.12.16-slim-bookworm

FROM ${PYTHON_IMAGE} AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1
RUN groupadd --system app && useradd --system --gid app --home-dir /app --no-create-home app
WORKDIR /app
HEALTHCHECK --interval=30s --timeout=5s --start-period=180s --retries=3 \
    CMD ["python", "-c", "import sys, urllib.request; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8080/health', timeout=4).status == 200 else 1)"]
EXPOSE 8080

# --- YomiToku（既定） ---
FROM base AS yomitoku
# OpenCV（YomiToku の依存）が使う共有ライブラリ。
RUN apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*
# PyTorch は CPU 版を先に入れる（CUDA 版は数 GB あるため）。GPU 構成では install.sh が
# TORCH_INDEX_URL=https://download.pytorch.org/whl/cu124 などを渡してビルドする。
ARG TORCH_INDEX_URL=https://download.pytorch.org/whl/cpu
RUN pip install --index-url "${TORCH_INDEX_URL}" torch torchvision
COPY requirements.txt requirements-yomitoku.txt ./
RUN pip install -r requirements-yomitoku.txt
COPY app ./app
ENV OCR_LOCAL_ENGINE=yomitoku \
    OCR_LOCAL_MODEL_DIR=/opt/models/yomitoku
# ビルド時にモデルを /opt/models/yomitoku に保存する（ここだけネットワークを使う）。
# 続けて Hub に出られない状態（HF_HUB_OFFLINE=1）で動くことを確かめ、一時的な Hub のキャッシュは消す。
# 実行時は Hub のキャッシュではなく保存したディレクトリを直接読む（huggingface_hub 2.x はオフライン時に
# Hub に無い config.json を探して失敗するため。P2-09 で確認）。
RUN mkdir -p /opt/models \
    && HF_HOME=/tmp/hf-cache python -m app.prefetch \
    && HF_HOME=/tmp/hf-empty HF_HUB_OFFLINE=1 python -m app.prefetch --verify \
    && rm -rf /tmp/hf-cache /tmp/hf-empty \
    && chown -R app:app /opt/models
ENV HF_HUB_OFFLINE=1 \
    TRANSFORMERS_OFFLINE=1
USER app
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]

# --- Tesseract（軽量構成） ---
FROM base AS tesseract
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-jpn \
    && rm -rf /var/lib/apt/lists/*
COPY requirements.txt requirements-tesseract.txt ./
RUN pip install -r requirements-tesseract.txt
COPY app ./app
ENV OCR_LOCAL_ENGINE=tesseract
RUN python -m app.prefetch
USER app
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8080", "--workers", "1"]
