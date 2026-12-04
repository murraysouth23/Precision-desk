from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from desk.bots.base import BotContext
from desk.bots.memory_bot import MemoryBot
from desk.core.bus import BusEvent
from desk.core.events import StructuredBotEvent
from desk.core.feedback import FeedbackEngine


class SummarizerBot:
    """
    Aggregates all bot outputs into dashboard-ready summaries and dated daily reviews.
    Triggers on session.close / day.close bus events.
    """

    name = "summarizer"

    def __init__(
        self,
        ctx: BotContext,
        memory: MemoryBot,
        feedback: FeedbackEngine | None = None,
        reviews_dir: str | Path = "reviews",
        close_hour_utc: int = 21,
        close_minute_utc: int = 0,
    ):
        self.ctx = ctx
        self.bus = ctx.bus
        self.memory = memory
        self.feedback = feedback
        self.reviews_dir = Path(reviews_dir)
        self.reviews_dir.mkdir(parents=True, exist_ok=True)
        self.close_hour_utc = close_hour_utc
        self.close_minute_utc = close_minute_utc
        self.latest_summary: dict[str, Any] | None = None
        self.latest_review_path: str | None = None
        self.bus.subscribe("session.close", self._on_session_close)
        self.bus.subscribe("day.close", self._on_session_close)
        self.bus.subscribe("summary.request", self._on_summary_request)

    def _emit(self, action: str, rationale: str, confidence: float, payload: dict | None = None) -> None:
        ev = StructuredBotEvent(
            bot=self.name,
            action=action,
            rationale=rationale,
            confidence=confidence,
            payload=payload or {},
        )
        self.bus.publish("bot.event", source=self.name, payload=ev.bus_payload())

    def _on_summary_request(self, event: BusEvent) -> None:
        summary = self.build_live_summary()
        self.latest_summary = summary
        self.bus.publish("summary.ready", source=self.name, payload=summary)
        self._emit("live_summary", "dashboard summary compiled", 0.8, summary)

    def _on_session_close(self, event: BusEvent) -> None:
        day = event.payload.get("day") or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        review = self.compile_daily_review(day=day, session_meta=event.payload)
        path = self.reviews_dir / f"{day}.json"
        path.write_text(json.dumps(review, indent=2, default=str), encoding="utf-8")
        # Also markdown for humans
        md_path = self.reviews_dir / f"{day}.md"
        md_path.write_text(self._to_markdown(review), encoding="utf-8")
        self.latest_review_path = str(path)
        self.latest_summary = review
        self.bus.publish("review.ready", source=self.name, payload=review)
        self._emit(
            "daily_review",
            f"persisted daily review for {day}",
            0.95,
            {"day": day, "path": str(path), "md_path": str(md_path)},
        )

    def build_live_summary(self) -> dict[str, Any]:
        recent = self.memory.recent(limit=100)
        lessons = self.memory.lessons(limit=20)
        by_bot: dict[str, list] = {}
        for item in recent:
            by_bot.setdefault(item["source"], []).append(item)
        feedback = self.feedback.summary() if self.feedback else {}
        return {
            "ts": datetime.now(timezone.utc).isoformat(),
            "events_by_bot": {k: len(v) for k, v in by_bot.items()},
            "recent_lessons": lessons[:10],
            "feedback": feedback,
            "plain_language": self._plain_language(by_bot, lessons, feedback),
        }

    def compile_daily_review(self, day: str, session_meta: dict | None = None) -> dict[str, Any]:
        bundle = self.memory.day_bundle(day)
        feedback = self.feedback.summary() if self.feedback else {}
        audit = self.feedback.recent_audit(80) if self.feedback else []

        # Per-bot breakdowns
        bot_stats: dict[str, dict[str, Any]] = {}
        for item in bundle["trades"] + bundle["decisions"] + bundle["signals"]:
            src = item["source"]
            st = bot_stats.setdefault(
                src,
                {"events": 0, "trades_opened": 0, "trades_closed": 0, "intents": 0, "pnl_usd": 0.0},
            )
            st["events"] += 1
            topic = item["topic"]
            if topic == "trade.opened":
                st["trades_opened"] += 1
            if topic == "trade.closed":
                st["trades_closed"] += 1
                st["pnl_usd"] += float(item["payload"].get("pnl_usd") or 0)
            if topic == "intent.proposed":
                st["intents"] += 1

        opened = [t for t in bundle["trades"] if t["topic"] == "trade.opened"]
        closed = [t for t in bundle["trades"] if t["topic"] == "trade.closed"]
        total_pnl = sum(float(t["payload"].get("pnl_usd") or 0) for t in closed)

        aggregate = {
            "day": day,
            "memory_events": bundle["memory_count"],
            "trades_opened": len(opened),
            "trades_closed": len(closed),
            "total_pnl_usd": round(total_pnl, 4),
            "decisions": len(bundle["decisions"]),
            "signals": len(bundle["signals"]),
            "lessons_count": len(bundle["lessons"]),
        }

        review = {
            "day": day,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "session_meta": session_meta or {},
            "aggregate": aggregate,
            "per_bot": bot_stats,
            "threshold_changes": audit,
            "feedback_snapshot": feedback,
            "notable_signals": bundle["signals"][-20:],
            "filter_and_risk_decisions": bundle["decisions"][-40:],
            "trades": bundle["trades"],
            "lessons": bundle["lessons"],
            "plain_language_summary": self._daily_plain(aggregate, bot_stats, feedback, bundle["lessons"]),
            "paper_first": True,
        }
        return review

    def maybe_autoclose(self, now: datetime | None = None) -> bool:
        """Return True and publish day.close if wall clock hits configured UTC close."""
        now = now or datetime.now(timezone.utc)
        if now.hour == self.close_hour_utc and now.minute == self.close_minute_utc:
            day = now.strftime("%Y-%m-%d")
            self.bus.publish(
                "day.close",
                source=self.name,
                payload={"day": day, "reason": "scheduled_close", "close_hour_utc": self.close_hour_utc},
            )
            return True
        return False

    def _plain_language(
        self,
        by_bot: dict[str, list],
        lessons: list,
        feedback: dict,
    ) -> str:
        bots = ", ".join(f"{k}={len(v)}" for k, v in sorted(by_bot.items())) or "none"
        wr = feedback.get("win_rate")
        wr_s = f"{wr:.0%}" if isinstance(wr, float) else "n/a"
        return (
            f"Desk activity by bot: {bots}. "
            f"Feedback win rate {wr_s} over {feedback.get('n_trades', 0)} closed paper trades. "
            f"Latest lesson: {lessons[0]['lesson'] if lessons else 'none yet'}."
        )

    def _daily_plain(
        self,
        aggregate: dict,
        bot_stats: dict,
        feedback: dict,
        lessons: list,
    ) -> str:
        leaders = sorted(bot_stats.items(), key=lambda kv: kv[1].get("pnl_usd", 0), reverse=True)
        top = leaders[0][0] if leaders else "n/a"
        return (
            f"On {aggregate['day']} the paper desk opened {aggregate['trades_opened']} and "
            f"closed {aggregate['trades_closed']} trades for ${aggregate['total_pnl_usd']:.2f} PnL. "
            f"Top bot by closed PnL: {top}. "
            f"Filter/risk decisions logged: {aggregate['decisions']}. "
            f"Threshold adaptations this session: {len(feedback.get('last_changes') or [])}. "
            f"Lessons captured: {aggregate['lessons_count']}."
        )

    def _to_markdown(self, review: dict[str, Any]) -> str:
        agg = review["aggregate"]
        lines = [
            f"# Daily Review — {review['day']}",
            "",
            review.get("plain_language_summary", ""),
            "",
            "## Aggregate",
            f"- Opened: {agg['trades_opened']}",
            f"- Closed: {agg['trades_closed']}",
            f"- PnL: ${agg['total_pnl_usd']:.2f}",
            f"- Decisions: {agg['decisions']}",
            f"- Lessons: {agg['lessons_count']}",
            "",
            "## Per-bot",
        ]
        for bot, st in sorted(review["per_bot"].items()):
            lines.append(
                f"- **{bot}**: events={st['events']} opened={st['trades_opened']} "
                f"closed={st['trades_closed']} pnl=${st['pnl_usd']:.2f} intents={st['intents']}"
            )
        lines += ["", "## Threshold changes"]
        for ch in review.get("threshold_changes") or []:
            lines.append(
                f"- `{ch['name']}`: {ch['before']} → {ch['after']} "
                f"(CI {ch['ci_low']:.4g}–{ch['ci_high']:.4g}, n={ch['n']}) — {ch['rationale']}"
            )
        if not review.get("threshold_changes"):
            lines.append("- none")
        lines += ["", "## Lessons"]
        for lesson in review.get("lessons") or []:
            lines.append(f"- {lesson.get('lesson')}")
        if not review.get("lessons"):
            lines.append("- none")
        lines += ["", "_Paper-first. No live wallet activity._", ""]
        return "\n".join(lines)
