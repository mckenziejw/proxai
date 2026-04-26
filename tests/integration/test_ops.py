import json
import pytest
from fastapi.testclient import TestClient
from ai_gateway.main import build_app
from ai_gateway.db import ModelDeployment

def test_healthz(db_inited):
    app = build_app()
    c = TestClient(app)
    r = c.get("/healthz")
    assert r.status_code == 200

@pytest.fixture
def app(monkeypatch, db_inited):
    monkeypatch.setenv("GATEWAY_DB_URL",
        "postgresql+asyncpg://gateway:gateway@localhost/gateway_test")
    return build_app()

@pytest.mark.asyncio
async def test_readyz_requires_active_deployment(app, session):
    with TestClient(app) as c:
        r = c.get("/readyz")
        assert r.status_code == 503  # no deployments yet

        session.add(ModelDeployment(canonical="m", provider="anthropic",
                                    endpoint_style="azure_foundry",
                                    base_url="u", api_version="v",
                                    key_ref="K", active=True))
        await session.commit()

        r = c.get("/readyz")
        assert r.status_code == 200

def test_metrics(db_inited):
    app = build_app()
    c = TestClient(app)
    r = c.get("/metrics")
    assert r.status_code == 200
    assert "text/plain" in r.headers["content-type"]

def test_metrics_includes_gateway_series(db_inited):
    from fastapi.testclient import TestClient
    from ai_gateway.main import build_app
    c = TestClient(build_app())
    r = c.get("/metrics")
    text = r.text
    assert "gateway_requests_total" in text
    assert "gateway_upstream_latency_seconds" in text

def test_readyz_db_error_returns_well_formed_json(monkeypatch):
    """When the DB is unreachable /readyz must return 503 with valid JSON
    that does NOT leak DB hostnames, ports, or driver internals."""
    from ai_gateway.db import session as db_sess
    db_sess.init("postgresql+asyncpg://leaky-host:1/nope-db")
    monkeypatch.setenv("GATEWAY_DB_URL", "postgresql+asyncpg://leaky-host:1/nope-db")
    app = build_app()
    with TestClient(app) as c:
        r = c.get("/readyz")
    assert r.status_code == 503
    data = json.loads(r.text)
    assert data["status"] == "db_error"
    assert "error" in data
    # Generic message — must not surface the connection string or driver detail.
    leaky_substrings = ["leaky-host", "nope-db", "asyncpg", "psycopg", "Connection refused"]
    body = r.text.lower()
    for s in leaky_substrings:
        assert s.lower() not in body, f"/readyz response leaked {s!r}"
