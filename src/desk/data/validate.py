from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from desk.core.events import ReasonCode
from desk.core.models import PairCandidate, utcnow


@dataclass
class ValidationResult:
    ok: bool
    reason_code: str
    errors: list[str]
    normalized: dict[str, Any]
    payload_hash: str


def _hash_payload(raw: dict[str, Any]) -> str:
    blob = json.dumps(raw, sort_keys=True, default=str).encode()
    return hashlib.sha256(blob).hexdigest()


class SignalValidator:
    """
    Validate every field before Scout emits a signal.

    Checks timestamps, slot numbers (when present), lamport amounts,
    and a deterministic payload signature (sha256) for replay integrity.
    """

    def __init__(
        self,
        *,
        max_age_sec: float = 180.0,
        min_liquidity_usd: float = 1000.0,
        replay_db: str | Path = "data/raw_replay.db",
    ):
        self.max_age_sec = max_age_sec
        self.min_liquidity_usd = min_liquidity_usd
        self.replay_db = Path(replay_db)
        self.replay_db.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.replay_db)
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS raw_payloads (
              id INTEGER PRIMARY KEY AUTOINCREMENT,
              ts TEXT NOT NULL,
              mint TEXT,
              source TEXT,
              payload_hash TEXT NOT NULL,
              payload TEXT NOT NULL,
              valid INTEGER NOT NULL,
              errors TEXT
            )
            """
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def validate_candidate(self, candidate: PairCandidate) -> ValidationResult:
        errors: list[str] = []
        raw = dict(candidate.raw or {})
        now = time.time()

        # --- required identity ---
        if not candidate.mint or len(candidate.mint) < 32:
            errors.append("mint missing or too short for Solana address")
        if candidate.chain_id and candidate.chain_id.lower() != "solana":
            errors.append(f"chain_id={candidate.chain_id} not solana")

        # --- price / amounts ---
        if candidate.price_usd is None or candidate.price_usd < 0:
            errors.append("price_usd invalid")
        if candidate.liquidity_usd < self.min_liquidity_usd:
            errors.append(f"liquidity_usd {candidate.liquidity_usd} < {self.min_liquidity_usd}")
        for name, val in (
            ("volume_h1_usd", candidate.volume_h1_usd),
            ("volume_m5_usd", candidate.volume_m5_usd),
            ("buys_h1", candidate.buys_h1),
            ("sells_h1", candidate.sells_h1),
        ):
            if val is None or val < 0:
                errors.append(f"{name} negative/missing")

        # --- timestamps ---
        discovered = candidate.discovered_at.timestamp()
        if discovered > now + 5:
            errors.append("discovered_at in the future")
        age = now - discovered
        if age > self.max_age_sec * 10:
            # candidate object age (not pool age) — soft for discovery records
            pass

        # pairCreatedAt / slot from raw
        created_ms = raw.get("pairCreatedAt") or raw.get("createdAt")
        if created_ms is not None:
            try:
                created_ms_f = float(created_ms)
                if created_ms_f > 1e12:
                    created_sec = created_ms_f / 1000.0
                else:
                    created_sec = created_ms_f
                if created_sec > now + 60:
                    errors.append("pairCreatedAt in the future")
                if created_sec < now - 86400 * 365 * 5:
                    errors.append("pairCreatedAt unreasonably old")
            except (TypeError, ValueError):
                errors.append("pairCreatedAt not numeric")

        slot = raw.get("slot") or raw.get("context", {}).get("slot") if isinstance(raw.get("context"), dict) else raw.get("slot")
        if slot is not None:
            try:
                slot_i = int(slot)
                if slot_i <= 0:
                    errors.append("slot <= 0")
                # Solana slots are large; reject tiny placeholders
                if slot_i < 1_000_000:
                    errors.append(f"slot {slot_i} implausibly small")
            except (TypeError, ValueError):
                errors.append("slot not integer")

        # --- lamport amounts when present ---
        for key in ("lamports", "baseLamports", "quoteLamports", "amount"):
            if key in raw and raw[key] is not None:
                try:
                    lamports = int(raw[key])
                    if lamports < 0:
                        errors.append(f"{key} negative lamports")
                except (TypeError, ValueError):
                    errors.append(f"{key} not integer lamports")

        # nested token amounts
        for path in (("baseToken", "liquidity"), ("liquidity", "base"), ("liquidity", "quote")):
            node: Any = raw
            ok_path = True
            for p in path:
                if not isinstance(node, dict) or p not in node:
                    ok_path = False
                    break
                node = node[p]
            if ok_path and node is not None:
                try:
                    float(node)
                except (TypeError, ValueError):
                    errors.append(f"{'.'.join(path)} not numeric")

        # --- signature / hash verification of payload ---
        payload_hash = _hash_payload(raw if raw else candidate.model_dump(mode="json"))
        claimed = raw.get("payloadHash") or raw.get("signature") or raw.get("payload_signature")
        if claimed and isinstance(claimed, str) and len(claimed) >= 32:
            # If upstream provides a hash, require match; hex signatures compared case-insensitive
            if claimed.startswith("0x"):
                claimed = claimed[2:]
            if claimed.lower() != payload_hash.lower() and len(claimed) == 64:
                # Only enforce when it looks like sha256 hex; Solana tx sigs are base58 — skip those
                try:
                    int(claimed, 16)
                    errors.append("payload hash mismatch vs recomputed sha256")
                except ValueError:
                    # base58 tx signature — store but don't fail field validation
                    pass

        # Staleness of orderflow annotation
        flow = raw.get("orderflow") if isinstance(raw.get("orderflow"), dict) else None
        if flow and "ts" in flow:
            try:
                flow_age = now - float(flow["ts"])
                if flow_age > self.max_age_sec:
                    errors.append(f"orderflow stale ({flow_age:.0f}s)")
            except (TypeError, ValueError):
                errors.append("orderflow.ts invalid")

        ok = len(errors) == 0
        reason = ReasonCode.OK if ok else (
            ReasonCode.DATA_STALE if any("stale" in e for e in errors) else ReasonCode.DATA_INVALID
        )
        normalized = {
            "mint": candidate.mint,
            "symbol": candidate.symbol,
            "price_usd": candidate.price_usd,
            "liquidity_usd": candidate.liquidity_usd,
            "volume_h1_usd": candidate.volume_h1_usd,
            "volume_m5_usd": candidate.volume_m5_usd,
            "pool_age_minutes": candidate.pool_age_minutes,
            "slot": slot,
            "payload_hash": payload_hash,
            "source": candidate.source,
        }
        self._log_raw(candidate, payload_hash, ok, errors)
        return ValidationResult(
            ok=ok,
            reason_code=reason,
            errors=errors,
            normalized=normalized,
            payload_hash=payload_hash,
        )

    def _log_raw(
        self,
        candidate: PairCandidate,
        payload_hash: str,
        valid: bool,
        errors: list[str],
    ) -> None:
        payload = candidate.raw or candidate.model_dump(mode="json")
        self._conn.execute(
            """
            INSERT INTO raw_payloads (ts, mint, source, payload_hash, payload, valid, errors)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                utcnow().isoformat(),
                candidate.mint,
                candidate.source,
                payload_hash,
                json.dumps(payload, default=str),
                1 if valid else 0,
                json.dumps(errors),
            ),
        )
        self._conn.commit()
