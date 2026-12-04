from __future__ import annotations

from collections import defaultdict
from typing import Any

import httpx

from desk.core.models import SafetySnapshot
from desk.data.http import get_json, make_client


def _cluster_from_holders(holders: list[dict[str, Any]]) -> tuple[float, int]:
    """
    Heuristic bubble-map / funding-cluster detector.

    Rug creators often split supply across many fresh wallets that share:
    - identical or near-identical balances (bundled distribution)
    - common funding lineage markers when present in RugCheck payloads
    - sequential / patterned owner prefixes (weak signal)

    Returns (cluster_ownership_pct, largest_same_funding_cluster_size).
    """
    if not holders:
        return 0.0, 0

    # Balance banding: group wallets with nearly identical pct holdings.
    bands: dict[str, list[float]] = defaultdict(list)
    funding_groups: dict[str, list[float]] = defaultdict(list)
    total_cluster_pct = 0.0

    for h in holders:
        pct = float(h.get("pct") or h.get("percentage") or h.get("share") or 0)
        if pct <= 0:
            continue
        # Band by 0.25% buckets for identical-bundle detection
        band_key = f"{round(pct * 4) / 4:.2f}"
        bands[band_key].append(pct)

        funder = (
            h.get("fundedBy")
            or h.get("funded_by")
            or h.get("funder")
            or (h.get("insider") and "insider")
            or None
        )
        if isinstance(funder, dict):
            funder = funder.get("address") or funder.get("owner")
        if funder:
            funding_groups[str(funder)].append(pct)

    # Any band with >= 4 wallets at near-identical size is suspicious.
    for members in bands.values():
        if len(members) >= 4:
            total_cluster_pct += sum(members)

    largest_funding = 0
    funding_cluster_pct = 0.0
    for members in funding_groups.values():
        largest_funding = max(largest_funding, len(members))
        if len(members) >= 3:
            funding_cluster_pct += sum(members)

    cluster_pct = max(total_cluster_pct, funding_cluster_pct)
    # Cap at 100 for sanity
    return min(cluster_pct, 100.0), largest_funding


