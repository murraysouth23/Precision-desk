from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from desk.core.models import AnalysisResult, EquityPoint, FilterResult, Rejection, TradeFill, utcnow


class LoggerAgent:
    """AGENT 6 — Durable audit trail + equity curve samples."""

    def __init__(self, db_path: str | Path = "data/desk.db"):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        self._conn.close()

    def _init_schema(self) -> None:
        cur = self._conn.cursor()
        cur.executescript(
            """
            CREATE TABLE IF NOT EXISTS events (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              ts TEXT NOT NULL,
              kind TEXT NOT NULL,
              mint TEXT,
              symbol TEXT,
              agent TEXT,
              payload TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS fills (
              id TEXT PRIMARY KEY,
              ts TEXT NOT NULL,
              side TEXT NOT NULL,
              mint TEXT NOT NULL,
              symbol TEXT,
              price REAL,
              size_usd REAL,
              quantity REAL,
              slippage_bps REAL,
              fees_usd REAL,
              score REAL,
              reason TEXT,
              paper INTEGER
            );
            CREATE TABLE IF NOT EXISTS equity (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              ts TEXT NOT NULL,
              equity REAL NOT NULL,
              cash REAL NOT NULL,
              open_positions INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS rejections (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              ts TEXT NOT NULL,
              mint TEXT,
              symbol TEXT,
              agent TEXT,
              reason TEXT,
              details TEXT
            );
            """
        )
        self._conn.commit()

    def log_event(self, kind: str, payload: dict[str, Any], *, mint: str | None = None,
                  symbol: str | None = None, agent: str | None = None) -> None:
        self._conn.execute(
            "INSERT INTO events (ts, kind, mint, symbol, agent, payload) VALUES (?, ?, ?, ?, ?, ?)",
            (utcnow().isoformat(), kind, mint, symbol, agent, json.dumps(payload, default=str)),
        )
        self._conn.commit()

    def log_filter(self, result: FilterResult) -> None:
        self.log_event(
            "filter",
            result.model_dump(mode="json"),
            mint=result.candidate.mint,
            symbol=result.candidate.symbol,
            agent="FILTER",
        )
        if result.verdict.value == "reject":
            self.log_rejection(
                Rejection(
                    mint=result.candidate.mint,
                    symbol=result.candidate.symbol,
                    agent="FILTER",
                    reason=result.reason,
                    details=result.quant_signals,
                )
            )

    def log_analysis(self, result: AnalysisResult) -> None:
        self.log_event(
            "analysis",
            result.model_dump(mode="json"),
            mint=result.mint,
            symbol=result.symbol,
            agent="ANALYST",
        )

    def log_fill(self, fill: TradeFill) -> None:
        self._conn.execute(
            """
            INSERT OR REPLACE INTO fills
            (id, ts, side, mint, symbol, price, size_usd, quantity, slippage_bps, fees_usd, score, reason, paper)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                fill.id,
                fill.ts.isoformat(),
                fill.side,
                fill.mint,
                fill.symbol,
                fill.price,
                fill.size_usd,
                fill.quantity,
                fill.slippage_bps,
                fill.fees_usd,
                fill.score,
                fill.reason,
                1 if fill.paper else 0,
            ),
        )
        self._conn.commit()
        self.log_event("fill", fill.model_dump(mode="json"), mint=fill.mint, symbol=fill.symbol, agent="EXECUTOR")

    def log_rejection(self, rejection: Rejection) -> None:
        self._conn.execute(
            "INSERT INTO rejections (ts, mint, symbol, agent, reason, details) VALUES (?, ?, ?, ?, ?, ?)",
            (
                rejection.ts.isoformat(),
                rejection.mint,
                rejection.symbol,
                rejection.agent,
                rejection.reason,
                json.dumps(rejection.details, default=str),
            ),
        )
        self._conn.commit()

    def log_equity(self, point: EquityPoint) -> None:
        self._conn.execute(
            "INSERT INTO equity (ts, equity, cash, open_positions) VALUES (?, ?, ?, ?)",
            (point.ts.isoformat(), point.equity, point.cash, point.open_positions),
        )
        self._conn.commit()

    def recent_rejections(self, limit: int = 12) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT ts, mint, symbol, agent, reason FROM rejections ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def recent_fills(self, limit: int = 12) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT ts, side, symbol, mint, price, size_usd, reason FROM fills ORDER BY ts DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return [dict(r) for r in rows]

    def equity_series(self, limit: int = 120) -> list[float]:
        rows = self._conn.execute(
            "SELECT equity FROM equity ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        vals = [float(r["equity"]) for r in rows]
        vals.reverse()
        return vals

    def morning_recap(self) -> dict[str, Any]:
        fills = self._conn.execute("SELECT COUNT(*) AS n, side FROM fills GROUP BY side").fetchall()
        rej = self._conn.execute("SELECT COUNT(*) AS n FROM rejections").fetchall()
        eq = self._conn.execute("SELECT equity FROM equity ORDER BY id DESC LIMIT 1").fetchone()
        return {
            "fills_by_side": {r["side"]: r["n"] for r in fills},
            "rejections": rej[0]["n"] if rej else 0,
            "last_equity": eq["equity"] if eq else None,
        }
