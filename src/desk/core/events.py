from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


class StructuredBotEvent(BaseModel):
    """Canonical structured log emitted by every bot."""

    event_id: str = Field(default_factory=lambda: uuid4().hex[:12])
    bot: str
    ts: str = Field(default_factory=utcnow_iso)
    action: str
    rationale: str
    confidence: float = Field(ge=0.0, le=1.0)
    mint: str | None = None
    symbol: str | None = None
    reason_code: str | None = None
    payload: dict[str, Any] = Field(default_factory=dict)

    def bus_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


# Discipline / risk machine-readable reason codes
class ReasonCode:
    OK = "OK"
    KILL_MAX_DRAWDOWN = "KILL_MAX_DRAWDOWN"
    KILL_DAILY_LOSS = "KILL_DAILY_LOSS"
    BLOCK_MAX_POSITIONS = "BLOCK_MAX_POSITIONS"
    BLOCK_SINGLE_SIZE = "BLOCK_SINGLE_SIZE"
    BLOCK_PORTFOLIO_HEAT = "BLOCK_PORTFOLIO_HEAT"
    BLOCK_EQUITY_DEPLETED = "BLOCK_EQUITY_DEPLETED"
    BLOCK_KILL_ACTIVE = "BLOCK_KILL_ACTIVE"
    SIZE_CONVICTION = "SIZE_CONVICTION"
    REJECT_SCORE = "REJECT_SCORE"
    REJECT_DUPLICATE_MINT = "REJECT_DUPLICATE_MINT"
    REJECT_PAPER_ONLY = "REJECT_PAPER_ONLY"
    REJECT_INVALID_PRICE = "REJECT_INVALID_PRICE"
    REJECT_INSUFFICIENT_CASH = "REJECT_INSUFFICIENT_CASH"
    DATA_INVALID = "DATA_INVALID"
    DATA_STALE = "DATA_STALE"
    FILTER_PASS = "FILTER_PASS"
    FILTER_REJECT = "FILTER_REJECT"
