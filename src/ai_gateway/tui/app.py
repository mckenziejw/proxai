import asyncio

from textual.app import App
from ai_gateway.config import Settings
from ai_gateway.db import session as db_session
from ai_gateway.tui.screens.tokens import TokensScreen

class GatewayAdmin(App):
    TITLE = "gateway-admin"
    def on_mount(self) -> None:
        self.push_screen(TokensScreen())

def run() -> None:
    s = Settings()
    db_session.init(s.db_url)
    try:
        GatewayAdmin().run()
    finally:
        # Dispose the legacy default DB engine on exit.  One-shot CLI
        # use would mask the leak (process exit reclaims everything),
        # but the gateway-admin entry point is also reachable via
        # `docker compose run --rm gateway gateway-admin`, scripted
        # automation, etc., where multiple init/exit cycles in one
        # process would otherwise accumulate connection pools.
        try:
            asyncio.run(db_session.close_default())
        except Exception:
            # Cleanup is best-effort; never block CLI exit on it.
            pass
