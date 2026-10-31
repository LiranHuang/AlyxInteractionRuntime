FROM node:24.18.0-bookworm-slim

ARG OPENCLAW_VERSION=2026.10.5

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    QQAGENT_REPO_ROOT=/opt/alyx \
    OPENCLAW_BIN=/usr/local/bin/openclaw \
    ALYX_OPENCLAW_DIST=/usr/local/lib/node_modules/openclaw/dist

RUN apt-get update \
    && apt-get install -y --no-install-recommends python3 python3-pip python3-venv ca-certificates curl libxcb1 libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/* \
    && npm install --global --omit=dev "openclaw@${OPENCLAW_VERSION}" \
    && node -e "const p=require('/usr/local/lib/node_modules/openclaw/package.json'); if(p.version!=='${OPENCLAW_VERSION}') throw new Error('unexpected OpenClaw version'); require('fs').accessSync('/usr/local/lib/node_modules/openclaw/dist')"

WORKDIR /opt/alyx
COPY requirements.txt ./
RUN python3 -m pip install --no-cache-dir --break-system-packages -r requirements.txt

COPY . ./
RUN sed -i 's/\r$//' /opt/alyx/deploy/docker/entrypoint.sh \
    && chmod 0755 /opt/alyx/deploy/docker/entrypoint.sh \
    && useradd --create-home --uid 10001 air \
    && mkdir -p /opt/alyx/qq_agent_service/state /opt/alyx/qq_agent_service/logs /opt/alyx/logs /var/lib/alyx/openclaw /var/lib/alyx/hot /var/log/alyx/audit \
    && chown -R air:air /opt/alyx /var/lib/alyx /var/log/alyx

USER air
EXPOSE 18910 18911
ENTRYPOINT ["/opt/alyx/deploy/docker/entrypoint.sh"]
CMD ["air"]
