import time

from desk.agents.risk import RiskAgent
from desk.core.models import Position


def _pos(price: float = 1.0) -> Position:
    now = time.time()
    return Position(
        mint="m",
        symbol="T",
        entry_price=price,
        size_usd=20,
        quantity=20,
        peak_price=price,
        last_candle_close=price,
        last_candle_ts=now,
        price_samples=[(now, price)],
    )


def test_single_toxic_tick_does_not_stop_when_candle_confirm_required():
    risk = RiskAgent(
        hard_stop_pct=-0.08,
        require_candle_close_confirm=True,
        candle_confirm_seconds=60,
        twap_window_sec=60,
    )
    pos = _pos(1.0)
    # One -12% tick — candle close still 1.0
    signals = risk.evaluate({"m": pos}, {"m": 0.88})
    assert signals == []


def test_confirmed_candle_hard_stop():
    risk = RiskAgent(
        hard_stop_pct=-0.08,
        require_candle_close_confirm=True,
        candle_confirm_seconds=1,
        twap_window_sec=10,
        twap_samples=4,
    )
    pos = _pos(1.0)
    now = time.time()
    # Age the candle window and feed depressed prices
    pos.last_candle_ts = now - 2
    for i in range(6):
        pos.price_samples.append((now + i, 0.90))
    pos.last_candle_close = 0.90  # confirmed
    signals = risk.evaluate({"m": pos}, {"m": 0.90})
    assert len(signals) == 1
    assert "HARD STOP" in signals[0].reason


def test_trailing_activates_and_exits_on_giveback():
    risk = RiskAgent(
        trailing_activate_pct=0.15,
        trailing_giveback_pct=0.07,
        require_candle_close_confirm=True,
        candle_confirm_seconds=1,
        hard_stop_pct=-0.50,
    )
    pos = _pos(1.0)
    now = time.time()
    pos.last_candle_close = 1.20
    pos.last_candle_ts = now
    pos.peak_price = 1.20
    pos.trailing_active = True
    pos.price_samples = [(now, 1.10)]
    # 8.3% giveback from peak
    signals = risk.evaluate({"m": pos}, {"m": 1.10})
    # Force candle to 1.10
    pos.last_candle_close = 1.10
    signals = risk.evaluate({"m": pos}, {"m": 1.10})
    assert any("TRAILING" in s.reason for s in signals)
