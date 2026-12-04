from __future__ import annotations

from typing import Any

from desk.bots.base import BotContext, StrategyBot
from desk.core.events import ReasonCode, StructuredBotEvent
from desk.core.models import AnalysisResult, FilterResult, PairCandidate


class SniperBot(StrategyBot):
    name = "sniper"

    def __init__(
        self,
        ctx: BotContext,
        min_score: float = 0.66,
        max_age_min: float = 25,
        min_velocity: float = 1000,
    ):
        super().__init__(ctx)
        self.min_score = min_score
        self.max_age_min = max_age_min
        self.min_velocity = min_velocity

    def consider(
        self,
        candidate: PairCandidate,
        filt: FilterResult,
        analysis: AnalysisResult,
    ) -> dict[str, Any] | None:
        age = candidate.pool_age_minutes
        conf = analysis.composite_score
        if (
            age is None
            or age > self.max_age_min
            or analysis.composite_score < self.min_score
            or candidate.volume_velocity_usd_per_min < self.min_velocity
            or candidate.price_change_m5_pct > 60
        ):
            self.emit(
                "bot.event",
                StructuredBotEvent(
                    bot=self.name,
                    action="skip",
                    rationale=(
                        f"age={age} vel={candidate.volume_velocity_usd_per_min:.0f} "
                        f"score={analysis.composite_score:.3f}"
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
            "style": "snipe",
            "hold_hint_min": 25,
            "score": analysis.composite_score,
            "urgency": 0.9,
            "reason": f"snipe age={age:.0f}m vel={candidate.volume_velocity_usd_per_min:.0f}/min",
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
                confidence=min(1.0, conf + 0.1),
                mint=candidate.mint,
                symbol=candidate.symbol,
                reason_code=ReasonCode.OK,
            ).bus_payload(),
        )
        return intent
