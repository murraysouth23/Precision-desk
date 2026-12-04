from __future__ import annotations

import json
import sqlite3
import threading
from pathlib import Path
from typing import Any

from desk.bots.base import BotContext
from desk.core.bus import BusEvent
from desk.core.models import utcnow


class MemoryBot:
    """
    Stores and retrieves learnings / events from every bot via the shared bus.
    """

    name = "memory"

    def __init__(self, ctx: BotContext, db_path: str | Path = "data/memory.db"):
        self.ctx = ctx
        self.bus = ctx.bus
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init()
        # Subscribe broadly
        self.bus.subscribe("*", self._on_event)
        self.bus.subscribe("memory.query", self._on_query)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS memories (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  ts TEXT NOT NULL,
                  topic TEXT NOT NULL,
                  source TEXT NOT NULL,
                  payload TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS lessons (
                  id INTEGER PRIMARY KEY AUTOINCREMENT,
                  ts TEXT NOT NULL,
                  bot TEXT,
                  lesson TEXT NOT NULL,
                  meta TEXT
                );
                """
            )
            self._conn.commit()

    def _on_event(self, event: BusEvent) -> None:
        if event.topic.startswith("memory."):
            return
        with self._lock:
            self._conn.execute(
                "INSERT INTO memories (ts, topic, source, payload) VALUES (?, ?, ?, ?)",
                (
                    utcnow().isoformat(),
                    event.topic,
                    event.source,
                    json.dumps(event.payload, default=str),
                ),
            )
            # Derive lessons from closed trades
            if event.topic == "trade.closed":
                pnl = float(event.payload.get("pnl_usd") or 0)
                lesson = (
                    f"{event.payload.get('bot', 'desk')} "
                    f"{'won' if pnl >= 0 else 'lost'} "
                    f"{event.payload.get('symbol')} "
                    f"pnl=${pnl:.2f} — "
                    f"{event.payload.get('reason', '')}"
                )
                self._conn.execute(
                    "INSERT INTO lessons (ts, bot, lesson, meta) VALUES (?, ?, ?, ?)",
                    (
                        utcnow().isoformat(),
                        event.payload.get("bot"),
                        lesson,
                        json.dumps(event.payload, default=str),
                    ),
                )
            self._conn.commit()

    def _on_query(self, event: BusEvent) -> None:
        kind = event.payload.get("kind", "recent")
        limit = int(event.payload.get("limit") or 50)
        if kind == "lessons":
            data = self.lessons(limit=limit)
        elif kind == "day":
            data = self.day_bundle(event.payload.get("day"))
        else:
            data = self.recent(limit=limit, topic=event.payload.get("topic"))
        self.bus.publish(
            "memory.result",
            source=self.name,
            payload={"request_id": event.payload.get("request_id"), "data": data},
        )

    def recent(self, limit: int = 50, topic: str | None = None) -> list[dict[str, Any]]:
        with self._lock:
            if topic:
                rows = self._conn.execute(
                    "SELECT ts, topic, source, payload FROM memories WHERE topic = ? ORDER BY id DESC LIMIT ?",
                    (topic, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT ts, topic, source, payload FROM memories ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        out = []
        for r in rows:
            out.append(
                {
                    "ts": r["ts"],
                    "topic": r["topic"],
                    "source": r["source"],
                    "payload": json.loads(r["payload"]),
                }
            )
        return out

    def lessons(self, limit: int = 40) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT ts, bot, lesson, meta FROM lessons ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            {
                "ts": r["ts"],
                "bot": r["bot"],
                "lesson": r["lesson"],
                "meta": json.loads(r["meta"] or "{}"),
            }
            for r in rows
        ]

    def day_bundle(self, day: str | None = None) -> dict[str, Any]:
        """Aggregate memories/lessons/trades for a UTC calendar day (YYYY-MM-DD)."""
        if not day:
            day = utcnow().strftime("%Y-%m-%d")
        like = f"{day}%"
        with self._lock:
            mem = self._conn.execute(
                "SELECT ts, topic, source, payload FROM memories WHERE ts LIKE ? ORDER BY id",
                (like,),
            ).fetchall()
            lessons = self._conn.execute(
                "SELECT ts, bot, lesson, meta FROM lessons WHERE ts LIKE ? ORDER BY id",
                (like,),
            ).fetchall()
        trades = []
        decisions = []
        signals = []
        for r in mem:
            payload = json.loads(r["payload"])
            item = {
                "ts": r["ts"],
                "topic": r["topic"],
                "source": r["source"],
                "payload": payload,
            }
            if r["topic"] in ("trade.opened", "trade.closed", "fill"):
                trades.append(item)
            elif r["topic"] in ("filter.decision", "risk.exit", "discipline.block", "intent.proposed"):
                decisions.append(item)
            elif r["topic"] in ("scout.batch", "flow.tick", "signal"):
                signals.append(item)
        return {
            "day": day,
            "trades": trades,
            "decisions": decisions,
            "signals": signals,
            "lessons": [
                {
                    "ts": r["ts"],
                    "bot": r["bot"],
                    "lesson": r["lesson"],
                    "meta": json.loads(r["meta"] or "{}"),
                }
                for r in lessons
            ],
            "memory_count": len(mem),
        }
