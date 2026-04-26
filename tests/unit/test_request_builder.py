# tests/unit/test_request_builder.py
from ai_gateway.upstream.request_builder import build_upstream_request
from ai_gateway.db import ModelDeployment

def _dep(provider="anthropic", endpoint_style="azure_foundry", base_url=None, api_version="2024-05-01"):
    if base_url is None:
        base_url = "https://foundry.example/anthropic/deployments/m"
    return ModelDeployment(
        canonical="m", provider=provider,
        endpoint_style=endpoint_style,
        base_url=base_url,
        api_version=api_version,
        key_ref="K_EAST", active=True,
    )

KEYS = {"K_EAST": "secret-value"}

def test_anthropic_headers_and_url():
    raw = b'{"model": "m", "max_tokens": 10}'
    req = build_upstream_request(
        deployment=_dep("anthropic"),
        body={"model": "m", "max_tokens": 10},
        path_tail="/v1/messages",
        incoming_headers={"authorization": "Bearer glk_x", "content-type": "application/json"},
        upstream_keys=KEYS,
        raw_body=raw,
    )
    assert req.url == "https://foundry.example/anthropic/deployments/m/v1/messages?api-version=2024-05-01"
    assert "authorization" not in {k.lower() for k in req.headers}
    assert req.headers.get("x-api-key") == "secret-value"
    assert req.headers.get("anthropic-version")  # passed through from defaults
    # Anthropic: passthrough path — raw_body is forwarded verbatim, json_body is None
    assert req.raw_body == raw
    assert req.json_body is None

def test_openai_injects_stream_options_when_streaming():
    req = build_upstream_request(
        deployment=_dep("openai"),
        body={"model": "m", "stream": True, "messages": []},
        path_tail="/chat/completions",
        incoming_headers={"authorization": "Bearer x"},
        upstream_keys=KEYS,
    )
    assert req.json_body["stream_options"] == {"include_usage": True}

def test_openai_overwrites_false_include_usage():
    req = build_upstream_request(
        deployment=_dep("openai"),
        body={"model": "m", "stream": True, "stream_options": {"include_usage": False}},
        path_tail="/chat/completions",
        incoming_headers={},
        upstream_keys=KEYS,
    )
    assert req.json_body["stream_options"]["include_usage"] is True

def test_openai_does_not_inject_when_not_streaming():
    raw = b'{"model": "m", "stream": false}'
    req = build_upstream_request(
        deployment=_dep("openai"),
        body={"model": "m", "stream": False},
        path_tail="/chat/completions",
        incoming_headers={},
        upstream_keys=KEYS,
        raw_body=raw,
    )
    # Non-streaming OpenAI: passthrough — raw_body forwarded, json_body is None
    assert req.raw_body == raw
    assert req.json_body is None

def test_missing_key_raises():
    import pytest
    with pytest.raises(KeyError):
        build_upstream_request(
            deployment=_dep(),
            body={"model": "m"},
            path_tail="/v1/messages",
            incoming_headers={},
            upstream_keys={},
        )


def test_empty_key_value_raises():
    """Defense-in-depth: load_upstream_keys drops empty values, but the
    runtime path also rejects them so a stale dict can't slip through."""
    import pytest
    with pytest.raises(KeyError, match="empty"):
        build_upstream_request(
            deployment=_dep(),
            body={"model": "m"},
            path_tail="/v1/messages",
            incoming_headers={},
            upstream_keys={"K_EAST": ""},
        )

# C2: extra stream_options keys must be preserved; include_usage forced True
def test_openai_preserves_other_stream_options_keys():
    req = build_upstream_request(
        deployment=_dep("openai"),
        body={
            "model": "m",
            "stream": True,
            "stream_options": {"include_usage": False, "other_key": "x"},
        },
        path_tail="/chat/completions",
        incoming_headers={},
        upstream_keys=KEYS,
    )
    assert req.json_body["stream_options"] == {"include_usage": True, "other_key": "x"}

# I7: raw passthrough for non-injection cases
def test_anthropic_raw_body_passthrough():
    """For anthropic, raw_body is forwarded verbatim and json_body is None."""
    raw = b'{"model":"m","max_tokens":5,"messages":[]}'
    req = build_upstream_request(
        deployment=_dep("anthropic"),
        body={"model": "m", "max_tokens": 5, "messages": []},
        path_tail="/v1/messages",
        incoming_headers={},
        upstream_keys=KEYS,
        raw_body=raw,
    )
    assert req.raw_body is raw  # exact same bytes object
    assert req.json_body is None

def test_openai_streaming_uses_json_body_not_raw():
    """OpenAI+streaming must set json_body (with stream_options merged) and raw_body=None."""
    raw = b'{"model":"m","stream":true,"messages":[]}'
    req = build_upstream_request(
        deployment=_dep("openai"),
        body={"model": "m", "stream": True, "messages": []},
        path_tail="/chat/completions",
        incoming_headers={},
        upstream_keys=KEYS,
        raw_body=raw,
    )
    assert req.json_body is not None
    assert req.json_body["stream_options"] == {"include_usage": True}
    assert req.raw_body is None

