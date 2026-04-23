from textual.app import ComposeResult
from textual.screen import Screen
from textual.widgets import DataTable, Footer, Header, Static
from textual.binding import Binding
from ai_gateway.tui import queries

class TokensScreen(Screen):
    BINDINGS = [
        Binding("a", "add", "Add"),
        Binding("r", "revoke", "Revoke"),
        Binding("e", "edit", "Edit"),
        Binding("u", "usage", "Usage"),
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
        from ai_gateway.tui.screens.tokens import AddTokenModal  # (defined below in Task 26)
        await self.app.push_screen(AddTokenModal())

    async def action_revoke(self) -> None:
        row = self.table.cursor_row
        if row is None:
            return
        key = self.table.get_row_at(row)
        # Look up by name match (simpler than tracking UUIDs in the row)
        for t in await queries.list_tokens():
            if t.name == key[0]:
                await queries.revoke_token(t.id)
                await self._refresh()
                return

    def action_edit(self) -> None:
        self.notify("Edit not yet implemented")

    def action_usage(self) -> None:
        self.notify("Usage screen not yet implemented")

    def action_help(self) -> None:
        self.notify("Keys: a add, r revoke, e edit, u usage, q quit")
