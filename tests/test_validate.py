from desk.core.models import PairCandidate
from desk.data.validate import SignalValidator


def test_valid_candidate_passes_and_logs_hash(tmp_path):
    v = SignalValidator(replay_db=tmp_path / "replay.db", min_liquidity_usd=1000)
    c = PairCandidate(
        mint="So11111111111111111111111111111111111111112",
        symbol="SOL",
        price_usd=100,
        liquidity_usd=50_000,
        volume_h1_usd=10_000,
        volume_m5_usd=1_000,
        buys_h1=10,
        sells_h1=5,
        source="test",
        raw={"pairCreatedAt": 1_700_000_000_000, "slot": 250_000_000},
    )
    result = v.validate_candidate(c)
    assert result.ok
    assert result.payload_hash
    assert len(result.payload_hash) == 64
    v.close()


def test_invalid_mint_and_negative_liquidity_rejected(tmp_path):
    v = SignalValidator(replay_db=tmp_path / "replay.db", min_liquidity_usd=1000)
    c = PairCandidate(
        mint="short",
        symbol="X",
        price_usd=-1,
        liquidity_usd=10,
        volume_h1_usd=-5,
        source="test",
        raw={},
    )
    result = v.validate_candidate(c)
    assert not result.ok
    assert result.reason_code == "DATA_INVALID"
    assert any("mint" in e for e in result.errors)
    v.close()