# ---------------------------------------------------------------------------
# endpoint_style: openai_direct
# ---------------------------------------------------------------------------

def test_openai_direct_url_and_auth():
    raw = b'{"model": "gpt-4o", "messages": []}'
    dep = _dep(
        provider="openai", endpoint_style="openai_direct",
        base_url="https://api.openai.com/v1", api_version=None,
    )
    req = build_upstream_request(
        deployment=dep,
        body={"model": "gpt-4o", "messages": []},
        path_tail="/chat/completions",
        incoming_headers={"content-type": "application/json"},
        upstream_keys=KEYS,
        raw_body=raw,
    )
    # No api-version query param; URL is base_url + path_tail unchanged.
    assert req.url == "https://api.openai.com/v1/chat/completions"
    assert req.headers.get("Authorization") == "Bearer secret-value"
    # Azure-style header must NOT be set on direct
    assert "api-key" not in req.headers
    assert req.raw_body == raw
    assert req.json_body is None

def test_openai_direct_streaming_still_injects_stream_options():
    """Wire-format quirks (stream_options) are independent of endpoint_style."""
    dep = _dep(
        provider="openai", endpoint_style="openai_direct",
        base_url="https://api.openai.com/v1", api_version=None,
    )
    req = build_upstream_request(
        deployment=dep,
        body={"model": "gpt-4o", "stream": True, "messages": []},
        path_tail="/chat/completions",
        incoming_headers={},
        upstream_keys=KEYS,
    )
    assert req.json_body["stream_options"] == {"include_usage": True}

# ---------------------------------------------------------------------------
# endpoint_style: anthropic_direct
# ---------------------------------------------------------------------------

def test_anthropic_direct_url_and_auth():
    raw = b'{"model": "claude-sonnet-4-5", "messages": [], "max_tokens": 10}'
    dep = _dep(
        provider="anthropic", endpoint_style="anthropic_direct",
        base_url="https://api.anthropic.com", api_version=None,
    )
    req = build_upstream_request(
        deployment=dep,
        body={"model": "claude-sonnet-4-5", "messages": [], "max_tokens": 10},
        path_tail="/v1/messages",
        incoming_headers={},
        upstream_keys=KEYS,
        raw_body=raw,
    )
    assert req.url == "https://api.anthropic.com/v1/messages"
    assert req.headers.get("x-api-key") == "secret-value"
    assert req.headers.get("anthropic-version") == "2023-06-01"
    assert "Authorization" not in req.headers
    assert req.raw_body == raw
    assert req.json_body is None

def test_anthropic_direct_passes_through_client_anthropic_version():
    dep = _dep(
        provider="anthropic", endpoint_style="anthropic_direct",
        base_url="https://api.anthropic.com", api_version=None,
    )
    req = build_upstream_request(
        deployment=dep,
        body={"model": "m", "max_tokens": 1},
        path_tail="/v1/messages",
        incoming_headers={"anthropic-version": "2024-10-22"},
        upstream_keys=KEYS,
    )
    assert req.headers["anthropic-version"] == "2024-10-22"

# ---------------------------------------------------------------------------
# endpoint_style validation
# ---------------------------------------------------------------------------

def test_provider_style_mismatch_raises():
    import pytest
    dep = _dep(
        provider="openai", endpoint_style="anthropic_direct",
        base_url="https://api.anthropic.com", api_version=None,
    )
    with pytest.raises(ValueError, match="anthropic_direct"):
        build_upstream_request(
            deployment=dep, body={"model": "m"},
            path_tail="/v1/messages",
            incoming_headers={}, upstream_keys=KEYS,
        )

def test_unknown_endpoint_style_raises():
    import pytest
    dep = _dep(endpoint_style="someday_bedrock")
    with pytest.raises(ValueError, match="endpoint_style"):
        build_upstream_request(
            deployment=dep, body={"model": "m"},
            path_tail="/v1/messages",
            incoming_headers={}, upstream_keys=KEYS,
        )

def test_azure_foundry_without_api_version_raises():
    """The DB CHECK constraint should keep this from happening, but
    request_builder rejects the case at runtime as defense-in-depth."""
    import pytest
    dep = _dep(endpoint_style="azure_foundry", api_version=None)
    with pytest.raises(ValueError, match="api_version"):
        build_upstream_request(
            deployment=dep, body={"model": "m"},
            path_tail="/v1/messages",
            incoming_headers={}, upstream_keys=KEYS,
        )


# ---------------------------------------------------------------------------
# Issue 2: base_url must be a parseable http(s) URL with a host.
# ---------------------------------------------------------------------------

import pytest

