import logging
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI
from sqlalchemy import select
from ai_gateway.config import Settings, load_upstream_keys
from ai_gateway.db import ModelDeployment
from ai_gateway.db.session import DbSession
from ai_gateway.limits.gate import Limiter
from ai_gateway.metering.writer import MeteringWriter
from ai_gateway.upstream.client import UpstreamClient
from ai_gateway.routes import ops
from ai_gateway.logging_conf import configure as configure_logging

log = logging.getLogger(__name__)


async def _warn_on_missing_upstream_keys(app: FastAPI) -> None:
    """Emit a WARNING-level log if any active deployment references a key
    that wasn't loaded from secrets.env.  Does not fail startup — partial
    functionality is preferable to total downtime; the missing-key path
    still returns a clean 500 with `error_code="misconfigured_key"`.

    The same condition is reflected in /readyz, so load balancers see the
    process as not-ready until the operator fixes secrets.env.
    """
    try:
        async with app.state.db.session() as s:
            active = (await s.execute(
                select(ModelDeployment).where(ModelDeployment.active == True)  # noqa: E712
            )).scalars().all()
    except Exception:
        # DB might not be reachable yet; the readyz probe will surface this.
        log.exception("startup key check could not query model_deployments")
        return
    loaded = set(app.state.upstream_keys.keys())
    missing = sorted({d.key_ref for d in active if d.key_ref not in loaded})
    if missing:
        log.warning(
            "startup: active deployments reference unloaded upstream keys: %s. "
            "Add the matching entries to secrets.env or those deployments will "
            "return 500 misconfigured_key on every request.",
            missing,
        )


def build_app(settings: Settings | None = None) -> FastAPI:
    """Construct a FastAPI app with all per-app dependencies on app.state.

    Heavy resources (DbSession, UpstreamClient, MeteringWriter) are created
    in lifespan setup and disposed in lifespan teardown — so each
    ``with TestClient(app)`` cycle gets a fresh DB engine and httpx client
    rather than reusing a previously-closed one.  Lightweight state
    (settings, upstream_keys, the Limiter) is set up at construction time
    so tests can poke at it before entering the lifespan.
    """
    settings = settings or Settings()
    configure_logging()

    @asynccontextmanager
    async def _lifespan(app: FastAPI):
        # Setup: build heavy resources fresh per lifespan cycle.
        db = DbSession(settings.db_url)
        upstream = UpstreamClient(
            settings.upstream_connect_timeout_s, settings.upstream_read_timeout_s,
        )
        metering = MeteringWriter(db, settings.metering_statement_timeout_ms)
        app.state.db = db
        app.state.upstream = upstream
        app.state.metering = metering
        await _warn_on_missing_upstream_keys(app)
        try:
            yield
        finally:
            # Teardown: dispose in reverse order; never let one failure
            # skip the others (matches the tee_stream cleanup pattern).
            for closer, name in (
                (metering.wait_pending, "metering.wait_pending"),
                (upstream.close, "upstream.close"),
                (db.dispose, "db.dispose"),
            ):
                try:
                    await closer()
                except Exception:
                    log.exception("lifespan teardown step %s raised; ignoring", name)
            # In multiprocess Prometheus mode, mark this worker's pid as
            # dead so its file shards are dropped from future scrapes.
            if "PROMETHEUS_MULTIPROC_DIR" in os.environ:
                try:
                    from prometheus_client import multiprocess
                    multiprocess.mark_process_dead(os.getpid())
                except Exception:
                    log.exception("prometheus mark_process_dead failed; ignoring")

    app = FastAPI(title="ai-gateway", lifespan=_lifespan)
    # Lightweight state: available immediately so tests can override
    # `app.state.upstream_keys` before entering the lifespan.
    app.state.limiter = Limiter()
    app.state.upstream_keys = load_upstream_keys(settings.secrets_file)
    app.state.settings = settings
    app.include_router(ops.router)
    from ai_gateway.routes import messages as messages_route, chat_completions as chat_route
    app.include_router(messages_route.router)
    app.include_router(chat_route.router)
    return app


def run() -> None:
    import uvicorn
    s = Settings()
    uvicorn.run("ai_gateway.main:build_app", factory=True, host=s.bind_host, port=s.bind_port)
