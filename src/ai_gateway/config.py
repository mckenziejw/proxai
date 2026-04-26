from pathlib import Path
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="GATEWAY_", extra="ignore")

    db_url: str = Field(default="postgresql+asyncpg://gateway:gateway@localhost/gateway")
    bind_host: str = "127.0.0.1"
    bind_port: int = 8080
    secrets_file: str = "/etc/ai-gateway/secrets.env"
    default_rpm: int = 60
    default_concurrency: int = 2
    upstream_connect_timeout_s: float = 5.0
    upstream_read_timeout_s: float = 300.0
    metering_statement_timeout_ms: int = 2000
    # Reject requests whose body exceeds this limit before buffering the
    # full payload.  10 MiB is well above any realistic chat completion
    # request (large multimodal images included) and small enough that
    # an attacker can't OOM the worker by streaming a fake big body.
    max_request_bytes: int = 10 * 1024 * 1024

def load_upstream_keys(path: str) -> dict[str, str]:
    """Parse a `KEY=VALUE` secrets file into a dict.

    Empty values (lines like `KEY=`) are treated as missing — they would
    otherwise produce blank-credential upstream requests that the readiness
    check can't distinguish from a properly-loaded key.  Skipping them
    here makes /readyz flip to `missing_upstream_keys` for any deployment
    that references such a row, exactly as if the entry weren't present
    at all.
    """
    p = Path(path)
    if not p.exists():
        return {}
    out: dict[str, str] = {}
    for line in p.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            continue
        k, _, v = line.partition("=")
        k = k.strip()
        v = v.strip()
        if not v:
            continue
        out[k] = v
    return out
