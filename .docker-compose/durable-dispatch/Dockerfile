# syntax=docker/dockerfile:1.7
FROM python:3.9-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONPATH=/workspace/video-streaming

WORKDIR /workspace

COPY requirements-integration-py39.txt /workspace/requirements-integration-py39.txt
RUN --mount=type=cache,target=/root/.cache/pip \
    python -m pip install --requirement /workspace/requirements-integration-py39.txt

COPY video-streaming /workspace/video-streaming
COPY scripts/run_durable_dispatch_acceptance.py /workspace/scripts/run_durable_dispatch_acceptance.py

RUN cp video-streaming/video_streaming/.env.example video-streaming/video_streaming/.env \
    && cd video-streaming/scripts \
    && sh generate_grpc_codes.sh \
    && rm -f ../video_streaming/.env

ENTRYPOINT ["python", "/workspace/scripts/run_durable_dispatch_acceptance.py"]
