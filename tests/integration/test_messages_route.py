# tests/integration/test_messages_route.py
import pytest
import httpx
from pathlib import Path
from fastapi.testclient import TestClient
from ai_gateway.main import build_app
from tests.integration._helpers import make_token, make_deployment

FIX = Path(__file__).parent.parent / "fixtures" / "sse"

@pytest.fixture
def app(monkeypatch, db_inited):
    monkeypatch.setenv("GATEWAY_DB_URL",
        "postgresql+asyncpg://gateway:gateway@localhost/gateway_test")
    app = build_app()
    app.state.upstream_keys = {"K_TEST": "secret"}
    return app

@pytest.mark.asyncio
async def test_streaming_happy_path(app, session, mock_upstream):
    raw, _ = await make_token(session)
    await make_deployment(session, canonical="claude-3", provider="anthropic")
    body = FIX.joinpath("anthropic_basic.bin").read_bytes()
    mock_upstream.post(url__startswith="https://foundry.test").mock(
        return_value=httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})
    )

    with TestClient(app) as c:
        r = c.post("/v1/messages",
                   headers={"authorization": f"Bearer {raw}"},
                   json={"model": "claude-3", "stream": True, "max_tokens": 10, "messages": []})
        assert r.status_code == 200
        assert r.content == body

    # Verify a usage row was written with correct values
    from sqlalchemy import select
    from ai_gateway.db import UsageEvent
    rows = (await session.execute(select(UsageEvent))).scalars().all()
    assert len(rows) == 1
    row = rows[0]
    assert row.status == 200
    assert row.stream is True
    assert row.input_tokens == 12
    assert row.output_tokens == 6

@pytest.mark.asyncio
async def test_401_no_auth(app, session):
    from sqlalchemy import select
    from ai_gateway.db import UsageEvent
    from ai_gateway.metering.writer import wait_pending

    with TestClient(app) as c:
        r = c.post("/v1/messages", json={"model": "m"})
    assert r.status_code == 401
    # Issue 4: auth failures must be metered (matches the README contract
    # that every request reaching the handler writes one row).
    await wait_pending()
    rows = (await session.execute(select(UsageEvent))).scalars().all()
    assert len(rows) == 1
    assert rows[0].status == 401
    assert rows[0].token_id is None  # no authenticated principal
    assert rows[0].subject is None
    assert rows[0].error_code == "auth_failed"

@pytest.mark.asyncio
async def test_401_unknown_token(app, session):
    from sqlalchemy import select
    from ai_gateway.db import UsageEvent
    from ai_gateway.metering.writer import wait_pending

    with TestClient(app) as c:
        r = c.post("/v1/messages", headers={"authorization": "Bearer glk_unknown"},
                   json={"model": "m"})
    assert r.status_code == 401
    await wait_pending()
    rows = (await session.execute(select(UsageEvent))).scalars().all()
    assert len(rows) == 1
    assert rows[0].error_code == "auth_failed"

@pytest.mark.asyncio
async def test_403_allowlist(app, session, mock_upstream):
    raw, _ = await make_token(session, allowlist=["other-model"])
    await make_deployment(session, canonical="claude-3", provider="anthropic")
    with TestClient(app) as c:
        r = c.post("/v1/messages", headers={"authorization": f"Bearer {raw}"},
                   json={"model": "claude-3"})
    assert r.status_code == 403

@pytest.mark.asyncio
async def test_400_provider_mismatch(app, session, mock_upstream):
    raw, _ = await make_token(session)
    await make_deployment(session, canonical="gpt-x", provider="openai")
    with TestClient(app) as c:
        r = c.post("/v1/messages", headers={"authorization": f"Bearer {raw}"},
                   json={"model": "gpt-x"})
    assert r.status_code == 400

# ---------------------------------------------------------------------------
# Issue 1: non-object JSON bodies must produce 400, not 500.
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_400_when_body_is_json_array(app, session):
    raw, _ = await make_token(session)
    await make_deployment(session, canonical="claude-3", provider="anthropic")
    with TestClient(app) as c:
        # `json=[]` sends a JSON array as the request body.
        r = c.post("/v1/messages",
                   headers={"authorization": f"Bearer {raw}"},
                   json=[])
    assert r.status_code == 400
    assert "object" in r.json()["error"]["message"].lower()

