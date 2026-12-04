from __future__ import annotations

from rich.console import Console, Group
from rich.live import Live
from rich.panel import Panel
from rich.table import Table
from rich.text import Text


class DeskDashboard:
    """Live terminal view: equity, agents, rejections, fills."""

    def __init__(self, console: Console | None = None):
        self.console = console or Console()
        self._live: Live | None = None
        self.state: dict = {
            "mode": "PAPER",
            "balance": 0.0,
            "equity": 0.0,
            "open": 0,
            "cycle": 0,
            "scanned": 0,
            "passed": 0,
            "entries": 0,
            "exits": 0,
            "last_action": "boot",
            "positions": [],
            "rejections": [],
            "fills": [],
            "equity_curve": [],
            "summary": "",
            "review_path": None,
        }

    def start(self) -> None:
        self._live = Live(self.render(), console=self.console, refresh_per_second=4)
        self._live.start()

    def stop(self) -> None:
        if self._live:
            self._live.stop()
            self._live = None

    def update(self, **kwargs) -> None:
        self.state.update(kwargs)
        if self._live:
            self._live.update(self.render())

    def render(self):
        s = self.state
        header = Table.grid(expand=True)
        header.add_column(justify="left")
        header.add_column(justify="right")
        title = Text("GROK TRADING DESK", style="bold")
        meta = Text(
            f"{s['mode']}  ·  cash ${s['balance']:.2f}  ·  equity ${s['equity']:.2f}  ·  "
            f"open {s['open']}  ·  cycle {s['cycle']}",
            style="dim",
        )
        header.add_row(title, meta)

        stats = Table(expand=True, show_header=True, header_style="bold")
        stats.add_column("Scanned")
        stats.add_column("Filter Pass")
        stats.add_column("Entries")
        stats.add_column("Exits")
        stats.add_column("Last Action")
        stats.add_row(
            str(s["scanned"]),
            str(s["passed"]),
            str(s["entries"]),
            str(s["exits"]),
            str(s["last_action"])[:60],
        )

        pos = Table(expand=True, show_header=True, header_style="bold")
        pos.add_column("Symbol")
        pos.add_column("Entry")
        pos.add_column("Peak")
        pos.add_column("Trail")
        pos.add_column("Size")
        for p in s.get("positions") or []:
            pos.add_row(
                p.get("symbol", "?"),
                f"${p.get('entry', 0):.8g}",
                f"${p.get('peak', 0):.8g}",
                "ON" if p.get("trail") else "off",
                f"${p.get('size', 0):.2f}",
            )
        if not s.get("positions"):
            pos.add_row("—", "—", "—", "—", "—")

        rej = Table(expand=True, show_header=True, header_style="bold")
        rej.add_column("Agent", width=10)
        rej.add_column("Symbol", width=10)
        rej.add_column("Reason")
        for r in (s.get("rejections") or [])[:8]:
            rej.add_row(str(r.get("agent", "")), str(r.get("symbol", ""))[:10], str(r.get("reason", ""))[:70])
        if not s.get("rejections"):
            rej.add_row("—", "—", "waiting for vetoes")

        fills = Table(expand=True, show_header=True, header_style="bold")
        fills.add_column("Side", width=6)
        fills.add_column("Symbol", width=10)
        fills.add_column("USD", width=10)
        fills.add_column("Reason")
        for f in (s.get("fills") or [])[:8]:
            fills.add_row(
                str(f.get("side", "")).upper(),
                str(f.get("symbol", ""))[:10],
                f"${float(f.get('size_usd') or 0):.2f}",
                str(f.get("reason", ""))[:60],
            )
        if not s.get("fills"):
            fills.add_row("—", "—", "—", "no fills yet")

        curve = s.get("equity_curve") or []
        spark = _sparkline(curve) if curve else "·"
        curve_panel = Panel(Text(spark, style="bold"), title="Equity", border_style="dim")
        summary_text = str(s.get("summary") or "Summarizer idle — waiting for bus activity")
        review = s.get("review_path")
        if review:
            summary_text = f"{summary_text}\n\nLatest review: {review}"
        summary_panel = Panel(Text(summary_text), title="Daily / Live Summary", border_style="magenta")

        body = Group(
            Panel(header, border_style="cyan"),
            Panel(stats, title="Cycle", border_style="dim"),
            Panel(pos, title="Open Positions", border_style="green"),
            Panel(rej, title="Recent Vetoes", border_style="red"),
            Panel(fills, title="Fills", border_style="yellow"),
            curve_panel,
            summary_panel,
        )
        return body


def _sparkline(values: list[float]) -> str:
    if not values:
        return ""
    blocks = "▁▂▃▄▅▆▇█"
    lo, hi = min(values), max(values)
    if hi - lo < 1e-9:
        return blocks[0] * min(len(values), 48)
    out = []
    for v in values[-48:]:
        idx = int((v - lo) / (hi - lo) * (len(blocks) - 1))
        out.append(blocks[idx])
    return "".join(out)
