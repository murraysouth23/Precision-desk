from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console

from desk.core.config import DOTENV_PATH, ROOT, load_settings
from desk.core.secrets import resolve_xai_key
from desk.desk import TradingDesk
from desk.sim.demo import run_paper_simulation

app = typer.Typer(add_completion=False, no_args_is_help=True, help="Precision multi-bot Solana paper desk")
console = Console()


def _configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def _print_xai_banner(settings) -> None:
    status = resolve_xai_key(settings)
    if status.present:
        console.print(f"[green]{status.startup_message}[/green]")
    else:
        console.print(f"[yellow]{status.startup_message}[/yellow]")


@app.command("run")
def run(
    cycles: Optional[int] = typer.Option(None, help="Stop after N scout cycles (default: forever)"),
    config: Path = typer.Option(Path("config/default.yaml"), exists=False, help="YAML config path"),
    paper: bool = typer.Option(True, help="Force paper mode (default true)"),
) -> None:
    """Run the live-market multi-bot desk (paper only). Needs network for feeds/RugCheck."""
    _configure_logging()
    settings = load_settings(config if config.exists() else None)
    settings.paper_mode = True if paper else settings.paper_mode
    if not settings.paper_mode:
        console.print("[red]Live trading disabled — paper-first only.[/red]")
        raise typer.Exit(code=2)
    _print_xai_banner(settings)
    desk = TradingDesk(settings)
    console.print(
        f"[cyan]Starting multi-bot desk[/cyan] paper={settings.paper_mode} "
        f"balance=${settings.starting_balance_usd:.2f} analyst={desk.analyst.mode}"
    )
    desk.run_forever(max_cycles=cycles)


@app.command("simulate")
def simulate(
    minutes: float = typer.Option(8.0, help="Simulated session length in minutes"),
    seed: int = typer.Option(42, help="RNG seed"),
    config: Path = typer.Option(Path("config/default.yaml"), exists=False),
) -> None:
    """Offline harness for filter/TWAP regressions (synthetic tape)."""
    settings = load_settings(config if config.exists() else None)
    settings.paper_mode = True
    summary = run_paper_simulation(settings, minutes=minutes, seed=seed)
    console.print_json(data=summary)


@app.command("close-day")
def close_day(
    config: Path = typer.Option(Path("config/default.yaml"), exists=False),
    day: Optional[str] = typer.Option(None, help="UTC day YYYY-MM-DD (default today)"),
) -> None:
    """Force session.close so Summarizer writes reviews/<day>.json + .md from Memory."""
    settings = load_settings(config if config.exists() else None)
    settings.paper_mode = True
    desk = TradingDesk(settings)
    from datetime import datetime, timezone

    day_s = day or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    desk.bus.publish(
        "session.close",
        source="cli",
        payload={"day": day_s, "reason": "manual_close_day", "paper": True},
    )
    # Allow summarizer handler to run synchronously via bus
    path = desk.summarizer.latest_review_path
    console.print(f"[green]Daily review written[/green] day={day_s} path={path}")
    if desk.summarizer.latest_summary:
        console.print_json(data={
            "aggregate": desk.summarizer.latest_summary.get("aggregate"),
            "plain_language_summary": desk.summarizer.latest_summary.get("plain_language_summary"),
            "per_bot": desk.summarizer.latest_summary.get("per_bot"),
        })
    desk.market.close()
    desk.safety.close()
    desk.validator.close()
    desk.feedback.close()
    desk.memory.close()
    desk.logger.close()


@app.command("review")
def review(
    day: Optional[str] = typer.Option(None, help="UTC day YYYY-MM-DD"),
    config: Path = typer.Option(Path("config/default.yaml"), exists=False),
) -> None:
    """Print a persisted daily review from reviews/."""
    settings = load_settings(config if config.exists() else None)
    review_dir = Path(settings.yaml.get("review", {}).get("dir", "reviews"))
    from datetime import datetime, timezone

    day_s = day or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    path = review_dir / f"{day_s}.json"
    if not path.exists():
        console.print(f"[yellow]No review for {day_s}[/yellow] — run close-day first")
        raise typer.Exit(code=1)
    console.print_json(data=json.loads(path.read_text(encoding="utf-8")))


@app.command("recap")
def recap(config: Path = typer.Option(Path("config/default.yaml"), exists=False)) -> None:
    """Print morning audit recap from the SQLite trade log."""
    settings = load_settings(config if config.exists() else None)
    db = settings.yaml.get("logger", {}).get("db_path", "data/desk.db")
    from desk.agents.logger import LoggerAgent

    logger = LoggerAgent(db)
    console.print_json(data=logger.morning_recap())
    logger.close()


@app.command("doctor")
def doctor(config: Path = typer.Option(Path("config/default.yaml"), exists=False)) -> None:
    """Check XAI_API_KEY / .env wiring without printing secret values."""
    _configure_logging()
    settings = load_settings(config if config.exists() else None)
    status = resolve_xai_key(settings)
    _print_xai_banner(settings)
    console.print_json(
        data={
            "project_root": str(ROOT),
            "dotenv_path": str(DOTENV_PATH),
            "dotenv_exists": DOTENV_PATH.exists(),
            "env_var": status.env_var,
            "key_present": status.present,
            "key_source": status.source,
            "analyst_mode": status.mode,
            "how_to_add_key": (
                f"1) cp .env.example .env   2) edit {DOTENV_PATH} and set "
                f"{status.env_var}=<your_key_from_console.x.ai>   3) desk doctor"
            ),
        }
    )


if __name__ == "__main__":
    app()
