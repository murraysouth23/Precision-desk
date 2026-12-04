# Precision Multi-Bot Solana Paper Desk

Paper-first multi-bot trading desk with validated live feeds, transparent feedback,
discipline reason codes, and dated daily reviews.

## Layers

1. **Data** — Order-flow feed (DexScreener/GeckoTerminal) → field validation (timestamps, slots, lamports, payload hash) → raw replay DB → Scout
2. **Brain** — Per-trade feature vectors + threshold before/after with confidence intervals; Analyst uses `XAI_API_KEY` when set, else quant-only
3. **Discipline** — Max drawdown / daily loss kill switch, heat caps, conviction sizing — every decision emits a machine-readable `reason_code`

## Six bots on the event bus

`scalper` · `swing` · `sniper` · `memory` · `executor` (paper only) · `summarizer`

Executor never connects wallets or broadcasts transactions.

## Daily review

At `review.close_hour_utc` (or `desk close-day`), Summarizer reads Memory and writes `reviews/YYYY-MM-DD.json` + `.md`, also surfaced on the TUI.

## Quick start

```bash
pip install -e ".[dev]"
cp .env.example .env          # optional XAI_API_KEY
desk simulate --seed 42       # offline regression tape
desk run --cycles 3           # live feeds, paper fills
desk close-day                # force daily review
desk review --day 2026-12-04
pytest -q
```

## Safety

Paper-first. No Phantom / live Solana signing in this build.
