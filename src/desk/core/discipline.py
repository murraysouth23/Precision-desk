from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from desk.core.events import ReasonCode, StructuredBotEvent


@dataclass
class DisciplineDecision:
    allowed: bool
    reason_code: str
    rationale: str
    details: dict[str, Any]


@dataclass
class DisciplineState:
    peak_equity: float
    killed: bool = False
    kill_reason_code: str | None = None
    kill_rationale: str | None = None
    day_start_equity: float = 0.0
    realized_pnl_session: float = 0.0


class DisciplineGuard:
    """Hard risk caps + max-drawdown kill switch with machine-readable reason codes."""

    def __init__(
        self,
        *,
        starting_equity: float,
        max_drawdown_pct: float = 0.15,
        max_daily_loss_pct: float = 0.08,
        max_portfolio_heat_pct: float = 0.32,
        max_open_positions: int = 4,
        max_single_position_pct: float = 0.12,
    ):
        self.max_drawdown_pct = max_drawdown_pct
        self.max_daily_loss_pct = max_daily_loss_pct
        self.max_portfolio_heat_pct = max_portfolio_heat_pct
        self.max_open_positions = max_open_positions
        self.max_single_position_pct = max_single_position_pct
        self.state = DisciplineState(
            peak_equity=starting_equity,
            day_start_equity=starting_equity,
        )
        self.last_events: list[StructuredBotEvent] = []

    def observe_equity(self, equity: float) -> DisciplineDecision:
        if equity > self.state.peak_equity:
            self.state.peak_equity = equity
        dd = 0.0
        if self.state.peak_equity > 0:
            dd = (equity - self.state.peak_equity) / self.state.peak_equity
        if dd <= -self.max_drawdown_pct:
            self.state.killed = True
            self.state.kill_reason_code = ReasonCode.KILL_MAX_DRAWDOWN
            self.state.kill_rationale = (
                f"drawdown {dd:.4%} breached cap -{self.max_drawdown_pct:.2%}"
            )
            return DisciplineDecision(
                False,
                ReasonCode.KILL_MAX_DRAWDOWN,
                self.state.kill_rationale,
                {"drawdown": dd, "peak": self.state.peak_equity, "equity": equity},
            )
        day_pnl = 0.0
        if self.state.day_start_equity > 0:
            day_pnl = (equity - self.state.day_start_equity) / self.state.day_start_equity
        if day_pnl <= -self.max_daily_loss_pct:
            self.state.killed = True
            self.state.kill_reason_code = ReasonCode.KILL_DAILY_LOSS
            self.state.kill_rationale = (
                f"daily loss {day_pnl:.4%} breached cap -{self.max_daily_loss_pct:.2%}"
            )
            return DisciplineDecision(
                False,
                ReasonCode.KILL_DAILY_LOSS,
                self.state.kill_rationale,
                {"day_pnl": day_pnl, "equity": equity},
            )
        return DisciplineDecision(
            True,
            ReasonCode.OK,
            "equity within drawdown and daily loss caps",
            {"drawdown": dd, "day_pnl": day_pnl, "equity": equity},
        )

    def allow_entry(
        self,
        *,
        equity: float,
        open_positions: int,
        proposed_size_usd: float,
        open_notional_usd: float,
    ) -> DisciplineDecision:
        obs = self.observe_equity(equity)
        if self.state.killed:
            return DisciplineDecision(
                False,
                ReasonCode.BLOCK_KILL_ACTIVE,
                f"kill switch active: {self.state.kill_rationale}",
                {"kill_reason_code": self.state.kill_reason_code, **obs.details},
            )
        if open_positions >= self.max_open_positions:
            return DisciplineDecision(
                False,
                ReasonCode.BLOCK_MAX_POSITIONS,
                f"open={open_positions} >= max={self.max_open_positions}",
                {"open_positions": open_positions},
            )
        if equity <= 0:
            return DisciplineDecision(
                False,
                ReasonCode.BLOCK_EQUITY_DEPLETED,
                "equity depleted",
                {"equity": equity},
            )
        single_pct = proposed_size_usd / equity
        if single_pct > self.max_single_position_pct + 1e-12:
            return DisciplineDecision(
                False,
                ReasonCode.BLOCK_SINGLE_SIZE,
                f"single size {single_pct:.4%} > cap {self.max_single_position_pct:.2%}",
                {"proposed_size_usd": proposed_size_usd, "single_pct": single_pct},
            )
        heat = (open_notional_usd + proposed_size_usd) / equity
        if heat > self.max_portfolio_heat_pct + 1e-12:
            return DisciplineDecision(
                False,
                ReasonCode.BLOCK_PORTFOLIO_HEAT,
                f"heat {heat:.4%} > cap {self.max_portfolio_heat_pct:.2%}",
                {"heat": heat, "open_notional_usd": open_notional_usd},
            )
        return DisciplineDecision(
            True,
            ReasonCode.OK,
            "entry within position, heat, and kill constraints",
            {
                "proposed_size_usd": proposed_size_usd,
                "single_pct": single_pct,
                "heat": heat,
            },
        )

    def conviction_size(
        self,
        *,
        equity: float,
        score: float,
        base_fraction: float = 0.08,
        min_fraction: float = 0.03,
        max_fraction: float = 0.12,
    ) -> tuple[float, DisciplineDecision]:
        t = max(0.0, min(1.0, (score - 0.55) / 0.45))
        frac = base_fraction * (0.5 + 0.75 * t)
        frac = max(min_fraction, min(max_fraction, frac))
        frac = min(frac, self.max_single_position_pct)
        size = round(equity * frac, 2)
        decision = DisciplineDecision(
            True,
            ReasonCode.SIZE_CONVICTION,
            (
                f"conviction size ${size:.2f} = equity ${equity:.2f} * {frac:.4%} "
                f"(score={score:.4f}, t={t:.4f})"
            ),
            {
                "score": score,
                "fraction": frac,
                "size_usd": size,
                "base_fraction": base_fraction,
            },
        )
        return size, decision

    def reset(self, equity: float) -> None:
        self.state = DisciplineState(peak_equity=equity, day_start_equity=equity)
