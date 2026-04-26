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

def load_upstream_keys(path: str) -> dict[str, str]:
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
        out[k.strip()] = v.strip()
    return out
