from __future__ import annotations

from typing import Any

from desk.bots.base import BotContext, StrategyBot
from desk.core.events import ReasonCode, StructuredBotEvent
from desk.core.models import AnalysisResult, FilterResult, PairCandidate


class SwingBot(StrategyBot):
    name = "swing"

    def __init__(self, ctx: BotContext, min_score: float = 0.68, min_liquidity: float = 40_000):
        super().__init__(ctx)
        self.min_score = min_score
        self.min_liquidity = min_liquidity

    def consider(
        self,
        candidate: PairCandidate,
        filt: FilterResult,
        analysis: AnalysisResult,
    ) -> dict[str, Any] | None:
        conf = analysis.composite_score
        if (
            analysis.composite_score < self.min_score
            or candidate.liquidity_usd < self.min_liquidity
            or candidate.buy_sell_ratio < 1.1
            or candidate.price_change_m5_pct > 40
            or (candidate.pool_age_minutes or 0) < 25
        ):
            self.emit(
                "bot.event",
                StructuredBotEvent(
                    bot=self.name,
                    action="skip",
                    rationale=(
                        f"score={analysis.composite_score:.3f} liq={candidate.liquidity_usd:.0f} "
                        f"bs={candidate.buy_sell_ratio:.2f}"
                    ),
                    confidence=conf,
                    mint=candidate.mint,
                    symbol=candidate.symbol,
                    reason_code=ReasonCode.REJECT_SCORE,
                ).bus_payload(),
            )
            return None

        intent = {
            "bot": self.name,
            "mint": candidate.mint,
            "symbol": candidate.symbol,
            "style": "swing",
            "hold_hint_min": 120,
            "score": analysis.composite_score,
            "urgency": 0.35,
            "reason": f"swing liq=${candidate.liquidity_usd:.0f} b/s={candidate.buy_sell_ratio:.2f}",
            "candidate": candidate.model_dump(mode="json"),
            "analysis": analysis.model_dump(mode="json"),
        }
        self.emit("intent.proposed", intent)
        self.emit(
            "bot.event",
            StructuredBotEvent(
                bot=self.name,
                action="propose_intent",
                rationale=intent["reason"],
                confidence=conf,
                mint=candidate.mint,
                symbol=candidate.symbol,
                reason_code=ReasonCode.OK,
            ).bus_payload(),
        )
        return intent
