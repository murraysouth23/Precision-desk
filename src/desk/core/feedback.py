from __future__ import annotations

import json
import math
import sqlite3
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from desk.core.models import utcnow


@dataclass
class FeatureVector:
    volume_ratio: float  # buys/sells or velocity proxy
    cluster_pct: float
    mint_authority_revoked: bool
    freeze_authority_revoked: bool
    top10_pct: float
    lp_locked_pct: float
    quant_score: float
    grok_score: float
    composite_score: float
    pool_age_minutes: float
    buy_pressure: float
    liquidity_usd: float

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ThresholdChange:
    name: str
    before: float
    after: float
    ci_low: float
    ci_high: float
    n: int
    rationale: str


@dataclass
class AdaptiveThresholds:
    soft_min_volume_h1_usd: float = 15_000
    min_volume_velocity_usd_per_min: float = 800
    min_unique_buyers_15m: float = 25
    max_top10_holders_pct: float = 18.0
    max_cluster_ownership_pct: float = 22.0
    min_score: float = 0.62
    wins: int = 0
    losses: int = 0
    expectancy_usd: float = 0.0
    pnl_samples: list[float] = field(default_factory=list)

    def as_filter_kwargs(self) -> dict[str, Any]:
        return {
            "soft_min_volume_h1_usd": float(self.soft_min_volume_h1_usd),
            "min_volume_velocity_usd_per_min": float(self.min_volume_velocity_usd_per_min),
            "min_unique_buyers_15m": int(self.min_unique_buyers_15m),
            "max_top10_holders_pct": float(self.max_top10_holders_pct),
            "max_cluster_ownership_pct": float(self.max_cluster_ownership_pct),
        }


