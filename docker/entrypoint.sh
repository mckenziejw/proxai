#!/bin/sh
# AI Gateway container entrypoint.
#
# Runs `alembic upgrade head` only when the container is starting the HTTP
# server (CMD begins with `uvicorn` or `gateway`).  When you run a different
# command — `gateway-admin`, `pytest`, `sh`, etc. — migrations are skipped to
# avoid surprise DB writes from incidental container starts.

set -eu

case "${1:-}" in
    uvicorn|gateway)
        echo "[entrypoint] alembic upgrade head"
        alembic upgrade head
        ;;
esac

exec "$@"
