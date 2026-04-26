import json
import logging
import time
from typing import Literal
import httpx
from fastapi import Request
from fastapi.responses import Response, StreamingResponse
from ai_gateway.auth.authenticate import authenticate
from ai_gateway.auth.resolver import resolve_model
from ai_gateway.errors import (
    ModelError, PayloadTooLargeError, RateLimitError, ConcurrencyError,
    UpstreamError, GatewayError,
)
from ai_gateway.metering.parsers import UsageParser
from ai_gateway.metering.snapshot import UsageSnapshot
from ai_gateway.metering.tee import tee_stream
from ai_gateway.metering.writer import UsageRowPayload
from ai_gateway.metrics import REQUEST_COUNT, UPSTREAM_LATENCY, UPSTREAM_TTFB, INFLIGHT, RATE_LIMIT_HITS
from ai_gateway.upstream.request_builder import build_upstream_request

log = logging.getLogger(__name__)


# Upstream response headers we forward downstream.  Allowlist instead
# of denylist for the same reasons request-header forwarding uses one:
# hop-by-hop headers (connection, transfer-encoding, content-encoding,
# content-length) and headers that FastAPI manages itself
# (content-length again) must not pass through, while operationally
# meaningful signals (rate-limit info, request IDs, retry advice) must.
_FORWARDED_RESPONSE_HEADERS = frozenset({
    "content-type",
    "retry-after",
    "request-id",
    "x-request-id",
    "cache-control",
    "date",
    # SSE-specific anti-buffering hint to nginx-style proxies.
    "x-accel-buffering",
})

# Prefix matches for vendor-specific signals: rate limits and
# attribution headers we want operators and clients to see.
_FORWARDED_RESPONSE_PREFIXES = (
    "x-ratelimit-",
    "anthropic-",
    "x-anthropic-",
    "openai-",
    "x-openai-",
)


def _select_response_headers(upstream_headers) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in upstream_headers.items():
        kl = k.lower()
        if kl in _FORWARDED_RESPONSE_HEADERS or any(
            kl.startswith(p) for p in _FORWARDED_RESPONSE_PREFIXES
        ):
            out[k] = v
    return out


async def _read_body_with_limit(request: Request, max_bytes: int) -> bytes:
    """Read the full request body, rejecting if it exceeds *max_bytes*.

    Two-step guard:

    - If `Content-Length` is present and trustworthy, reject up front
      with 413 — the client knew it was sending too much.
    - Stream the body chunk-by-chunk so we can bail the moment the
      running total exceeds the limit, without buffering the whole
      thing.  This is the part that protects against a hostile client
      sending a fake/missing Content-Length.
    """
    cl = request.headers.get("content-length")
    if cl is not None:
        try:
            if int(cl) > max_bytes:
                raise PayloadTooLargeError(
                    f"request body declared {cl} bytes, limit is {max_bytes}"
                )
        except ValueError:
            # Bogus Content-Length — fall through to streamed read with limit.
            pass
    chunks: list[bytes] = []
    total = 0
    async for chunk in request.stream():
        total += len(chunk)
        if total > max_bytes:
            raise PayloadTooLargeError(
                f"request body exceeded {max_bytes} bytes"
            )
        chunks.append(chunk)
    return b"".join(chunks)

def _error_response(e: GatewayError) -> Response:
    body = {"error": {"type": type(e).__name__, "message": str(e)}}
    if isinstance(e, UpstreamError):
        return Response(content=e.body, status_code=e.status_code, media_type="application/json")
    headers = {}
    if isinstance(e, RateLimitError):
        headers["Retry-After"] = str(e.retry_after)
    return Response(content=json.dumps(body), status_code=e.status_code,
                    media_type="application/json", headers=headers)

