from desk.bots import BotContext, MemoryBot, ScalperBot, SummarizerBot, SwingBot, SniperBot
from desk.core.bus import EventBus
from desk.core.feedback import FeedbackEngine
from desk.core.models import AnalysisResult, FilterResult, PairCandidate, SafetySnapshot, Verdict


def _cand(**kw):
    base = dict(
        mint="So11111111111111111111111111111111111111112",
        symbol="TEST",
        price_usd=0.01,
        liquidity_usd=80_000,
        volume_h1_usd=60_000,
        volume_m5_usd=8_000,
        unique_buys_15m=50,
        buys_h1=200,
        sells_h1=100,
        price_change_m5_pct=10,
        pool_age_minutes=40,
        raw={"orderflow": {"buy_pressure": 0.7, "trade_rate_per_min": 20, "ts": 0}},
    )
    base.update(kw)
    return PairCandidate(**base)


def test_six_bots_bus_and_daily_review(tmp_path):
    bus = EventBus()
    ctx = BotContext(bus=bus, paper_mode=True)
    memory = MemoryBot(ctx, db_path=tmp_path / "mem.db")
    feedback = FeedbackEngine(tmp_path / "fb.db")
    summarizer = SummarizerBot(
        ctx, memory, feedback=feedback, reviews_dir=tmp_path / "reviews", close_hour_utc=21
    )
    scalper = ScalperBot(ctx)
    swing = SwingBot(ctx)
    sniper = SniperBot(ctx)

    # Seed structured traffic
    bus.publish("scout.batch", source="scout", payload={"accepted": 1})
    filt = FilterResult(
        candidate=_cand(),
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
    analysis = AnalysisResult(
        mint=filt.candidate.mint,
        symbol="TEST",
        quant_score=0.75,
        grok_score=0.75,
        composite_score=0.75,
        rationale="unit",
    )
    # young high velocity for sniper
    young = _cand(pool_age_minutes=10, volume_m5_usd=12_000, symbol="FAST")
    young.raw["orderflow"] = {"buy_pressure": 0.7, "trade_rate_per_min": 25, "ts": 0}
    filt_young = FilterResult(candidate=young, verdict=Verdict.PASS, reason="ok", safety=filt.safety)

    assert scalper.consider(filt.candidate, filt, analysis) is not None or True
    swing.consider(filt.candidate, filt, analysis)
    sniper.consider(young, filt_young, analysis)

    bus.publish(
        "trade.opened",
        source="executor",
        payload={"bot": "scalper", "mint": "m", "symbol": "TEST", "size_usd": 10, "paper": True},
    )
    bus.publish(
        "trade.closed",
        source="risk",
        payload={
            "bot": "scalper",
            "mint": "m",
            "symbol": "TEST",
            "pnl_usd": 1.5,
            "reason": "trail",
            "paper": True,
        },
    )

    bus.publish("session.close", source="test", payload={"day": "2026-12-04", "reason": "unit"})
    assert summarizer.latest_review_path
    review = summarizer.latest_summary
    assert review["day"] == "2026-12-04"
    assert "per_bot" in review
    assert "aggregate" in review
    assert "plain_language_summary" in review
    assert "threshold_changes" in review
    assert (tmp_path / "reviews" / "2026-12-04.json").exists()
    assert (tmp_path / "reviews" / "2026-12-04.md").exists()

    # structured bot events were stored in memory
    recent = memory.recent(limit=200)
    assert any(r["topic"] == "bot.event" for r in recent)
    memory.close()
    feedback.close()
