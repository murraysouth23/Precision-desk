from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from desk.core.config import ROOT, Settings

logger = logging.getLogger("desk.secrets")


@dataclass(frozen=True)
class XaiKeyStatus:
    present: bool
    source: str  # "env" | "dotenv" | "missing"
    mode: str  # "grok+quant" | "quant-only"
    env_var: str = "XAI_API_KEY"
    dotenv_path: Path = ROOT / ".env"

    @property
    def startup_message(self) -> str:
        if self.present:
            return (
                f"[ANALYST] XAI_API_KEY loaded from {self.source} → "
                f"mode={self.mode} (real model calls enabled)"
            )
        return (
            f"[ANALYST] XAI_API_KEY missing → mode={self.mode} "
            f"(quant-only fallback). Paste your key into {self.dotenv_path} "
            f"as {self.env_var}=... (file is gitignored; never commit it)."
        )


def normalize_api_key(raw: str | None) -> str | None:
    if raw is None:
        return None
    key = raw.strip()
    if not key or key.lower() in {"your_key_here", "changeme", "xxx", "null", "none"}:
        return None
    return key


def _read_key_from_dotenv(dotenv: Path) -> str | None:
    if not dotenv.exists():
        return None
    try:
        for line in dotenv.read_text(encoding="utf-8").splitlines():
            if line.startswith("XAI_API_KEY="):
                return normalize_api_key(line.split("=", 1)[1])
    except OSError:
        return None
    return None


def resolve_xai_key(settings: Settings) -> XaiKeyStatus:
    """
    Resolve XAI_API_KEY from Settings, with a direct .env fallback.

    Never logs the key value — only presence and mode.
    """
    dotenv = ROOT / ".env"
    key = normalize_api_key(settings.xai_api_key)
    source = "env"
    if key is None:
        # Fallback: read the project .env directly (covers empty-env override bugs)
        key = _read_key_from_dotenv(dotenv)
        if key:
            source = "dotenv"
            # Keep process + settings in sync for AnalystAgent construction
            settings.xai_api_key = key
    elif dotenv.exists() and _read_key_from_dotenv(dotenv):
        source = "dotenv"

    if key:
        return XaiKeyStatus(present=True, source=source, mode="grok+quant", dotenv_path=dotenv)
    return XaiKeyStatus(present=False, source="missing", mode="quant-only", dotenv_path=dotenv)


def log_xai_startup(settings: Settings) -> XaiKeyStatus:
    status = resolve_xai_key(settings)
    if status.present:
        logger.info(status.startup_message)
    else:
        logger.warning(status.startup_message)
    return status
