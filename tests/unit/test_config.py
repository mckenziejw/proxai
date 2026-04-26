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


def test_load_upstream_keys_strips_matching_quotes(tmp_path):
    """`.env`-style quoted values must produce the unquoted secret —
    otherwise `OPENAI_API_KEY="sk-..."` stores the literal quotes,
    passes /readyz, and 401s at upstream auth."""
    secrets = tmp_path / "secrets.env"
    secrets.write_text(
        'OPENAI_API_KEY="sk-double-quoted"\n'
        "ANTHROPIC_API_KEY='sk-ant-single-quoted'\n"
        # Mismatched/single-side quotes are NOT stripped — that's a
        # legitimate value with quote characters in it.
        'BARE_KEY=sk-no-quotes\n'
        'WEIRD_KEY="unbalanced\n'
    )
    keys = load_upstream_keys(str(secrets))
    assert keys["OPENAI_API_KEY"] == "sk-double-quoted"
    assert keys["ANTHROPIC_API_KEY"] == "sk-ant-single-quoted"
    assert keys["BARE_KEY"] == "sk-no-quotes"
    assert keys["WEIRD_KEY"] == '"unbalanced'
