from __future__ import annotations

import json
import logging
import math
import re
from typing import Any

from openai import OpenAI

from desk.core.models import AnalysisResult, FilterResult
from desk.core.secrets import normalize_api_key

logger = logging.getLogger("desk.analyst")


SYSTEM_PROMPT = """You are the ANALYST agent on a Solana memecoin trading desk.
Score organic momentum vs distribution / rug risk. Be skeptical of bot-farm hype.
Return ONLY valid JSON with this schema:
{
  "score": <float 0.00-1.00>,
  "rationale": "<one concise sentence>",
  "organic_momentum": <float 0-1>,
  "liquidity_quality": <float 0-1>,
  "distribution_risk": <float 0-1>,
  "timing": <float 0-1>
}
No markdown. No extra keys."""


class AnalystAgent:
    """
    AGENT 3 — Hybrid scorer.

    Blends a transparent deterministic quant score with Grok conviction.
    Falls back to quant-only when XAI_API_KEY is missing (paper demos).
    """

    def __init__(
        self,
        api_key: str | None,
        *,
        model: str = "grok-3",
        temperature: float = 0.1,
        min_score: float = 0.62,
        quant_weight: float = 0.45,
        grok_weight: float = 0.55,
        timeout_sec: float = 20.0,
    ):
        self.model = model
        self.temperature = temperature
        self.min_score = min_score
        self.quant_weight = quant_weight
        self.grok_weight = grok_weight
        self.timeout_sec = timeout_sec
        self._client: OpenAI | None = None
        key = normalize_api_key(api_key)
        if key:
            self._client = OpenAI(
                api_key=key,
                base_url="https://api.x.ai/v1",
                timeout=timeout_sec,
            )
            logger.info(
                "[ANALYST] startup: XAI_API_KEY present → mode=grok+quant "
                "(model=%s, real xAI calls enabled)",
                self.model,
            )
        else:
            logger.warning(
                "[ANALYST] startup: XAI_API_KEY missing → mode=quant-only "
                "(no model calls). Set XAI_API_KEY in the project .env file."
            )

    @property
    def mode(self) -> str:
        return "grok+quant" if self._client is not None else "quant-only"

    @property
    def uses_grok(self) -> bool:
        return self._client is not None

    def score(self, filt: FilterResult) -> AnalysisResult:
        c = filt.candidate
        quant = self._quant_score(filt)
        grok_score = quant
        rationale = "quant-only fallback (no XAI_API_KEY)"
        factors: dict[str, float] = dict(filt.quant_signals)
        factors["quant_score"] = quant
        used_grok = False

        if self._client is not None:
            try:
                grok = self._ask_grok(filt)
                grok_score = float(grok.get("score", 0.0))
                grok_score = max(0.0, min(1.0, grok_score))
                rationale = str(grok.get("rationale") or "grok scored")
                for k in ("organic_momentum", "liquidity_quality", "distribution_risk", "timing"):
                    if k in grok:
                        try:
                            factors[k] = float(grok[k])
                        except (TypeError, ValueError):
                            pass
                used_grok = True
            except Exception as exc:  # noqa: BLE001 — never block the desk on LLM errors
                rationale = f"grok error → quant fallback ({exc.__class__.__name__})"
                grok_score = quant

        if used_grok:
            composite = self.quant_weight * quant + self.grok_weight * grok_score
        else:
            composite = quant

        return AnalysisResult(
            mint=c.mint,
            symbol=c.symbol,
            quant_score=round(quant, 4),
            grok_score=round(grok_score, 4),
            composite_score=round(composite, 4),
            rationale=rationale,
            factors=factors,
            used_grok=used_grok,
            model=self.model if used_grok else None,
        )

    def passes(self, result: AnalysisResult) -> bool:
        return result.composite_score >= self.min_score

    def _quant_score(self, filt: FilterResult) -> float:
        """Transparent, bounded feature score — no LLM required."""
        c = filt.candidate
        s = filt.safety
        parts: list[float] = []

        # Liquidity quality (log-scaled)
        liq = c.liquidity_usd
        parts.append(_clamp01((math.log10(liq + 1) - 3.5) / 2.0))  # ~3k→0, ~300k→1

        # Velocity (target ~800–3000 $/min)
        vel = c.volume_velocity_usd_per_min
        parts.append(_clamp01((vel - 400) / 2600))

        # Buy pressure
        parts.append(_clamp01((c.buy_sell_ratio - 0.8) / 1.4))

        # Unique buyers
        parts.append(_clamp01((c.unique_buys_15m - 10) / 90))

        # Avoid chasing vertical pumps / late distribution
        m5 = c.price_change_m5_pct
        if m5 > 80:
            parts.append(0.05)  # parabolic — treat as distribution
            parts.append(0.1)  # double-weight the penalty
        elif m5 > 35:
            parts.append(0.35)
        elif m5 >= 0:
            parts.append(0.75 + min(m5, 20) / 80)
        else:
            parts.append(_clamp01(0.55 + m5 / 40))

        # Exhausted buy pressure while price vertical = exit liquidity for early bags
        if m5 > 50 and c.buy_sell_ratio < 1.15:
            parts.append(0.1)

        # Holder quality
        top10 = s.top10_holders_pct
        if top10 is None:
            parts.append(0.4)
        else:
            parts.append(_clamp01((22 - top10) / 18))

        cluster = s.cluster_ownership_pct or 0
        parts.append(_clamp01((25 - cluster) / 25))

        lp = s.lp_locked_pct
        if lp is None:
            parts.append(0.3)
        else:
            parts.append(_clamp01((lp - 90) / 10))

        return round(sum(parts) / len(parts), 4)

    def _ask_grok(self, filt: FilterResult) -> dict[str, Any]:
        assert self._client is not None
        c = filt.candidate
        payload = {
            "symbol": c.symbol,
            "mint": c.mint,
            "metrics": {
                "price_usd": c.price_usd,
                "liquidity_usd": c.liquidity_usd,
                "volume_h1_usd": c.volume_h1_usd,
                "volume_m5_usd": c.volume_m5_usd,
                "volume_velocity_usd_per_min": c.volume_velocity_usd_per_min,
                "buy_sell_ratio": c.buy_sell_ratio,
                "unique_buys_15m": c.unique_buys_15m,
                "price_change_m5_pct": c.price_change_m5_pct,
                "price_change_h1_pct": c.price_change_h1_pct,
                "pool_age_minutes": c.pool_age_minutes,
                "top10_holders_pct": filt.safety.top10_holders_pct,
                "cluster_ownership_pct": filt.safety.cluster_ownership_pct,
                "lp_locked_pct": filt.safety.lp_locked_pct,
                "rugcheck_risks": filt.safety.risks[:8],
            },
            "quant_score_hint": self._quant_score(filt),
        }
        completion = self._client.chat.completions.create(
            model=self.model,
            temperature=self.temperature,
            messages=[
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": (
                        "Check organic momentum vs rug / distribution risk for this Solana pool. "
                        "Penalize late parabolic entries and clustered wallets.\n"
                        + json.dumps(payload)
                    ),
                },
            ],
        )
        text = completion.choices[0].message.content or ""
        return _parse_json_object(text)


def _clamp01(x: float) -> float:
    return max(0.0, min(1.0, x))


def _parse_json_object(text: str) -> dict[str, Any]:
    text = text.strip()
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return data
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{.*\}", text, re.DOTALL)
    if not match:
        # Legacy float-only responses
        try:
            return {"score": float(text), "rationale": "legacy float response"}
        except ValueError as exc:
            raise ValueError(f"unparseable analyst response: {text[:200]}") from exc
    data = json.loads(match.group(0))
    if not isinstance(data, dict):
        raise ValueError("analyst JSON was not an object")
    return data
