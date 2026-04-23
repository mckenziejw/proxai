# tests/unit/test_request_builder.py
from ai_gateway.upstream.request_builder import build_upstream_request
from ai_gateway.db import ModelDeployment

def _dep(provider="anthropic"):
    return ModelDeployment(
        canonical="m", provider=provider,
        azure_base_url="https://foundry.example/anthropic/deployments/m",
        azure_api_version="2024-05-01",
        azure_key_ref="K_EAST", active=True,
    )

KEYS = {"K_EAST": "secret-value"}

def test_anthropic_headers_and_url():
    req = build_upstream_request(
        deployment=_dep("anthropic"),
        body={"model": "m", "max_tokens": 10},
        path_tail="/v1/messages",
        incoming_headers={"authorization": "Bearer glk_x", "content-type": "application/json"},
        azure_keys=KEYS,
    )
    assert req.url == "https://foundry.example/anthropic/deployments/m/v1/messages?api-version=2024-05-01"
    assert "authorization" not in {k.lower() for k in req.headers}
    assert req.headers.get("x-api-key") == "secret-value"
    assert req.headers.get("anthropic-version")  # passed through from defaults
    assert req.json_body["model"] == "m"

def test_openai_injects_stream_options_when_streaming():
    req = build_upstream_request(
        deployment=_dep("openai"),
        body={"model": "m", "stream": True, "messages": []},
        path_tail="/chat/completions",
        incoming_headers={"authorization": "Bearer x"},
        azure_keys=KEYS,
    )
    assert req.json_body["stream_options"] == {"include_usage": True}

def test_openai_overwrites_false_include_usage():
    req = build_upstream_request(
        deployment=_dep("openai"),
        body={"model": "m", "stream": True, "stream_options": {"include_usage": False}},
        path_tail="/chat/completions",
        incoming_headers={},
        azure_keys=KEYS,
    )
    assert req.json_body["stream_options"]["include_usage"] is True

def test_openai_does_not_inject_when_not_streaming():
    req = build_upstream_request(
        deployment=_dep("openai"),
        body={"model": "m", "stream": False},
        path_tail="/chat/completions",
        incoming_headers={},
        azure_keys=KEYS,
    )
    assert "stream_options" not in req.json_body

def test_missing_key_raises():
    import pytest
    with pytest.raises(KeyError):
        build_upstream_request(
            deployment=_dep(),
            body={"model": "m"},
            path_tail="/v1/messages",
            incoming_headers={},
            azure_keys={},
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
        azure_keys=KEYS,
    )
    assert req.json_body["stream_options"] == {"include_usage": True, "other_key": "x"}
