FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    CLOUDOPS_ENV=production \
    CLOUDOPS_AUTH_MODE=token \
    CLOUDOPS_AUDIT_EVENTS_DB=/var/lib/cloudops/audit-events.db \
    CLOUDOPS_AUDIT_IDEMPOTENCY_DB=/var/lib/cloudops/audit-idempotency.db \
    CLOUDOPS_ACTION_PLANS_DB_PATH=/var/lib/cloudops/action-plans.db \
    CLOUDOPS_GITOPS_DB_PATH=/var/lib/cloudops/gitops.db

WORKDIR /app
COPY backend/requirements.txt /app/requirements.txt
# Apply available Debian security updates for runtime zstd and OpenSSL packages.
# Remove package-installation tooling after dependency installation; it is not needed at runtime.
RUN apt-get update \
    && apt-get install --no-install-recommends --only-upgrade --yes libzstd1 libssl3t64 openssl openssl-provider-legacy \
    && rm -rf /var/lib/apt/lists/* \
    && python -m pip install --no-cache-dir --requirement /app/requirements.txt \
    && python -m pip uninstall --yes setuptools pip \
    && python -c "import importlib.util; assert importlib.util.find_spec('pip') is None; assert importlib.util.find_spec('setuptools') is None" \
    && groupadd --system cloudops \
    && useradd --system --gid cloudops --home-dir /nonexistent --shell /usr/sbin/nologin cloudops \
    && mkdir -p /var/lib/cloudops \
    && chown cloudops:cloudops /var/lib/cloudops

COPY --chown=cloudops:cloudops backend/ /app/backend/
WORKDIR /app/backend
USER cloudops
VOLUME ["/var/lib/cloudops"]
EXPOSE 8000

# Liveness only: dependency readiness is exposed separately by GET /ready.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)"]

CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