async def _parse_usage_from_body(body_bytes: bytes, provider: str) -> UsageSnapshot:
    try:
        obj = json.loads(body_bytes)
    except Exception:
        return UsageSnapshot()
    usage = obj.get("usage") if isinstance(obj, dict) else None
    snap = UsageSnapshot()
    if not isinstance(usage, dict):
        return snap
    if provider == "openai":
        snap.input_tokens = usage.get("prompt_tokens")
        snap.output_tokens = usage.get("completion_tokens")
        details = usage.get("prompt_tokens_details") or {}
        if isinstance(details, dict):
            snap.cache_read_tokens = details.get("cached_tokens")
    elif provider == "anthropic":
        snap.input_tokens = usage.get("input_tokens")
        snap.output_tokens = usage.get("output_tokens")
        snap.cache_read_tokens = usage.get("cache_read_input_tokens")
        snap.cache_write_tokens = usage.get("cache_creation_input_tokens")
    return snap

async def handle(
    request: Request, *, route_provider: Literal["openai", "anthropic"], path_tail: str,
) -> Response:
    started = time.monotonic()
    session_id = request.headers.get("X-Lab-Session")

    # Per-app dependencies — all owned by build_app() and stored on
    # app.state.  Reading them here (rather than via module globals)
    # means a second app in the same process can't disturb this one's
    # DB engine, upstream client, limiter, or metering pending set.
    app_state = request.app.state
    db = app_state.db
    upstream = app_state.upstream
    metering = app_state.metering
    limiter = app_state.limiter

    # Initialize all locals at the top so catch-all can reference them safely.
    token = None
    body: dict = {}
    raw_body: bytes = b""
    deployment = None
    slot_held = False

    INFLIGHT.labels(route=path_tail).inc()
    # When the streaming success path is taken, INFLIGHT is decremented by the
    # tee's on_finish callback (after the stream ends), not by this finally.
    deferred_inflight_release = False
    try:
        try:
            # Two short DB windows instead of one long one.  The body
            # read (`await request.body()`) can take arbitrarily long
            # for slow clients; pinning a pool connection through it
            # would let one slow uploader starve unrelated requests.
            try:
                # Window 1: authenticate the bearer token.  Token is
                # safe to access after the session closes because the
                # session uses expire_on_commit=False.
                async with db.session() as s:
                    token = await authenticate(request.headers.get("authorization"), session=s)

                # Body read + parse + type validation: no DB needed.
                # Streamed read with a size cap protects the worker from
                # OOM under a hostile client that streams an unbounded
                # body without an honest Content-Length.
                raw_body = await _read_body_with_limit(
                    request, app_state.settings.max_request_bytes,
                )
                try:
                    # `json.loads(bytes)` decodes UTF-8 implicitly, so
                    # invalid byte sequences raise UnicodeDecodeError —
                    # not JSONDecodeError.  Treat both as bad-input 400.
                    body = json.loads(raw_body or b"{}")
                except (json.JSONDecodeError, UnicodeDecodeError):
                    raise ModelError("request body is not valid JSON")
                if not isinstance(body, dict):
                    # OpenAI/Anthropic both require a JSON object at the top
                    # level; arrays/scalars are well-formed JSON but not
                    # valid requests.  Catch here so the rest of the
                    # handler can assume `body` is a dict.
                    raise ModelError("request body must be a JSON object")
                # `stream` must be a real boolean.  bool("false") is True,
                # bool(0) is False — accepting these silently produces
                # split-brain behavior between the handler (truthiness) and
                # the request builder (`is True` identity check), e.g.
                # OpenAI streaming without stream_options.include_usage.
                if "stream" in body and not isinstance(body["stream"], bool):
                    raise ModelError("'stream' must be a boolean")

                # Window 2: resolve the requested model + allowlist.
                async with db.session() as s:
                    deployment = await resolve_model(token, body, route_provider=route_provider, session=s)
            except GatewayError as e:
                # Record an event for every request that reaches the handler,
                # regardless of why it failed (auth/allowlist/model/body
                # validation).  Auth failures get token_id=None subject=None
                # since we have no authenticated principal — but error_code
                # ("auth_failed") still makes them visible to ops and matches
                # the README's "every request reaching the handler writes one
                # row" contract.
                #
                # `body` may be a non-dict here (the type check raises
                # ModelError mid-parse), so guard the .get() call.  Also
                # coerce-to-str: clients sometimes send `{"model": 123}`
                # which is well-formed JSON, and the metering writer's
                # truncation would otherwise call len(int) and TypeError.
                fb_model_raw = body.get("model", "") if isinstance(body, dict) else ""
                fb_model = str(fb_model_raw) if fb_model_raw is not None else ""
                metering.schedule(UsageRowPayload(
                    token_id=token.id if token else None,
                    subject=token.subject if token else None,
                    session_id=session_id,
                    provider=route_provider,
                    model_canonical=fb_model,
                    upstream_url=None, status=e.status_code, stream=False,
                    usage=UsageSnapshot(),
                    latency_ms=int((time.monotonic() - started) * 1000),
                    error_code=e.error_code or type(e).__name__.lower(),
                ))
                REQUEST_COUNT.labels(route=path_tail, provider=route_provider, status=str(e.status_code)).inc()
                return _error_response(e)

            # Limits — acquire slot + rpm
            try:
                await limiter.acquire(token)
                slot_held = True
            except (RateLimitError, ConcurrencyError) as e:
                metering.schedule(UsageRowPayload(
                    token_id=token.id, subject=token.subject, session_id=session_id,
                    provider=route_provider, model_canonical=deployment.canonical,
                    upstream_url=deployment.base_url,
                    status=e.status_code, stream=False, usage=UsageSnapshot(),
                    latency_ms=int((time.monotonic() - started) * 1000),
                    error_code=e.error_code,
                ))
                if isinstance(e, RateLimitError):
                    RATE_LIMIT_HITS.labels(kind="rpm").inc()
                else:
                    RATE_LIMIT_HITS.labels(kind="concurrency").inc()
                REQUEST_COUNT.labels(route=path_tail, provider=route_provider, status=str(e.status_code)).inc()
                return _error_response(e)

            # Slot and rpm token are now held — must be released on every exit path.
            try:
                try:
                    req = build_upstream_request(
                        deployment=deployment, body=body, path_tail=path_tail,
                        incoming_headers=dict(request.headers),
                        upstream_keys=request.app.state.upstream_keys,
                        raw_body=raw_body,
                    )
                except (KeyError, ValueError) as exc:
                    # Both indicate the deployment row is misconfigured (admin
                    # error, not the student's fault) — refund the slot and
                    # surface a 500 with a specific error_code so operators can
                    # tell this apart from a generic internal_error in the logs.
                    if isinstance(exc, KeyError):
                        log.error("upstream key ref not found: %s", exc)
                        error_code = "misconfigured_key"
                        public_msg = "upstream key not configured"
                    else:
                        log.error(
                            "deployment %r is misconfigured: %s",
                            deployment.canonical, exc,
                        )
                        error_code = "deployment_misconfigured"
                        public_msg = "deployment is misconfigured"
                    await limiter.release(token)
                    slot_held = False
                    metering.schedule(UsageRowPayload(
                        token_id=token.id, subject=token.subject, session_id=session_id,
                        provider=route_provider, model_canonical=deployment.canonical,
                        upstream_url=deployment.base_url,
                        status=500, stream=bool(body.get("stream")), usage=UsageSnapshot(),
                        latency_ms=int((time.monotonic() - started) * 1000),
                        error_code=error_code,
                    ))
                    REQUEST_COUNT.labels(route=path_tail, provider=route_provider, status="500").inc()
                    body_out = json.dumps({"error": {"type": "ConfigurationError",
                                                      "message": public_msg}})
                    return Response(content=body_out, status_code=500, media_type="application/json")

                stream_requested = bool(body.get("stream"))

                if not stream_requested:
                    try:
                        upstream_resp = await upstream.post(req)
                    except UpstreamError as e:
                        metering.schedule(UsageRowPayload(
                            token_id=token.id, subject=token.subject, session_id=session_id,
                            provider=route_provider, model_canonical=deployment.canonical,
                            upstream_url=deployment.base_url,
                            status=e.status_code, stream=False, usage=UsageSnapshot(),
                            latency_ms=int((time.monotonic() - started) * 1000),
                            error_code=e.error_code,
                        ))
                        REQUEST_COUNT.labels(route=path_tail, provider=route_provider, status=str(e.status_code)).inc()
                        return _error_response(e)

                    snap = await _parse_usage_from_body(upstream_resp.content, route_provider)
                    error_code = None
                    if upstream_resp.status_code >= 500:
                        error_code = "upstream_5xx"
                    elif upstream_resp.status_code >= 400:
                        error_code = "upstream_4xx"
                    metering.schedule(UsageRowPayload(
                        token_id=token.id, subject=token.subject, session_id=session_id,
                        provider=route_provider, model_canonical=deployment.canonical,
                        upstream_url=deployment.base_url,
                        status=upstream_resp.status_code, stream=False, usage=snap,
                        latency_ms=int((time.monotonic() - started) * 1000),
                        error_code=error_code,
                    ))
                    latency = time.monotonic() - started
                    UPSTREAM_LATENCY.labels(route=path_tail, provider=route_provider).observe(latency)
                    REQUEST_COUNT.labels(route=path_tail, provider=route_provider, status=str(upstream_resp.status_code)).inc()
                    return Response(
                        content=upstream_resp.content,
                        status_code=upstream_resp.status_code,
                        headers=_select_response_headers(upstream_resp.headers),
                    )

                # Streaming path — connect/timeout errors during stream
                # startup must be mapped to 502/504 with a usage row, just
                # like the non-streaming `post()` path above.
                try:
                    ctx = upstream.stream(req)
                    upstream_resp = await ctx.__aenter__()
                except UpstreamError as e:
                    metering.schedule(UsageRowPayload(
                        token_id=token.id, subject=token.subject, session_id=session_id,
                        provider=route_provider, model_canonical=deployment.canonical,
                        upstream_url=deployment.base_url,
                        status=e.status_code, stream=True, usage=UsageSnapshot(),
                        latency_ms=int((time.monotonic() - started) * 1000),
                        error_code=e.error_code,
                    ))
                    REQUEST_COUNT.labels(route=path_tail, provider=route_provider, status=str(e.status_code)).inc()
                    return _error_response(e)
                if upstream_resp.status_code >= 400:
                    # Streaming response with an error status — read the
                    # full error body and return it as non-streaming.
                    # Both `aread()` and the context-manager exit can
                    # raise (transport reset mid-body, connection closed
                    # by upstream after sending headers).  We already
                    # have the upstream's status code from the headers,
                    # so a transport failure here must NOT degrade into
                    # `internal_error` — keep the upstream classification.
                    err_code = "upstream_5xx" if upstream_resp.status_code >= 500 else "upstream_4xx"
                    media_type = upstream_resp.headers.get("content-type", "application/json")
                    try:
                        body_bytes = await upstream_resp.aread()
                    except (httpx.StreamError, httpx.TransportError):
                        log.exception(
                            "upstream stream read failed during error response (status=%d)",
                            upstream_resp.status_code,
                        )
                        # Synthesize a JSON envelope so the client can
                        # still parse a coherent error body.
                        body_bytes = json.dumps({
                            "error": {
                                "type": "UpstreamError",
                                "message": "upstream error (body unavailable)",
                            }
                        }).encode()
                        media_type = "application/json"
                    try:
                        await ctx.__aexit__(None, None, None)
                    except Exception:
                        log.exception(
                            "upstream stream close failed during error response (status=%d)",
                            upstream_resp.status_code,
                        )
                    metering.schedule(UsageRowPayload(
                        token_id=token.id, subject=token.subject, session_id=session_id,
                        provider=route_provider, model_canonical=deployment.canonical,
                        upstream_url=deployment.base_url,
                        status=upstream_resp.status_code, stream=True, usage=UsageSnapshot(),
                        latency_ms=int((time.monotonic() - started) * 1000),
                        error_code=err_code,
                    ))
                    REQUEST_COUNT.labels(route=path_tail, provider=route_provider, status=str(upstream_resp.status_code)).inc()
                    # Forward upstream headers (Retry-After, x-ratelimit-*,
                    # request-id, etc.) — but if our body-read fell back
                    # to the synthesized JSON envelope, force the
                    # content-type to application/json to match.
                    headers = _select_response_headers(upstream_resp.headers)
                    if media_type == "application/json":
                        headers["content-type"] = "application/json"
                    return Response(content=body_bytes,
                                    status_code=upstream_resp.status_code,
                                    headers=headers)

                parser = UsageParser.for_provider(route_provider)
                # Streaming records time-to-first-byte into a separate
                # histogram (`gateway_upstream_ttfb_seconds`); the
                # full-response latency for non-streaming requests goes
                # to `gateway_upstream_latency_seconds`.  Mixing the two
                # made percentiles meaningless.
                latency = time.monotonic() - started
                UPSTREAM_TTFB.labels(route=path_tail, provider=route_provider).observe(latency)
                REQUEST_COUNT.labels(route=path_tail, provider=route_provider, status=str(upstream_resp.status_code)).inc()

                # Build the on_finish callback: releases the concurrency slot and
                # decrements INFLIGHT.  Both are fire-and-forget best-effort — tee
                # logs exceptions from on_finish and continues to write_usage.
                _token_ref = token
                _path_tail_ref = path_tail

                async def _on_finish() -> None:
                    await limiter.release(_token_ref)
                    INFLIGHT.labels(route=_path_tail_ref).dec()

                gen = tee_stream(
                    upstream_resp=upstream_resp, parser=parser,
                    upstream_ctx=ctx,
                    token_id=token.id, subject=token.subject, session_id=session_id,
                    provider=route_provider, model_canonical=deployment.canonical,
                    upstream_url=deployment.base_url,
                    started_monotonic=started, stream=True,
                    on_finish=_on_finish,
                    metering=metering,
                    initial_status=upstream_resp.status_code,
                )
                # Hand off lifecycle to tee — do NOT release the slot or decrement
                # INFLIGHT in the outer finally.
                deferred_inflight_release = True
                slot_held = False
                return StreamingResponse(
                    gen,
                    status_code=upstream_resp.status_code,
                    headers=_select_response_headers(upstream_resp.headers),
                )
            finally:
                # Release the concurrency slot for all non-streaming exit paths.
                # For the streaming success path deferred_inflight_release is True
                # by the time we reach this block, so we skip the slot release here
                # (tee's on_finish owns it). Also skip if slot_held is already False —
                # the misconfigured_key branch already released it.
                if slot_held and not deferred_inflight_release:
                    await limiter.release(token)
                    slot_held = False

        except GatewayError:
            raise  # already handled above
        except Exception:
            log.exception("unexpected handler error")
            if slot_held:
                await limiter.release(token)
                slot_held = False
            # `body` is guaranteed to be a dict by the parse-and-type-check
            # above, but defensive isinstance keeps the catch-all from
            # turning into its own AttributeError if a future bug skips that
            # validation.  Same coerce-to-str logic as the GatewayError path.
            fallback_raw = body.get("model", "") if isinstance(body, dict) else ""
            fallback_model = str(fallback_raw) if fallback_raw is not None else ""
            metering.schedule(UsageRowPayload(
                token_id=token.id if token else None,
                subject=token.subject if token else None,
                session_id=session_id,
                provider=route_provider,
                model_canonical=deployment.canonical if deployment else fallback_model,
                upstream_url=deployment.base_url if deployment else None,
                status=500, stream=False, usage=UsageSnapshot(),
                latency_ms=int((time.monotonic() - started) * 1000),
                error_code="internal_error",
            ))
            REQUEST_COUNT.labels(route=path_tail, provider=route_provider, status="500").inc()
            return Response(
                content=json.dumps({"error": {"type": "InternalError", "message": "internal error"}}),
                status_code=500, media_type="application/json",
            )
    finally:
        if not deferred_inflight_release:
            INFLIGHT.labels(route=path_tail).dec()
