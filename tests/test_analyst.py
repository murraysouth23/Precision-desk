from desk.agents.analyst import AnalystAgent
from desk.core.models import FilterResult, PairCandidate, SafetySnapshot, Verdict


def test_quant_score_penalizes_parabolic_and_clusters():
    agent = AnalystAgent(api_key=None)
    clean = FilterResult(
        candidate=PairCandidate(
            mint="a",
            symbol="CLEAN",
            price_usd=0.01,
            liquidity_usd=120_000,
            volume_h1_usd=80_000,
            volume_m5_usd=6_000,
            unique_buys_15m=70,
            buys_h1=200,
            sells_h1=100,
            price_change_m5_pct=8,
            pool_age_minutes=60,
        ),
        verdict=Verdict.PASS,
        reason="ok",
        safety=SafetySnapshot(
            mint_authority_revoked=True,
            freeze_authority_revoked=True,
            lp_locked_pct=100,
            top10_holders_pct=12,
            cluster_ownership_pct=5,
            verified=True,
        ),
    )
    parabolic = FilterResult(
        candidate=PairCandidate(
            mint="b",
            symbol="MOON",
            price_usd=0.01,
            liquidity_usd=120_000,
            volume_h1_usd=80_000,
            volume_m5_usd=6_000,
            unique_buys_15m=70,
            buys_h1=200,
            sells_h1=100,
            price_change_m5_pct=140,
            pool_age_minutes=60,
        ),
        verdict=Verdict.PASS,
        reason="ok",
        safety=SafetySnapshot(
            mint_authority_revoked=True,
            freeze_authority_revoked=True,
            lp_locked_pct=100,
            top10_holders_pct=12,
            cluster_ownership_pct=35,
            verified=True,
        ),
    )
    s_clean = agent.score(clean).composite_score
    s_moon = agent.score(parabolic).composite_score
    assert s_clean > s_moon
