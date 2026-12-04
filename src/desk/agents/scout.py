from __future__ import annotations

from desk.core.bus import EventBus
from desk.core.events import StructuredBotEvent
from desk.core.models import PairCandidate
from desk.data.orderflow import OrderFlowFeed
from desk.data.validate import SignalValidator


class ScoutAgent:
    """AGENT 1 — Live order-flow discovery with field validation + raw replay logging."""

    name = "scout"

    def __init__(
        self,
        feed: OrderFlowFeed,
        validator: SignalValidator,
        bus: EventBus | None = None,
        max_pairs: int = 30,
        min_liquidity_usd: float = 8000,
        max_age_minutes: float = 180,
    ):
        self.feed = feed
        self.validator = validator
        self.bus = bus
        self.max_pairs = max_pairs
        self.min_liquidity_usd = min_liquidity_usd
        self.max_age_minutes = max_age_minutes

    def scan(self) -> list[PairCandidate]:
        raw = self.feed.poll(force=True)
        accepted: list[PairCandidate] = []
        rejected = 0
        for c in raw:
            if c.liquidity_usd < self.min_liquidity_usd:
                continue
            if c.pool_age_minutes is not None and c.pool_age_minutes > self.max_age_minutes:
                continue
            result = self.validator.validate_candidate(c)
            if not result.ok:
                rejected += 1
                if self.bus:
                    self.bus.publish(
                        "scout.rejected",
                        source=self.name,
                        payload={
                            "mint": c.mint,
                            "symbol": c.symbol,
                            "reason_code": result.reason_code,
                            "errors": result.errors,
                            "payload_hash": result.payload_hash,
                        },
                    )
                continue
            # Stamp validation metadata onto raw for replay
            c.raw = dict(c.raw or {})
            c.raw["validation"] = result.normalized
            c.raw["payload_hash"] = result.payload_hash
            accepted.append(c)

        accepted = accepted[: self.max_pairs]
        if self.bus:
            self.bus.publish(
                "scout.batch",
                source=self.name,
                payload={
                    "accepted": len(accepted),
                    "rejected_invalid": rejected,
                    "feed_health": self.feed.health(),
                    "mints": [c.mint for c in accepted],
                },
            )
            self.bus.publish(
                "bot.event",
                source=self.name,
                payload=StructuredBotEvent(
                    bot=self.name,
                    action="scan",
                    rationale=f"accepted={len(accepted)} rejected_invalid={rejected}",
                    confidence=0.85 if accepted else 0.4,
                    reason_code="OK" if accepted else "DATA_INVALID",
                    payload={"accepted": len(accepted), "rejected": rejected},
                ).bus_payload(),
            )
        return accepted
