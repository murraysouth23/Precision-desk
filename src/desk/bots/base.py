from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from desk.core.bus import EventBus
from desk.core.models import AnalysisResult, FilterResult, PairCandidate


@dataclass
class BotContext:
    bus: EventBus
    paper_mode: bool = True


class StrategyBot(ABC):
    """Base for specialized strategy bots that emit intents on the shared bus."""

    name: str = "bot"

    def __init__(self, ctx: BotContext):
        self.ctx = ctx
        self.bus = ctx.bus
        self.paper_mode = ctx.paper_mode

    def emit(self, topic: str, payload: dict[str, Any]) -> None:
        self.bus.publish(topic, source=self.name, payload=payload)

    @abstractmethod
    def consider(
        self,
        candidate: PairCandidate,
        filt: FilterResult,
        analysis: AnalysisResult,
    ) -> dict[str, Any] | None:
        """Return an intent payload or None to pass."""