@pytest.mark.asyncio
async def test_upstream_response_headers_are_forwarded(app, session, mock_upstream):
    """Operationally meaningful upstream headers (Retry-After,
    x-ratelimit-*, request-id, vendor-specific signals) must reach the
    client.  Hop-by-hop and not-on-allowlist headers must not."""
    raw, _ = await make_token(session)
    await make_deployment(session, canonical="claude-3", provider="anthropic")
    mock_upstream.post(url__startswith="https://foundry.test").mock(
        return_value=httpx.Response(
            200,
            json={"usage": {"input_tokens": 1, "output_tokens": 1}},
            headers={
                # Allowlisted — must pass
                "Retry-After": "30",
                "X-Request-ID": "req_abc123",
                "X-RateLimit-Remaining": "999",
                "anthropic-ratelimit-tokens-remaining": "1000",
                "openai-organization": "org-test",
                # Not on allowlist — must be dropped
                "Set-Cookie": "tracking=xyz",
                "X-Internal-Trace-Id": "should-not-leak",
            },
        ))
    with TestClient(app) as c:
        r = c.post("/v1/messages",
                   headers={"authorization": f"Bearer {raw}"},
                   json={"model": "claude-3", "stream": False, "messages": []})
    assert r.status_code == 200
    assert r.headers.get("Retry-After") == "30"
    assert r.headers.get("X-Request-ID") == "req_abc123"
    assert r.headers.get("X-RateLimit-Remaining") == "999"
    assert r.headers.get("anthropic-ratelimit-tokens-remaining") == "1000"
    assert r.headers.get("openai-organization") == "org-test"
    assert "Set-Cookie" not in r.headers
    assert "X-Internal-Trace-Id" not in r.headers


@pytest.mark.asyncio
async def test_413_when_body_exceeds_limit(app, session):
    """A request with body larger than max_request_bytes must be rejected
    with 413 before being buffered.  The handler also writes a usage row
    tagged `payload_too_large`."""
    from sqlalchemy import select
    from ai_gateway.db import UsageEvent
    from ai_gateway.metering.writer import wait_pending

    raw, _ = await make_token(session)
    await make_deployment(session, canonical="claude-3", provider="anthropic")
    # Shrink the limit on the live app so the test can use a small payload.
    app.state.settings.max_request_bytes = 1024
    big_body = b'{"model":"claude-3","junk":"' + (b"x" * 2048) + b'"}'
    with TestClient(app) as c:
        r = c.post(
            "/v1/messages",
            headers={
                "authorization": f"Bearer {raw}",
                "content-type": "application/json",
            },
            content=big_body,
        )
    assert r.status_code == 413
    await wait_pending()
    rows = (await session.execute(select(UsageEvent))).scalars().all()
    assert len(rows) == 1
    assert rows[0].status == 413
    assert rows[0].error_code == "payload_too_large"


@pytest.mark.asyncio
async def test_413_when_content_length_declares_too_much(app, session):
    """If the client honestly declares a Content-Length larger than the
    cap, reject before reading a single byte."""
    raw, _ = await make_token(session)
    await make_deployment(session, canonical="claude-3", provider="anthropic")
    app.state.settings.max_request_bytes = 1024
    # TestClient computes Content-Length from `content`; set the body to
    # 2 KiB to exceed the 1 KiB cap.
    with TestClient(app) as c:
        r = c.post(
            "/v1/messages",
            headers={
                "authorization": f"Bearer {raw}",
                "content-type": "application/json",
            },
            content=b"x" * 2048,
        )
    assert r.status_code == 413


@pytest.mark.asyncio
async def test_400_when_body_is_invalid_utf8(app, session):
    """Non-UTF-8 bytes sent as application/json must produce 400, not 500.
    `json.loads` raises UnicodeDecodeError before JSONDecodeError on
    invalid UTF-8; only the latter was being caught."""
    raw, _ = await make_token(session)
    await make_deployment(session, canonical="claude-3", provider="anthropic")
    with TestClient(app) as c:
        r = c.post(
            "/v1/messages",
            headers={"authorization": f"Bearer {raw}", "content-type": "application/json"},
            content=b'\xff\xfe invalid utf-8',
        )
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_400_when_body_is_json_scalar(app, session):
    raw, _ = await make_token(session)
    await make_deployment(session, canonical="claude-3", provider="anthropic")
    with TestClient(app) as c:
        r = c.post(
            "/v1/messages",
            headers={"authorization": f"Bearer {raw}", "content-type": "application/json"},
            content=b'42',  # bare number is valid JSON, but not a JSON object
        )
    assert r.status_code == 400

