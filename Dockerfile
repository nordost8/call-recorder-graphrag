# CPU server image. Capture backends are not installed; run the agent on the machine
# that has the microphone. The GPU profile in docker-compose.yml rebuilds with EXTRAS=gpu.
FROM python:3.12-slim

RUN apt-get update \
    && apt-get install -y --no-install-recommends ffmpeg \
    && rm -rf /var/lib/apt/lists/*

RUN useradd --create-home --uid 10001 --shell /usr/sbin/nologin dictaphone

WORKDIR /app
COPY pyproject.toml README.md LICENSE ./
COPY src ./src
COPY deploy/healthcheck.py /usr/local/bin/dictaphone-healthcheck

ARG EXTRAS=
RUN if [ -n "$EXTRAS" ]; then pip install --no-cache-dir ".[${EXTRAS}]"; \
    else pip install --no-cache-dir .; fi \
    && mkdir -p /data/state \
    && chown -R dictaphone:dictaphone /data

ENV DICTAPHONE_HOST=0.0.0.0 \
    DICTAPHONE_PORT=8765 \
    DICTAPHONE_DATA_DIR=/data \
    DICTAPHONE_STATE_DIR=/data/state \
    DICTAPHONE_CONFIG=/data/config.toml \
    DICTAPHONE_OPEN_BROWSER=false

USER dictaphone
EXPOSE 8765
VOLUME /data

# A non-loopback bind requires a bearer token. Read it from the environment or
# from the config file written on first start (ensure_remote_token).
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "/usr/local/bin/dictaphone-healthcheck"]

CMD ["dictaphone", "server"]
