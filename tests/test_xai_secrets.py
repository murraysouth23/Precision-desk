import logging
import os

from desk.agents.analyst import AnalystAgent
from desk.core.config import Settings, _bootstrap_dotenv
from desk.core.secrets import normalize_api_key, resolve_xai_key


def test_normalize_blank_and_placeholder():
    assert normalize_api_key(None) is None
    assert normalize_api_key("") is None
    assert normalize_api_key("  ") is None
    assert normalize_api_key("changeme") is None
    assert normalize_api_key("real-key-123") == "real-key-123"


def test_resolve_missing_key_is_quant_only(monkeypatch, tmp_path):
    monkeypatch.setattr("desk.core.secrets.ROOT", tmp_path)
    settings = Settings(xai_api_key=None)
    status = resolve_xai_key(settings)
    assert status.present is False
    assert status.mode == "quant-only"
    assert "XAI_API_KEY missing" in status.startup_message


def test_resolve_present_key_is_grok_quant(monkeypatch, tmp_path):
    monkeypatch.setattr("desk.core.secrets.ROOT", tmp_path)
    settings = Settings(xai_api_key="sk-test-not-real")
    status = resolve_xai_key(settings)
    assert status.present is True
    assert status.mode == "grok+quant"
    assert "loaded" in status.startup_message


def test_empty_environ_does_not_block_dotenv(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("XAI_API_KEY=xai-from-file-not-secret\n", encoding="utf-8")
    monkeypatch.setattr("desk.core.config.DOTENV_PATH", env_file)
    monkeypatch.setenv("XAI_API_KEY", "")
    _bootstrap_dotenv()
    assert os.environ.get("XAI_API_KEY") == "xai-from-file-not-secret"


def test_resolve_falls_back_to_dotenv_file(monkeypatch, tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("XAI_API_KEY=xai-fallback-not-secret\n", encoding="utf-8")
    monkeypatch.setattr("desk.core.secrets.ROOT", tmp_path)
    settings = Settings(xai_api_key=None)
    status = resolve_xai_key(settings)
    assert status.present is True
    assert status.mode == "grok+quant"
    assert status.source == "dotenv"
    assert settings.xai_api_key == "xai-fallback-not-secret"


def test_analyst_mode_switches_with_key(caplog):
    with caplog.at_level(logging.WARNING, logger="desk.analyst"):
        a = AnalystAgent(api_key=None)
    assert a.mode == "quant-only"
    assert a.uses_grok is False
    assert any("quant-only" in r.message for r in caplog.records)

    with caplog.at_level(logging.INFO, logger="desk.analyst"):
        b = AnalystAgent(api_key="sk-test-not-real")
    assert b.mode == "grok+quant"
    assert b.uses_grok is True
    assert any("grok+quant" in r.message for r in caplog.records)
