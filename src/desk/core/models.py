from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field, computed_field


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Verdict(str, Enum):
    PASS = "pass"
    REJECT = "reject"
    HOLD = "hold"
    EXIT = "exit"


class PairCandidate(BaseModel):
    """Normalized discovery record from Scout."""

    mint: str
    pair_address: str | None = None
    symbol: str = "UNKNOWN"
    name: str = ""
    chain_id: str = "solana"
    dex_id: str | None = None
    price_usd: float = 0.0
    liquidity_usd: float = 0.0
    volume_h1_usd: float = 0.0
    volume_m5_usd: float = 0.0
    volume_m15_usd: float = 0.0
    price_change_m5_pct: float = 0.0
    price_change_h1_pct: float = 0.0
    buys_h1: int = 0
    sells_h1: int = 0
    unique_buys_15m: int = 0
    pool_age_minutes: float | None = None
    fdv_usd: float | None = None
    source: str = "unknown"
    discovered_at: datetime = Field(default_factory=utcnow)
    raw: dict[str, Any] = Field(default_factory=dict)

    @computed_field  # type: ignore[prop-decorator]
    @property
    def volume_velocity_usd_per_min(self) -> float:
        """Prefer short-window velocity to avoid the $50k lag trap."""
        if self.volume_m5_usd > 0:
            return self.volume_m5_usd / 5.0
        if self.volume_m15_usd > 0:
            return self.volume_m15_usd / 15.0
        if self.volume_h1_usd > 0:
            return self.volume_h1_usd / 60.0
        return 0.0

    @computed_field  # type: ignore[prop-decorator]
    @property
    def buy_sell_ratio(self) -> float:
        if self.sells_h1 <= 0:
            return float(self.buys_h1) if self.buys_h1 else 0.0
        return self.buys_h1 / max(self.sells_h1, 1)


class SafetySnapshot(BaseModel):
    mint_authority_revoked: bool | None = None
    freeze_authority_revoked: bool | None = None
    lp_locked_pct: float | None = None
    top10_holders_pct: float | None = None
    cluster_ownership_pct: float | None = None
    same_funding_cluster_size: int | None = None
    honeypot_ok: bool | None = None
    rugcheck_score: float | None = None
    risks: list[str] = Field(default_factory=list)
    verified: bool = False
    source: str = "none"


class FilterResult(BaseModel):
    candidate: PairCandidate
    verdict: Verdict
    reason: str
    safety: SafetySnapshot = Field(default_factory=SafetySnapshot)
    adaptive_volume_ok: bool = False
    quant_signals: dict[str, float] = Field(default_factory=dict)


class AnalysisResult(BaseModel):
    mint: str
    symbol: str
    quant_score: float
    grok_score: float
    composite_score: float
    rationale: str
    factors: dict[str, float] = Field(default_factory=dict)
    used_grok: bool = False
    model: str | None = None


class Position(BaseModel):
    mint: str
    symbol: str
    entry_price: float
    size_usd: float
    quantity: float
    peak_price: float
    trailing_active: bool = False
    opened_at: datetime = Field(default_factory=utcnow)
    entry_score: float = 0.0
    paper: bool = True
    tx_hash: str | None = None
    # TWAP / candle buffers for precise exits
    price_samples: list[tuple[float, float]] = Field(default_factory=list)  # (ts, price)
    last_candle_close: float | None = None
    last_candle_ts: float | None = None

    def unrealized_pnl_pct(self, mark: float) -> float:
        if self.entry_price <= 0:
            return 0.0
        return (mark - self.entry_price) / self.entry_price


class TradeFill(BaseModel):
    id: str = Field(default_factory=lambda: uuid4().hex[:12])
    side: str
    mint: str
    symbol: str
    price: float
    size_usd: float
    quantity: float
    slippage_bps: float = 0.0
    fees_usd: float = 0.0
    score: float | None = None
    reason: str = ""
    paper: bool = True
    tx_hash: str | None = None
    ts: datetime = Field(default_factory=utcnow)


class Rejection(BaseModel):
    mint: str
    symbol: str
    agent: str
    reason: str
    details: dict[str, Any] = Field(default_factory=dict)
    ts: datetime = Field(default_factory=utcnow)


class EquityPoint(BaseModel):
    equity: float
    cash: float
    open_positions: int
    ts: datetime = Field(default_factory=utcnow)


class CycleReport(BaseModel):
    scanned: int = 0
    filtered_pass: int = 0
    analyzed: int = 0
    entries: int = 0
    exits: int = 0
    rejections: list[Rejection] = Field(default_factory=list)
    fills: list[TradeFill] = Field(default_factory=list)
