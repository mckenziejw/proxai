# tests/unit/test_request_builder.py
from ai_gateway.upstream.request_builder import build_upstream_request
from ai_gateway.db import ModelDeployment

def _dep(provider="anthropic"):
    return ModelDeployment(
        canonical="m", provider=provider,
        endpoint_style="azure_foundry",
        base_url="https://foundry.example/anthropic/deployments/m",
        api_version="2024-05-01",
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
