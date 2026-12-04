from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import httpx

from desk.core.models import PairCandidate
from desk.data.http import get_json, make_client


def _age_minutes(created_ms: int | None) -> float | None:
    if not created_ms:
        return None
    created = datetime.fromtimestamp(created_ms / 1000, tz=timezone.utc)
    return (datetime.now(timezone.utc) - created).total_seconds() / 60.0


def _from_dexscreener_pair(pair: dict[str, Any]) -> PairCandidate | None:
    if pair.get("chainId") != "solana":
        return None
    base = pair.get("baseToken") or {}
    mint = base.get("address")
    if not mint:
        return None
    volume = pair.get("volume") or {}
    txns = pair.get("txns") or {}
    h1 = txns.get("h1") or {}
    m5 = txns.get("m5") or {}
    price_change = pair.get("priceChange") or {}
    liquidity = pair.get("liquidity") or {}

    buys_m5 = int(m5.get("buys") or 0)
    # Approximate unique buyers when API does not expose them.
    unique_est = max(buys_m5 * 2, int(h1.get("buys") or 0) // 3)

    return PairCandidate(
        mint=mint,
        pair_address=pair.get("pairAddress"),
        symbol=base.get("symbol") or "UNKNOWN",
        name=base.get("name") or "",
        dex_id=pair.get("dexId"),
        price_usd=float(pair.get("priceUsd") or 0),
        liquidity_usd=float(liquidity.get("usd") or 0),
        volume_h1_usd=float(volume.get("h1") or 0),
        volume_m5_usd=float(volume.get("m5") or 0),
        volume_m15_usd=float(volume.get("m15") or 0),
        price_change_m5_pct=float(price_change.get("m5") or 0),
        price_change_h1_pct=float(price_change.get("h1") or 0),
        buys_h1=int(h1.get("buys") or 0),
        sells_h1=int(h1.get("sells") or 0),
        unique_buys_15m=unique_est,
        pool_age_minutes=_age_minutes(pair.get("pairCreatedAt")),
        fdv_usd=float(pair["fdv"]) if pair.get("fdv") is not None else None,
        source="dexscreener",
        raw=pair,
    )


class MarketDataClient:
    """Multi-source pair discovery for Scout."""

    def __init__(self, client: httpx.Client | None = None):
        self._client = client or make_client()
        self._owns = client is None

    def close(self) -> None:
        if self._owns:
            self._client.close()

    def __enter__(self) -> "MarketDataClient":
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def fetch_dexscreener_boosted(self, limit: int = 30) -> list[PairCandidate]:
        url = "https://api.dexscreener.com/token-boosts/latest/v1"
        try:
            payload = get_json(self._client, url)
        except Exception:
            return []
        if not isinstance(payload, list):
            return []
        out: list[PairCandidate] = []
        for item in payload:
            if item.get("chainId") != "solana":
                continue
            mint = item.get("tokenAddress")
            if not mint:
                continue
            # Enrich via pairs endpoint
            enriched = self.fetch_pairs_for_mint(mint)
            if enriched:
                out.append(enriched[0])
            if len(out) >= limit:
                break
        return out

    def fetch_dexscreener_search(self, query: str = "SOL", limit: int = 30) -> list[PairCandidate]:
        url = "https://api.dexscreener.com/latest/dex/search"
        try:
            payload = get_json(self._client, url, params={"q": query})
        except Exception:
            return []
        pairs = payload.get("pairs") if isinstance(payload, dict) else None
        if not isinstance(pairs, list):
            return []
        out: list[PairCandidate] = []
        for pair in pairs:
            cand = _from_dexscreener_pair(pair)
            if cand:
                out.append(cand)
            if len(out) >= limit:
                break
        return out

    def fetch_pairs_for_mint(self, mint: str) -> list[PairCandidate]:
        url = f"https://api.dexscreener.com/latest/dex/tokens/{mint}"
        try:
            payload = get_json(self._client, url)
        except Exception:
            return []
        pairs = payload.get("pairs") if isinstance(payload, dict) else None
        if not isinstance(pairs, list):
            return []
        out: list[PairCandidate] = []
        for pair in pairs:
            cand = _from_dexscreener_pair(pair)
            if cand:
                out.append(cand)
        return out

    def fetch_geckoterminal_new(self, limit: int = 30) -> list[PairCandidate]:
        url = "https://api.geckoterminal.com/api/v2/networks/solana/new_pools"
        try:
            payload = get_json(self._client, url)
        except Exception:
            return []
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, list):
            return []
        out: list[PairCandidate] = []
        for item in data[:limit]:
            attrs = item.get("attributes") or {}
            rel = item.get("relationships") or {}
            base_rel = ((rel.get("base_token") or {}).get("data") or {})
            mint = (base_rel.get("id") or "").replace("solana_", "")
            if not mint:
                continue
            # Prefer DexScreener enrichment when possible
            enriched = self.fetch_pairs_for_mint(mint)
            if enriched:
                cand = enriched[0]
                cand.source = "geckoterminal+dexscreener"
                out.append(cand)
                continue
            out.append(
                PairCandidate(
                    mint=mint,
                    pair_address=attrs.get("address"),
                    symbol=attrs.get("name") or "UNKNOWN",
                    price_usd=float(attrs.get("base_token_price_usd") or 0),
                    liquidity_usd=float(attrs.get("reserve_in_usd") or 0),
                    volume_h1_usd=float(attrs.get("volume_usd_h1") or 0) if attrs.get("volume_usd_h1") else 0,
                    source="geckoterminal",
                    raw=item,
                )
            )
        return out

    def live_price(self, mint: str) -> float | None:
        pairs = self.fetch_pairs_for_mint(mint)
        if not pairs:
            return None
        # Prefer highest-liquidity Solana pair
        pairs.sort(key=lambda p: p.liquidity_usd, reverse=True)
        return pairs[0].price_usd or None
