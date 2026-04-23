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
    GatewayAdmin().run()
