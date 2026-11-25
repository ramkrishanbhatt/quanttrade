# QuantTrade Next, Native-only PAPER container (NATIVE-CONTAINER-V1). No broker orders; no Chartink/browser services.
# One container, two supervised processes (Native server/feed + Native MAST worker) plus a watchdog. The MAST worker and
# sizer call 127.0.0.1:8788, so they must share this container. Never run more than one replica: these processes own
# the feed and the ledger writes.
FROM python:3.14.10-slim

RUN apt-get update \
 && apt-get install -y --no-install-recommends supervisor tzdata \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 10001 qtn

WORKDIR /app
COPY qtn ./qtn
COPY web ./web
COPY rules ./rules
COPY tools ./tools
COPY deploy ./deploy

# One root for code + data, so Native (cfg.data_dir) and MAST/sizing (QTN_APP_ROOT/data) read the SAME
# data/paper_sizing_policy.json. Without QTN_APP_ROOT, paper_quantity.native_root() cannot resolve /app and every
# sized entry would be blocked as UNKNOWN.
# QTN_HOST=0.0.0.0 binds inside the container only; the compose file publishes NO app port. Nginx (separate
# container, same private network) is the only published entry point.
ENV TZ=Asia/Kolkata \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    QTN_APP_ROOT=/app \
    QTN_DATA_DIR=/app/data \
    QTN_HOST=0.0.0.0 \
    QTN_PORT=8788 \
    QTN_AUTH_MODE=analytics \
    QTN_ANALYTICS_TOKEN_FILE=/run/secrets/upstox_analytics_token

RUN mkdir -p /app/data/logs && chown -R qtn:qtn /app/data
USER qtn
VOLUME ["/app/data"]

# Health = server answers. A hung-but-running process is handled by deploy/watchdog.py under Supervisor;
# Docker itself does not restart a container that is merely unhealthy.
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s \
  CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8788/api/health',timeout=4)" || exit 1

ENTRYPOINT ["python", "-B", "/app/deploy/entrypoint.py"]
CMD ["supervisord", "-n", "-c", "/app/deploy/supervisord.conf"]
