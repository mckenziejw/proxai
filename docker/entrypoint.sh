#!/bin/sh
# AI Gateway container entrypoint.
#
# Runs `alembic upgrade head` only when the container is starting the HTTP
# server (CMD begins with `uvicorn` or `gateway`).  When you run a different
# command — `gateway-admin`, `pytest`, `sh`, etc. — migrations are skipped to
# avoid surprise DB writes from incidental container starts.
#
# Also prepares the Prometheus multiprocess directory so multi-worker
# uvicorn produces correct /metrics: each worker writes file shards under
# PROMETHEUS_MULTIPROC_DIR, which the /metrics handler aggregates.  Stale
# shards from a previous container start would inflate counters; we wipe
# the dir at every server start.

set -eu

case "${1:-}" in
    uvicorn|gateway)
        echo "[entrypoint] alembic upgrade head"
        alembic upgrade head
        if [ -n "${PROMETHEUS_MULTIPROC_DIR:-}" ]; then
            echo "[entrypoint] preparing $PROMETHEUS_MULTIPROC_DIR"
            mkdir -p "$PROMETHEUS_MULTIPROC_DIR"
            # Wipe stale shards from previous runs.  -mindepth 1 keeps the
            # dir itself; -delete handles both files and (now-empty) dirs.
            find "$PROMETHEUS_MULTIPROC_DIR" -mindepth 1 -delete
        fi
        ;;
esac

exec "$@"
