# tests/integration/test_chat_completions_route.py
import json
import pytest
import httpx
from pathlib import Path
from fastapi.testclient import TestClient
from ai_gateway.main import build_app
from tests.integration._helpers import make_token, make_deployment

FIX = Path(__file__).parent.parent / "fixtures" / "sse"

@pytest.fixture
def app(db_inited):
    app = build_app()
    app.state.azure_keys = {"K_TEST": "secret"}
    return app

@pytest.mark.asyncio
async def test_streaming_injects_include_usage(app, session, mock_upstream):
    raw, _ = await make_token(session)
    d = await make_deployment(session, canonical="gpt-x", provider="openai")

    captured = {}
    def record(req):
        captured["body"] = json.loads(req.content)
        return httpx.Response(200, content=FIX.joinpath("openai_basic.bin").read_bytes(),
                              headers={"content-type": "text/event-stream"})
    mock_upstream.post(url__startswith="https://foundry.test").mock(side_effect=record)

    with TestClient(app) as c:
        r = c.post("/v1/chat/completions",
                   headers={"authorization": f"Bearer {raw}"},
                   json={"model": "gpt-x", "stream": True, "messages": []})
        assert r.status_code == 200
    assert captured["body"]["stream_options"] == {"include_usage": True}

@pytest.mark.asyncio
async def test_non_streaming_records_usage(app, session, mock_upstream):
    raw, _ = await make_token(session)
    await make_deployment(session, canonical="gpt-x", provider="openai")
    mock_upstream.post(url__startswith="https://foundry.test").mock(
        return_value=httpx.Response(200, json={
            "id": "a", "choices": [],
            "usage": {"prompt_tokens": 11, "completion_tokens": 3,
                      "prompt_tokens_details": {"cached_tokens": 8}}}))
    with TestClient(app) as c:
        r = c.post("/v1/chat/completions",
                   headers={"authorization": f"Bearer {raw}"},
                   json={"model": "gpt-x", "stream": False, "messages": []})
    assert r.status_code == 200

    from sqlalchemy import select
    from ai_gateway.db import UsageEvent
    rows = (await session.execute(select(UsageEvent))).scalars().all()
    assert len(rows) == 1
    assert rows[0].input_tokens == 11
    assert rows[0].output_tokens == 3
    assert rows[0].cache_read_tokens == 8