def _wilson_interval(successes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n <= 0:
        return 0.0, 1.0
    p = successes / n
    denom = 1 + z**2 / n
    centre = p + z**2 / (2 * n)
    margin = z * math.sqrt(p * (1 - p) / n + z**2 / (4 * n**2))
    low = max(0.0, (centre - margin) / denom)
    high = min(1.0, (centre + margin) / denom)
    return low, high


def _mean_ci(samples: list[float], z: float = 1.96) -> tuple[float, float, float]:
    if not samples:
        return 0.0, 0.0, 0.0
    n = len(samples)
    mean = sum(samples) / n
    if n == 1:
        return mean, mean, mean
    var = sum((x - mean) ** 2 for x in samples) / (n - 1)
    se = math.sqrt(var / n)
    return mean, mean - z * se, mean + z * se


class FeedbackEngine:
    """
    Transparent feedback loop: stores per-trade feature vectors and applies
    threshold updates with explicit before/after values + confidence intervals.
    """

    def __init__(self, db_path: str | Path, initial: AdaptiveThresholds | None = None):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.thresholds = initial or AdaptiveThresholds()
        self.last_changes: list[ThresholdChange] = []
        self._conn = sqlite3.connect(self.db_path)
        self._init()
        self._load()

    def close(self) -> None:
        self._conn.close()

    def _init(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS feedback_state (
              id INTEGER PRIMARY KEY CHECK (id = 1),
              payload TEXT NOT NULL,
              updated_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS trade_outcomes (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              ts TEXT NOT NULL,
              mint TEXT,
              symbol TEXT,
              pnl_usd REAL,
              pnl_pct REAL,
              entry_score REAL,
              bot TEXT,
              features TEXT NOT NULL,
              changes TEXT NOT NULL,
              meta TEXT
            );
            CREATE TABLE IF NOT EXISTS threshold_audit (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              ts TEXT NOT NULL,
              name TEXT,
              before_val REAL,
              after_val REAL,
              ci_low REAL,
              ci_high REAL,
              n INTEGER,
              rationale TEXT
            );
            """
        )
        self._conn.commit()

    def _load(self) -> None:
        row = self._conn.execute("SELECT payload FROM feedback_state WHERE id = 1").fetchone()
        if not row:
            self._persist()
            return
        data = json.loads(row[0])
        samples = data.pop("pnl_samples", [])
        base = asdict(AdaptiveThresholds())
        base.update({k: v for k, v in data.items() if k in base})
        self.thresholds = AdaptiveThresholds(**base)
        self.thresholds.pnl_samples = list(samples)[-200:]

    def _persist(self) -> None:
        payload = asdict(self.thresholds)
        self._conn.execute(
            """
            INSERT INTO feedback_state (id, payload, updated_at) VALUES (1, ?, ?)
            ON CONFLICT(id) DO UPDATE SET payload = excluded.payload, updated_at = excluded.updated_at
            """,
            (json.dumps(payload), utcnow().isoformat()),
        )
        self._conn.commit()

    def record_outcome(
        self,
        *,
        mint: str,
        symbol: str,
        pnl_usd: float,
        pnl_pct: float,
        entry_score: float,
        features: FeatureVector,
        bot: str = "desk",
        meta: dict[str, Any] | None = None,
    ) -> tuple[AdaptiveThresholds, list[ThresholdChange]]:
        t = self.thresholds
        before = asdict(t)
        changes: list[ThresholdChange] = []

        t.pnl_samples.append(pnl_usd)
        t.pnl_samples = t.pnl_samples[-200:]
        n_prev = t.wins + t.losses
        t.expectancy_usd = (t.expectancy_usd * n_prev + pnl_usd) / (n_prev + 1)

        win = pnl_usd >= 0
        if win:
            t.wins += 1
        else:
            t.losses += 1

        n = t.wins + t.losses
        win_lo, win_hi = _wilson_interval(t.wins, n)
        exp_mean, exp_lo, exp_hi = _mean_ci(t.pnl_samples)

        def apply(name: str, new_val: float, rationale: str) -> None:
            old = float(before[name])
            if abs(old - new_val) < 1e-12:
                return
            # CI band around the new value using win-rate CI width as uncertainty scale
            width = max(0.02, (win_hi - win_lo)) * abs(new_val) * 0.25
            ch = ThresholdChange(
                name=name,
                before=old,
                after=new_val,
                ci_low=new_val - width,
                ci_high=new_val + width,
                n=n,
                rationale=rationale,
            )
            changes.append(ch)
            setattr(t, name, new_val)
            self._conn.execute(
                """
                INSERT INTO threshold_audit
                (ts, name, before_val, after_val, ci_low, ci_high, n, rationale)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    utcnow().isoformat(),
                    ch.name,
                    ch.before,
                    ch.after,
                    ch.ci_low,
                    ch.ci_high,
                    ch.n,
                    ch.rationale,
                ),
            )

        # Feature-aware adjustments (explicit, never touch mint/freeze authority rules)
        if not win:
            apply(
                "min_volume_velocity_usd_per_min",
                min(2500.0, t.min_volume_velocity_usd_per_min * 1.06),
                f"loss pnl=${pnl_usd:.2f}; tighten velocity (win_ci={win_lo:.2f}-{win_hi:.2f})",
            )
            apply(
                "min_unique_buyers_15m",
                min(80.0, t.min_unique_buyers_15m + 1),
                "loss → require more unique buyers",
            )
            if features.cluster_pct >= 15:
                apply(
                    "max_cluster_ownership_pct",
                    max(12.0, t.max_cluster_ownership_pct - 0.5),
                    f"loss with cluster={features.cluster_pct:.1f}% → tighten cluster cap",
                )
            apply(
                "max_top10_holders_pct",
                max(12.0, t.max_top10_holders_pct - 0.3),
                f"loss with top10={features.top10_pct:.1f}%",
            )
            apply(
                "min_score",
                min(0.85, t.min_score + 0.015),
                f"loss at score={features.composite_score:.2f} → raise min_score",
            )
            apply(
                "soft_min_volume_h1_usd",
                min(80_000.0, t.soft_min_volume_h1_usd * 1.04),
                f"loss volume_ratio={features.volume_ratio:.2f}",
            )
        else:
            if features.buy_pressure >= 0.55 and features.composite_score >= 0.7:
                apply(
                    "min_volume_velocity_usd_per_min",
                    max(500.0, t.min_volume_velocity_usd_per_min * 0.98),
                    f"win expectancy_ci=${exp_lo:.2f}-${exp_hi:.2f}; gentle velocity ease",
                )
                apply(
                    "min_score",
                    max(0.55, t.min_score - 0.005),
                    "high-conviction win → slight score ease",
                )

        self.last_changes = changes
        self._conn.execute(
            """
            INSERT INTO trade_outcomes
            (ts, mint, symbol, pnl_usd, pnl_pct, entry_score, bot, features, changes, meta)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                utcnow().isoformat(),
                mint,
                symbol,
                pnl_usd,
                pnl_pct,
                entry_score,
                bot,
                json.dumps(features.as_dict()),
                json.dumps([asdict(c) for c in changes]),
                json.dumps({**(meta or {}), "expectancy_ci": [exp_lo, exp_hi], "win_ci": [win_lo, win_hi]}),
            ),
        )
        self._persist()
        self._conn.commit()
        return t, changes

    def summary(self) -> dict[str, Any]:
        n = self.thresholds.wins + self.thresholds.losses
        win_lo, win_hi = _wilson_interval(self.thresholds.wins, n)
        exp_mean, exp_lo, exp_hi = _mean_ci(self.thresholds.pnl_samples)
        return {
            **{k: v for k, v in asdict(self.thresholds).items() if k != "pnl_samples"},
            "win_rate": self.thresholds.wins / max(n, 1),
            "win_rate_ci": [win_lo, win_hi],
            "expectancy_usd": exp_mean,
            "expectancy_ci": [exp_lo, exp_hi],
            "last_changes": [asdict(c) for c in self.last_changes],
            "n_trades": n,
        }

    def recent_audit(self, limit: int = 40) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            """
            SELECT ts, name, before_val, after_val, ci_low, ci_high, n, rationale
            FROM threshold_audit ORDER BY id DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
        return [
            {
                "ts": r[0],
                "name": r[1],
                "before": r[2],
                "after": r[3],
                "ci_low": r[4],
                "ci_high": r[5],
                "n": r[6],
                "rationale": r[7],
            }
            for r in rows
        ]
