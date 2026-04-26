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

    Behavior:

    - Lines starting with `#` and blank lines are ignored.
    - Surrounding whitespace is stripped from key and value.
    - A pair of matching surrounding quotes (`"..."` or `'...'`) is
      stripped from the value, mirroring `.env` convention.  Without
      this, `OPENAI_API_KEY="sk-..."` would store the literal string
      `"sk-..."` (quotes included), pass /readyz (non-empty), and
      then fail upstream auth at runtime.
    - Empty values (`KEY=`) are treated as missing — same effect as
      omitting the line entirely.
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
        # Strip a single layer of matching surrounding quotes.
        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
            v = v[1:-1]
        if not v:
            continue
        out[k] = v
    return out
