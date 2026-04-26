from contextlib import asynccontextmanager
from fastapi import FastAPI
from ai_gateway.config import Settings, load_upstream_keys
from ai_gateway.db import session as db_session
from ai_gateway.upstream import client as upstream_client
from ai_gateway.metering import writer as metering_writer
from ai_gateway.metering.writer import wait_pending
from ai_gateway.routes import ops
from ai_gateway.logging_conf import configure as configure_logging

@asynccontextmanager
async def _lifespan(app: FastAPI):
    yield
    await wait_pending()
    await upstream_client.close()

def build_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    configure_logging()
    db_session.init(settings.db_url)
    upstream_client.init(settings.upstream_connect_timeout_s, settings.upstream_read_timeout_s)
    metering_writer.configure_default_statement_timeout(settings.metering_statement_timeout_ms)
    app = FastAPI(title="ai-gateway", lifespan=_lifespan)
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
