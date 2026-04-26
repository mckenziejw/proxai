# syntax=docker/dockerfile:1.7

ARG PYTHON_VERSION=3.12

# ---------------------------------------------------------------------------
# Builder: install dependencies into /app/.venv using uv
# ---------------------------------------------------------------------------
FROM ghcr.io/astral-sh/uv:python${PYTHON_VERSION}-bookworm-slim AS builder

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PROJECT_ENVIRONMENT=/app/.venv

WORKDIR /app

# Sync dependencies first, without the project, so this layer is cached
# whenever pyproject.toml + uv.lock are unchanged.  We need --all-extras
# because alembic requires psycopg2-binary (sync driver) and that lives in
# the dev extras alongside the test deps.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --all-extras --no-install-project

# Now bring in the project source and finalize the install (registers
# console scripts: gateway, gateway-admin).
COPY src ./src
COPY alembic.ini ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --all-extras

# ---------------------------------------------------------------------------
# Runtime: minimal python image + venv + source
# ---------------------------------------------------------------------------
FROM python:${PYTHON_VERSION}-slim-bookworm AS runtime

RUN groupadd --system --gid 1000 gateway && \
    useradd  --system --uid 1000 --gid gateway --no-create-home --shell /sbin/nologin gateway

WORKDIR /app

COPY --from=builder --chown=gateway:gateway /app/.venv      /app/.venv
COPY --from=builder --chown=gateway:gateway /app/src        /app/src
COPY --from=builder --chown=gateway:gateway /app/alembic.ini /app/alembic.ini
COPY --chown=gateway:gateway docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    GATEWAY_BIND_HOST=0.0.0.0 \
    GATEWAY_BIND_PORT=8080 \
    PROMETHEUS_MULTIPROC_DIR=/tmp/prometheus-multiproc

USER gateway

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \
    CMD python -c "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=2); sys.exit(0)" \
    || exit 1

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
CMD ["uvicorn", "ai_gateway.main:build_app", "--factory", \
     "--host", "0.0.0.0", "--port", "8080", "--workers", "2"]
