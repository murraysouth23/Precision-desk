from __future__ import annotations

from typing import Any

from desk.bots.base import BotContext, StrategyBot
from desk.core.events import ReasonCode, StructuredBotEvent
from desk.core.models import AnalysisResult, FilterResult, PairCandidate


class ScalperBot(StrategyBot):
    name = "scalper"

    def __init__(self, ctx: BotContext, min_score: float = 0.64, min_pressure: float = 0.58):
        super().__init__(ctx)
        self.min_score = min_score
        self.min_pressure = min_pressure

    def consider(
        self,
        candidate: PairCandidate,
        filt: FilterResult,
        analysis: AnalysisResult,
    ) -> dict[str, Any] | None:
        flow = (candidate.raw or {}).get("orderflow") or {}
        pressure = float(flow.get("buy_pressure") or 0.5)
        rate = float(flow.get("trade_rate_per_min") or 0)
        conf = min(1.0, (analysis.composite_score + pressure) / 2)

        if analysis.composite_score < self.min_score or pressure < self.min_pressure or rate < 8:
            self.emit(
                "bot.event",
                StructuredBotEvent(
                    bot=self.name,
                    action="skip",
                    rationale=f"score={analysis.composite_score:.3f} pressure={pressure:.2f} rate={rate:.1f}",
                    confidence=conf,
                    mint=candidate.mint,
                    symbol=candidate.symbol,
                    reason_code=ReasonCode.REJECT_SCORE,
                ).bus_payload(),
            )
            return None
        if candidate.pool_age_minutes is not None and candidate.pool_age_minutes > 90:
            return None

        intent = {
            "bot": self.name,
            "mint": candidate.mint,
            "symbol": candidate.symbol,
            "style": "scalp",
            "hold_hint_min": 8,
            "score": analysis.composite_score,
            "urgency": min(1.0, rate / 40.0),
            "reason": f"scalp pressure={pressure:.2f} rate={rate:.1f}/min",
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
                payload={"urgency": intent["urgency"]},
            ).bus_payload(),
        )
        return intent
