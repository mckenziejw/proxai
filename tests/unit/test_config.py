import os
from ai_gateway.config import Settings, load_azure_keys

def test_settings_reads_env(monkeypatch):
    monkeypatch.setenv("GATEWAY_DB_URL", "postgresql+asyncpg://u:p@h/db")
    monkeypatch.setenv("GATEWAY_BIND_HOST", "0.0.0.0")
    monkeypatch.setenv("GATEWAY_BIND_PORT", "8080")
    monkeypatch.setenv("GATEWAY_DEFAULT_RPM", "120")
    monkeypatch.setenv("GATEWAY_DEFAULT_CONCURRENCY", "4")
    s = Settings()
    assert s.db_url == "postgresql+asyncpg://u:p@h/db"
    assert s.bind_port == 8080
    assert s.default_rpm == 120
    assert s.default_concurrency == 4

def test_load_azure_keys_from_file(tmp_path, monkeypatch):
    secrets = tmp_path / "secrets.env"
    secrets.write_text("AZURE_KEY_EAST=abc123\nAZURE_KEY_WEST=def456\n")
    keys = load_azure_keys(str(secrets))
    assert keys == {"AZURE_KEY_EAST": "abc123", "AZURE_KEY_WEST": "def456"}

def test_load_azure_keys_missing_file_returns_empty(tmp_path):
    assert load_azure_keys(str(tmp_path / "missing.env")) == {}