# ---------------------------------------------------------------------------
# Issue 2: `stream` must be a boolean.
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_400_when_stream_is_string(app, session):
    raw, _ = await make_token(session)
    await make_deployment(session, canonical="claude-3", provider="anthropic")
    with TestClient(app) as c:
        # `"stream": "true"` is truthy but not a boolean.
        r = c.post("/v1/messages",
                   headers={"authorization": f"Bearer {raw}"},
                   json={"model": "claude-3", "stream": "true"})
    assert r.status_code == 400
    assert "boolean" in r.json()["error"]["message"].lower()

@pytest.mark.asyncio
async def test_400_when_stream_is_int(app, session):
    raw, _ = await make_token(session)
    await make_deployment(session, canonical="claude-3", provider="anthropic")
    with TestClient(app) as c:
        # bool(1) is True but `1 is True` is False — without the type check
        # the handler and request_builder disagree on streaming.
        r = c.post("/v1/messages",
                   headers={"authorization": f"Bearer {raw}"},
                   json={"model": "claude-3", "stream": 1})
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_400_when_model_is_int_does_not_500(app, session):
    """{"model": 123} should produce a clean 400 ModelError, not a 500
    triggered by the metering writer's truncation calling len(int)."""
    from sqlalchemy import select
    from ai_gateway.db import UsageEvent
    from ai_gateway.metering.writer import wait_pending

    raw, _ = await make_token(session)
    with TestClient(app) as c:
        r = c.post("/v1/messages",
                   headers={"authorization": f"Bearer {raw}"},
                   json={"model": 123})
    assert r.status_code == 400
    # The fallback model in the usage row got coerced to a string.
    await wait_pending()
    rows = (await session.execute(select(UsageEvent))).scalars().all()
    assert len(rows) == 1
    assert rows[0].status == 400
    assert rows[0].model_canonical == "123"

@pytest.mark.asyncio
async def test_upstream_5xx_passes_through(app, session, mock_upstream):
    raw, _ = await make_token(session)
    await make_deployment(session, canonical="claude-3", provider="anthropic")
    mock_upstream.post(url__startswith="https://foundry.test").mock(
        return_value=httpx.Response(503, content=b'{"error":"unavailable"}',
                                    headers={"content-type": "application/json"}))
    with TestClient(app) as c:
        r = c.post("/v1/messages", headers={"authorization": f"Bearer {raw}"},
                   json={"model": "claude-3", "stream": False, "messages": []})
    assert r.status_code == 503
    assert r.content == b'{"error":"unavailable"}'

@pytest.mark.asyncio
async def test_rate_limit(app, session, mock_upstream):
    raw, _ = await make_token(session, rpm=1, conc=1)
    await make_deployment(session, canonical="claude-3", provider="anthropic")
    mock_upstream.post(url__startswith="https://foundry.test").mock(
        return_value=httpx.Response(200, json={"usage": {"input_tokens": 1, "output_tokens": 1}}))
    with TestClient(app) as c:
        r1 = c.post("/v1/messages", headers={"authorization": f"Bearer {raw}"},
                    json={"model": "claude-3"})
        r2 = c.post("/v1/messages", headers={"authorization": f"Bearer {raw}"},
                    json={"model": "claude-3"})
    assert r1.status_code == 200
    assert r2.status_code == 429
    assert "Retry-After" in r2.headers

# ---------------------------------------------------------------------------
# C1: concurrency slot must be held for the entire stream lifetime
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_concurrency_slot_held_during_streaming(app, session):
    """While a streaming response is being consumed, a second request from the
    same token (concurrency_limit=1) must be rejected with 429.

    This is a unit-level test of the Limiter: we directly call acquire() to
    hold the slot, verify a second acquire() raises ConcurrencyError (the same
    error the handler would surface as 429), then release and confirm the slot
    is free.  A full integration wiring test would require a slow-streaming
    upstream mock that is hard to synchronize across TestClient threads without
    flakiness, so we validate the mechanism here and trust the handler wiring
    (visible in _handler.py) to use acquire/release correctly.
    """
    from ai_gateway.limits.gate import Limiter
    from ai_gateway.errors import ConcurrencyError

    _, token_row = await make_token(session, rpm=100, conc=1)

    lim = Limiter()
    await lim.acquire(token_row)   # simulates streaming req-1 holding the slot

    # req-2: slot is full — must raise ConcurrencyError (→ 429 in handler)
    with pytest.raises(ConcurrencyError):
        await lim.acquire(token_row)

    # Release (simulates stream end for req-1)
    await lim.release(token_row)

    # req-3: slot is now free — must succeed
    await lim.acquire(token_row)
    await lim.release(token_row)

