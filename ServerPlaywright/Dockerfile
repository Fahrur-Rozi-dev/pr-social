FROM python:3.12-slim-bookworm

ENV PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    DEBIAN_FRONTEND=noninteractive

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        ca-certificates curl gnupg xvfb x11vnc novnc websockify fluxbox \
        libnss3 libatk1.0-0 libatk-bridge2.0-0 libcups2 libdrm2 libxkbcommon0 \
        libxcomposite1 libxdamage1 libxfixes3 libxrandr2 libgbm1 libasound2 \
        libpango-1.0-0 libcairo2 fonts-liberation procps libatomic1 \
    && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
    && curl -fsSL https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb -o /tmp/google-chrome-stable.deb \
    && apt-get install -y --no-install-recommends /tmp/google-chrome-stable.deb \
    && rm -f /tmp/google-chrome-stable.deb \
    && apt-get install -y --no-install-recommends nodejs \
    && npm install -g @jackwener/opencli@2.1.0 \
    && rm -rf /var/lib/apt/lists/*

# Main-process browser only. OpenCLI's own daemon stays on localhost; this
# image never publishes port 19825.
RUN mkdir -p /data/chrome-profiles /data/work /run/opencli

WORKDIR /srv/worker

COPY requirements.txt ./requirements.txt
RUN pip install -r requirements.txt

COPY . ./

# Sensible non-root runtime. Chrome will additionally use --no-sandbox and a
# per-account --user-data-dir under /data/chrome-profiles.
RUN useradd --create-home --uid 10001 worker \
    && chown -R worker:worker /srv/worker /data

USER worker

EXPOSE 6080 8000

# Override in compose per account/task. The entrypoint starts Xvfb + optional
# noVNC, the OpenCLI daemon check, then the Python worker.
CMD ["python", "-m", "worker.main"]
