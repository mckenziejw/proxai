from datetime import datetime, timedelta, timezone
from textual.app import ComposeResult
from textual.screen import Screen
from textual.widgets import Header, Footer, Static
from sqlalchemy import func, select
from ai_gateway.db import session as db_session
from ai_gateway.db import Token, ModelDeployment, UsageEvent

class StatusScreen(Screen):
    BINDINGS = [("q", "app.pop_screen", "Back")]

    def compose(self) -> ComposeResult:
        yield Header()
        self.panel = Static("loading...")
        yield self.panel
        yield Footer()

    async def on_mount(self) -> None:
        one_hour = datetime.now(timezone.utc) - timedelta(hours=1)
        async with db_session.session() as s:
            tokens = (await s.execute(select(func.count(Token.id)))).scalar_one()
            models = (await s.execute(select(func.count(ModelDeployment.canonical)).where(ModelDeployment.active == True))).scalar_one()  # noqa: E712
            requests = (await s.execute(select(func.count(UsageEvent.id)).where(UsageEvent.ts >= one_hour))).scalar_one()
            errors = (await s.execute(select(func.count(UsageEvent.id)).where(
                UsageEvent.ts >= one_hour, UsageEvent.status >= 400
            ))).scalar_one()
            top = (await s.execute(
                select(UsageEvent.subject, func.count(UsageEvent.id).label("n"))
                .where(UsageEvent.ts >= one_hour)
                .group_by(UsageEvent.subject)
                .order_by(func.count(UsageEvent.id).desc())
                .limit(5)
            )).all()
        lines = [
            f"Tokens: {tokens}",
            f"Active models: {models}",
            f"Requests (last 1h): {requests}",
            f"Errors (last 1h): {errors}",
            "",
            "Top consumers (last 1h):",
        ] + [f"  {r.subject or '(anon)'}: {r.n}" for r in top]
        self.panel.update("\n".join(lines))
