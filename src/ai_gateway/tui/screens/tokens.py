from textual.app import ComposeResult
from textual.screen import Screen
from textual.widgets import DataTable, Footer, Header, Static, Input, Button, Label
from textual.containers import Vertical, Horizontal
from textual.binding import Binding
from ai_gateway.config import Settings
from ai_gateway.tui import queries
from ai_gateway.auth.tokens import generate_token, hash_token
from uuid import UUID, uuid4

class TokensScreen(Screen):
    BINDINGS = [
        Binding("a", "add", "Add"),
        Binding("r", "revoke", "Revoke"),
        Binding("e", "edit", "Edit"),
        Binding("u", "usage", "Usage"),
        Binding("m", "models", "Models"),
        Binding("s", "status", "Status"),
        Binding("q", "app.quit", "Quit"),
        Binding("?", "help", "Help"),
    ]

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        self.table = DataTable()
        self.table.cursor_type = "row"
        self.table.add_columns("Name", "Subject", "Kind", "Course", "RPM", "Conc.", "Revoked?")
        yield self.table
        yield Footer()

    async def on_mount(self) -> None:
        await self._refresh()

    async def _refresh(self) -> None:
        self.table.clear()
        for t in await queries.list_tokens():
            self.table.add_row(
                t.name, t.subject, t.kind, t.course or "",
                str(t.rpm_limit), str(t.concurrency_limit),
                "yes" if t.revoked_at else "",
                key=str(t.id),
            )

    async def action_add(self) -> None:
        await self.app.push_screen(AddTokenModal())
        await self._refresh()

    def _cursor_token_id(self) -> UUID | None:
        """Resolve the cursor row to its stored UUID row key.

        `_refresh()` adds rows with `key=str(t.id)`; this maps the cursor
        coordinate back to that UUID so revoke/edit operate on the row the
        user pointed at, not the first token that happens to share its
        visible name.
        """
        coord = self.table.cursor_coordinate
        if coord is None:
            return None
        try:
            row_key = self.table.coordinate_to_cell_key(coord).row_key.value
        except Exception:
            return None
        if not row_key:
            return None
        try:
            return UUID(row_key)
        except (TypeError, ValueError):
            return None

    async def action_revoke(self) -> None:
        token_id = self._cursor_token_id()
        if token_id is None:
            return
        await queries.revoke_token(token_id)
        await self._refresh()

    async def action_edit(self) -> None:
        token_id = self._cursor_token_id()
        if token_id is None:
            return
        from ai_gateway.tui.screens.allowlist import AllowlistModal
        await self.app.push_screen(AllowlistModal(token_id))
        await self._refresh()

    async def action_usage(self) -> None:
        from ai_gateway.tui.screens.usage import UsageScreen
        await self.app.push_screen(UsageScreen())

    async def action_models(self) -> None:
        from ai_gateway.tui.screens.models import ModelsScreen
        await self.app.push_screen(ModelsScreen())

    async def action_status(self) -> None:
        from ai_gateway.tui.screens.status import StatusScreen
        await self.app.push_screen(StatusScreen())

    def action_help(self) -> None:
        self.notify("Keys: a add, r revoke, e edit, u usage, m models, q quit")


class _RawTokenModal(Screen):
    def __init__(self, raw: str):
        super().__init__()
        self.raw = raw

    def compose(self) -> ComposeResult:
        yield Vertical(
            Label("Token created. Copy it now — it won't be shown again."),
            Static(self.raw, id="raw"),
            Button("Close", id="close"),
        )

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.app.pop_screen()


class AddTokenModal(Screen):
    def __init__(self) -> None:
        super().__init__()
        # Read defaults at modal-open time so changes to the env (or
        # gateway.env) take effect on the next operator action without
        # restarting the TUI.
        self._defaults = Settings()

    def compose(self) -> ComposeResult:
        yield Vertical(
            Label("New token"),
            Input(placeholder="name", id="name"),
            Input(placeholder="subject (e.g. student:alice)", id="subject"),
            Input(placeholder="kind (student/dev/service)", id="kind", value="student"),
            Input(placeholder="course (optional)", id="course"),
            Input(placeholder="rpm", id="rpm", value=str(self._defaults.default_rpm)),
            Input(placeholder="concurrency", id="conc", value=str(self._defaults.default_concurrency)),
            Horizontal(
                Button("Create", id="create", variant="primary"),
                Button("Cancel", id="cancel"),
            ),
        )

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel":
            self.app.pop_screen()
            return
        name = self.query_one("#name", Input).value.strip()
        subject = self.query_one("#subject", Input).value.strip()
        kind = self.query_one("#kind", Input).value.strip() or "student"
        course = self.query_one("#course", Input).value.strip() or None
        try:
            rpm = int(self.query_one("#rpm", Input).value or str(self._defaults.default_rpm))
            conc = int(self.query_one("#conc", Input).value or str(self._defaults.default_concurrency))
        except ValueError:
            self.notify("rpm and concurrency must be integers", severity="error")
            return
        if not name or not subject:
            self.notify("name and subject are required", severity="error")
            return
        if kind not in ("student", "dev", "service"):
            self.notify("kind must be student, dev, or service", severity="error")
            return
        if rpm <= 0 or conc <= 0:
            self.notify("rpm and concurrency must be positive", severity="error")
            return

        raw = generate_token()
        await queries.insert_token(
            id=uuid4(), token_hash=hash_token(raw),
            name=name, subject=subject, kind=kind, course=course,
            rpm_limit=rpm, concurrency_limit=conc,
        )
        self.app.pop_screen()
        await self.app.push_screen(_RawTokenModal(raw))
        # caller screen will re-mount & refresh on next focus