# ---------------------------------------------------------------------------
# C3: missing upstream key → 500 with "misconfigured_key" error_code + usage row
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_missing_upstream_key_returns_500_with_usage_row(app, session, mock_upstream):
    """A deployment whose key_ref is absent from app.state.upstream_keys
    must return 500 with error code "misconfigured_key" and write a usage row.
    """
    from sqlalchemy import select
    from ai_gateway.db import UsageEvent

    raw, _ = await make_token(session)
    # Deployment uses key ref "K_TEST" but we will remove it from upstream_keys
    await make_deployment(session, canonical="claude-3", provider="anthropic")
    # Remove the key so the gateway has no way to authenticate with upstream
    app.state.upstream_keys = {}  # K_TEST is gone

    with TestClient(app) as c:
        r = c.post(
            "/v1/messages",
            headers={"authorization": f"Bearer {raw}"},
            json={"model": "claude-3", "messages": []},
        )

    assert r.status_code == 500
    body_obj = r.json()
    assert body_obj["error"]["type"] == "ConfigurationError"

    # A usage row must have been written with error_code="misconfigured_key"
    rows = (await session.execute(select(UsageEvent))).scalars().all()
    assert len(rows) == 1
    assert rows[0].error_code == "misconfigured_key"
    assert rows[0].status == 500

# ---------------------------------------------------------------------------
# I4: unexpected internal error → 500 + usage row with error_code="internal_error"
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_internal_error_returns_500_with_usage_row(app, session, mock_upstream):
    """An unforeseen exception in the handler must return 500 (without leaking details)
    and write a usage row with error_code='internal_error'.
    """
    from sqlalchemy import select
    from ai_gateway.db import UsageEvent

    raw, _ = await make_token(session)
    await make_deployment(session, canonical="claude-3", provider="anthropic")

    # Simulate an unexpected bug: upstream.post raises RuntimeError.
    # The upstream client is created in lifespan setup, so we have to
    # monkeypatch on the live instance after entering the TestClient
    # context manager.
    async def _boom(*args, **kwargs):
        raise RuntimeError("simulated internal bug")

    with TestClient(app) as c:
        c.app.state.upstream.post = _boom
        r = c.post(
            "/v1/messages",
            headers={"authorization": f"Bearer {raw}"},
            json={"model": "claude-3", "stream": False, "messages": []},
        )

    assert r.status_code == 500
    body_obj = r.json()
    assert body_obj["error"]["type"] == "InternalError"
    # Must not leak the exception message
    assert "simulated" not in body_obj["error"]["message"]

    rows = (await session.execute(select(UsageEvent))).scalars().all()
    assert len(rows) == 1
    assert rows[0].error_code == "internal_error"
    assert rows[0].status == 500


# ---------------------------------------------------------------------------
# Issue 5 (round 4): the runtime "deployment_misconfigured" handler path
# is exercised by the unit test test_provider_style_mismatch_raises in
# test_request_builder.py.  An end-to-end test inserting an invalid pair
# row and POSTing against it isn't reachable any more — the DB
# `ck_model_deployments_provider_style_pair` CHECK rejects the insert
# directly.  Defense-in-depth at the request_builder layer remains unit-
# tested.


# ---------------------------------------------------------------------------
# Issue 1: streaming startup failures (UpstreamError on ctx.__aenter__)
# must surface as 502/504 with a usage row, not as an unhandled 500.
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_stream_connect_error_maps_to_502_with_usage_row(app, session, mock_upstream):
    """A connect failure during stream startup must return 502, write a
    usage row with error_code='upstream_unreachable', and release the
    concurrency slot (so a follow-up request from the same token isn't
    permanently locked out)."""
    from sqlalchemy import select
    from ai_gateway.db import UsageEvent

    raw, _ = await make_token(session, conc=1)
    await make_deployment(session, canonical="claude-3", provider="anthropic")
    mock_upstream.post(url__startswith="https://foundry.test").mock(
        side_effect=httpx.ConnectError("connection refused"))

    with TestClient(app) as c:
        r = c.post(
            "/v1/messages",
            headers={"authorization": f"Bearer {raw}"},
            json={"model": "claude-3", "stream": True, "messages": []},
        )

    assert r.status_code == 502
    # Issue 8: synthesized error responses must be valid JSON, since the
    # gateway serves them with `application/json`.
    body_obj = r.json()
    assert body_obj["error"]["type"] == "UpstreamError"
    assert "transport error" in body_obj["error"]["message"].lower() or \
           "connection refused" in body_obj["error"]["message"].lower()
    rows = (await session.execute(select(UsageEvent))).scalars().all()
    assert len(rows) == 1
    assert rows[0].status == 502
    assert rows[0].stream is True
    assert rows[0].error_code == "upstream_unreachable"

    # Slot must have been released — second request with conc=1 must succeed
    # (not hang or 429).  Use a non-streaming follow-up so we don't depend on
    # the streaming path again.
    mock_upstream.post(url__startswith="https://foundry.test").mock(
        return_value=httpx.Response(200, json={"usage": {"input_tokens": 1, "output_tokens": 1}}))
    with TestClient(app) as c:
        r2 = c.post(
            "/v1/messages",
            headers={"authorization": f"Bearer {raw}"},
            json={"model": "claude-3", "stream": False, "messages": []},
        )
    assert r2.status_code == 200


