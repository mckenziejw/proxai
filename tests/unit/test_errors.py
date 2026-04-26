from ai_gateway.errors import (
    GatewayError, AuthError, AllowlistError, ModelError,
    RateLimitError, ConcurrencyError, UpstreamError,
)

def test_auth_error_maps_to_401():
    e = AuthError("bad token")
    assert e.status_code == 401
    assert e.error_code == "auth_failed"

def test_allowlist_error_maps_to_403():
    assert AllowlistError("nope").status_code == 403

def test_rate_limit_error_includes_retry_after():
    e = RateLimitError("slow down", retry_after=5)
    assert e.status_code == 429
    assert e.retry_after == 5

def test_upstream_error_carries_status_and_body():
    e = UpstreamError(503, b"unavailable")
    assert e.status_code == 503
    assert e.body == b"unavailable"

def test_all_inherit_gateway_error():
    for cls in [AuthError, AllowlistError, ModelError, RateLimitError, ConcurrencyError, UpstreamError]:
        assert issubclass(cls, GatewayError)
