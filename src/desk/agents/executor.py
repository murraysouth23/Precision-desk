from __future__ import annotations

from desk.core.models import AnalysisResult, PairCandidate, Position, TradeFill


class ExecutorAgent:
    """AGENT 4 — Position sizing + paper/live entry. Single entry per mint. Max 8% equity."""

    def __init__(
        self,
        *,
        position_fraction: float = 0.08,
        max_open_positions: int = 4,
        single_entry_per_mint: bool = True,
        paper_slippage_bps: float = 150,
        paper_priority_fee_usd: float = 0.35,
        min_score_to_enter: float = 0.62,
        paper_mode: bool = True,
    ):
        self.position_fraction = position_fraction
        self.max_open_positions = max_open_positions
        self.single_entry_per_mint = single_entry_per_mint
        self.paper_slippage_bps = paper_slippage_bps
        self.paper_priority_fee_usd = paper_priority_fee_usd
        self.min_score_to_enter = min_score_to_enter
        self.paper_mode = paper_mode

    def try_enter(
        self,
        *,
        balance: float,
        positions: dict[str, Position],
        candidate: PairCandidate,
        analysis: AnalysisResult,
    ) -> tuple[Position | None, TradeFill | None, str | None]:
        if analysis.composite_score < self.min_score_to_enter:
            return None, None, f"score {analysis.composite_score:.2f} < {self.min_score_to_enter}"

        if self.single_entry_per_mint and candidate.mint in positions:
            return None, None, "already holding mint (no averaging down)"

        if len(positions) >= self.max_open_positions:
            return None, None, f"max open positions ({self.max_open_positions})"

        if candidate.price_usd <= 0:
            return None, None, "invalid mark price"

        notional = round(balance * self.position_fraction, 2)
        if notional < 5:
            return None, None, "position size too small"

        if not self.paper_mode:
            return None, None, "LIVE mode requires explicit Jupiter wiring — staying paper-safe"

        slip = self.paper_slippage_bps / 10_000.0
        fill_price = candidate.price_usd * (1.0 + slip)
        fees = self.paper_priority_fee_usd
        spend = notional + fees
        if spend > balance:
            return None, None, "insufficient cash after fees"

        qty = notional / fill_price
        pos = Position(
            mint=candidate.mint,
            symbol=candidate.symbol,
            entry_price=fill_price,
            size_usd=notional,
            quantity=qty,
            peak_price=fill_price,
            trailing_active=False,
            entry_score=analysis.composite_score,
            paper=True,
            price_samples=[],
            last_candle_close=fill_price,
        )
        fill = TradeFill(
            side="buy",
            mint=candidate.mint,
            symbol=candidate.symbol,
            price=fill_price,
            size_usd=notional,
            quantity=qty,
            slippage_bps=self.paper_slippage_bps,
            fees_usd=fees,
            score=analysis.composite_score,
            reason=analysis.rationale,
            paper=True,
        )
        return pos, fill, None
