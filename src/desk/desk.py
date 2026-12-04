from __future__ import annotations

import time
from typing import Any, Callable

from desk.agents import AnalystAgent, FilterAgent, LoggerAgent, RiskAgent, ScoutAgent
from desk.bots import (
    BotContext,
    ExecutorBot,
    MemoryBot,
    ScalperBot,
    SniperBot,
    SummarizerBot,
    SwingBot,
)
from desk.core.bus import EventBus
from desk.core.config import Settings
from desk.core.discipline import DisciplineGuard
from desk.core.events import ReasonCode
from desk.core.feedback import FeatureVector, FeedbackEngine
from desk.core.models import EquityPoint, Position, Rejection, Verdict
from desk.core.secrets import log_xai_startup, resolve_xai_key
from desk.data.market import MarketDataClient
from desk.data.orderflow import OrderFlowFeed
from desk.data.safety import SafetyClient
from desk.data.validate import SignalValidator
from desk.ui.terminal import DeskDashboard


class TradingDesk:
    """
    Multi-bot paper desk orchestrator.

    Data → Filter → Analyst → strategy bots (scalper/swing/sniper) → executor
    Memory + Summarizer listen on the bus. Discipline wraps every entry.
    """

    def __init__(self, settings: Settings, dashboard: DeskDashboard | None = None):
        self.settings = settings
        self.paper_mode = bool(settings.paper_mode)
        if not self.paper_mode:
            # Hard paper-first guard
            self.paper_mode = True

        self.balance = float(settings.starting_balance_usd)
        self.starting_balance = self.balance
        self.positions: dict[str, Position] = {}
        self.position_meta: dict[str, dict[str, Any]] = {}
        self.cycle = 0
        self.total_scanned = 0
        self.total_passed = 0
        self.total_entries = 0
        self.total_exits = 0

        cfg = settings.yaml
        scout_cfg = cfg.get("scout", {})
        filt_cfg = cfg.get("filter", {})
        anal_cfg = cfg.get("analyst", {})
        exec_cfg = cfg.get("executor", {})
        risk_cfg = cfg.get("risk", {})
        disc_cfg = cfg.get("discipline", {})
        log_cfg = cfg.get("logger", {})
        cycle_cfg = cfg.get("cycle", {})
        review_cfg = cfg.get("review", {})
        bots_cfg = cfg.get("bots", {})
        data_cfg = cfg.get("data", {})

        self.scout_interval = float(cycle_cfg.get("scout_interval_sec", 45))
        self.risk_interval = float(cycle_cfg.get("risk_interval_sec", 5))
        self.max_pairs = int(cycle_cfg.get("max_pairs_per_cycle", 30))
        self.equity_sample_sec = float(log_cfg.get("equity_sample_sec", 30))
        self._last_equity_log = 0.0

        self.bus = EventBus()
        self.market = MarketDataClient()
        self.feed = OrderFlowFeed(
            self.market,
            poll_sec=float(data_cfg.get("orderflow_poll_sec", 15)),
        )
        self.validator = SignalValidator(
            max_age_sec=float(data_cfg.get("max_signal_age_sec", 180)),
            min_liquidity_usd=float(scout_cfg.get("min_liquidity_usd", 8000)),
            replay_db=str(data_cfg.get("replay_db", "data/raw_replay.db")),
        )
        self.safety = SafetyClient(
            rugcheck_base=settings.rugcheck_base_url,
            solana_rpc=settings.solana_rpc_url,
        )

        self.feedback = FeedbackEngine(
            log_cfg.get("feedback_db", "data/feedback.db"),
        )
        # Seed filter thresholds from feedback state
        merged_filter = {**filt_cfg, **self.feedback.thresholds.as_filter_kwargs()}

        self.scout = ScoutAgent(
            self.feed,
            self.validator,
            bus=self.bus,
            max_pairs=self.max_pairs,
            min_liquidity_usd=float(scout_cfg.get("min_liquidity_usd", 8000)),
            max_age_minutes=float(scout_cfg.get("max_age_minutes", 180)),
        )
        self.filter = FilterAgent(self.safety, **_pick(merged_filter, FilterAgent.__init__))
        # Resolve key before Analyst construction (fills settings from .env if needed)
        self.xai_status = resolve_xai_key(settings)
        self.analyst = AnalystAgent(
            settings.xai_api_key,
            model=str(anal_cfg.get("model", "grok-3")),
            temperature=float(anal_cfg.get("temperature", 0.1)),
            min_score=float(self.feedback.thresholds.min_score),
            quant_weight=float(anal_cfg.get("quant_weight", 0.45)),
            grok_weight=float(anal_cfg.get("grok_weight", 0.55)),
            timeout_sec=float(anal_cfg.get("timeout_sec", 20)),
        )
        self.risk = RiskAgent(
            hard_stop_pct=float(risk_cfg.get("hard_stop_pct", -0.08)),
            trailing_activate_pct=float(risk_cfg.get("trailing_activate_pct", 0.15)),
            trailing_giveback_pct=float(risk_cfg.get("trailing_giveback_pct", 0.07)),
            twap_window_sec=float(risk_cfg.get("twap_window_sec", 60)),
            twap_samples=int(risk_cfg.get("twap_samples", 12)),
            require_candle_close_confirm=bool(risk_cfg.get("require_candle_close_confirm", True)),
            candle_confirm_seconds=float(risk_cfg.get("candle_confirm_seconds", 60)),
        )
        self.discipline = DisciplineGuard(
            starting_equity=self.balance,
            max_drawdown_pct=float(disc_cfg.get("max_drawdown_pct", 0.15)),
            max_daily_loss_pct=float(disc_cfg.get("max_daily_loss_pct", 0.08)),
            max_portfolio_heat_pct=float(
                disc_cfg.get("max_portfolio_heat_pct", risk_cfg.get("max_portfolio_heat_pct", 0.32))
            ),
            max_open_positions=int(exec_cfg.get("max_open_positions", 4)),
            max_single_position_pct=float(disc_cfg.get("max_single_position_pct", 0.12)),
        )

        self.logger = LoggerAgent(log_cfg.get("db_path", "data/desk.db"))
        self.dashboard = dashboard or DeskDashboard()

        # Startup key check — never logs the secret value
        log_xai_startup(settings)

        bot_ctx = BotContext(bus=self.bus, paper_mode=True)
        self.memory = MemoryBot(bot_ctx, db_path=log_cfg.get("memory_db", "data/memory.db"))
        self.scalper = ScalperBot(bot_ctx, min_score=float(bots_cfg.get("scalper_min_score", 0.64)))
        self.swing = SwingBot(bot_ctx, min_score=float(bots_cfg.get("swing_min_score", 0.68)))
        self.sniper = SniperBot(bot_ctx, min_score=float(bots_cfg.get("sniper_min_score", 0.66)))
        self.executor_bot = ExecutorBot(
            bot_ctx,
            self.discipline,
            base_fraction=float(exec_cfg.get("position_fraction", 0.08)),
            paper_slippage_bps=float(exec_cfg.get("paper_slippage_bps", 150)),
            paper_fee_usd=float(exec_cfg.get("paper_priority_fee_usd", 0.35)),
            min_score=float(self.feedback.thresholds.min_score),
        )
        self.summarizer = SummarizerBot(
            bot_ctx,
            self.memory,
            feedback=self.feedback,
            reviews_dir=review_cfg.get("dir", "reviews"),
            close_hour_utc=int(review_cfg.get("close_hour_utc", 21)),
            close_minute_utc=int(review_cfg.get("close_minute_utc", 0)),
        )
        self.strategy_bots = [self.scalper, self.swing, self.sniper]

    def close(self) -> None:
        self.bus.publish(
            "session.close",
            source="desk",
            payload={
                "day": time.strftime("%Y-%m-%d", time.gmtime()),
                "reason": "desk_shutdown",
                "equity": self.equity(),
                "paper": True,
            },
        )
        self.market.close()
        self.safety.close()
        self.validator.close()
        self.feedback.close()
        self.memory.close()
        self.logger.close()

    def equity(self, marks: dict[str, float] | None = None) -> float:
        marks = marks or {}
        equity = self.balance
        for mint, pos in self.positions.items():
            px = marks.get(mint) or pos.last_candle_close or pos.entry_price
            equity += pos.quantity * px
        return equity

    def run_forever(self, max_cycles: int | None = None, should_stop: Callable[[], bool] | None = None) -> None:
        self.dashboard.start()
        self._refresh_dashboard(last_action="multi-bot paper desk online")
        try:
            while True:
                if should_stop and should_stop():
                    break
                if max_cycles is not None and self.cycle >= max_cycles:
                    break
                self.run_cycle()
                deadline = time.time() + self.scout_interval
                while time.time() < deadline:
                    if should_stop and should_stop():
                        return
                    time.sleep(self.risk_interval)
                    self._risk_pass(last_action_prefix="risk tick")
                    self.summarizer.maybe_autoclose()
        finally:
            self.dashboard.stop()
            self.close()

    def run_cycle(self) -> None:
        self.cycle += 1
        self._risk_pass(last_action_prefix="pre-scout risk")
        self._apply_feedback_thresholds()

        candidates = self.scout.scan()
        self.total_scanned += len(candidates)
        self._refresh_dashboard(last_action=f"SCOUT accepted {len(candidates)} validated pairs")

        for cand in candidates:
            if cand.mint in self.positions:
                continue
            filt = self.filter.evaluate(cand)
            self.logger.log_filter(filt)
            self.bus.publish(
                "filter.decision",
                source="filter",
                payload={
                    "mint": cand.mint,
                    "symbol": cand.symbol,
                    "verdict": filt.verdict.value,
                    "reason": filt.reason,
                    "reason_code": ReasonCode.FILTER_PASS
                    if filt.verdict == Verdict.PASS
                    else ReasonCode.FILTER_REJECT,
                    "quant_signals": filt.quant_signals,
                    "safety": filt.safety.model_dump(mode="json"),
                },
            )
            if filt.verdict != Verdict.PASS:
                self._refresh_dashboard(last_action=f"FILTER veto {cand.symbol}: {filt.reason[:48]}")
                continue

            self.total_passed += 1
            analysis = self.analyst.score(filt)
            self.logger.log_analysis(analysis)
            self.bus.publish(
                "analyst.score",
                source="analyst",
                payload=analysis.model_dump(mode="json"),
            )

            # Strategy bots propose intents on the bus
            intents = []
            for bot in self.strategy_bots:
                intent = bot.consider(cand, filt, analysis)
                if intent:
                    intents.append(intent)

            if not intents:
                self.logger.log_rejection(
                    Rejection(
                        mint=cand.mint,
                        symbol=cand.symbol,
                        agent="BOTS",
                        reason="no strategy bot proposed intent",
                    )
                )
                continue

            # Highest urgency intent wins
            intents.sort(key=lambda i: (float(i.get("urgency") or 0), float(i.get("score") or 0)), reverse=True)
            winner = intents[0]
            eq = self.equity()
            pos, fill, ev = self.executor_bot.try_execute(
                balance=self.balance,
                equity=eq,
                positions=self.positions,
                candidate=cand,
                analysis=analysis,
                owner_bot=str(winner["bot"]),
            )
            if not pos or not fill:
                self.logger.log_rejection(
                    Rejection(
                        mint=cand.mint,
                        symbol=cand.symbol,
                        agent="EXECUTOR",
                        reason=ev.rationale,
                        details={"reason_code": ev.reason_code},
                    )
                )
                self._refresh_dashboard(last_action=f"EXECUTOR skip {cand.symbol}: {ev.reason_code}")
                continue

            self.balance -= fill.size_usd + fill.fees_usd
            self.positions[pos.mint] = pos
            self.position_meta[pos.mint] = {
                "bot": winner["bot"],
                "features": self._features(filt, analysis),
                "entry_score": analysis.composite_score,
            }
            self.logger.log_fill(fill)
            self.total_entries += 1
            self._refresh_dashboard(
                last_action=f"PAPER BUY {cand.symbol} via {winner['bot']} ${fill.size_usd:.2f}"
            )

        self.bus.publish("summary.request", source="desk", payload={"cycle": self.cycle})
        self._maybe_log_equity()
        self._refresh_dashboard(last_action=f"cycle {self.cycle} done")

    def _features(self, filt, analysis) -> FeatureVector:
        c = filt.candidate
        s = filt.safety
        flow = (c.raw or {}).get("orderflow") or {}
        return FeatureVector(
            volume_ratio=float(c.buy_sell_ratio),
            cluster_pct=float(s.cluster_ownership_pct or 0),
            mint_authority_revoked=bool(s.mint_authority_revoked),
            freeze_authority_revoked=bool(s.freeze_authority_revoked),
            top10_pct=float(s.top10_holders_pct or 0),
            lp_locked_pct=float(s.lp_locked_pct or 0),
            quant_score=float(analysis.quant_score),
            grok_score=float(analysis.grok_score),
            composite_score=float(analysis.composite_score),
            pool_age_minutes=float(c.pool_age_minutes or 0),
            buy_pressure=float(flow.get("buy_pressure") or 0.5),
            liquidity_usd=float(c.liquidity_usd),
        )

    def _apply_feedback_thresholds(self) -> None:
        kw = self.feedback.thresholds.as_filter_kwargs()
        for k, v in kw.items():
            if hasattr(self.filter, k):
                setattr(self.filter, k, v)
        self.analyst.min_score = float(self.feedback.thresholds.min_score)
        self.executor_bot.min_score = float(self.feedback.thresholds.min_score)

    def _risk_pass(self, last_action_prefix: str = "risk") -> None:
        eq = self.equity()
        disc = self.discipline.observe_equity(eq)
        self.bus.publish(
            "discipline.decision",
            source="discipline",
            payload={
                "kind": "observe_equity",
                "reason_code": disc.reason_code,
                "rationale": disc.rationale,
                "details": disc.details,
            },
        )
        if not self.positions:
            self._maybe_log_equity()
            return
        marks = self.feed.live_prices(list(self.positions.keys()))
        signals = self.risk.evaluate(self.positions, marks)
        for sig in signals:
            pos = self.positions.get(sig.mint)
            if not pos:
                continue
            fill = self.risk.settle_exit(pos, sig)
            self.balance += fill.size_usd - fill.fees_usd
            meta = self.position_meta.pop(sig.mint, {})
            entry_cost = pos.size_usd
            pnl_usd = fill.size_usd - fill.fees_usd - entry_cost
            pnl_pct = pos.unrealized_pnl_pct(fill.price)
            features = meta.get("features") or FeatureVector(
                volume_ratio=0,
                cluster_pct=0,
                mint_authority_revoked=True,
                freeze_authority_revoked=True,
                top10_pct=0,
                lp_locked_pct=100,
                quant_score=pos.entry_score,
                grok_score=pos.entry_score,
                composite_score=pos.entry_score,
                pool_age_minutes=0,
                buy_pressure=0.5,
                liquidity_usd=0,
            )
            _, changes = self.feedback.record_outcome(
                mint=pos.mint,
                symbol=pos.symbol,
                pnl_usd=pnl_usd,
                pnl_pct=pnl_pct,
                entry_score=pos.entry_score,
                features=features,
                bot=str(meta.get("bot") or "desk"),
                meta={"exit_reason": sig.reason},
            )
            self.bus.publish(
                "trade.closed",
                source="risk",
                payload={
                    "bot": meta.get("bot"),
                    "mint": pos.mint,
                    "symbol": pos.symbol,
                    "pnl_usd": pnl_usd,
                    "pnl_pct": pnl_pct,
                    "reason": sig.reason,
                    "threshold_changes": [
                        {
                            "name": c.name,
                            "before": c.before,
                            "after": c.after,
                            "ci_low": c.ci_low,
                            "ci_high": c.ci_high,
                            "n": c.n,
                            "rationale": c.rationale,
                        }
                        for c in changes
                    ],
                    "paper": True,
                },
            )
            self.bus.publish(
                "risk.exit",
                source="risk",
                payload={"mint": pos.mint, "symbol": pos.symbol, "reason": sig.reason, "pnl_usd": pnl_usd},
            )
            del self.positions[sig.mint]
            self.logger.log_fill(fill)
            self.total_exits += 1
            self._refresh_dashboard(
                last_action=f"{last_action_prefix}: EXIT {pos.symbol} — {sig.reason}"
            )
        self._maybe_log_equity(marks)
        self._refresh_dashboard()

    def _maybe_log_equity(self, marks: dict[str, float] | None = None) -> None:
        now = time.time()
        if now - self._last_equity_log < self.equity_sample_sec and self._last_equity_log > 0:
            return
        self._last_equity_log = now
        eq = self.equity(marks)
        self.logger.log_equity(
            EquityPoint(equity=eq, cash=self.balance, open_positions=len(self.positions))
        )

    def _refresh_dashboard(self, last_action: str | None = None) -> None:
        summary = self.summarizer.latest_summary or {}
        positions_view = [
            {
                "symbol": p.symbol,
                "entry": p.entry_price,
                "peak": p.peak_price,
                "trail": p.trailing_active,
                "size": p.size_usd,
            }
            for p in self.positions.values()
        ]
        kwargs = {
            "mode": "PAPER-MULTI",
            "balance": self.balance,
            "equity": self.equity(),
            "open": len(self.positions),
            "cycle": self.cycle,
            "scanned": self.total_scanned,
            "passed": self.total_passed,
            "entries": self.total_entries,
            "exits": self.total_exits,
            "positions": positions_view,
            "rejections": self.logger.recent_rejections(10),
            "fills": self.logger.recent_fills(10),
            "equity_curve": self.logger.equity_series(64),
            "summary": summary.get("plain_language")
            or summary.get("plain_language_summary")
            or "",
            "review_path": self.summarizer.latest_review_path,
        }
        if last_action is not None:
            kwargs["last_action"] = last_action
        self.dashboard.update(**kwargs)


def _pick(cfg: dict, init_fn) -> dict:
    import inspect

    params = set(inspect.signature(init_fn).parameters) - {"self", "safety"}
    return {k: v for k, v in cfg.items() if k in params}
