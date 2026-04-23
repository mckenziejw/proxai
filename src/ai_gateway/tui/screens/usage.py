import csv
from io import StringIO
from pathlib import Path
from textual.app import ComposeResult
from textual.screen import Screen
from textual.widgets import DataTable, Header, Footer, Label
from textual.binding import Binding
from ai_gateway.tui import queries

class UsageScreen(Screen):
    BINDINGS = [
        Binding("x", "export_csv", "Export CSV"),
        Binding("q", "app.pop_screen", "Back"),
    ]

    def compose(self) -> ComposeResult:
        yield Header()
        self.table = DataTable()
        self.table.cursor_type = "row"
        self.table.add_columns("ts", "subject", "model", "status", "in", "out", "cr", "cw", "err")
        yield self.table
        self.status = Label("")
        yield self.status
        yield Footer()

    async def on_mount(self) -> None:
        await self._refresh()

    async def _refresh(self) -> None:
        self.table.clear()
        self._rows = await queries.recent_usage(500)
        for e in self._rows:
            self.table.add_row(
                e.ts.strftime("%Y-%m-%d %H:%M:%S"),
                e.subject or "",
                e.model_canonical,
                str(e.status),
                "" if e.input_tokens is None else str(e.input_tokens),
                "" if e.output_tokens is None else str(e.output_tokens),
                "" if e.cache_read_tokens is None else str(e.cache_read_tokens),
                "" if e.cache_write_tokens is None else str(e.cache_write_tokens),
                e.error_code or "",
            )

    async def action_export_csv(self) -> None:
        out = StringIO()
        w = csv.writer(out)
        w.writerow(["ts","subject","session_id","provider","model","status","stream",
                    "in","out","cache_read","cache_write","latency_ms","error_code"])
        for e in self._rows:
            w.writerow([e.ts.isoformat(), e.subject or "", e.session_id or "",
                        e.provider, e.model_canonical, e.status, e.stream,
                        e.input_tokens, e.output_tokens, e.cache_read_tokens,
                        e.cache_write_tokens, e.latency_ms, e.error_code or ""])
        path = Path.home() / "gateway-usage.csv"
        path.write_text(out.getvalue())
        self.status.update(f"Wrote {path}")
