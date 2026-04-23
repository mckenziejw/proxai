from dataclasses import dataclass

class GatewayError(Exception):
    status_code: int = 500
    error_code: str | None = None

class AuthError(GatewayError):
    status_code = 401

class AllowlistError(GatewayError):
    status_code = 403
    error_code = "allowlist_denied"

class ModelError(GatewayError):
    status_code = 400

class RateLimitError(GatewayError):
    status_code = 429
    error_code = "rate_limited"
    def __init__(self, msg: str, retry_after: int = 1):
        super().__init__(msg)
        self.retry_after = retry_after

class ConcurrencyError(GatewayError):
    status_code = 429
    error_code = "concurrency_cap"

class UpstreamError(GatewayError):
    def __init__(self, status: int, body: bytes, error_code: str = "upstream_error"):
        super().__init__(f"upstream {status}")
        self.status_code = status
        self.body = body
        self.error_code = error_code
