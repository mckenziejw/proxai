# src/ai_gateway/upstream/request_builder.py
from dataclasses import dataclass
from copy import deepcopy
from urllib.parse import urlencode
from ai_gateway.db import ModelDeployment

# Headers we never forward upstream
_STRIPPED = {"authorization", "host", "content-length"}

@dataclass
class UpstreamRequest:
    url: str
    headers: dict[str, str]
    json_body: dict

def _merged_headers(incoming: dict[str, str], extra: dict[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in incoming.items():
        if k.lower() in _STRIPPED:
            continue
        out[k] = v
    out.update(extra)
    return out

def build_upstream_request(
    *,
    deployment: ModelDeployment,
    body: dict,
    path_tail: str,
    incoming_headers: dict[str, str],
    azure_keys: dict[str, str],
) -> UpstreamRequest:
    if deployment.azure_key_ref not in azure_keys:
        raise KeyError(f"azure key ref {deployment.azure_key_ref!r} not loaded")

    key = azure_keys[deployment.azure_key_ref]
    body = deepcopy(body)

    if deployment.provider == "openai":
        headers = _merged_headers(incoming_headers, {"api-key": key})
        if body.get("stream") is True:
            so = body.get("stream_options")
            so = dict(so) if isinstance(so, dict) else {}
            so["include_usage"] = True
            body["stream_options"] = so
    elif deployment.provider == "anthropic":
        # Azure Foundry's Anthropic-native endpoint accepts x-api-key.
        headers = _merged_headers(incoming_headers, {
            "x-api-key": key,
            "anthropic-version": incoming_headers.get("anthropic-version", "2023-06-01"),
        })
    else:
        raise ValueError(f"unsupported provider: {deployment.provider}")

    url = (
        deployment.azure_base_url.rstrip("/")
        + path_tail
        + "?" + urlencode({"api-version": deployment.azure_api_version})
    )
    return UpstreamRequest(url=url, headers=headers, json_body=body)
