# src/ai_gateway/upstream/request_builder.py
import json as _json
from dataclasses import dataclass, field
from copy import deepcopy
from urllib.parse import urlencode, urlparse
from ai_gateway.db import ModelDeployment

# Headers we forward upstream verbatim from the client.  Anything not on
# this allowlist is dropped — auth headers we replace, hop-by-hop headers
# (RFC 7230 sec. 6.1) would break the upstream connection, and gateway-host
# metadata (`X-Forwarded-*`, `Cookie`, `User-Agent`) leaks information about
# our network to the upstream vendor.
#
# The auth headers required by each upstream (`api-key`, `Authorization`,
# `x-api-key`, `anthropic-version`) are injected by `_auth_headers()` and
# overwrite any client-supplied value via the explicit-update at the end of
# `_merged_headers()`.  `content-type` is forwarded so OpenAI/Anthropic know
# how to parse the body.  `accept` is forwarded so SSE negotiation works.
#
# `accept-encoding` is intentionally NOT on this list: the streaming path
# uses `aiter_raw()` which sees raw bytes (so a gzip'd SSE response would
# feed gibberish to the parser), and the downstream Response only copies
# `content-type` (so a compressed body would arrive labeled as plain
# text/event-stream).  We force `Accept-Encoding: identity` upstream below
# to prevent both.
_FORWARDED_HEADERS = {
    "content-type",
    "accept",
    "anthropic-version",
    "anthropic-beta",
    "openai-beta",
    "openai-organization",
}

@dataclass
class UpstreamRequest:
    url: str
    headers: dict[str, str]
    # Exactly one of json_body or raw_body is non-None.
    json_body: dict | None = field(default=None)
    raw_body: bytes | None = field(default=None)

def _merged_headers(incoming: dict[str, str], extra: dict[str, str]) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in incoming.items():
        if k.lower() in _FORWARDED_HEADERS:
            out[k] = v
    out.update(extra)
    return out


def _auth_headers(
    *, endpoint_style: str, provider: str, key: str, incoming_headers: dict[str, str],
) -> dict[str, str]:
    if endpoint_style == "azure_foundry":
        if provider == "openai":
            return {"api-key": key}
        return {
            "x-api-key": key,
            "anthropic-version": incoming_headers.get("anthropic-version", "2023-06-01"),
        }
    if endpoint_style == "openai_direct":
        return {"Authorization": f"Bearer {key}"}
    if endpoint_style == "anthropic_direct":
        return {
            "x-api-key": key,
            "anthropic-version": incoming_headers.get("anthropic-version", "2023-06-01"),
        }
    raise ValueError(f"unsupported endpoint_style: {endpoint_style!r}")


def _compose_url(deployment: ModelDeployment, path_tail: str) -> str:
    base = deployment.base_url.rstrip("/")
    if deployment.endpoint_style == "azure_foundry":
        return base + path_tail + "?" + urlencode({"api-version": deployment.api_version})
    return base + path_tail


def validate_deployment(
    deployment: ModelDeployment, upstream_keys: dict[str, str],
) -> None:
    """Run all deterministic compatibility checks on a deployment row.

    Raises ``KeyError`` if the row's ``key_ref`` is not loaded.  Raises
    ``ValueError`` for provider/style mismatches or missing api_version on
    azure_foundry rows.

    Called from ``build_upstream_request`` at request time, and from
    ``/readyz`` as a preflight so misconfigured rows show up before a
    client request hits them.
    """
    if deployment.key_ref not in upstream_keys:
        raise KeyError(f"upstream key ref {deployment.key_ref!r} not loaded")
    # An empty value would produce a blank-credential request upstream;
    # `load_upstream_keys` skips empty lines, but defend against any
    # other path that might inject a `""` here.
    if not upstream_keys[deployment.key_ref]:
        raise KeyError(f"upstream key ref {deployment.key_ref!r} is empty")

    style = deployment.endpoint_style
    # Reject provider/style mismatches that would never produce a working request.
    if style == "openai_direct" and deployment.provider != "openai":
        raise ValueError("openai_direct endpoint_style requires provider=openai")
    if style == "anthropic_direct" and deployment.provider != "anthropic":
        raise ValueError("anthropic_direct endpoint_style requires provider=anthropic")
    # `azure_foundry` URL composition is `?api-version=...`; without
    # api_version it produces literal `?api-version=None`.  The DB CHECK
    # constraint blocks new rows like this, but guard at runtime too.
    if style == "azure_foundry" and not deployment.api_version:
        raise ValueError("azure_foundry deployment requires api_version")
    # base_url must be an http(s) URL with a host AND a clean path
    # prefix — `_compose_url` concatenates it with `path_tail` directly,
    # so a query string or fragment in base_url would consume the path
    # (`https://x.com/v1?a=1` + `/chat/completions` →
    # `https://x.com/v1?a=1/chat/completions`).  The DB CHECK rejects
    # `?`/`#`/whitespace at INSERT time; this catches the parse-level
    # cases the regex permits (scheme-only, missing netloc).
    parsed = urlparse(deployment.base_url or "")
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(
            f"deployment.base_url is not a valid http(s) URL: {deployment.base_url!r}"
        )
    if parsed.query or parsed.fragment:
        raise ValueError(
            "deployment.base_url must not contain a query string or fragment: "
            f"{deployment.base_url!r}"
        )


def build_upstream_request(
    *,
    deployment: ModelDeployment,
    body: dict,
    path_tail: str,
    incoming_headers: dict[str, str],
    upstream_keys: dict[str, str],
    raw_body: bytes | None = None,
) -> "UpstreamRequest":
    validate_deployment(deployment, upstream_keys)
    style = deployment.endpoint_style

    key = upstream_keys[deployment.key_ref]
    extra_headers = _auth_headers(
        endpoint_style=style, provider=deployment.provider,
        key=key, incoming_headers=incoming_headers,
    )
    # Force uncompressed responses upstream.  See the comment on
    # _FORWARDED_HEADERS — compressed SSE breaks both the parser (which
    # sees gzip bytes via aiter_raw) and the downstream Response (which
    # copies content-type but not content-encoding).
    extra_headers["Accept-Encoding"] = "identity"
    headers = _merged_headers(incoming_headers, extra_headers)

    if deployment.provider == "openai":
        if body.get("stream") is True:
            # Must inject stream_options.include_usage — serialize via json_body
            body_copy = deepcopy(body)
            so = body_copy.get("stream_options")
            so = dict(so) if isinstance(so, dict) else {}
            so["include_usage"] = True
            body_copy["stream_options"] = so
            json_body = body_copy
            effective_raw_body = None
        else:
            json_body = None
            effective_raw_body = raw_body if raw_body is not None else _json.dumps(body).encode()
    elif deployment.provider == "anthropic":
        json_body = None
        effective_raw_body = raw_body if raw_body is not None else _json.dumps(body).encode()
    else:
        raise ValueError(f"unsupported provider: {deployment.provider}")

    return UpstreamRequest(
        url=_compose_url(deployment, path_tail),
        headers=headers,
        json_body=json_body,
        raw_body=effective_raw_body,
    )
