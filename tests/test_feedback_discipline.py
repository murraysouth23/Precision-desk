from desk.core.discipline import DisciplineGuard
from desk.core.events import ReasonCode
from desk.core.feedback import FeatureVector, FeedbackEngine


def _features(**kwargs):
    base = dict(
        volume_ratio=1.5,
        cluster_pct=20,
        mint_authority_revoked=True,
        freeze_authority_revoked=True,
        top10_pct=16,
        lp_locked_pct=100,
        quant_score=0.7,
        grok_score=0.7,
        composite_score=0.7,
        pool_age_minutes=40,
        buy_pressure=0.6,
        liquidity_usd=50_000,
    )
    base.update(kwargs)
    return FeatureVector(**base)


def test_feedback_records_features_and_before_after(tmp_path):
    eng = FeedbackEngine(tmp_path / "fb.db")
    before = eng.thresholds.min_score
    _, changes = eng.record_outcome(
        mint="m",
        symbol="T",
        pnl_usd=-5.0,
        pnl_pct=-0.1,
        entry_score=0.7,
        features=_features(),
        bot="scalper",
    )
    assert eng.thresholds.losses == 1
    assert any(c.name == "min_score" for c in changes)
    scored = next(c for c in changes if c.name == "min_score")
    assert scored.before == before
    assert scored.after > before
    assert scored.ci_low <= scored.after <= scored.ci_high
    audit = eng.recent_audit()
    assert audit
    eng.close()


def test_discipline_emits_reason_codes():
    g = DisciplineGuard(starting_equity=100, max_drawdown_pct=0.1, max_single_position_pct=0.1)
    ok = g.allow_entry(equity=100, open_positions=0, proposed_size_usd=5, open_notional_usd=0)
    assert ok.allowed and ok.reason_code == ReasonCode.OK
    blocked = g.allow_entry(equity=100, open_positions=0, proposed_size_usd=50, open_notional_usd=0)
    assert not blocked.allowed and blocked.reason_code == ReasonCode.BLOCK_SINGLE_SIZE
    g.observe_equity(85)  # -15% from peak 100 with 10% cap
    killed = g.allow_entry(equity=85, open_positions=0, proposed_size_usd=5, open_notional_usd=0)
    assert not killed.allowed
    assert killed.reason_code in (ReasonCode.BLOCK_KILL_ACTIVE, ReasonCode.KILL_MAX_DRAWDOWN)
    size, dec = g.conviction_size(equity=100, score=0.9)
    assert dec.reason_code == ReasonCode.SIZE_CONVICTION
    assert size > 0
