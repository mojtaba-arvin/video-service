# syntax=docker/dockerfile:1.7
ARG PYTHON_BASE=python:3.9-slim-bookworm
FROM ${PYTHON_BASE}

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/workspace/video-streaming

ARG REQUIREMENTS_FILE=requirements-integration-py39.txt

WORKDIR /workspace

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

COPY ${REQUIREMENTS_FILE} /workspace/requirements.txt
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip install --requirement /workspace/requirements.txt

COPY video-streaming /workspace/video-streaming
COPY docs /workspace/docs
COPY scripts/run_durable_dispatch_acceptance.py /workspace/scripts/run_durable_dispatch_acceptance.py

RUN cp video-streaming/video_streaming/.env.example video-streaming/video_streaming/.env \
    && cd video-streaming/scripts \
    && sh generate_grpc_codes.sh

ENTRYPOINT ["python", "/workspace/scripts/run_durable_dispatch_acceptance.py"]
