from urllib.parse import urlparse
from textual.app import ComposeResult
from textual.screen import Screen
from textual.widgets import DataTable, Header, Footer, Input, Button, Label, Select
from textual.containers import Vertical, Horizontal
from textual.binding import Binding
from ai_gateway.db import session as db_session
from ai_gateway.db import ModelDeployment, ENDPOINT_STYLES, PROVIDERS
from ai_gateway.tui import queries

class ModelsScreen(Screen):
    BINDINGS = [
        Binding("a", "add", "Add"),
        Binding("t", "toggle_active", "Toggle active"),
        Binding("q", "app.pop_screen", "Back"),
    ]

    def compose(self) -> ComposeResult:
        yield Header()
        self.table = DataTable()
        self.table.cursor_type = "row"
        self.table.add_columns(
            "Canonical", "Provider", "Endpoint style", "Base URL",
            "API version", "Key ref", "Active",
        )
        yield self.table
        yield Footer()

    async def on_mount(self) -> None:
        await self._refresh()

    async def _refresh(self) -> None:
        self.table.clear()
        for m in await queries.list_models():
            self.table.add_row(
                m.canonical, m.provider, m.endpoint_style, m.base_url,
                m.api_version or "", m.key_ref, "yes" if m.active else "no",
            )

    async def action_toggle_active(self) -> None:
        row = self.table.cursor_row
        if row is None:
            return
        canonical = self.table.get_row_at(row)[0]
        async with db_session.session() as s:
            m = await s.get(ModelDeployment, canonical)
            if m:
                m.active = not m.active
                await s.commit()
        await self._refresh()

    async def action_add(self) -> None:
        await self.app.push_screen(AddModelModal())
        await self._refresh()


class AddModelModal(Screen):
    def compose(self) -> ComposeResult:
        yield Vertical(
            Label("New model deployment"),
            Input(placeholder="canonical (e.g. claude-sonnet-4-6)", id="canonical"),
            Select(
                [(p, p) for p in PROVIDERS],
                id="provider", prompt="provider", value=PROVIDERS[0],
            ),
            Select(
                [(s, s) for s in ENDPOINT_STYLES],
                id="style", prompt="endpoint_style", value=ENDPOINT_STYLES[0],
            ),
            Input(placeholder="base_url", id="url"),
            Input(placeholder="api_version (Azure only; blank for direct)", id="ver"),
            Input(placeholder="key_ref (env var name in secrets.env)", id="key"),
            Horizontal(Button("Create", id="create"), Button("Cancel", id="cancel")),
        )

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel":
            self.app.pop_screen()
            return
        canonical = self.query_one("#canonical", Input).value.strip()
        key_ref = self.query_one("#key", Input).value.strip()
        if not canonical:
            self.notify("canonical is required", severity="error")
            return
        if not key_ref:
            self.notify("key_ref is required", severity="error")
            return
        api_version = self.query_one("#ver", Input).value.strip() or None
        endpoint_style = str(self.query_one("#style", Select).value)
        provider = str(self.query_one("#provider", Select).value)
        base_url = self.query_one("#url", Input).value.strip()
        parsed = urlparse(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            self.notify(
                "base_url must be an http(s) URL with a host",
                severity="error",
            )
            return
        if parsed.query or parsed.fragment:
            self.notify(
                "base_url must not contain a query string or fragment",
                severity="error",
            )
            return
        if endpoint_style == "azure_foundry" and not api_version:
            self.notify(
                "api_version is required for azure_foundry deployments",
                severity="error",
            )
            return
        if endpoint_style == "openai_direct" and provider != "openai":
            self.notify(
                "openai_direct requires provider=openai",
                severity="error",
            )
            return
        if endpoint_style == "anthropic_direct" and provider != "anthropic":
            self.notify(
                "anthropic_direct requires provider=anthropic",
                severity="error",
            )
            return
        try:
            async with db_session.session() as s:
                s.add(ModelDeployment(
                    canonical=canonical,
                    provider=provider,
                    endpoint_style=endpoint_style,
                    base_url=base_url,
                    api_version=api_version,
                    key_ref=key_ref,
                    active=True,
                ))
                await s.commit()
        except Exception as e:
            # Duplicate canonical PK, CHECK violations not caught by
            # the in-form validators, transient DB outages: surface as
            # an operator notification instead of letting the
            # exception unwind through Textual and crash the screen.
            self.notify(f"failed to add deployment: {e}", severity="error")
            return
        self.app.pop_screen()
