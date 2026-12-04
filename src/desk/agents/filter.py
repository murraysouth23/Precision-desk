from __future__ import annotations

from desk.core.models import FilterResult, PairCandidate, SafetySnapshot, Verdict
from desk.data.safety import SafetyClient


class FilterAgent:
    """
    AGENT 2 — Deterministic safety gate.

    Improvements over the viral blueprint:
    1. Adaptive volume: young pools may pass on velocity, not a rigid $50k H1.
    2. Cluster / bubble-map ownership to catch bundled insider wallets.
    3. Reject-on-unverifiable: never assume safe when data is missing.
    """

    def __init__(
        self,
        safety: SafetyClient,
        *,
        require_mint_revoked: bool = True,
        require_freeze_revoked: bool = True,
        min_lp_locked_pct: float = 95.0,
        max_top10_holders_pct: float = 18.0,
        soft_min_volume_h1_usd: float = 15000,
        young_pool_max_age_min: float = 30,
        min_volume_velocity_usd_per_min: float = 800,
        min_unique_buyers_15m: int = 25,
        max_cluster_ownership_pct: float = 22.0,
        max_same_funding_cluster_wallets: int = 8,
        reject_on_unverifiable: bool = True,
    ):
        self.safety = safety
        self.require_mint_revoked = require_mint_revoked
        self.require_freeze_revoked = require_freeze_revoked
        self.min_lp_locked_pct = min_lp_locked_pct
        self.max_top10_holders_pct = max_top10_holders_pct
        self.soft_min_volume_h1_usd = soft_min_volume_h1_usd
        self.young_pool_max_age_min = young_pool_max_age_min
        self.min_volume_velocity_usd_per_min = min_volume_velocity_usd_per_min
        self.min_unique_buyers_15m = min_unique_buyers_15m
        self.max_cluster_ownership_pct = max_cluster_ownership_pct
        self.max_same_funding_cluster_wallets = max_same_funding_cluster_wallets
        self.reject_on_unverifiable = reject_on_unverifiable

    def evaluate(self, candidate: PairCandidate) -> FilterResult:
        snap = self.safety.inspect(candidate.mint)
        volume_ok, volume_reason = self._adaptive_volume(candidate)
        quant = self._quant_signals(candidate, snap)

        if self.reject_on_unverifiable and not snap.verified:
            return self._reject(candidate, snap, volume_ok, quant, "REJECT: safety data unverifiable")

        if self.require_mint_revoked and snap.mint_authority_revoked is False:
            return self._reject(candidate, snap, volume_ok, quant, "REJECT: mint authority still active")

        if self.require_freeze_revoked and snap.freeze_authority_revoked is False:
            return self._reject(candidate, snap, volume_ok, quant, "REJECT: freeze authority still active")

        if snap.lp_locked_pct is not None and snap.lp_locked_pct < self.min_lp_locked_pct:
            return self._reject(
                candidate,
                snap,
                volume_ok,
                quant,
                f"REJECT: LP locked/burned {snap.lp_locked_pct:.1f}% < {self.min_lp_locked_pct}%",
            )
        if snap.lp_locked_pct is None and self.reject_on_unverifiable:
            return self._reject(candidate, snap, volume_ok, quant, "REJECT: LP lock status unverifiable")

        if snap.top10_holders_pct is not None and snap.top10_holders_pct > self.max_top10_holders_pct:
            return self._reject(
                candidate,
                snap,
                volume_ok,
                quant,
                f"REJECT: top10 holders {snap.top10_holders_pct:.1f}% > {self.max_top10_holders_pct}%",
            )

        # FIX 3 — Bundled insider wallets
        if (
            snap.cluster_ownership_pct is not None
            and snap.cluster_ownership_pct > self.max_cluster_ownership_pct
        ):
            return self._reject(
                candidate,
                snap,
                volume_ok,
                quant,
                f"REJECT: wallet cluster owns {snap.cluster_ownership_pct:.1f}% (bundled supply)",
            )
        if (
            snap.same_funding_cluster_size is not None
            and snap.same_funding_cluster_size > self.max_same_funding_cluster_wallets
        ):
            return self._reject(
                candidate,
                snap,
                volume_ok,
                quant,
                f"REJECT: same-funding cluster size {snap.same_funding_cluster_size}",
            )

        if snap.honeypot_ok is False:
            return self._reject(candidate, snap, volume_ok, quant, "REJECT: honeypot / transfer risk flagged")

        if not volume_ok:
            return self._reject(candidate, snap, volume_ok, quant, volume_reason)

        return FilterResult(
            candidate=candidate,
            verdict=Verdict.PASS,
            reason="PASSED adaptive safety + volume gate",
            safety=snap,
            adaptive_volume_ok=True,
            quant_signals=quant,
        )

    def _adaptive_volume(self, c: PairCandidate) -> tuple[bool, str]:
        age = c.pool_age_minutes
        velocity = c.volume_velocity_usd_per_min
        young = age is not None and age <= self.young_pool_max_age_min

        min_buyers = int(self.min_unique_buyers_15m)
        if young:
            if velocity >= self.min_volume_velocity_usd_per_min and c.unique_buys_15m >= min_buyers:
                return True, "young pool velocity OK"
            if velocity >= self.min_volume_velocity_usd_per_min * 1.5:
                return True, "young pool high velocity OK"
            return (
                False,
                f"REJECT: young pool velocity {velocity:.0f}/min < {self.min_volume_velocity_usd_per_min} "
                f"or buyers {c.unique_buys_15m} < {min_buyers}",
            )

        # Mature pools: soft absolute floor OR strong velocity
        if c.volume_h1_usd >= self.soft_min_volume_h1_usd:
            return True, "mature volume floor OK"
        if velocity >= self.min_volume_velocity_usd_per_min * 1.25:
            return True, "mature velocity override OK"
        return (
            False,
            f"REJECT: H1 volume ${c.volume_h1_usd:.0f} < ${self.soft_min_volume_h1_usd:.0f} "
            f"and velocity too weak ({velocity:.0f}/min)",
        )

    def _quant_signals(self, c: PairCandidate, snap: SafetySnapshot) -> dict[str, float]:
        return {
            "liquidity_usd": c.liquidity_usd,
            "volume_h1_usd": c.volume_h1_usd,
            "volume_velocity": c.volume_velocity_usd_per_min,
            "buy_sell_ratio": c.buy_sell_ratio,
            "unique_buys_15m": float(c.unique_buys_15m),
            "price_change_m5_pct": c.price_change_m5_pct,
            "top10_holders_pct": float(snap.top10_holders_pct or 0),
            "cluster_ownership_pct": float(snap.cluster_ownership_pct or 0),
            "lp_locked_pct": float(snap.lp_locked_pct or 0),
            "pool_age_minutes": float(c.pool_age_minutes or 0),
        }

    def _reject(
        self,
        candidate: PairCandidate,
        snap: SafetySnapshot,
        volume_ok: bool,
        quant: dict[str, float],
        reason: str,
    ) -> FilterResult:
        return FilterResult(
            candidate=candidate,
            verdict=Verdict.REJECT,
            reason=reason,
            safety=snap,
            adaptive_volume_ok=volume_ok,
            quant_signals=quant,
        )
