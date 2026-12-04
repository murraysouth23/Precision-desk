from __future__ import annotations

import time
from dataclasses import dataclass

from desk.core.models import Position, TradeFill


@dataclass
class ExitSignal:
    mint: str
    reason: str
    mark: float
    twap: float
    pnl_pct: float


class RiskAgent:
    """
    AGENT 5 — Capital preservation.

    FIX 2 vs viral blueprint:
    - Stops evaluate on TWAP / synthetic 1-minute candle close, not raw ticks.
    - Wider hard stop (-8%) and later trailing activation (+15%) to survive
      Solana memecoin micro-structure spreads of 8–15%.
    """

    def __init__(
        self,
        *,
        hard_stop_pct: float = -0.08,
        trailing_activate_pct: float = 0.15,
        trailing_giveback_pct: float = 0.07,
        twap_window_sec: float = 60,
        twap_samples: int = 12,
        require_candle_close_confirm: bool = True,
        candle_confirm_seconds: float = 60,
        paper_exit_slippage_bps: float = 180,
        paper_priority_fee_usd: float = 0.35,
    ):
        self.hard_stop_pct = hard_stop_pct
        self.trailing_activate_pct = trailing_activate_pct
        self.trailing_giveback_pct = trailing_giveback_pct
        self.twap_window_sec = twap_window_sec
        self.twap_samples = twap_samples
        self.require_candle_close_confirm = require_candle_close_confirm
        self.candle_confirm_seconds = candle_confirm_seconds
        self.paper_exit_slippage_bps = paper_exit_slippage_bps
        self.paper_priority_fee_usd = paper_priority_fee_usd

    def observe(self, position: Position, mark: float, now: float | None = None) -> float:
        """Record a price sample and return current TWAP."""
        ts = now if now is not None else time.time()
        position.price_samples.append((ts, mark))
        # Keep a rolling window
        cutoff = ts - self.twap_window_sec
        position.price_samples = [(t, p) for t, p in position.price_samples if t >= cutoff]
        # Bound sample count
        if len(position.price_samples) > self.twap_samples * 3:
            position.price_samples = position.price_samples[-self.twap_samples * 3 :]

        twap = self.twap(position)
        # Synthetic candle close: update once per confirm window
        if position.last_candle_ts is None:
            position.last_candle_ts = ts
            position.last_candle_close = twap
        elif ts - position.last_candle_ts >= self.candle_confirm_seconds:
            position.last_candle_close = twap
            position.last_candle_ts = ts
        return twap

    def twap(self, position: Position) -> float:
        samples = position.price_samples
        if not samples:
            return position.entry_price
        # Equal-weight recent samples (true TWAP would weight by time; samples are periodic)
        recent = samples[-self.twap_samples :]
        return sum(p for _, p in recent) / len(recent)

    def evaluate(self, positions: dict[str, Position], live_prices: dict[str, float]) -> list[ExitSignal]:
        exits: list[ExitSignal] = []
        now = time.time()
        for mint, pos in list(positions.items()):
            mark = live_prices.get(mint)
            if mark is None or mark <= 0:
                continue
            twap = self.observe(pos, mark, now=now)
            decision_price = pos.last_candle_close if self.require_candle_close_confirm else twap
            if decision_price is None:
                decision_price = twap

            if decision_price > pos.peak_price:
                pos.peak_price = decision_price

            pnl = pos.unrealized_pnl_pct(decision_price)
            if (not pos.trailing_active) and pnl >= self.trailing_activate_pct:
                pos.trailing_active = True

            # Hard stop on confirmed price, not a single tick
            if pnl <= self.hard_stop_pct:
                exits.append(
                    ExitSignal(
                        mint=mint,
                        reason=f"HARD STOP {pnl:.2%} on candle/TWAP",
                        mark=mark,
                        twap=twap,
                        pnl_pct=pnl,
                    )
                )
                continue

            if pos.trailing_active:
                drawdown = (decision_price - pos.peak_price) / pos.peak_price
                if drawdown <= -self.trailing_giveback_pct:
                    exits.append(
                        ExitSignal(
                            mint=mint,
                            reason=f"TRAILING STOP {drawdown:.2%} from peak on candle/TWAP",
                            mark=mark,
                            twap=twap,
                            pnl_pct=pnl,
                        )
                    )
        return exits

    def settle_exit(self, pos: Position, signal: ExitSignal) -> TradeFill:
        slip = self.paper_exit_slippage_bps / 10_000.0
        # Sell into the bid — adverse slippage
        fill_price = signal.mark * (1.0 - slip)
        proceeds = pos.quantity * fill_price
        fees = self.paper_priority_fee_usd
        return TradeFill(
            side="sell",
            mint=pos.mint,
            symbol=pos.symbol,
            price=fill_price,
            size_usd=round(proceeds, 4),
            quantity=pos.quantity,
            slippage_bps=self.paper_exit_slippage_bps,
            fees_usd=fees,
            reason=signal.reason,
            paper=pos.paper,
        )
