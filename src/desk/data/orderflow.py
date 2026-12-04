from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from desk.core.models import PairCandidate
from desk.data.market import MarketDataClient


@dataclass
class FlowSnapshot:
    mint: str
    symbol: str
    price_usd: float
    buys_delta: int
    sells_delta: int
    volume_delta_usd: float
    buy_pressure: float  # 0..1
    trade_rate_per_min: float
    ts: float = field(default_factory=time.time)


class OrderFlowFeed:
    """
    Real-time-ish Solana order-flow layer on top of public pair APIs.

    Polls DexScreener/GeckoTerminal, diffs txn/volume counters between ticks,
    and emits flow snapshots the Scout/bots can rank on. Safety/cluster checks
    stay in Filter — this feed only shapes signal urgency.
    """

    def __init__(self, market: MarketDataClient, poll_sec: float = 15.0):
        self.market = market
        self.poll_sec = poll_sec
        self._prev: dict[str, dict[str, float]] = {}
        self._last_poll = 0.0
        self._cache: list[PairCandidate] = []
        self._flows: dict[str, FlowSnapshot] = {}

    def poll(self, force: bool = False) -> list[PairCandidate]:
        now = time.time()
        if not force and self._cache and (now - self._last_poll) < self.poll_sec:
            return list(self._cache)

        boosted = self.market.fetch_dexscreener_boosted(limit=25)
        search = self.market.fetch_dexscreener_search("SOL", limit=25)
        gecko = self.market.fetch_geckoterminal_new(limit=20)

        by_mint: dict[str, PairCandidate] = {}
        for c in boosted + search + gecko:
            prev = by_mint.get(c.mint)
            if prev is None or c.liquidity_usd > prev.liquidity_usd:
                by_mint[c.mint] = c

        elapsed = max(now - self._last_poll, self.poll_sec) if self._last_poll else self.poll_sec
        flows: dict[str, FlowSnapshot] = {}
        for mint, c in by_mint.items():
            state = {
                "buys": float(c.buys_h1),
                "sells": float(c.sells_h1),
                "vol": float(c.volume_h1_usd),
                "price": float(c.price_usd),
            }
            prev = self._prev.get(mint)
            if prev:
                buys_d = max(0.0, state["buys"] - prev["buys"])
                sells_d = max(0.0, state["sells"] - prev["sells"])
                vol_d = max(0.0, state["vol"] - prev["vol"])
            else:
                # First sight: approximate short-window flow from m5 metrics
                buys_d = max(c.unique_buys_15m / 3.0, c.buys_h1 / 12.0)
                sells_d = max(c.sells_h1 / 12.0, 0.0)
                vol_d = c.volume_m5_usd or (c.volume_h1_usd / 12.0)

            total = buys_d + sells_d
            pressure = buys_d / total if total > 0 else 0.5
            rate = (buys_d + sells_d) / max(elapsed / 60.0, 1e-6)
            flows[mint] = FlowSnapshot(
                mint=mint,
                symbol=c.symbol,
                price_usd=c.price_usd,
                buys_delta=int(round(buys_d)),
                sells_delta=int(round(sells_d)),
                volume_delta_usd=vol_d,
                buy_pressure=pressure,
                trade_rate_per_min=rate,
            )
            # Annotate candidate raw with live flow for downstream agents
            c.raw = dict(c.raw or {})
            c.raw["orderflow"] = {
                "buys_delta": flows[mint].buys_delta,
                "sells_delta": flows[mint].sells_delta,
                "volume_delta_usd": flows[mint].volume_delta_usd,
                "buy_pressure": flows[mint].buy_pressure,
                "trade_rate_per_min": flows[mint].trade_rate_per_min,
                "ts": flows[mint].ts,
            }
            self._prev[mint] = state

        # Rank by live flow intensity (order flow first, not stale H1 volume)
        ranked = sorted(
            by_mint.values(),
            key=lambda x: (
                float((x.raw or {}).get("orderflow", {}).get("volume_delta_usd", 0)),
                x.volume_velocity_usd_per_min,
                x.liquidity_usd,
            ),
            reverse=True,
        )
        self._cache = ranked
        self._flows = flows
        self._last_poll = now
        return list(ranked)

    def flow(self, mint: str) -> FlowSnapshot | None:
        return self._flows.get(mint)

    def live_prices(self, mints: list[str]) -> dict[str, float]:
        out: dict[str, float] = {}
        for mint in mints:
            px = self.market.live_price(mint)
            if px:
                out[mint] = px
            elif mint in self._flows:
                out[mint] = self._flows[mint].price_usd
        return out

    def health(self) -> dict[str, Any]:
        return {
            "cached_pairs": len(self._cache),
            "tracked_mints": len(self._prev),
            "last_poll_age_sec": (time.time() - self._last_poll) if self._last_poll else None,
            "poll_sec": self.poll_sec,
        }