# ---------------------------------------------------------------------------
# Issue 7: broader httpx exception coverage.  Previously only ConnectError
# and TimeoutException were caught; ReadError / RemoteProtocolError /
# WriteError leaked through as 500 internal_error.
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_streaming_error_body_read_failure_keeps_upstream_classification(
    app, session, mock_upstream,
):
    """If the upstream returns 5xx and then the connection drops while
    we're reading the error body, the response must still surface as
    the upstream's status (not an internal_error 500).  Mock the
    streaming upstream to deliver headers + status_code=503, then make
    the body read fail."""
    from sqlalchemy import select
    from ai_gateway.db import UsageEvent

    raw, _ = await make_token(session)
    await make_deployment(session, canonical="claude-3", provider="anthropic")

    # respx returns the response immediately on stream(); we need to
    # arrange the body read to fail.  An empty stream that errors mid-
    # read is hard to express; the simpler approach is to use a custom
    # `side_effect` callable that returns a Response whose `.aread()`
    # raises.  httpx.MockTransport can construct that, but respx's
    # API gives us a cleaner path: use a Response whose stream raises.
    class _FlakyByteStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            raise httpx.ReadError("connection reset mid body")
            yield b""  # unreachable, satisfies generator protocol

        async def aclose(self):
            pass

    response = httpx.Response(
        503,
        headers={"content-type": "application/json"},
        stream=_FlakyByteStream(),
    )
    mock_upstream.post(url__startswith="https://foundry.test").mock(return_value=response)

    with TestClient(app) as c:
        r = c.post(
            "/v1/messages",
            headers={"authorization": f"Bearer {raw}"},
            json={"model": "claude-3", "stream": True, "messages": []},
        )

    # Must be 503 (the upstream's status), not 500 internal_error.
    assert r.status_code == 503
    body_obj = r.json()
    assert body_obj["error"]["type"] == "UpstreamError"
    assert "body unavailable" in body_obj["error"]["message"]

    rows = (await session.execute(select(UsageEvent))).scalars().all()
    assert len(rows) == 1
    assert rows[0].status == 503
    assert rows[0].error_code == "upstream_5xx"


@pytest.mark.asyncio
@pytest.mark.parametrize("exc,expected_status", [
    (httpx.ReadError("connection reset"), 502),
    (httpx.RemoteProtocolError("invalid HTTP response"), 502),
    (httpx.WriteError("broken pipe"), 502),
    (httpx.PoolTimeout("pool exhausted"), 504),
    (httpx.ReadTimeout("read timed out"), 504),
])
async def test_non_streaming_maps_transport_errors_to_502_or_504(
    app, session, mock_upstream, exc, expected_status,
):
    """All httpx.TransportError subclasses must map to a gateway error
    with a JSON body, not leak as `internal_error` 500."""
    from sqlalchemy import select
    from ai_gateway.db import UsageEvent

    raw, _ = await make_token(session)
    await make_deployment(session, canonical="claude-3", provider="anthropic")
    mock_upstream.post(url__startswith="https://foundry.test").mock(side_effect=exc)

    with TestClient(app) as c:
        r = c.post(
            "/v1/messages",
            headers={"authorization": f"Bearer {raw}"},
            json={"model": "claude-3", "stream": False, "messages": []},
        )

    assert r.status_code == expected_status
    # Body is valid JSON with the gateway's standard error envelope.
    body_obj = r.json()
    assert body_obj["error"]["type"] == "UpstreamError"
    rows = (await session.execute(select(UsageEvent))).scalars().all()
    assert len(rows) == 1
    assert rows[0].error_code == "upstream_unreachable"
    assert rows[0].status == expected_status
