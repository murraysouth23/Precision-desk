from desk.data.safety import _cluster_from_holders


def test_identical_balance_band_detected():
    holders = [{"pct": 1.2, "owner": f"w{i}"} for i in range(10)]
    holders += [{"pct": 8.0, "owner": "whale"}]
    cluster_pct, _ = _cluster_from_holders(holders)
    assert cluster_pct >= 10.0  # 10 * 1.2


def test_funding_cluster_detected():
    holders = [{"pct": 2.0, "owner": f"w{i}", "fundedBy": "bundler"} for i in range(5)]
    holders += [{"pct": 3.0, "owner": "solo", "fundedBy": "other"}]
    cluster_pct, size = _cluster_from_holders(holders)
    assert size == 5
    assert cluster_pct >= 10.0
