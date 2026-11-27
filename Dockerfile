# CSCI 599 HW3 assistant: Hermes gateway + hybrid routing proxy + userspace Tailscale.
# Base images are pinned by digest (resolved from the registries on 2026-11-13).
# No secrets in the image: everything sensitive comes from the environment at run time
# (Secret Manager on Cloud Run, `--env-file .env.container` locally).

FROM tailscale/tailscale:v1.104.4@sha256:ed6480b33c6eb67c9cbd203ed42b9fb57e361986725b6856def71b7a3d9e276c AS tailscale
FROM ghcr.io/astral-sh/uv:0.5.31@sha256:7bff3c3776ec467fc1437960f2c469d8beb30f536a6465a3350c647ccd260ec2 AS uv

# Hermes v0.21.5 requires Python >=3.11,<3.14 (Deploy Ref 6.1).
FROM python:3.13-slim-bookworm@sha256:a5a7017efc5969e00ae2b91c8eb0631049a569652aa4ffc4501769049ae45c72

# git: Hermes is fetched at a fixed tag. tini: PID 1, forwards SIGTERM and reaps orphans.
RUN apt-get update \
 && apt-get install -y --no-install-recommends git ca-certificates tini \
 && rm -rf /var/lib/apt/lists/*

# Tailscale binaries from the official image (Deploy Ref 4.1); uv to install Hermes from its lock file.
COPY --from=tailscale /usr/local/bin/tailscaled /usr/local/bin/tailscale /usr/local/bin/
COPY --from=uv /uv /usr/local/bin/uv

# Hermes at the tested release, exactly as locked (Deploy Ref 6.1: clone the tag, uv sync --frozen,
# --extra messaging for the Telegram adapter). The system Python is used; uv downloads none.
ARG HERMES_TAG=v2026.9.24
ENV UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1
RUN git clone --depth 1 --branch "${HERMES_TAG}" https://github.com/NousResearch/hermes-agent /opt/hermes-agent \
 && cd /opt/hermes-agent \
 && uv sync --frozen --extra messaging --no-dev --python /usr/local/bin/python3.13 \
 && rm -rf /root/.cache /opt/hermes-agent/.git

# Our code and configuration, owned by root and read-only for the agent user.
COPY router/ /app/router/
COPY hermes/ /app/hermes/
COPY skills/ /app/skills/
COPY personalization/SOUL.md /app/personalization/SOUL.md
COPY personalization/memories/ /app/personalization/memories/
COPY scripts/install_hermes_files.sh scripts/setup_cron_jobs.sh /app/scripts/
COPY container/ /app/container/

# Non-root user (R7). HERMES_HOME and the router log stay on the container's local disk;
# only snapshots go to the bucket mount at /mnt/agent-state.
RUN useradd --create-home --uid 1000 --shell /usr/sbin/nologin agent \
 && mkdir -p /mnt/agent-state && chown agent:agent /mnt/agent-state
USER agent
WORKDIR /home/agent
ENV HOME=/home/agent \
    HERMES_HOME=/home/agent/.hermes \
    ROUTER_LOG_DIR=/home/agent/router \
    A3_BUCKET_DIR=/mnt/agent-state \
    PATH=/opt/hermes-agent/.venv/bin:/usr/local/bin:/usr/bin:/bin \
    PYTHONUNBUFFERED=1 \
    API_SERVER_ENABLED=true \
    API_SERVER_HOST=127.0.0.1 \
    API_SERVER_PORT=8081

# Graders reach the agent through the web chat (container/web_ui.py) on 8080; Hermes' API server
# listens inside the container only (Assignment3_local_Gemma.pdf Part 1, Steps 3-5).
EXPOSE 8080
ENTRYPOINT ["/usr/bin/tini", "--", "python3", "/app/container/supervisor.py"]