@pytest.mark.parametrize("bad", [
    "",                                  # empty
    "   ",                               # whitespace only
    "not a url",                         # no scheme
    "ftp://x.com",                       # wrong scheme
    "http://",                           # scheme but no host
    "https:///path",                     # empty host
    "https://x.com/v1?a=1",              # query string would clobber path tail
    "https://x.com/v1#frag",             # fragment likewise
    "https://x.com/v1?a=1#frag",         # both
])
def test_invalid_base_url_raises(bad):
    dep = _dep(base_url=bad)
    with pytest.raises(ValueError, match="base_url"):
        build_upstream_request(
            deployment=dep, body={"model": "m"},
            path_tail="/v1/messages",
            incoming_headers={}, upstream_keys=KEYS,
        )


@pytest.mark.parametrize("good", [
    "http://localhost",
    "https://api.openai.com/v1",
    "https://foundry.example.com/openai/deployments/m",
    "https://x.y.z:8443/path",
])
def test_valid_base_url_accepted(good):
    dep = _dep(base_url=good)
    # Should not raise
    build_upstream_request(
        deployment=dep, body={"model": "m"},
        path_tail="/v1/messages",
        incoming_headers={}, upstream_keys=KEYS,
    )

# ---------------------------------------------------------------------------
# Issue 3: compressed SSE protection.  `Accept-Encoding` from the client
# must be dropped, and the upstream request must always carry
# `Accept-Encoding: identity` to prevent gzip'd SSE that would break the
# tee parser (aiter_raw sees raw bytes) and arrive downstream mislabeled
# as plain text/event-stream.
# ---------------------------------------------------------------------------

def test_client_accept_encoding_is_overridden_with_identity():
    req = build_upstream_request(
        deployment=_dep("anthropic"),
        body={"model": "m", "max_tokens": 1},
        path_tail="/v1/messages",
        incoming_headers={"Accept-Encoding": "gzip, br"},  # client requested compression
        upstream_keys=KEYS,
    )
    # Find whatever case the header ended up in.
    enc = next((v for k, v in req.headers.items() if k.lower() == "accept-encoding"), None)
    assert enc == "identity", f"upstream Accept-Encoding must be identity, got {enc!r}"

def test_accept_encoding_set_even_when_client_omits_it():
    req = build_upstream_request(
        deployment=_dep("anthropic"),
        body={"model": "m", "max_tokens": 1},
        path_tail="/v1/messages",
        incoming_headers={},
        upstream_keys=KEYS,
    )
    enc = next((v for k, v in req.headers.items() if k.lower() == "accept-encoding"), None)
    assert enc == "identity"


# ---------------------------------------------------------------------------
# Header allowlist
# ---------------------------------------------------------------------------

def test_only_allowlisted_headers_forwarded():
    """Hop-by-hop and gateway-host headers must not reach upstream."""
    req = build_upstream_request(
        deployment=_dep("anthropic"),
        body={"model": "m", "max_tokens": 1},
        path_tail="/v1/messages",
        incoming_headers={
            # allowlisted — must pass
            "content-type": "application/json",
            "accept": "text/event-stream",
            "anthropic-beta": "prompt-caching-2024-07-31",
            # accept-encoding is dropped from the client and replaced with
            # `identity` upstream (covered by the dedicated tests above).
            "accept-encoding": "gzip",
            # hop-by-hop / never-forward — must be dropped
            "Connection": "keep-alive",
            "Keep-Alive": "timeout=5",
            "Transfer-Encoding": "chunked",
            "Upgrade": "websocket",
            "Proxy-Authorization": "Basic xxx",
            # gateway-host metadata — must be dropped (privacy)
            "X-Forwarded-For": "10.0.0.1",
            "X-Forwarded-Proto": "https",
            "Forwarded": "for=10.0.0.1",
            "X-Real-IP": "10.0.0.1",
            "Cookie": "sid=abc123",
            "User-Agent": "openai-python/1.30.0",
            # gateway-internal — must be dropped
            "X-Lab-Session": "lab-42",
        },
        upstream_keys=KEYS,
    )
    forwarded = {k.lower() for k in req.headers}
    # passes
    assert "content-type" in forwarded
    assert "accept" in forwarded
    assert "anthropic-beta" in forwarded
    # auth-injected
    assert "x-api-key" in forwarded
    assert "anthropic-version" in forwarded
    # accept-encoding is now overridden to `identity`, never the client's value
    enc = next((v for k, v in req.headers.items() if k.lower() == "accept-encoding"), None)
    assert enc == "identity"
    # dropped
    for h in ("connection", "keep-alive", "transfer-encoding", "upgrade",
              "proxy-authorization", "x-forwarded-for", "x-forwarded-proto",
              "forwarded", "x-real-ip", "cookie", "user-agent", "x-lab-session"):
        assert h not in forwarded, f"{h} must not be forwarded upstream"
