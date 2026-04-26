import logging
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

    Each app owns its own DbSession, UpstreamClient, MeteringWriter, and
    Limiter; the lifespan close hook disposes them.  No module-global
    state, so two apps in one process cannot break each other's
    connections, pending tasks, or rate-limit buckets.
    """
    settings = settings or Settings()
    configure_logging()

    db = DbSession(settings.db_url)
    upstream = UpstreamClient(
        settings.upstream_connect_timeout_s, settings.upstream_read_timeout_s,
    )
    metering = MeteringWriter(db, settings.metering_statement_timeout_ms)
    limiter = Limiter()

    @asynccontextmanager
    async def _lifespan(app: FastAPI):
        await _warn_on_missing_upstream_keys(app)
        yield
        await metering.wait_pending()
        await upstream.close()
        await db.dispose()

    app = FastAPI(title="ai-gateway", lifespan=_lifespan)
    app.state.db = db
    app.state.upstream = upstream
    app.state.metering = metering
    app.state.limiter = limiter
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
