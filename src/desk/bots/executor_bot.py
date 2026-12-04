from __future__ import annotations

from typing import Any

from desk.bots.base import BotContext
from desk.core.bus import BusEvent
from desk.core.discipline import DisciplineGuard
from desk.core.events import ReasonCode, StructuredBotEvent
from desk.core.models import AnalysisResult, PairCandidate, Position, TradeFill


class ExecutorBot:
    """
    Paper-first execution bot.

    Never connects to wallets or broadcasts Solana transactions.
    Phantom / live addresses are ignored until explicitly enabled later.
    """

    name = "executor"

    def __init__(
        self,
        ctx: BotContext,
        discipline: DisciplineGuard,
        *,
        base_fraction: float = 0.08,
        paper_slippage_bps: float = 150,
        paper_fee_usd: float = 0.35,
        min_score: float = 0.62,
    ):
        assert ctx.paper_mode, "ExecutorBot refuses non-paper construction"
        self.ctx = ctx
        self.bus = ctx.bus
        self.discipline = discipline
        self.base_fraction = base_fraction
        self.paper_slippage_bps = paper_slippage_bps
        self.paper_fee_usd = paper_fee_usd
        self.min_score = min_score
        self.claimed: dict[str, str] = {}  # mint -> bot
        self.bus.subscribe("intent.proposed", self._on_intent)

    def _emit(self, action: str, rationale: str, confidence: float, **kwargs: Any) -> StructuredBotEvent:
        ev = StructuredBotEvent(
            bot=self.name,
            action=action,
            rationale=rationale,
            confidence=confidence,
            **kwargs,
        )
        self.bus.publish("bot.event", source=self.name, payload=ev.bus_payload())
        return ev

    def _on_intent(self, event: BusEvent) -> None:
        # Coordination only — actual fills go through try_execute called by desk
        mint = event.payload.get("mint")
        bot = event.payload.get("bot")
        if not mint or not bot:
            return
        # Highest urgency wins claim if contested
        existing = self.claimed.get(mint)
        if existing and existing != bot:
            self._emit(
                "claim_conflict",
                f"{bot} contested {mint} already claimed by {existing}",
                0.4,
                mint=mint,
                symbol=event.payload.get("symbol"),
                reason_code="CLAIM_CONFLICT",
                payload={"existing": existing, "challenger": bot, "urgency": event.payload.get("urgency")},
            )
            # Keep higher urgency
            if float(event.payload.get("urgency") or 0) <= 0.5:
                return
        self.claimed[mint] = bot
        self._emit(
            "claim",
            f"claimed {mint} for {bot}",
            0.7,
            mint=mint,
            symbol=event.payload.get("symbol"),
            reason_code=ReasonCode.OK,
            payload={"owner_bot": bot},
        )

    def try_execute(
        self,
        *,
        balance: float,
        equity: float,
        positions: dict[str, Position],
        candidate: PairCandidate,
        analysis: AnalysisResult,
        owner_bot: str,
    ) -> tuple[Position | None, TradeFill | None, StructuredBotEvent]:
        if analysis.composite_score < self.min_score:
            ev = self._emit(
                "reject",
                f"score {analysis.composite_score:.4f} < {self.min_score}",
                analysis.composite_score,
                mint=candidate.mint,
                symbol=candidate.symbol,
                reason_code=ReasonCode.REJECT_SCORE,
            )
            return None, None, ev

        if candidate.mint in positions:
            ev = self._emit(
                "reject",
                "already holding mint",
                0.9,
                mint=candidate.mint,
                symbol=candidate.symbol,
                reason_code=ReasonCode.REJECT_DUPLICATE_MINT,
            )
            return None, None, ev

        if candidate.price_usd <= 0:
            ev = self._emit(
                "reject",
                "invalid mark price",
                1.0,
                mint=candidate.mint,
                symbol=candidate.symbol,
                reason_code=ReasonCode.REJECT_INVALID_PRICE,
            )
            return None, None, ev

        open_notional = sum(p.size_usd for p in positions.values())
        size, size_dec = self.discipline.conviction_size(
            equity=equity,
            score=analysis.composite_score,
            base_fraction=self.base_fraction,
        )
        self.bus.publish(
            "discipline.decision",
            source=self.name,
            payload={
                "kind": "size",
                "reason_code": size_dec.reason_code,
                "rationale": size_dec.rationale,
                "details": size_dec.details,
            },
        )

        allow = self.discipline.allow_entry(
            equity=equity,
            open_positions=len(positions),
            proposed_size_usd=size,
            open_notional_usd=open_notional,
        )
        self.bus.publish(
            "discipline.decision",
            source=self.name,
            payload={
                "kind": "allow_entry",
                "reason_code": allow.reason_code,
                "rationale": allow.rationale,
                "details": allow.details,
            },
        )
        if not allow.allowed:
            ev = self._emit(
                "reject",
                allow.rationale,
                0.95,
                mint=candidate.mint,
                symbol=candidate.symbol,
                reason_code=allow.reason_code,
                payload=allow.details,
            )
            return None, None, ev

        slip = self.paper_slippage_bps / 10_000.0
        fill_price = candidate.price_usd * (1.0 + slip)
        fees = self.paper_fee_usd
        if size + fees > balance:
            ev = self._emit(
                "reject",
                "insufficient cash after fees",
                0.9,
                mint=candidate.mint,
                symbol=candidate.symbol,
                reason_code=ReasonCode.REJECT_INSUFFICIENT_CASH,
            )
            return None, None, ev

        qty = size / fill_price
        pos = Position(
            mint=candidate.mint,
            symbol=candidate.symbol,
            entry_price=fill_price,
            size_usd=size,
            quantity=qty,
            peak_price=fill_price,
            trailing_active=False,
            entry_score=analysis.composite_score,
            paper=True,
            last_candle_close=fill_price,
        )
        # stash owner bot on raw-like extension via entry reason
        fill = TradeFill(
            side="buy",
            mint=candidate.mint,
            symbol=candidate.symbol,
            price=fill_price,
            size_usd=size,
            quantity=qty,
            slippage_bps=self.paper_slippage_bps,
            fees_usd=fees,
            score=analysis.composite_score,
            reason=f"paper:{owner_bot}:{size_dec.reason_code}:{analysis.rationale}",
            paper=True,
        )
        ev = self._emit(
            "paper_fill",
            f"PAPER buy {candidate.symbol} ${size:.2f} via {owner_bot} (no wallet, no broadcast)",
            min(1.0, analysis.composite_score),
            mint=candidate.mint,
            symbol=candidate.symbol,
            reason_code=ReasonCode.SIZE_CONVICTION,
            payload={
                "owner_bot": owner_bot,
                "size_usd": size,
                "fill_price": fill_price,
                "paper": True,
                "wallet_connected": False,
            },
        )
        self.bus.publish(
            "trade.opened",
            source=self.name,
            payload={
                "bot": owner_bot,
                "mint": candidate.mint,
                "symbol": candidate.symbol,
                "size_usd": size,
                "price": fill_price,
                "score": analysis.composite_score,
                "paper": True,
            },
        )
        return pos, fill, ev
