from ai_gateway.config import Settings, load_upstream_keys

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

def test_load_upstream_keys_from_file(tmp_path):
    secrets = tmp_path / "secrets.env"
    secrets.write_text("OPENAI_API_KEY=abc123\nANTHROPIC_API_KEY=def456\n")
    keys = load_upstream_keys(str(secrets))
    assert keys == {"OPENAI_API_KEY": "abc123", "ANTHROPIC_API_KEY": "def456"}

def test_load_upstream_keys_missing_file_returns_empty(tmp_path):
    assert load_upstream_keys(str(tmp_path / "missing.env")) == {}


def test_load_upstream_keys_skips_empty_values(tmp_path):
    """`KEY=` is treated as missing — it would otherwise pass /readyz
    but produce blank-credential upstream requests."""
    secrets = tmp_path / "secrets.env"
    secrets.write_text(
        "OPENAI_API_KEY=sk-real\n"
        "ANTHROPIC_API_KEY=\n"           # empty
        "AZURE_KEY_GPT=    \n"            # whitespace-only
    )
    keys = load_upstream_keys(str(secrets))
    assert keys == {"OPENAI_API_KEY": "sk-real"}
