from desk.agents.filter import FilterAgent
from desk.core.models import PairCandidate, SafetySnapshot


class FakeSafety:
    def __init__(self, snap: SafetySnapshot):
        self.snap = snap

    def inspect(self, mint: str) -> SafetySnapshot:
        return self.snap


def _cand(**kwargs) -> PairCandidate:
    base = dict(
        mint="m",
        symbol="T",
        price_usd=1.0,
        liquidity_usd=50_000,
        volume_h1_usd=20_000,
        volume_m5_usd=5_000,
        unique_buys_15m=40,
        buys_h1=100,
        sells_h1=50,
        pool_age_minutes=20,
    )
    base.update(kwargs)
    return PairCandidate(**base)


def _safe(**kwargs) -> SafetySnapshot:
    base = dict(
        mint_authority_revoked=True,
        freeze_authority_revoked=True,
        lp_locked_pct=100.0,
        top10_holders_pct=12.0,
        cluster_ownership_pct=5.0,
        same_funding_cluster_size=2,
        honeypot_ok=True,
        verified=True,
    )
    base.update(kwargs)
    return SafetySnapshot(**base)


def test_young_pool_passes_on_velocity_not_50k():
    agent = FilterAgent(FakeSafety(_safe()))
    # Under classic $50k H1, but strong velocity
    result = agent.evaluate(_cand(volume_h1_usd=9_000, volume_m5_usd=5_500, pool_age_minutes=15))
    assert result.verdict.value == "pass"
    assert result.adaptive_volume_ok


def test_cluster_veto_even_when_top10_ok():
    agent = FilterAgent(FakeSafety(_safe(top10_holders_pct=16.0, cluster_ownership_pct=40.0)))
    result = agent.evaluate(_cand(pool_age_minutes=40, volume_h1_usd=80_000))
    assert result.verdict.value == "reject"
    assert "cluster" in result.reason.lower()


def test_unverifiable_rejected():
    agent = FilterAgent(FakeSafety(SafetySnapshot(verified=False)), reject_on_unverifiable=True)
    result = agent.evaluate(_cand())
    assert result.verdict.value == "reject"
    assert "unverifiable" in result.reason.lower()


def test_mint_authority_rejected():
    agent = FilterAgent(FakeSafety(_safe(mint_authority_revoked=False)))
    result = agent.evaluate(_cand(volume_h1_usd=100_000, pool_age_minutes=60))
    assert result.verdict.value == "reject"
    assert "mint" in result.reason.lower()
