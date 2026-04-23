from uuid import UUID
from textual.app import ComposeResult
from textual.screen import Screen
from textual.widgets import Checkbox, Header, Footer, Button, Label
from textual.containers import Vertical, Horizontal
from sqlalchemy import select
from ai_gateway.db import session as db_session
from ai_gateway.db import ModelDeployment, TokenModelAllowlist

class AllowlistModal(Screen):
    def __init__(self, token_id: UUID):
        super().__init__()
        self.token_id = token_id
        self._checkboxes: list[tuple[str, Checkbox]] = []

    def compose(self) -> ComposeResult:
        yield Header()
        self.body = Vertical(Label("Allowlist (empty = all allowed)"))
        yield self.body
        yield Horizontal(Button("Save", id="save"), Button("Cancel", id="cancel"))
        yield Footer()

    async def on_mount(self) -> None:
        async with db_session.session() as s:
            models = (await s.execute(select(ModelDeployment))).scalars().all()
            current = {r.model for r in
                       (await s.execute(select(TokenModelAllowlist).where(
                           TokenModelAllowlist.token_id == self.token_id))).scalars()}
        for m in models:
            cb = Checkbox(m.canonical, value=(m.canonical in current))
            self.body.mount(cb)
            self._checkboxes.append((m.canonical, cb))

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel":
            self.app.pop_screen()
            return
        chosen = {n for n, cb in self._checkboxes if cb.value}
        async with db_session.session() as s:
            existing = (await s.execute(select(TokenModelAllowlist).where(
                TokenModelAllowlist.token_id == self.token_id))).scalars().all()
            for e in existing:
                if e.model not in chosen:
                    await s.delete(e)
            have = {e.model for e in existing}
            for n in chosen - have:
                s.add(TokenModelAllowlist(token_id=self.token_id, model=n))
            await s.commit()
        self.app.pop_screen()