class SafetyClient:
    """Deterministic rug / authority / holder-cluster checks. Never delegated to an LLM."""

    def __init__(
        self,
        rugcheck_base: str = "https://api.rugcheck.xyz/v1",
        solana_rpc: str = "https://api.mainnet-beta.solana.com",
        client: httpx.Client | None = None,
    ):
        self.rugcheck_base = rugcheck_base.rstrip("/")
        self.solana_rpc = solana_rpc
        self._client = client or make_client(timeout=20.0)
        self._owns = client is None

    def close(self) -> None:
        if self._owns:
            self._client.close()

    def inspect(self, mint: str) -> SafetySnapshot:
        snap = SafetySnapshot(source="composite")
        risks: list[str] = []

        rug = self._rugcheck_report(mint)
        if rug:
            snap.source = "rugcheck"
            snap.verified = True
            token = rug.get("token") or {}
            mint_auth = token.get("mintAuthority")
            freeze_auth = token.get("freezeAuthority")
            # RugCheck null / missing authority => revoked
            snap.mint_authority_revoked = mint_auth in (None, "", "null")
            snap.freeze_authority_revoked = freeze_auth in (None, "", "null")

            markets = rug.get("markets") or []
            lp_locked = self._lp_locked_pct(markets, rug)
            snap.lp_locked_pct = lp_locked

            top10 = rug.get("topHolders") or rug.get("top_holders") or []
            holders_norm = self._normalize_holders(top10, rug)
            if holders_norm:
                snap.top10_holders_pct = sum(h["pct"] for h in holders_norm[:10])
                cluster_pct, cluster_size = _cluster_from_holders(holders_norm)
                snap.cluster_ownership_pct = cluster_pct
                snap.same_funding_cluster_size = cluster_size

            score = rug.get("score") or rug.get("score_normalised")
            if score is not None:
                try:
                    snap.rugcheck_score = float(score)
                except (TypeError, ValueError):
                    pass

            for r in rug.get("risks") or []:
                if isinstance(r, dict):
                    name = r.get("name") or r.get("level") or "risk"
                    risks.append(str(name))
                else:
                    risks.append(str(r))

            # Honeypot / transfer hooks if present
            if any("honeypot" in r.lower() or "transfer" in r.lower() for r in risks):
                snap.honeypot_ok = False
            else:
                snap.honeypot_ok = True
        else:
            # Fallback: Solana RPC mint account parse (authorities only)
            auth = self._rpc_authorities(mint)
            if auth:
                snap.mint_authority_revoked = auth["mint_revoked"]
                snap.freeze_authority_revoked = auth["freeze_revoked"]
                snap.verified = True
                snap.source = "solana_rpc"
            else:
                snap.verified = False
                risks.append("unverifiable_safety_data")

        snap.risks = risks
        return snap

    def _rugcheck_report(self, mint: str) -> dict[str, Any] | None:
        url = f"{self.rugcheck_base}/tokens/{mint}/report"
        try:
            payload = get_json(self._client, url)
        except Exception:
            return None
        return payload if isinstance(payload, dict) else None

    def _normalize_holders(self, top: list[Any], rug: dict[str, Any]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for h in top:
            if not isinstance(h, dict):
                continue
            pct = h.get("pct")
            if pct is None:
                pct = h.get("percentage")
            if pct is None and h.get("uiAmount") and rug.get("token", {}).get("supply"):
                try:
                    pct = 100.0 * float(h["uiAmount"]) / float(rug["token"]["supply"])
                except Exception:
                    pct = 0.0
            out.append(
                {
                    "owner": h.get("owner") or h.get("address") or h.get("wallet"),
                    "pct": float(pct or 0),
                    "fundedBy": h.get("fundedBy") or h.get("funded_by"),
                    "insider": h.get("insider"),
                }
            )
        # Also merge graph/insider clusters if RugCheck exposes them
        for graph in rug.get("graphInsiders") or rug.get("insiderNetworks") or []:
            if isinstance(graph, dict):
                out.append(
                    {
                        "owner": graph.get("id") or graph.get("address"),
                        "pct": float(graph.get("pct") or graph.get("tokenPercentage") or 0),
                        "fundedBy": graph.get("fundedBy") or "insider_graph",
                        "insider": True,
                    }
                )
        return out

    def _lp_locked_pct(self, markets: list[Any], rug: dict[str, Any]) -> float | None:
        # Prefer explicit lock fields
        if "lpLockedPct" in rug:
            try:
                return float(rug["lpLockedPct"])
            except (TypeError, ValueError):
                pass
        locked = 0.0
        total = 0.0
        for m in markets:
            if not isinstance(m, dict):
                continue
            lp = m.get("lp") or m
            try:
                t = float(lp.get("lpAmount") or lp.get("total") or 0)
                l = float(lp.get("lpLocked") or lp.get("locked") or 0)
            except (TypeError, ValueError):
                continue
            total += t
            locked += l
        if total > 0:
            return 100.0 * locked / total
        # Some reports expose boolean locks only
        if rug.get("markets"):
            locks = []
            for m in markets:
                if isinstance(m, dict) and "lpLocked" in (m.get("lp") or m):
                    locks.append(bool((m.get("lp") or m).get("lpLocked")))
            if locks and all(locks):
                return 100.0
        return None

    def _rpc_authorities(self, mint: str) -> dict[str, bool] | None:
        """Minimal SPL mint authority probe via getAccountInfo (parsed)."""
        body = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "getAccountInfo",
            "params": [mint, {"encoding": "jsonParsed"}],
        }
        try:
            resp = self._client.post(self.solana_rpc, json=body)
            resp.raise_for_status()
            value = ((resp.json() or {}).get("result") or {}).get("value")
            if not value:
                return None
            info = ((value.get("data") or {}).get("parsed") or {}).get("info") or {}
            return {
                "mint_revoked": info.get("mintAuthority") is None,
                "freeze_revoked": info.get("freezeAuthority") is None,
            }
        except Exception:
            return None
