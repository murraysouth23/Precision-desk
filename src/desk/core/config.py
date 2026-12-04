from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv
from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CONFIG = ROOT / "config" / "default.yaml"
DOTENV_PATH = ROOT / ".env"

# Env vars that must not stay as empty placeholders (they block .env values).
_SECRET_ENV_KEYS = ("XAI_API_KEY", "HELIUS_API_KEY", "TRADING_WALLET_PRIVATE_KEY")


def _bootstrap_dotenv() -> None:
    """
    Load project-root .env into process env before Settings reads it.

    Empty shell exports like XAI_API_KEY= would otherwise win over a filled
    .env because python-dotenv defaults to override=False.
    """
    for name in _SECRET_ENV_KEYS:
        if name in os.environ and not str(os.environ.get(name, "")).strip():
            os.environ.pop(name, None)
    if DOTENV_PATH.exists():
        # Project .env is the source of truth for local secrets.
        load_dotenv(DOTENV_PATH, override=True)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(DOTENV_PATH),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    xai_api_key: str | None = None
    solana_rpc_url: str = "https://api.mainnet-beta.solana.com"
    rugcheck_base_url: str = "https://api.rugcheck.xyz/v1"
    helius_api_key: str | None = None
    paper_mode: bool = True
    starting_balance_usd: float = 280.0
    trading_wallet_private_key: str | None = None

    # Nested YAML config (loaded separately)
    yaml: dict[str, Any] = Field(default_factory=dict)

    @field_validator("xai_api_key", "helius_api_key", "trading_wallet_private_key", mode="before")
    @classmethod
    def _blank_to_none(cls, v: Any) -> Any:
        if v is None:
            return None
        if isinstance(v, str) and not v.strip():
            return None
        return v

    def section(self, name: str) -> dict[str, Any]:
        return dict(self.yaml.get(name, {}))


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"Config root must be a mapping: {path}")
    return data


def load_settings(config_path: Path | None = None) -> Settings:
    _bootstrap_dotenv()
    path = config_path or DEFAULT_CONFIG
    settings = Settings()
    settings.yaml = _load_yaml(path)
    return settings


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()
