# AI Gateway Proxy Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build a self-hosted HTTP gateway that proxies OpenAI- and Anthropic-format API calls from student lab agents to Azure Foundry, authenticates with locally issued bearer tokens, and records per-request usage (including cache hits) in Postgres.

**Architecture:** FastAPI + uvicorn (4 workers), Postgres for state, Textual-based admin TUI. Two proxy endpoints (`/v1/chat/completions`, `/v1/messages`) that authenticate, rate-limit, forward to Azure Foundry, and tee the streaming response through provider-specific SSE parsers to capture usage. Best-effort metering writes; never block or fail a request on DB writes.

**Tech Stack:** Python 3.12, FastAPI, uvicorn, httpx, SQLAlchemy 2.x (async), Alembic, Textual, pytest (+ pytest-asyncio, respx, pytest-postgresql). Project managed with `uv`.

**Reference spec:** `docs/superpowers/specs/2026-04-23-ai-gateway-proxy-design.md`

---

## File Structure

```
ai_gateway/
├── pyproject.toml
├── alembic.ini
├── README.md
├── src/ai_gateway/
│   ├── __init__.py
│   ├── config.py                        # settings + Azure key loader
│   ├── errors.py                        # exception hierarchy
│   ├── main.py                          # FastAPI app factory, uvicorn entry
│   ├── cli.py                           # gateway-admin TUI entry
│   ├── logging_conf.py                  # structured JSON logging
│   ├── db/
│   │   ├── __init__.py
│   │   ├── models.py                    # SQLAlchemy ORM
│   │   ├── session.py                   # async engine & session factory
│   │   └── migrations/                  # Alembic
│   ├── auth/
│   │   ├── __init__.py
│   │   ├── tokens.py                    # generate/hash/lookup
│   │   └── resolver.py                  # allowlist + model_deployments
│   ├── limits/
│   │   ├── __init__.py
│   │   └── gate.py                      # token-bucket + concurrency semaphore
│   ├── upstream/
│   │   ├── __init__.py
│   │   ├── request_builder.py           # header rewrite, stream_options injection
│   │   └── client.py                    # httpx forwarder
│   ├── metering/
│   │   ├── __init__.py
│   │   ├── snapshot.py                  # UsageSnapshot dataclass
│   │   ├── parsers.py                   # OpenAI + Anthropic SSE parsers
│   │   ├── writer.py                    # best-effort row writer
│   │   └── tee.py                       # streaming tee generator
│   ├── routes/
│   │   ├── __init__.py
│   │   ├── ops.py                       # /healthz /readyz /metrics
│   │   ├── chat_completions.py          # OpenAI route
│   │   ├── messages.py                  # Anthropic route
│   │   └── _handler.py                  # shared orchestration logic
│   └── tui/
│       ├── __init__.py
│       ├── app.py                       # Textual App
│       ├── queries.py                   # SQL layer
│       └── screens/
│           ├── tokens.py
│           ├── allowlist.py
│           ├── models.py
│           ├── usage.py
│           └── status.py
├── ops/
│   ├── ai-gateway.service               # systemd
│   └── secrets.env.example
└── tests/
    ├── conftest.py
    ├── unit/
    │   ├── test_auth_tokens.py
    │   ├── test_resolver.py
    │   ├── test_limits_gate.py
    │   ├── test_request_builder.py
    │   ├── test_parsers_openai.py
    │   └── test_parsers_anthropic.py
    ├── integration/
    │   ├── test_messages_route.py
    │   ├── test_chat_completions_route.py
    │   └── test_ops.py
    └── fixtures/
        └── sse/
            ├── anthropic_basic.bin
            ├── anthropic_cached.bin
            ├── openai_basic.bin
            └── openai_cached.bin
```

Each file has one responsibility. Tasks that change a file stay local to it.

---

## Phase 1 — Foundation

### Task 1: Project scaffolding

**Files:**
- Create: `pyproject.toml`
- Create: `README.md`
- Create: `src/ai_gateway/__init__.py`
- Create: `.gitignore`

- [ ] **Step 1: Write `pyproject.toml`**

```toml
[project]
name = "ai-gateway"
version = "0.1.0"
requires-python = ">=3.12"
dependencies = [
    "fastapi>=0.111",
    "uvicorn[standard]>=0.30",
    "httpx>=0.27",
    "sqlalchemy[asyncio]>=2.0",
    "asyncpg>=0.29",
    "alembic>=1.13",
    "pydantic>=2.7",
    "pydantic-settings>=2.2",
    "textual>=0.70",
    "python-json-logger>=2.0",
    "prometheus-client>=0.20",
]

[project.optional-dependencies]
dev = [
    "pytest>=8.2",
    "pytest-asyncio>=0.23",
    "pytest-postgresql>=6.0",
    "respx>=0.21",
    "ruff>=0.4",
]

[project.scripts]
gateway = "ai_gateway.main:run"
gateway-admin = "ai_gateway.cli:run"

[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[tool.pytest.ini_options]
asyncio_mode = "auto"
testpaths = ["tests"]

[tool.ruff]
line-length = 100
target-version = "py312"
```

- [ ] **Step 2: Write `.gitignore`**

```
__pycache__/
*.pyc
.venv/
.pytest_cache/
*.egg-info/
dist/
build/
.env
secrets.env
```

- [ ] **Step 3: Write empty package init**

```python
# src/ai_gateway/__init__.py
__version__ = "0.1.0"
```

- [ ] **Step 4: Write minimal README**

```markdown
# AI Gateway

Proxies OpenAI and Anthropic API calls to Azure Foundry. See
`docs/superpowers/specs/2026-04-23-ai-gateway-proxy-design.md` for design.

## Development

    uv sync --all-extras
    uv run pytest
```

- [ ] **Step 5: Initialize environment**

Run: `uv sync --all-extras`
Expected: creates `.venv/`, writes `uv.lock`, installs dependencies.

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml .gitignore src/ai_gateway/__init__.py README.md uv.lock
git commit -m "chore: scaffold ai-gateway project"
```

---

### Task 2: Configuration module

**Files:**
- Create: `src/ai_gateway/config.py`
- Create: `tests/unit/test_config.py`

- [ ] **Step 1: Write failing test**

```python
# tests/unit/test_config.py
import os
from ai_gateway.config import Settings, load_azure_keys

def test_settings_reads_env(monkeypatch):
    monkeypatch.setenv("GATEWAY_DB_URL", "postgresql+asyncpg://u:p@h/db")
    monkeypatch.setenv("GATEWAY_BIND_HOST", "0.0.0.0")
    monkeypatch.setenv("GATEWAY_BIND_PORT", "8080")
    monkeypatch.setenv("GATEWAY_DEFAULT_RPM", "120")
    monkeypatch.setenv("GATEWAY_DEFAULT_CONCURRENCY", "4")
    s = Settings()
    assert s.db_url == "postgresql+asyncpg://u:p@h/db"
    assert s.bind_port == 8080
    assert s.default_rpm == 120
    assert s.default_concurrency == 4

def test_load_azure_keys_from_file(tmp_path, monkeypatch):
    secrets = tmp_path / "secrets.env"
    secrets.write_text("AZURE_KEY_EAST=abc123\nAZURE_KEY_WEST=def456\n")
    keys = load_azure_keys(str(secrets))
    assert keys == {"AZURE_KEY_EAST": "abc123", "AZURE_KEY_WEST": "def456"}

def test_load_azure_keys_missing_file_returns_empty(tmp_path):
    assert load_azure_keys(str(tmp_path / "missing.env")) == {}
```

- [ ] **Step 2: Run test, verify it fails**

Run: `uv run pytest tests/unit/test_config.py -v`
Expected: FAIL (module not found).

- [ ] **Step 3: Implement `config.py`**

```python
# src/ai_gateway/config.py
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

def load_azure_keys(path: str) -> dict[str, str]:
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
```

- [ ] **Step 4: Run tests, verify pass**

Run: `uv run pytest tests/unit/test_config.py -v`
Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add src/ai_gateway/config.py tests/unit/test_config.py
git commit -m "feat(config): settings and Azure key loader"
```

---

### Task 3: Error types

**Files:**
- Create: `src/ai_gateway/errors.py`
- Create: `tests/unit/test_errors.py`

- [ ] **Step 1: Write failing test**

```python
# tests/unit/test_errors.py
from ai_gateway.errors import (
    GatewayError, AuthError, AllowlistError, ModelError,
    RateLimitError, ConcurrencyError, UpstreamError,
)

def test_auth_error_maps_to_401():
    e = AuthError("bad token")
    assert e.status_code == 401
    assert e.error_code is None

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
```

- [ ] **Step 2: Run test, verify fail**

Run: `uv run pytest tests/unit/test_errors.py -v`
Expected: FAIL (module missing).

- [ ] **Step 3: Implement `errors.py`**

```python
# src/ai_gateway/errors.py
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
```

- [ ] **Step 4: Run tests, verify pass**

Run: `uv run pytest tests/unit/test_errors.py -v`
Expected: 5 passed.

- [ ] **Step 5: Commit**

```bash
git add src/ai_gateway/errors.py tests/unit/test_errors.py
git commit -m "feat(errors): gateway exception hierarchy"
```

---

### Task 4: Database models

**Files:**
- Create: `src/ai_gateway/db/__init__.py` (empty)
- Create: `src/ai_gateway/db/models.py`

- [ ] **Step 1: Write `models.py`**

```python
# src/ai_gateway/db/models.py
from datetime import datetime
from uuid import UUID, uuid4
from sqlalchemy import (
    BigInteger, Boolean, DateTime, ForeignKey, Integer,
    LargeBinary, PrimaryKeyConstraint, SmallInteger, String, text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PGUUID
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

class Base(DeclarativeBase):
    pass

TOKEN_KINDS = ("student", "dev", "service")
PROVIDERS = ("openai", "anthropic")

class Token(Base):
    __tablename__ = "tokens"

    id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), primary_key=True, default=uuid4)
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    subject: Mapped[str] = mapped_column(String(200), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    course: Mapped[str | None] = mapped_column(String(200), nullable=True)
    rpm_limit: Mapped[int] = mapped_column(Integer, nullable=False)
    concurrency_limit: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    allowlist: Mapped[list["TokenModelAllowlist"]] = relationship(back_populates="token", cascade="all, delete-orphan")

class TokenModelAllowlist(Base):
    __tablename__ = "token_model_allowlist"
    __table_args__ = (PrimaryKeyConstraint("token_id", "model"),)

    token_id: Mapped[UUID] = mapped_column(PGUUID(as_uuid=True), ForeignKey("tokens.id", ondelete="CASCADE"))
    model: Mapped[str] = mapped_column(String(100), nullable=False)
    token: Mapped[Token] = relationship(back_populates="allowlist")

class ModelDeployment(Base):
    __tablename__ = "model_deployments"

    canonical: Mapped[str] = mapped_column(String(100), primary_key=True)
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    azure_base_url: Mapped[str] = mapped_column(String(500), nullable=False)
    azure_api_version: Mapped[str] = mapped_column(String(50), nullable=False)
    azure_key_ref: Mapped[str] = mapped_column(String(100), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

class UsageEvent(Base):
    __tablename__ = "usage_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=text("now()"), index=True)
    token_id: Mapped[UUID | None] = mapped_column(PGUUID(as_uuid=True), nullable=True, index=True)
    subject: Mapped[str | None] = mapped_column(String(200), nullable=True, index=True)
    session_id: Mapped[str | None] = mapped_column(String(200), nullable=True)
    provider: Mapped[str] = mapped_column(String(16), nullable=False)
    model_canonical: Mapped[str] = mapped_column(String(100), nullable=False)
    azure_deployment: Mapped[str | None] = mapped_column(String(500), nullable=True)
    status: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    stream: Mapped[bool] = mapped_column(Boolean, nullable=False)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cache_read_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cache_write_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    latency_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
```

- [ ] **Step 2: Create empty package file**

```python
# src/ai_gateway/db/__init__.py
from ai_gateway.db.models import Base, Token, TokenModelAllowlist, ModelDeployment, UsageEvent

__all__ = ["Base", "Token", "TokenModelAllowlist", "ModelDeployment", "UsageEvent"]
```

- [ ] **Step 3: Sanity-check the model imports**

Run: `uv run python -c "from ai_gateway.db import Base, Token; print(Token.__table__)"`
Expected: prints `tokens` table description without error.

- [ ] **Step 4: Commit**

```bash
git add src/ai_gateway/db/__init__.py src/ai_gateway/db/models.py
git commit -m "feat(db): SQLAlchemy models"
```

---

### Task 5: Alembic migration

**Files:**
- Create: `alembic.ini`
- Create: `src/ai_gateway/db/migrations/env.py`
- Create: `src/ai_gateway/db/migrations/script.py.mako`
- Create: `src/ai_gateway/db/migrations/versions/0001_initial.py`

- [ ] **Step 1: Create Alembic config**

```ini
# alembic.ini
[alembic]
script_location = src/ai_gateway/db/migrations
sqlalchemy.url = postgresql+psycopg2://gateway:gateway@localhost/gateway

[loggers]
keys = root
[handlers]
keys = console
[formatters]
keys = generic
[logger_root]
level = WARN
handlers = console
[handler_console]
class = StreamHandler
args = (sys.stderr,)
formatter = generic
[formatter_generic]
format = %(levelname)-5.5s [%(name)s] %(message)s
```

- [ ] **Step 2: Create `env.py`**

```python
# src/ai_gateway/db/migrations/env.py
import os
from logging.config import fileConfig
from sqlalchemy import engine_from_config, pool
from alembic import context
from ai_gateway.db.models import Base

config = context.config
if config.config_file_name:
    fileConfig(config.config_file_name)

if os.getenv("GATEWAY_DB_URL"):
    sync = os.environ["GATEWAY_DB_URL"].replace("+asyncpg", "+psycopg2")
    config.set_main_option("sqlalchemy.url", sync)

target_metadata = Base.metadata

def run_migrations_offline():
    context.configure(url=config.get_main_option("sqlalchemy.url"),
                      target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()

def run_migrations_online():
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.", poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()

if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
```

- [ ] **Step 3: Create `script.py.mako`**

```mako
"""${message}

Revision ID: ${up_revision}
Revises: ${down_revision | comma,n}
Create Date: ${create_date}

"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
${imports if imports else ""}

revision = ${repr(up_revision)}
down_revision = ${repr(down_revision)}
branch_labels = ${repr(branch_labels)}
depends_on = ${repr(depends_on)}

def upgrade() -> None:
    ${upgrades if upgrades else "pass"}

def downgrade() -> None:
    ${downgrades if downgrades else "pass"}
```

- [ ] **Step 4: Add psycopg2 to dev deps**

Edit `pyproject.toml`, add `"psycopg2-binary>=2.9"` to the `dev` extras list, then:

Run: `uv sync --all-extras`
Expected: installs psycopg2-binary.

- [ ] **Step 5: Autogenerate initial migration**

Run: `GATEWAY_DB_URL="postgresql+psycopg2://gateway:gateway@localhost/gateway" uv run alembic revision --autogenerate -m "initial"`
Expected: creates `src/ai_gateway/db/migrations/versions/0001_initial.py`. If this requires a live DB, hand-write the migration instead using the ORM column types — the script's only job is to create the 4 tables and their indexes.

If autogenerate is unavailable, write by hand:

```python
# src/ai_gateway/db/migrations/versions/0001_initial.py
"""initial
Revision ID: 0001
Revises:
Create Date: 2026-04-23
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None

def upgrade() -> None:
    op.create_table(
        "tokens",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("token_hash", sa.LargeBinary(length=32), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("subject", sa.String(200), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("course", sa.String(200)),
        sa.Column("rpm_limit", sa.Integer, nullable=False),
        sa.Column("concurrency_limit", sa.Integer, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()")),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("token_hash"),
    )
    op.create_index("ix_tokens_subject", "tokens", ["subject"])

    op.create_table(
        "token_model_allowlist",
        sa.Column("token_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("tokens.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("model", sa.String(100), primary_key=True),
    )

    op.create_table(
        "model_deployments",
        sa.Column("canonical", sa.String(100), primary_key=True),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("azure_base_url", sa.String(500), nullable=False),
        sa.Column("azure_api_version", sa.String(50), nullable=False),
        sa.Column("azure_key_ref", sa.String(100), nullable=False),
        sa.Column("active", sa.Boolean, nullable=False, server_default=sa.text("true")),
    )

    op.create_table(
        "usage_events",
        sa.Column("id", sa.BigInteger, primary_key=True, autoincrement=True),
        sa.Column("ts", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("token_id", postgresql.UUID(as_uuid=True)),
        sa.Column("subject", sa.String(200)),
        sa.Column("session_id", sa.String(200)),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("model_canonical", sa.String(100), nullable=False),
        sa.Column("azure_deployment", sa.String(500)),
        sa.Column("status", sa.SmallInteger, nullable=False),
        sa.Column("stream", sa.Boolean, nullable=False),
        sa.Column("input_tokens", sa.Integer),
        sa.Column("output_tokens", sa.Integer),
        sa.Column("cache_read_tokens", sa.Integer),
        sa.Column("cache_write_tokens", sa.Integer),
        sa.Column("latency_ms", sa.Integer, nullable=False),
        sa.Column("error_code", sa.String(50)),
    )
    op.create_index("ix_usage_events_ts", "usage_events", [sa.text("ts DESC")])
    op.create_index("ix_usage_events_subject_ts", "usage_events", ["subject", sa.text("ts DESC")])
    op.create_index("ix_usage_events_token_ts", "usage_events", ["token_id", sa.text("ts DESC")])

def downgrade() -> None:
    op.drop_table("usage_events")
    op.drop_table("model_deployments")
    op.drop_table("token_model_allowlist")
    op.drop_table("tokens")
```

- [ ] **Step 6: Run migration against a test Postgres**

Bring up a Postgres locally (docker) then:

Run: `GATEWAY_DB_URL="postgresql+psycopg2://gateway:gateway@localhost/gateway" uv run alembic upgrade head`
Expected: creates all four tables. Verify with `psql -c '\dt'`.

- [ ] **Step 7: Commit**

```bash
git add alembic.ini src/ai_gateway/db/migrations/
git commit -m "feat(db): Alembic migrations + initial schema"
```

---

### Task 6: Session factory + test DB fixtures

**Files:**
- Create: `src/ai_gateway/db/session.py`
- Create: `tests/conftest.py`

- [ ] **Step 1: Implement session factory**

```python
# src/ai_gateway/db/session.py
from contextlib import asynccontextmanager
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

_engine = None
_sessionmaker = None

def init(db_url: str) -> None:
    global _engine, _sessionmaker
    _engine = create_async_engine(db_url, pool_pre_ping=True, pool_size=10, max_overflow=10)
    _sessionmaker = async_sessionmaker(_engine, expire_on_commit=False, class_=AsyncSession)

def sessionmaker() -> async_sessionmaker[AsyncSession]:
    if _sessionmaker is None:
        raise RuntimeError("DB session not initialized; call db.session.init(url) first")
    return _sessionmaker

@asynccontextmanager
async def session():
    async with sessionmaker()() as s:
        yield s
```

- [ ] **Step 2: Write `conftest.py` with test DB**

```python
# tests/conftest.py
import os
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from alembic import command
from alembic.config import Config
from ai_gateway.db import Base
from ai_gateway.db import session as db_session

TEST_DB_URL = os.environ.get(
    "GATEWAY_TEST_DB_URL",
    "postgresql+asyncpg://gateway:gateway@localhost/gateway_test",
)

@pytest_asyncio.fixture(scope="session")
async def _engine():
    engine = create_async_engine(TEST_DB_URL)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)
    yield engine
    await engine.dispose()

@pytest_asyncio.fixture
async def session(_engine) -> AsyncSession:
    sm = async_sessionmaker(_engine, expire_on_commit=False, class_=AsyncSession)
    async with sm() as s:
        yield s
        await s.rollback()

@pytest_asyncio.fixture(autouse=True)
async def _clean_tables(_engine):
    yield
    async with _engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            await conn.execute(table.delete())

@pytest_asyncio.fixture
async def db_inited(_engine, monkeypatch):
    # initialize the module-level session factory for code under test
    db_session.init(TEST_DB_URL)
    yield
```

- [ ] **Step 3: Run the empty test suite**

Run: `GATEWAY_TEST_DB_URL="postgresql+asyncpg://gateway:gateway@localhost/gateway_test" uv run pytest tests/ -v`
Expected: collects and passes tests from earlier tasks; the conftest fixtures run without error.

- [ ] **Step 4: Commit**

```bash
git add src/ai_gateway/db/session.py tests/conftest.py
git commit -m "feat(db): async session factory and test fixtures"
```

---

## Phase 2 — Auth

### Task 7: Token generation and hashing

**Files:**
- Create: `src/ai_gateway/auth/__init__.py` (empty)
- Create: `src/ai_gateway/auth/tokens.py`
- Create: `tests/unit/test_auth_tokens.py`

- [ ] **Step 1: Write failing test**

```python
# tests/unit/test_auth_tokens.py
import pytest
from ai_gateway.auth.tokens import generate_token, hash_token, PREFIX

def test_generate_returns_prefixed_string():
    t = generate_token()
    assert t.startswith(PREFIX)
    assert len(t) > len(PREFIX) + 30

def test_hash_is_32_bytes_sha256():
    t = generate_token()
    h = hash_token(t)
    assert isinstance(h, bytes) and len(h) == 32

def test_same_input_same_hash():
    t = "glk_deadbeef"
    assert hash_token(t) == hash_token(t)

def test_different_input_different_hash():
    assert hash_token("glk_a") != hash_token("glk_b")
```

- [ ] **Step 2: Run test, verify fail**

Run: `uv run pytest tests/unit/test_auth_tokens.py -v`
Expected: FAIL (module missing).

- [ ] **Step 3: Implement**

```python
# src/ai_gateway/auth/tokens.py
import hashlib
import secrets
from base64 import urlsafe_b64encode

PREFIX = "glk_"

def generate_token() -> str:
    return PREFIX + urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")

def hash_token(raw: str) -> bytes:
    return hashlib.sha256(raw.encode("utf-8")).digest()
```

- [ ] **Step 4: Run tests, verify pass**

Run: `uv run pytest tests/unit/test_auth_tokens.py -v`
Expected: 4 passed.

- [ ] **Step 5: Commit**

```bash
git add src/ai_gateway/auth/__init__.py src/ai_gateway/auth/tokens.py tests/unit/test_auth_tokens.py
git commit -m "feat(auth): token generation and hashing"
```

---

### Task 8: `authenticate()` function

**Files:**
- Modify: `src/ai_gateway/auth/tokens.py` (add `authenticate`)
- Modify: `tests/unit/test_auth_tokens.py`

- [ ] **Step 1: Write failing test**

Append to `tests/unit/test_auth_tokens.py`:

```python
from datetime import datetime, timedelta, timezone
from uuid import uuid4
import pytest
from sqlalchemy import select
from ai_gateway.auth.tokens import authenticate, hash_token, generate_token
from ai_gateway.db import Token
from ai_gateway.errors import AuthError

@pytest.mark.asyncio
async def test_authenticate_rejects_missing():
    with pytest.raises(AuthError):
        await authenticate(None, session=None)

@pytest.mark.asyncio
async def test_authenticate_rejects_wrong_scheme():
    with pytest.raises(AuthError):
        await authenticate("Token abc", session=None)

@pytest.mark.asyncio
async def test_authenticate_rejects_unknown_token(session):
    with pytest.raises(AuthError):
        await authenticate("Bearer glk_unknown", session=session)

@pytest.mark.asyncio
async def test_authenticate_returns_token_on_valid(session):
    raw = generate_token()
    t = Token(
        id=uuid4(), token_hash=hash_token(raw), name="n", subject="student:a",
        kind="student", rpm_limit=60, concurrency_limit=2,
    )
    session.add(t); await session.commit()
    got = await authenticate(f"Bearer {raw}", session=session)
    assert got.id == t.id

@pytest.mark.asyncio
async def test_authenticate_rejects_revoked(session):
    raw = generate_token()
    t = Token(
        id=uuid4(), token_hash=hash_token(raw), name="n", subject="s",
        kind="student", rpm_limit=60, concurrency_limit=2,
        revoked_at=datetime.now(timezone.utc),
    )
    session.add(t); await session.commit()
    with pytest.raises(AuthError):
        await authenticate(f"Bearer {raw}", session=session)

@pytest.mark.asyncio
async def test_authenticate_rejects_expired(session):
    raw = generate_token()
    t = Token(
        id=uuid4(), token_hash=hash_token(raw), name="n", subject="s",
        kind="student", rpm_limit=60, concurrency_limit=2,
        expires_at=datetime.now(timezone.utc) - timedelta(seconds=1),
    )
    session.add(t); await session.commit()
    with pytest.raises(AuthError):
        await authenticate(f"Bearer {raw}", session=session)
```

- [ ] **Step 2: Run, verify fail**

Run: `uv run pytest tests/unit/test_auth_tokens.py -v`
Expected: new tests FAIL (authenticate missing).

- [ ] **Step 3: Implement `authenticate`**

Append to `src/ai_gateway/auth/tokens.py`:

```python
from datetime import datetime, timezone
from typing import TYPE_CHECKING
from sqlalchemy import select
if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
from ai_gateway.db import Token
from ai_gateway.errors import AuthError

async def authenticate(authorization_header: str | None, *, session: "AsyncSession") -> Token:
    if not authorization_header:
        raise AuthError("missing authorization")
    parts = authorization_header.split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "bearer":
        raise AuthError("malformed authorization")
    raw = parts[1].strip()
    if not raw:
        raise AuthError("empty token")
    h = hash_token(raw)
    result = await session.execute(select(Token).where(Token.token_hash == h))
    token = result.scalar_one_or_none()
    if token is None:
        raise AuthError("unknown token")
    now = datetime.now(timezone.utc)
    if token.revoked_at is not None:
        raise AuthError("revoked")
    if token.expires_at is not None and token.expires_at <= now:
        raise AuthError("expired")
    return token
```

- [ ] **Step 4: Run, verify pass**

Run: `uv run pytest tests/unit/test_auth_tokens.py -v`
Expected: all tests pass.

- [ ] **Step 5: Commit**

```bash
git add src/ai_gateway/auth/tokens.py tests/unit/test_auth_tokens.py
git commit -m "feat(auth): authenticate bearer tokens against DB"
```

---

### Task 9: Model resolver

**Files:**
- Create: `src/ai_gateway/auth/resolver.py`
- Create: `tests/unit/test_resolver.py`

- [ ] **Step 1: Write failing test**

```python
# tests/unit/test_resolver.py
import pytest
from uuid import uuid4
from ai_gateway.auth.resolver import resolve_model
from ai_gateway.auth.tokens import hash_token
from ai_gateway.db import Token, TokenModelAllowlist, ModelDeployment
from ai_gateway.errors import ModelError, AllowlistError

def _make_token(**kw):
    defaults = dict(
        id=uuid4(), token_hash=hash_token("x"), name="n", subject="s",
        kind="student", rpm_limit=60, concurrency_limit=2,
    )
    defaults.update(kw)
    return Token(**defaults)

@pytest.mark.asyncio
async def test_missing_model_field_raises(session):
    token = _make_token()
    session.add(token); await session.commit()
    with pytest.raises(ModelError):
        await resolve_model(token, {}, route_provider="anthropic", session=session)

@pytest.mark.asyncio
async def test_unknown_model_raises(session):
    token = _make_token()
    session.add(token); await session.commit()
    with pytest.raises(ModelError):
        await resolve_model(token, {"model": "unknown"}, route_provider="anthropic", session=session)

@pytest.mark.asyncio
async def test_inactive_model_raises(session):
    token = _make_token()
    dep = ModelDeployment(canonical="m", provider="anthropic", azure_base_url="u",
                          azure_api_version="v", azure_key_ref="K", active=False)
    session.add_all([token, dep]); await session.commit()
    with pytest.raises(ModelError):
        await resolve_model(token, {"model": "m"}, route_provider="anthropic", session=session)

@pytest.mark.asyncio
async def test_provider_mismatch_raises(session):
    token = _make_token()
    dep = ModelDeployment(canonical="m", provider="openai", azure_base_url="u",
                          azure_api_version="v", azure_key_ref="K", active=True)
    session.add_all([token, dep]); await session.commit()
    with pytest.raises(ModelError) as ei:
        await resolve_model(token, {"model": "m"}, route_provider="anthropic", session=session)
    assert "provider" in str(ei.value).lower()

@pytest.mark.asyncio
async def test_empty_allowlist_allows_any(session):
    token = _make_token()
    dep = ModelDeployment(canonical="m", provider="anthropic", azure_base_url="u",
                          azure_api_version="v", azure_key_ref="K", active=True)
    session.add_all([token, dep]); await session.commit()
    got = await resolve_model(token, {"model": "m"}, route_provider="anthropic", session=session)
    assert got.canonical == "m"

@pytest.mark.asyncio
async def test_populated_allowlist_restricts(session):
    token = _make_token()
    dep = ModelDeployment(canonical="m", provider="anthropic", azure_base_url="u",
                          azure_api_version="v", azure_key_ref="K", active=True)
    session.add_all([token, dep])
    await session.flush()
    session.add(TokenModelAllowlist(token_id=token.id, model="other"))
    await session.commit()
    with pytest.raises(AllowlistError):
        await resolve_model(token, {"model": "m"}, route_provider="anthropic", session=session)
```

- [ ] **Step 2: Run, verify fail**

Run: `uv run pytest tests/unit/test_resolver.py -v`
Expected: FAIL (module missing).

- [ ] **Step 3: Implement**

```python
# src/ai_gateway/auth/resolver.py
from typing import TYPE_CHECKING
from sqlalchemy import select
if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession
from ai_gateway.db import Token, TokenModelAllowlist, ModelDeployment
from ai_gateway.errors import ModelError, AllowlistError

async def resolve_model(
    token: Token, body: dict, *, route_provider: str, session: "AsyncSession",
) -> ModelDeployment:
    canonical = body.get("model")
    if not canonical or not isinstance(canonical, str):
        raise ModelError("missing or invalid 'model' field")

    # allowlist check (only if any rows present)
    allow_rows = (await session.execute(
        select(TokenModelAllowlist).where(TokenModelAllowlist.token_id == token.id)
    )).scalars().all()
    if allow_rows:
        allowed = {r.model for r in allow_rows}
        if canonical not in allowed:
            raise AllowlistError(f"model {canonical} not allowed for this token")

    dep = (await session.execute(
        select(ModelDeployment).where(ModelDeployment.canonical == canonical)
    )).scalar_one_or_none()
    if dep is None or not dep.active:
        raise ModelError(f"unknown or inactive model: {canonical}")
    if dep.provider != route_provider:
        raise ModelError(f"model {canonical} provider mismatch (want {route_provider}, got {dep.provider})")
    return dep
```

- [ ] **Step 4: Run, verify pass**

Run: `uv run pytest tests/unit/test_resolver.py -v`
Expected: 6 passed.

- [ ] **Step 5: Commit**

```bash
git add src/ai_gateway/auth/resolver.py tests/unit/test_resolver.py
git commit -m "feat(auth): model resolver with allowlist and provider check"
```

---

## Phase 3 — Limits

### Task 10: Token-bucket + concurrency gate

**Files:**
- Create: `src/ai_gateway/limits/__init__.py` (empty)
- Create: `src/ai_gateway/limits/gate.py`
- Create: `tests/unit/test_limits_gate.py`

- [ ] **Step 1: Write failing test**

```python
# tests/unit/test_limits_gate.py
import asyncio
import pytest
from uuid import uuid4
from ai_gateway.limits.gate import Limiter
from ai_gateway.errors import RateLimitError, ConcurrencyError

class FakeToken:
    def __init__(self, rpm=60, conc=2):
        self.id = uuid4()
        self.rpm_limit = rpm
        self.concurrency_limit = conc

@pytest.mark.asyncio
async def test_rpm_budget_enforced():
    lim = Limiter()
    t = FakeToken(rpm=2, conc=10)
    # Two requests should pass immediately
    async with lim.gate(t):
        pass
    async with lim.gate(t):
        pass
    # Third should raise RateLimitError (no wait)
    with pytest.raises(RateLimitError):
        async with lim.gate(t):
            pass

@pytest.mark.asyncio
async def test_rpm_refills_over_time(monkeypatch):
    lim = Limiter()
    t = FakeToken(rpm=60, conc=10)
    # Use time travel: run ~60 requests, then wait a tick
    for _ in range(60):
        async with lim.gate(t):
            pass
    with pytest.raises(RateLimitError):
        async with lim.gate(t):
            pass

@pytest.mark.asyncio
async def test_concurrency_cap():
    lim = Limiter()
    t = FakeToken(rpm=1000, conc=1)
    released = asyncio.Event()

    async def holder():
        async with lim.gate(t):
            await released.wait()

    h = asyncio.create_task(holder())
    await asyncio.sleep(0.01)  # let holder acquire
    with pytest.raises(ConcurrencyError):
        async with lim.gate(t):
            pass
    released.set()
    await h

@pytest.mark.asyncio
async def test_concurrency_released_on_exception():
    lim = Limiter()
    t = FakeToken(rpm=1000, conc=1)
    with pytest.raises(RuntimeError):
        async with lim.gate(t):
            raise RuntimeError("boom")
    # Slot should be free — this should not raise
    async with lim.gate(t):
        pass
```

- [ ] **Step 2: Run, verify fail**

Run: `uv run pytest tests/unit/test_limits_gate.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement**

```python
# src/ai_gateway/limits/gate.py
import asyncio
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from uuid import UUID
from ai_gateway.errors import RateLimitError, ConcurrencyError

@dataclass
class _Bucket:
    tokens: float
    last: float

@dataclass
class _Slot:
    inflight: int = 0

class Limiter:
    def __init__(self) -> None:
        self._buckets: dict[UUID, _Bucket] = {}
        self._slots: dict[UUID, _Slot] = {}
        self._lock = asyncio.Lock()

    def _take(self, token) -> None:
        now = time.monotonic()
        b = self._buckets.get(token.id)
        if b is None:
            b = _Bucket(tokens=float(token.rpm_limit), last=now)
            self._buckets[token.id] = b
        # refill
        elapsed = now - b.last
        b.tokens = min(token.rpm_limit, b.tokens + elapsed * (token.rpm_limit / 60.0))
        b.last = now
        if b.tokens < 1.0:
            # seconds until one token accrues
            need = 1.0 - b.tokens
            retry_after = max(1, int(need * 60.0 / token.rpm_limit) + 1)
            raise RateLimitError("rpm limit exceeded", retry_after=retry_after)
        b.tokens -= 1.0

    def _acquire_slot(self, token) -> None:
        s = self._slots.get(token.id)
        if s is None:
            s = _Slot()
            self._slots[token.id] = s
        if s.inflight >= token.concurrency_limit:
            raise ConcurrencyError("concurrency cap reached")
        s.inflight += 1

    def _release_slot(self, token) -> None:
        s = self._slots.get(token.id)
        if s is not None and s.inflight > 0:
            s.inflight -= 1

    @asynccontextmanager
    async def gate(self, token):
        async with self._lock:
            self._take(token)
            self._acquire_slot(token)
        try:
            yield
        finally:
            async with self._lock:
                self._release_slot(token)
```

- [ ] **Step 4: Run, verify pass**

Run: `uv run pytest tests/unit/test_limits_gate.py -v`
Expected: 4 passed.

- [ ] **Step 5: Commit**

```bash
git add src/ai_gateway/limits/__init__.py src/ai_gateway/limits/gate.py tests/unit/test_limits_gate.py
git commit -m "feat(limits): token-bucket RPM and concurrency semaphore"
```

---

## Phase 4 — Metering parsers

### Task 11: UsageSnapshot dataclass

**Files:**
- Create: `src/ai_gateway/metering/__init__.py` (empty)
- Create: `src/ai_gateway/metering/snapshot.py`

- [ ] **Step 1: Implement snapshot**

```python
# src/ai_gateway/metering/snapshot.py
from dataclasses import dataclass, field

@dataclass
class UsageSnapshot:
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
```

- [ ] **Step 2: Commit**

```bash
git add src/ai_gateway/metering/__init__.py src/ai_gateway/metering/snapshot.py
git commit -m "feat(metering): UsageSnapshot dataclass"
```

---

### Task 12: OpenAI SSE parser

**Files:**
- Create: `src/ai_gateway/metering/parsers.py`
- Create: `tests/fixtures/sse/openai_basic.bin`
- Create: `tests/fixtures/sse/openai_cached.bin`
- Create: `tests/unit/test_parsers_openai.py`

- [ ] **Step 1: Create fixture — basic stream**

Write to `tests/fixtures/sse/openai_basic.bin` (bytes — can be written via `open('wb')` in a one-off helper or captured from a real call):

```
data: {"id":"a","choices":[{"delta":{"content":"Hello"}}]}

data: {"id":"a","choices":[{"delta":{"content":" world"}}]}

data: {"id":"a","choices":[],"usage":{"prompt_tokens":7,"completion_tokens":2,"prompt_tokens_details":{"cached_tokens":0}}}

data: [DONE]

```

(Note the trailing blank line after each event. Save with Unix newlines.)

- [ ] **Step 2: Create fixture — cached stream**

Write to `tests/fixtures/sse/openai_cached.bin`:

```
data: {"id":"b","choices":[{"delta":{"content":"Hi"}}]}

data: {"id":"b","choices":[],"usage":{"prompt_tokens":100,"completion_tokens":5,"prompt_tokens_details":{"cached_tokens":80}}}

data: [DONE]

```

- [ ] **Step 3: Write failing test**

```python
# tests/unit/test_parsers_openai.py
from pathlib import Path
import pytest
from ai_gateway.metering.parsers import OpenAIUsageParser

FIX = Path(__file__).parent.parent / "fixtures" / "sse"

def _feed_in_chunks(parser, data: bytes, chunk_size: int = 7):
    for i in range(0, len(data), chunk_size):
        parser.feed(data[i : i + chunk_size])

def test_basic():
    p = OpenAIUsageParser()
    _feed_in_chunks(p, FIX.joinpath("openai_basic.bin").read_bytes())
    s = p.snapshot()
    assert s.input_tokens == 7
    assert s.output_tokens == 2
    assert s.cache_read_tokens == 0

def test_cached():
    p = OpenAIUsageParser()
    _feed_in_chunks(p, FIX.joinpath("openai_cached.bin").read_bytes())
    s = p.snapshot()
    assert s.input_tokens == 100
    assert s.output_tokens == 5
    assert s.cache_read_tokens == 80

def test_truncated_returns_partial():
    p = OpenAIUsageParser()
    data = FIX.joinpath("openai_basic.bin").read_bytes()
    p.feed(data[: len(data) // 2])
    s = p.snapshot()
    # No usage event seen yet, so fields stay None
    assert s.input_tokens is None

def test_malformed_json_does_not_raise():
    p = OpenAIUsageParser()
    p.feed(b"data: {bad json}\n\ndata: [DONE]\n\n")
    # Should not raise; snapshot fields are None
    assert p.snapshot().input_tokens is None
```

- [ ] **Step 4: Run, verify fail**

Run: `uv run pytest tests/unit/test_parsers_openai.py -v`
Expected: FAIL.

- [ ] **Step 5: Implement parser skeleton + OpenAI**

```python
# src/ai_gateway/metering/parsers.py
import json
import logging
from abc import ABC, abstractmethod
from ai_gateway.metering.snapshot import UsageSnapshot

log = logging.getLogger(__name__)

class UsageParser(ABC):
    def __init__(self) -> None:
        self._buffer = bytearray()
        self._snapshot = UsageSnapshot()
        self._broken = False

    def feed(self, chunk: bytes) -> None:
        if self._broken:
            return
        try:
            self._buffer.extend(chunk)
            while True:
                idx = self._buffer.find(b"\n\n")
                if idx < 0:
                    break
                raw_event = bytes(self._buffer[:idx])
                del self._buffer[: idx + 2]
                self._handle_event(raw_event)
        except Exception:
            log.exception("parser failed; ceasing updates for this stream")
            self._broken = True

    def snapshot(self) -> UsageSnapshot:
        return self._snapshot

    @abstractmethod
    def _handle_event(self, raw: bytes) -> None: ...

    @staticmethod
    def for_provider(provider: str) -> "UsageParser":
        if provider == "openai":
            return OpenAIUsageParser()
        if provider == "anthropic":
            return AnthropicUsageParser()
        raise ValueError(f"unknown provider: {provider}")


class OpenAIUsageParser(UsageParser):
    def _handle_event(self, raw: bytes) -> None:
        # Each event is one or more "data: ..." lines
        for line in raw.split(b"\n"):
            if not line.startswith(b"data: "):
                continue
            payload = line[len(b"data: "):].strip()
            if payload == b"[DONE]":
                continue
            try:
                obj = json.loads(payload)
            except json.JSONDecodeError:
                continue
            usage = obj.get("usage")
            if isinstance(usage, dict):
                self._snapshot.input_tokens = usage.get("prompt_tokens")
                self._snapshot.output_tokens = usage.get("completion_tokens")
                details = usage.get("prompt_tokens_details") or {}
                if isinstance(details, dict):
                    self._snapshot.cache_read_tokens = details.get("cached_tokens")


class AnthropicUsageParser(UsageParser):
    def _handle_event(self, raw: bytes) -> None:
        # Anthropic events have `event: <name>` + `data: <json>` lines
        event_name = None
        data_payload = None
        for line in raw.split(b"\n"):
            if line.startswith(b"event: "):
                event_name = line[len(b"event: "):].strip().decode("ascii", "ignore")
            elif line.startswith(b"data: "):
                data_payload = line[len(b"data: "):].strip()
        if data_payload is None:
            return
        try:
            obj = json.loads(data_payload)
        except json.JSONDecodeError:
            return
        if event_name == "message_start":
            msg = obj.get("message") or {}
            usage = msg.get("usage") or {}
            if usage:
                self._snapshot.input_tokens = usage.get("input_tokens")
                self._snapshot.output_tokens = usage.get("output_tokens")
                self._snapshot.cache_read_tokens = usage.get("cache_read_input_tokens")
                self._snapshot.cache_write_tokens = usage.get("cache_creation_input_tokens")
        elif event_name == "message_delta":
            usage = obj.get("usage") or {}
            if "output_tokens" in usage:
                self._snapshot.output_tokens = usage.get("output_tokens")
```

- [ ] **Step 6: Run, verify pass**

Run: `uv run pytest tests/unit/test_parsers_openai.py -v`
Expected: 4 passed.

- [ ] **Step 7: Commit**

```bash
git add src/ai_gateway/metering/parsers.py tests/fixtures/sse/openai_* tests/unit/test_parsers_openai.py
git commit -m "feat(metering): OpenAI SSE usage parser"
```

---

### Task 13: Anthropic SSE parser

**Files:**
- Create: `tests/fixtures/sse/anthropic_basic.bin`
- Create: `tests/fixtures/sse/anthropic_cached.bin`
- Create: `tests/unit/test_parsers_anthropic.py`

- [ ] **Step 1: Create fixture — basic stream**

Write to `tests/fixtures/sse/anthropic_basic.bin`:

```
event: message_start
data: {"type":"message_start","message":{"id":"msg_1","usage":{"input_tokens":12,"output_tokens":1,"cache_read_input_tokens":0,"cache_creation_input_tokens":0}}}

event: content_block_delta
data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"Hello"}}

event: message_delta
data: {"type":"message_delta","usage":{"output_tokens":6}}

event: message_stop
data: {"type":"message_stop"}

```

- [ ] **Step 2: Create fixture — cached stream**

Write to `tests/fixtures/sse/anthropic_cached.bin`:

```
event: message_start
data: {"type":"message_start","message":{"id":"msg_2","usage":{"input_tokens":200,"output_tokens":1,"cache_read_input_tokens":150,"cache_creation_input_tokens":50}}}

event: message_delta
data: {"type":"message_delta","usage":{"output_tokens":20}}

event: message_stop
data: {"type":"message_stop"}

```

- [ ] **Step 3: Write failing test**

```python
# tests/unit/test_parsers_anthropic.py
from pathlib import Path
from ai_gateway.metering.parsers import AnthropicUsageParser

FIX = Path(__file__).parent.parent / "fixtures" / "sse"

def _feed_in_chunks(parser, data: bytes, chunk_size: int = 9):
    for i in range(0, len(data), chunk_size):
        parser.feed(data[i : i + chunk_size])

def test_basic():
    p = AnthropicUsageParser()
    _feed_in_chunks(p, FIX.joinpath("anthropic_basic.bin").read_bytes())
    s = p.snapshot()
    assert s.input_tokens == 12
    assert s.output_tokens == 6
    assert s.cache_read_tokens == 0
    assert s.cache_write_tokens == 0

def test_cached():
    p = AnthropicUsageParser()
    _feed_in_chunks(p, FIX.joinpath("anthropic_cached.bin").read_bytes())
    s = p.snapshot()
    assert s.input_tokens == 200
    assert s.output_tokens == 20
    assert s.cache_read_tokens == 150
    assert s.cache_write_tokens == 50

def test_truncated_keeps_message_start_values():
    p = AnthropicUsageParser()
    data = FIX.joinpath("anthropic_basic.bin").read_bytes()
    # Feed only the message_start event and some of the next
    cutoff = data.index(b"event: message_delta")
    p.feed(data[:cutoff])
    s = p.snapshot()
    assert s.input_tokens == 12
    assert s.output_tokens == 1   # from message_start, pre-delta
```

- [ ] **Step 4: Run, verify pass**

Run: `uv run pytest tests/unit/test_parsers_anthropic.py -v`
Expected: 3 passed (parser already implemented in Task 12).

- [ ] **Step 5: Commit**

```bash
git add tests/fixtures/sse/anthropic_* tests/unit/test_parsers_anthropic.py
git commit -m "test(metering): Anthropic SSE parser fixtures and tests"
```

---

## Phase 5 — Upstream

### Task 14: Request builder

**Files:**
- Create: `src/ai_gateway/upstream/__init__.py` (empty)
- Create: `src/ai_gateway/upstream/request_builder.py`
- Create: `tests/unit/test_request_builder.py`

- [ ] **Step 1: Write failing test**

```python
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
```

- [ ] **Step 2: Run, verify fail**

Run: `uv run pytest tests/unit/test_request_builder.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement**

```python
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
            body["stream_options"] = {"include_usage": True}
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
```

- [ ] **Step 4: Run, verify pass**

Run: `uv run pytest tests/unit/test_request_builder.py -v`
Expected: 5 passed.

- [ ] **Step 5: Commit**

```bash
git add src/ai_gateway/upstream/__init__.py src/ai_gateway/upstream/request_builder.py tests/unit/test_request_builder.py
git commit -m "feat(upstream): request builder"
```

---

### Task 15: httpx client wrapper

**Files:**
- Create: `src/ai_gateway/upstream/client.py`

- [ ] **Step 1: Implement client**

```python
# src/ai_gateway/upstream/client.py
from contextlib import asynccontextmanager
import httpx
from ai_gateway.errors import UpstreamError
from ai_gateway.upstream.request_builder import UpstreamRequest

_client: httpx.AsyncClient | None = None

def init(connect_timeout_s: float = 5.0, read_timeout_s: float = 300.0) -> None:
    global _client
    _client = httpx.AsyncClient(
        timeout=httpx.Timeout(connect=connect_timeout_s, read=read_timeout_s, write=30.0, pool=30.0),
        http2=True,
    )

async def close() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None

def _client_or_raise() -> httpx.AsyncClient:
    if _client is None:
        raise RuntimeError("upstream client not initialized")
    return _client

async def post(req: UpstreamRequest) -> httpx.Response:
    try:
        return await _client_or_raise().post(req.url, headers=req.headers, json=req.json_body)
    except httpx.ConnectError as e:
        raise UpstreamError(502, str(e).encode(), error_code="upstream_unreachable") from e
    except httpx.TimeoutException as e:
        raise UpstreamError(504, b"upstream timeout", error_code="upstream_unreachable") from e

@asynccontextmanager
async def stream(req: UpstreamRequest):
    c = _client_or_raise()
    try:
        async with c.stream("POST", req.url, headers=req.headers, json=req.json_body) as resp:
            yield resp
    except httpx.ConnectError as e:
        raise UpstreamError(502, str(e).encode(), error_code="upstream_unreachable") from e
    except httpx.TimeoutException as e:
        raise UpstreamError(504, b"upstream timeout", error_code="upstream_unreachable") from e
```

- [ ] **Step 2: Smoke-check import**

Run: `uv run python -c "from ai_gateway.upstream import client; print('ok')"`
Expected: `ok`.

- [ ] **Step 3: Commit**

```bash
git add src/ai_gateway/upstream/client.py
git commit -m "feat(upstream): httpx-based forwarder"
```

---

## Phase 6 — Metering

### Task 16: Best-effort usage writer

**Files:**
- Create: `src/ai_gateway/metering/writer.py`
- Create: `tests/integration/test_metering_writer.py`

- [ ] **Step 1: Write failing test**

```python
# tests/integration/test_metering_writer.py
import pytest
from uuid import uuid4
from sqlalchemy import select
from ai_gateway.metering.writer import write_usage, UsageRowPayload
from ai_gateway.metering.snapshot import UsageSnapshot
from ai_gateway.db import UsageEvent

@pytest.mark.asyncio
async def test_writes_happy_path(session, db_inited):
    payload = UsageRowPayload(
        token_id=uuid4(), subject="student:a", session_id=None,
        provider="anthropic", model_canonical="m", azure_deployment="https://x",
        status=200, stream=True,
        usage=UsageSnapshot(input_tokens=7, output_tokens=2, cache_read_tokens=0, cache_write_tokens=0),
        latency_ms=42, error_code=None,
    )
    await write_usage(payload)
    rows = (await session.execute(select(UsageEvent))).scalars().all()
    assert len(rows) == 1
    assert rows[0].input_tokens == 7

@pytest.mark.asyncio
async def test_logs_on_db_failure(monkeypatch, caplog):
    # Point writer at a bogus DB; it must not raise.
    from ai_gateway.db import session as db_sess
    db_sess.init("postgresql+asyncpg://bad:bad@127.0.0.1:1/nope")
    payload = UsageRowPayload(
        token_id=None, subject=None, session_id=None,
        provider="anthropic", model_canonical="m", azure_deployment=None,
        status=401, stream=False,
        usage=UsageSnapshot(),
        latency_ms=1, error_code=None,
    )
    # must not raise
    await write_usage(payload)
    assert any("metering write failed" in r.message for r in caplog.records)
```

- [ ] **Step 2: Run, verify fail**

Run: `uv run pytest tests/integration/test_metering_writer.py -v`
Expected: FAIL (module missing).

- [ ] **Step 3: Implement writer**

```python
# src/ai_gateway/metering/writer.py
import logging
from dataclasses import asdict, dataclass
from uuid import UUID
from sqlalchemy import text
from ai_gateway.db import UsageEvent
from ai_gateway.db import session as db_session
from ai_gateway.metering.snapshot import UsageSnapshot

log = logging.getLogger(__name__)

@dataclass
class UsageRowPayload:
    token_id: UUID | None
    subject: str | None
    session_id: str | None
    provider: str
    model_canonical: str
    azure_deployment: str | None
    status: int
    stream: bool
    usage: UsageSnapshot
    latency_ms: int
    error_code: str | None

async def write_usage(p: UsageRowPayload, *, statement_timeout_ms: int = 2000) -> None:
    try:
        async with db_session.session() as s:
            await s.execute(text(f"SET LOCAL statement_timeout = {int(statement_timeout_ms)}"))
            s.add(UsageEvent(
                token_id=p.token_id, subject=p.subject, session_id=p.session_id,
                provider=p.provider, model_canonical=p.model_canonical,
                azure_deployment=p.azure_deployment, status=p.status, stream=p.stream,
                input_tokens=p.usage.input_tokens, output_tokens=p.usage.output_tokens,
                cache_read_tokens=p.usage.cache_read_tokens,
                cache_write_tokens=p.usage.cache_write_tokens,
                latency_ms=p.latency_ms, error_code=p.error_code,
            ))
            await s.commit()
    except Exception as e:
        log.error("metering write failed", extra={"payload": _safe_payload(p), "error": str(e)})

def _safe_payload(p: UsageRowPayload) -> dict:
    d = asdict(p)
    if d["token_id"] is not None:
        d["token_id"] = str(d["token_id"])
    return d
```

- [ ] **Step 4: Run, verify pass**

Run: `uv run pytest tests/integration/test_metering_writer.py -v`
Expected: 2 passed.

- [ ] **Step 5: Commit**

```bash
git add src/ai_gateway/metering/writer.py tests/integration/test_metering_writer.py
git commit -m "feat(metering): best-effort usage row writer"
```

---

### Task 17: Streaming tee generator

**Files:**
- Create: `src/ai_gateway/metering/tee.py`
- Create: `tests/integration/test_tee.py`

- [ ] **Step 1: Write failing test**

```python
# tests/integration/test_tee.py
import asyncio
import pytest
from unittest.mock import AsyncMock, MagicMock
from ai_gateway.metering.tee import tee_stream
from ai_gateway.metering.snapshot import UsageSnapshot

class FakeResp:
    def __init__(self, chunks, *, raise_at=None):
        self.chunks = chunks
        self.raise_at = raise_at
        self.closed = False
    async def aiter_raw(self):
        import httpx
        for i, c in enumerate(self.chunks):
            if self.raise_at == i:
                raise httpx.ReadError("boom")
            yield c
    async def aclose(self):
        self.closed = True

class FakeParser:
    def __init__(self): self.fed = []
    def feed(self, c): self.fed.append(c)
    def snapshot(self): return UsageSnapshot(input_tokens=1, output_tokens=2)

@pytest.mark.asyncio
async def test_forwards_and_parses_then_writes(monkeypatch):
    writes = []
    async def fake_write(p, **kw):
        writes.append(p)
    monkeypatch.setattr("ai_gateway.metering.tee.write_usage", fake_write)

    resp = FakeResp([b"hello", b" world"])
    gen = tee_stream(
        upstream_resp=resp, parser=FakeParser(),
        token_id=None, subject="s", session_id=None,
        provider="anthropic", model_canonical="m", azure_deployment="u",
        started_monotonic=0.0, stream=True,
    )
    out = b"".join([c async for c in gen])
    assert out == b"hello world"
    assert resp.closed
    assert len(writes) == 1
    assert writes[0].status == 200
    assert writes[0].usage.input_tokens == 1

@pytest.mark.asyncio
async def test_upstream_stream_error_recorded(monkeypatch):
    writes = []
    async def fake_write(p, **kw): writes.append(p)
    monkeypatch.setattr("ai_gateway.metering.tee.write_usage", fake_write)

    resp = FakeResp([b"hi"], raise_at=1)
    # Insert a real chunk then raise on the next iteration
    resp.chunks = [b"hi", b"x"]
    gen = tee_stream(
        upstream_resp=resp, parser=FakeParser(),
        token_id=None, subject=None, session_id=None,
        provider="anthropic", model_canonical="m", azure_deployment="u",
        started_monotonic=0.0, stream=True,
    )
    collected = []
    with pytest.raises(Exception):
        async for c in gen:
            collected.append(c)
    assert writes[0].error_code == "upstream_stream_error"
    assert writes[0].status == 502

@pytest.mark.asyncio
async def test_client_disconnect_recorded(monkeypatch):
    writes = []
    async def fake_write(p, **kw): writes.append(p)
    monkeypatch.setattr("ai_gateway.metering.tee.write_usage", fake_write)

    resp = FakeResp([b"a", b"b", b"c"])
    gen = tee_stream(
        upstream_resp=resp, parser=FakeParser(),
        token_id=None, subject=None, session_id=None,
        provider="anthropic", model_canonical="m", azure_deployment="u",
        started_monotonic=0.0, stream=True,
    )
    it = gen.__aiter__()
    await it.__anext__()
    # Simulate Starlette cancelling the generator
    await gen.aclose()
    # write still happened
    assert writes and writes[0].error_code == "client_disconnect"
```

- [ ] **Step 2: Run, verify fail**

Run: `uv run pytest tests/integration/test_tee.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement tee**

```python
# src/ai_gateway/metering/tee.py
import asyncio
import time
from uuid import UUID
import httpx
from ai_gateway.metering.parsers import UsageParser
from ai_gateway.metering.writer import UsageRowPayload, write_usage

async def tee_stream(
    *, upstream_resp, parser: UsageParser,
    token_id: UUID | None, subject: str | None, session_id: str | None,
    provider: str, model_canonical: str, azure_deployment: str | None,
    started_monotonic: float, stream: bool,
):
    status = 200
    error_code: str | None = None
    try:
        async for raw in upstream_resp.aiter_raw():
            parser.feed(raw)
            yield raw
    except httpx.StreamError:
        status = 502
        error_code = "upstream_stream_error"
        raise
    except asyncio.CancelledError:
        error_code = "client_disconnect"
        raise
    except GeneratorExit:
        error_code = error_code or "client_disconnect"
        raise
    finally:
        await upstream_resp.aclose()
        await write_usage(UsageRowPayload(
            token_id=token_id, subject=subject, session_id=session_id,
            provider=provider, model_canonical=model_canonical,
            azure_deployment=azure_deployment, status=status, stream=stream,
            usage=parser.snapshot(),
            latency_ms=int((time.monotonic() - started_monotonic) * 1000),
            error_code=error_code,
        ))
```

- [ ] **Step 4: Run, verify pass**

Run: `uv run pytest tests/integration/test_tee.py -v`
Expected: 3 passed.

- [ ] **Step 5: Commit**

```bash
git add src/ai_gateway/metering/tee.py tests/integration/test_tee.py
git commit -m "feat(metering): streaming tee generator with failure capture"
```

---

## Phase 7 — Routes

### Task 18: Ops endpoints

**Files:**
- Create: `src/ai_gateway/routes/__init__.py` (empty)
- Create: `src/ai_gateway/routes/ops.py`
- Create: `tests/integration/test_ops.py`

- [ ] **Step 1: Write failing test**

```python
# tests/integration/test_ops.py
import pytest
from fastapi.testclient import TestClient
from ai_gateway.main import build_app
from ai_gateway.db import session as db_session
from ai_gateway.db import ModelDeployment

def test_healthz(db_inited):
    app = build_app()
    c = TestClient(app)
    r = c.get("/healthz")
    assert r.status_code == 200

@pytest.mark.asyncio
async def test_readyz_requires_active_deployment(db_inited, session):
    app = build_app()
    c = TestClient(app)
    r = c.get("/readyz")
    assert r.status_code == 503  # no deployments yet

    session.add(ModelDeployment(canonical="m", provider="anthropic",
                                azure_base_url="u", azure_api_version="v",
                                azure_key_ref="K", active=True))
    await session.commit()

    r = c.get("/readyz")
    assert r.status_code == 200

def test_metrics(db_inited):
    app = build_app()
    c = TestClient(app)
    r = c.get("/metrics")
    assert r.status_code == 200
    assert "text/plain" in r.headers["content-type"]
```

- [ ] **Step 2: Run, verify fail**

Run: `uv run pytest tests/integration/test_ops.py -v`
Expected: FAIL.

- [ ] **Step 3: Implement ops routes**

```python
# src/ai_gateway/routes/ops.py
from fastapi import APIRouter, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import select, text
from ai_gateway.db import ModelDeployment
from ai_gateway.db import session as db_session

router = APIRouter()

@router.get("/healthz")
async def healthz():
    return {"status": "ok"}

@router.get("/readyz")
async def readyz():
    try:
        async with db_session.session() as s:
            await s.execute(text("SELECT 1"))
            row = (await s.execute(
                select(ModelDeployment).where(ModelDeployment.active == True).limit(1)  # noqa: E712
            )).scalar_one_or_none()
            if row is None:
                return Response('{"status":"no active deployments"}', status_code=503, media_type="application/json")
            return {"status": "ready"}
    except Exception as e:
        return Response(f'{{"status":"db_error","error":"{e}"}}', status_code=503, media_type="application/json")

@router.get("/metrics")
async def metrics():
    return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)
```

- [ ] **Step 4: Create minimal `main.py` skeleton**

```python
# src/ai_gateway/main.py
from fastapi import FastAPI
from ai_gateway.config import Settings, load_azure_keys
from ai_gateway.db import session as db_session
from ai_gateway.upstream import client as upstream_client
from ai_gateway.routes import ops

def build_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    db_session.init(settings.db_url)
    upstream_client.init(settings.upstream_connect_timeout_s, settings.upstream_read_timeout_s)
    app = FastAPI(title="ai-gateway")
    app.state.azure_keys = load_azure_keys(settings.secrets_file)
    app.state.settings = settings
    app.include_router(ops.router)
    return app

def run() -> None:
    import uvicorn
    s = Settings()
    uvicorn.run("ai_gateway.main:build_app", factory=True, host=s.bind_host, port=s.bind_port)
```

- [ ] **Step 5: Run, verify pass**

Run: `uv run pytest tests/integration/test_ops.py -v`
Expected: 3 passed.

- [ ] **Step 6: Commit**

```bash
git add src/ai_gateway/routes/__init__.py src/ai_gateway/routes/ops.py src/ai_gateway/main.py tests/integration/test_ops.py
git commit -m "feat(routes): ops endpoints and app factory"
```

---

### Task 19: Shared handler orchestration

**Files:**
- Create: `src/ai_gateway/routes/_handler.py`

- [ ] **Step 1: Implement the shared handler**

This module contains one function both provider routes call. It does the whole lifecycle from Section 3 of the spec.

```python
# src/ai_gateway/routes/_handler.py
import json
import time
from typing import Literal
from fastapi import Request
from fastapi.responses import Response, StreamingResponse
from ai_gateway.auth.tokens import authenticate
from ai_gateway.auth.resolver import resolve_model
from ai_gateway.db import session as db_session
from ai_gateway.errors import (
    AuthError, AllowlistError, ModelError, RateLimitError, ConcurrencyError, UpstreamError, GatewayError,
)
from ai_gateway.limits.gate import Limiter
from ai_gateway.metering.parsers import UsageParser
from ai_gateway.metering.snapshot import UsageSnapshot
from ai_gateway.metering.tee import tee_stream
from ai_gateway.metering.writer import UsageRowPayload, write_usage
from ai_gateway.upstream import client as upstream_client
from ai_gateway.upstream.request_builder import build_upstream_request

_limiter = Limiter()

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

    # Auth + model resolution (share one DB session)
    try:
        async with db_session.session() as s:
            token = await authenticate(request.headers.get("authorization"), session=s)
            raw_body = await request.body()
            try:
                body = json.loads(raw_body or b"{}")
            except json.JSONDecodeError:
                raise ModelError("request body is not valid JSON")
            deployment = await resolve_model(token, body, route_provider=route_provider, session=s)
    except GatewayError as e:
        if isinstance(e, (AllowlistError, ModelError)):
            # record event even though we didn't go upstream
            await write_usage(UsageRowPayload(
                token_id=getattr(locals().get("token"), "id", None),
                subject=getattr(locals().get("token"), "subject", None),
                session_id=session_id,
                provider=route_provider,
                model_canonical=(locals().get("body", {}) or {}).get("model", "") or "",
                azure_deployment=None, status=e.status_code, stream=False,
                usage=UsageSnapshot(),
                latency_ms=int((time.monotonic() - started) * 1000),
                error_code=e.error_code or type(e).__name__.lower(),
            ))
        return _error_response(e)

    # Limits
    try:
        async with _limiter.gate(token):
            req = build_upstream_request(
                deployment=deployment, body=body, path_tail=path_tail,
                incoming_headers=dict(request.headers),
                azure_keys=request.app.state.azure_keys,
            )
            stream_requested = bool(body.get("stream"))

            if not stream_requested:
                try:
                    upstream_resp = await upstream_client.post(req)
                except UpstreamError as e:
                    await write_usage(UsageRowPayload(
                        token_id=token.id, subject=token.subject, session_id=session_id,
                        provider=route_provider, model_canonical=deployment.canonical,
                        azure_deployment=deployment.azure_base_url,
                        status=e.status_code, stream=False, usage=UsageSnapshot(),
                        latency_ms=int((time.monotonic() - started) * 1000),
                        error_code=e.error_code,
                    ))
                    return _error_response(e)

                snap = await _parse_usage_from_body(upstream_resp.content, route_provider)
                error_code = None
                if upstream_resp.status_code >= 500:
                    error_code = "upstream_5xx"
                elif upstream_resp.status_code >= 400:
                    error_code = "upstream_4xx"
                await write_usage(UsageRowPayload(
                    token_id=token.id, subject=token.subject, session_id=session_id,
                    provider=route_provider, model_canonical=deployment.canonical,
                    azure_deployment=deployment.azure_base_url,
                    status=upstream_resp.status_code, stream=False, usage=snap,
                    latency_ms=int((time.monotonic() - started) * 1000),
                    error_code=error_code,
                ))
                return Response(
                    content=upstream_resp.content,
                    status_code=upstream_resp.status_code,
                    media_type=upstream_resp.headers.get("content-type", "application/json"),
                )

            # Streaming path
            ctx = upstream_client.stream(req)
            upstream_resp = await ctx.__aenter__()
            if upstream_resp.status_code >= 400:
                # Read full error body and return non-stream
                body_bytes = await upstream_resp.aread()
                await ctx.__aexit__(None, None, None)
                err_code = "upstream_5xx" if upstream_resp.status_code >= 500 else "upstream_4xx"
                await write_usage(UsageRowPayload(
                    token_id=token.id, subject=token.subject, session_id=session_id,
                    provider=route_provider, model_canonical=deployment.canonical,
                    azure_deployment=deployment.azure_base_url,
                    status=upstream_resp.status_code, stream=True, usage=UsageSnapshot(),
                    latency_ms=int((time.monotonic() - started) * 1000),
                    error_code=err_code,
                ))
                return Response(content=body_bytes, status_code=upstream_resp.status_code,
                                media_type=upstream_resp.headers.get("content-type", "application/json"))

            parser = UsageParser.for_provider(route_provider)
            gen = tee_stream(
                upstream_resp=upstream_resp, parser=parser,
                token_id=token.id, subject=token.subject, session_id=session_id,
                provider=route_provider, model_canonical=deployment.canonical,
                azure_deployment=deployment.azure_base_url,
                started_monotonic=started, stream=True,
            )
            return StreamingResponse(
                gen,
                status_code=upstream_resp.status_code,
                media_type=upstream_resp.headers.get("content-type", "text/event-stream"),
            )
    except (RateLimitError, ConcurrencyError) as e:
        await write_usage(UsageRowPayload(
            token_id=token.id, subject=token.subject, session_id=session_id,
            provider=route_provider, model_canonical=deployment.canonical,
            azure_deployment=deployment.azure_base_url,
            status=e.status_code, stream=False, usage=UsageSnapshot(),
            latency_ms=int((time.monotonic() - started) * 1000),
            error_code=e.error_code,
        ))
        return _error_response(e)
```

- [ ] **Step 2: Sanity check import**

Run: `uv run python -c "from ai_gateway.routes._handler import handle; print('ok')"`
Expected: `ok`.

- [ ] **Step 3: Commit**

```bash
git add src/ai_gateway/routes/_handler.py
git commit -m "feat(routes): shared request handler"
```

---

### Task 20: `/v1/messages` route

**Files:**
- Create: `src/ai_gateway/routes/messages.py`
- Modify: `src/ai_gateway/main.py` (register router)

- [ ] **Step 1: Implement route**

```python
# src/ai_gateway/routes/messages.py
from fastapi import APIRouter, Request
from ai_gateway.routes._handler import handle

router = APIRouter()

@router.post("/v1/messages")
async def messages(request: Request):
    return await handle(request, route_provider="anthropic", path_tail="/v1/messages")
```

- [ ] **Step 2: Register router in `main.py`**

Edit `src/ai_gateway/main.py` — add after `app.include_router(ops.router)`:

```python
from ai_gateway.routes import messages as messages_route
app.include_router(messages_route.router)
```

- [ ] **Step 3: Commit**

```bash
git add src/ai_gateway/routes/messages.py src/ai_gateway/main.py
git commit -m "feat(routes): POST /v1/messages"
```

---

### Task 21: `/v1/chat/completions` route

**Files:**
- Create: `src/ai_gateway/routes/chat_completions.py`
- Modify: `src/ai_gateway/main.py`

- [ ] **Step 1: Implement route**

```python
# src/ai_gateway/routes/chat_completions.py
from fastapi import APIRouter, Request
from ai_gateway.routes._handler import handle

router = APIRouter()

@router.post("/v1/chat/completions")
async def chat_completions(request: Request):
    return await handle(request, route_provider="openai", path_tail="/chat/completions")
```

- [ ] **Step 2: Register**

Edit `src/ai_gateway/main.py`:

```python
from ai_gateway.routes import chat_completions as chat_route
app.include_router(chat_route.router)
```

- [ ] **Step 3: Commit**

```bash
git add src/ai_gateway/routes/chat_completions.py src/ai_gateway/main.py
git commit -m "feat(routes): POST /v1/chat/completions"
```

---

## Phase 8 — Integration tests

### Task 22: Integration test helpers

**Files:**
- Modify: `tests/conftest.py` (add respx fixtures)
- Create: `tests/integration/__init__.py` (empty)
- Create: `tests/integration/_helpers.py`

- [ ] **Step 1: Add respx helpers**

Append to `tests/conftest.py`:

```python
import respx
import pytest

@pytest.fixture
def mock_upstream():
    with respx.mock(assert_all_called=False) as m:
        yield m
```

- [ ] **Step 2: Write `_helpers.py`**

```python
# tests/integration/_helpers.py
from uuid import uuid4
from datetime import datetime, timezone
from ai_gateway.auth.tokens import generate_token, hash_token
from ai_gateway.db import Token, ModelDeployment, TokenModelAllowlist

async def make_token(session, *, rpm=60, conc=2, allowlist=None) -> tuple[str, Token]:
    raw = generate_token()
    t = Token(
        id=uuid4(), token_hash=hash_token(raw), name="t", subject="student:x",
        kind="student", rpm_limit=rpm, concurrency_limit=conc,
    )
    session.add(t); await session.flush()
    if allowlist:
        for m in allowlist:
            session.add(TokenModelAllowlist(token_id=t.id, model=m))
    await session.commit()
    return raw, t

async def make_deployment(session, *, canonical="claude-3", provider="anthropic") -> ModelDeployment:
    d = ModelDeployment(
        canonical=canonical, provider=provider,
        azure_base_url="https://foundry.test/anthropic/deployments/" + canonical,
        azure_api_version="2024-05-01",
        azure_key_ref="K_TEST", active=True,
    )
    session.add(d); await session.commit()
    return d
```

- [ ] **Step 3: Commit**

```bash
git add tests/conftest.py tests/integration/__init__.py tests/integration/_helpers.py
git commit -m "test: integration helpers and respx fixture"
```

---

### Task 23: Messages route integration tests

**Files:**
- Create: `tests/integration/test_messages_route.py`

- [ ] **Step 1: Write tests**

```python
# tests/integration/test_messages_route.py
import pytest
import respx
import httpx
from pathlib import Path
from fastapi.testclient import TestClient
from ai_gateway.main import build_app
from tests.integration._helpers import make_token, make_deployment

FIX = Path(__file__).parent.parent / "fixtures" / "sse"

@pytest.fixture
def app(monkeypatch, db_inited):
    monkeypatch.setenv("GATEWAY_DB_URL",
        "postgresql+asyncpg://gateway:gateway@localhost/gateway_test")
    app = build_app()
    app.state.azure_keys = {"K_TEST": "secret"}
    return app

@pytest.mark.asyncio
async def test_streaming_happy_path(app, session, mock_upstream):
    raw, _ = await make_token(session)
    await make_deployment(session, canonical="claude-3", provider="anthropic")
    body = FIX.joinpath("anthropic_basic.bin").read_bytes()
    mock_upstream.post(url__startswith="https://foundry.test").mock(
        return_value=httpx.Response(200, content=body, headers={"content-type": "text/event-stream"})
    )

    with TestClient(app) as c:
        r = c.post("/v1/messages",
                   headers={"authorization": f"Bearer {raw}"},
                   json={"model": "claude-3", "stream": True, "max_tokens": 10, "messages": []})
        assert r.status_code == 200
        assert r.content == body

    # Verify a usage row was written with correct values
    from sqlalchemy import select
    from ai_gateway.db import UsageEvent
    rows = (await session.execute(select(UsageEvent))).scalars().all()
    assert len(rows) == 1
    row = rows[0]
    assert row.status == 200
    assert row.stream is True
    assert row.input_tokens == 12
    assert row.output_tokens == 6

@pytest.mark.asyncio
async def test_401_no_auth(app, session):
    with TestClient(app) as c:
        r = c.post("/v1/messages", json={"model": "m"})
    assert r.status_code == 401

@pytest.mark.asyncio
async def test_401_unknown_token(app, session):
    with TestClient(app) as c:
        r = c.post("/v1/messages", headers={"authorization": "Bearer glk_unknown"},
                   json={"model": "m"})
    assert r.status_code == 401

@pytest.mark.asyncio
async def test_403_allowlist(app, session, mock_upstream):
    raw, _ = await make_token(session, allowlist=["other-model"])
    await make_deployment(session, canonical="claude-3", provider="anthropic")
    with TestClient(app) as c:
        r = c.post("/v1/messages", headers={"authorization": f"Bearer {raw}"},
                   json={"model": "claude-3"})
    assert r.status_code == 403

@pytest.mark.asyncio
async def test_400_provider_mismatch(app, session, mock_upstream):
    raw, _ = await make_token(session)
    await make_deployment(session, canonical="gpt-x", provider="openai")
    with TestClient(app) as c:
        r = c.post("/v1/messages", headers={"authorization": f"Bearer {raw}"},
                   json={"model": "gpt-x"})
    assert r.status_code == 400

@pytest.mark.asyncio
async def test_upstream_5xx_passes_through(app, session, mock_upstream):
    raw, _ = await make_token(session)
    await make_deployment(session, canonical="claude-3", provider="anthropic")
    mock_upstream.post(url__startswith="https://foundry.test").mock(
        return_value=httpx.Response(503, content=b'{"error":"unavailable"}',
                                    headers={"content-type": "application/json"}))
    with TestClient(app) as c:
        r = c.post("/v1/messages", headers={"authorization": f"Bearer {raw}"},
                   json={"model": "claude-3", "stream": False, "messages": []})
    assert r.status_code == 503
    assert r.content == b'{"error":"unavailable"}'

@pytest.mark.asyncio
async def test_rate_limit(app, session, mock_upstream):
    raw, _ = await make_token(session, rpm=1, conc=1)
    await make_deployment(session, canonical="claude-3", provider="anthropic")
    mock_upstream.post(url__startswith="https://foundry.test").mock(
        return_value=httpx.Response(200, json={"usage": {"input_tokens": 1, "output_tokens": 1}}))
    with TestClient(app) as c:
        r1 = c.post("/v1/messages", headers={"authorization": f"Bearer {raw}"},
                    json={"model": "claude-3"})
        r2 = c.post("/v1/messages", headers={"authorization": f"Bearer {raw}"},
                    json={"model": "claude-3"})
    assert r1.status_code == 200
    assert r2.status_code == 429
    assert "Retry-After" in r2.headers
```

- [ ] **Step 2: Run**

Run: `uv run pytest tests/integration/test_messages_route.py -v`
Expected: all tests pass.

- [ ] **Step 3: Commit**

```bash
git add tests/integration/test_messages_route.py
git commit -m "test(routes): integration tests for /v1/messages"
```

---

### Task 24: Chat completions route integration tests

**Files:**
- Create: `tests/integration/test_chat_completions_route.py`

- [ ] **Step 1: Write tests**

```python
# tests/integration/test_chat_completions_route.py
import json
import pytest
import httpx
from pathlib import Path
from fastapi.testclient import TestClient
from ai_gateway.main import build_app
from tests.integration._helpers import make_token, make_deployment

FIX = Path(__file__).parent.parent / "fixtures" / "sse"

@pytest.fixture
def app(db_inited):
    app = build_app()
    app.state.azure_keys = {"K_TEST": "secret"}
    return app

@pytest.mark.asyncio
async def test_streaming_injects_include_usage(app, session, mock_upstream):
    raw, _ = await make_token(session)
    d = await make_deployment(session, canonical="gpt-x", provider="openai")

    captured = {}
    def record(req):
        captured["body"] = json.loads(req.content)
        return httpx.Response(200, content=FIX.joinpath("openai_basic.bin").read_bytes(),
                              headers={"content-type": "text/event-stream"})
    mock_upstream.post(url__startswith="https://foundry.test").mock(side_effect=record)

    with TestClient(app) as c:
        r = c.post("/v1/chat/completions",
                   headers={"authorization": f"Bearer {raw}"},
                   json={"model": "gpt-x", "stream": True, "messages": []})
        assert r.status_code == 200
    assert captured["body"]["stream_options"] == {"include_usage": True}

@pytest.mark.asyncio
async def test_non_streaming_records_usage(app, session, mock_upstream):
    raw, _ = await make_token(session)
    await make_deployment(session, canonical="gpt-x", provider="openai")
    mock_upstream.post(url__startswith="https://foundry.test").mock(
        return_value=httpx.Response(200, json={
            "id": "a", "choices": [],
            "usage": {"prompt_tokens": 11, "completion_tokens": 3,
                      "prompt_tokens_details": {"cached_tokens": 8}}}))
    with TestClient(app) as c:
        r = c.post("/v1/chat/completions",
                   headers={"authorization": f"Bearer {raw}"},
                   json={"model": "gpt-x", "stream": False, "messages": []})
    assert r.status_code == 200

    from sqlalchemy import select
    from ai_gateway.db import UsageEvent
    rows = (await session.execute(select(UsageEvent))).scalars().all()
    assert len(rows) == 1
    assert rows[0].input_tokens == 11
    assert rows[0].output_tokens == 3
    assert rows[0].cache_read_tokens == 8
```

- [ ] **Step 2: Run**

Run: `uv run pytest tests/integration/test_chat_completions_route.py -v`
Expected: 2 passed.

- [ ] **Step 3: Commit**

```bash
git add tests/integration/test_chat_completions_route.py
git commit -m "test(routes): integration tests for /v1/chat/completions"
```

---

## Phase 9 — Admin TUI

### Task 25: Textual app scaffold + token list screen

**Files:**
- Create: `src/ai_gateway/tui/__init__.py` (empty)
- Create: `src/ai_gateway/tui/queries.py`
- Create: `src/ai_gateway/tui/app.py`
- Create: `src/ai_gateway/tui/screens/__init__.py` (empty)
- Create: `src/ai_gateway/tui/screens/tokens.py`
- Create: `src/ai_gateway/cli.py`

- [ ] **Step 1: Query helpers**

```python
# src/ai_gateway/tui/queries.py
from sqlalchemy import select
from ai_gateway.db import session as db_session
from ai_gateway.db import Token, ModelDeployment, UsageEvent, TokenModelAllowlist

async def list_tokens() -> list[Token]:
    async with db_session.session() as s:
        return list((await s.execute(select(Token).order_by(Token.created_at.desc()))).scalars())

async def list_models() -> list[ModelDeployment]:
    async with db_session.session() as s:
        return list((await s.execute(select(ModelDeployment).order_by(ModelDeployment.canonical))).scalars())

async def recent_usage(limit: int = 200) -> list[UsageEvent]:
    async with db_session.session() as s:
        return list((await s.execute(
            select(UsageEvent).order_by(UsageEvent.ts.desc()).limit(limit)
        )).scalars())

async def revoke_token(token_id) -> None:
    from datetime import datetime, timezone
    async with db_session.session() as s:
        t = await s.get(Token, token_id)
        if t:
            t.revoked_at = datetime.now(timezone.utc)
            await s.commit()

async def insert_token(**kwargs) -> None:
    async with db_session.session() as s:
        s.add(Token(**kwargs))
        await s.commit()
```

- [ ] **Step 2: Tokens screen**

```python
# src/ai_gateway/tui/screens/tokens.py
from textual.app import ComposeResult
from textual.screen import Screen
from textual.widgets import DataTable, Footer, Header, Static
from textual.binding import Binding
from ai_gateway.tui import queries

class TokensScreen(Screen):
    BINDINGS = [
        Binding("a", "add", "Add"),
        Binding("r", "revoke", "Revoke"),
        Binding("e", "edit", "Edit"),
        Binding("u", "usage", "Usage"),
        Binding("q", "app.quit", "Quit"),
        Binding("?", "help", "Help"),
    ]

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        self.table = DataTable()
        self.table.cursor_type = "row"
        self.table.add_columns("Name", "Subject", "Kind", "Course", "RPM", "Conc.", "Revoked?")
        yield self.table
        yield Footer()

    async def on_mount(self) -> None:
        await self._refresh()

    async def _refresh(self) -> None:
        self.table.clear()
        for t in await queries.list_tokens():
            self.table.add_row(
                t.name, t.subject, t.kind, t.course or "",
                str(t.rpm_limit), str(t.concurrency_limit),
                "yes" if t.revoked_at else "",
                key=str(t.id),
            )

    async def action_add(self) -> None:
        from ai_gateway.tui.screens.tokens import AddTokenModal  # (defined below in Task 26)
        await self.app.push_screen(AddTokenModal())

    async def action_revoke(self) -> None:
        row = self.table.cursor_row
        if row is None:
            return
        key = self.table.get_row_at(row)
        # Look up by name match (simpler than tracking UUIDs in the row)
        for t in await queries.list_tokens():
            if t.name == key[0]:
                await queries.revoke_token(t.id)
                await self._refresh()
                return

    def action_edit(self) -> None:
        self.notify("Edit not yet implemented")

    def action_usage(self) -> None:
        self.notify("Usage screen not yet implemented")

    def action_help(self) -> None:
        self.notify("Keys: a add, r revoke, e edit, u usage, q quit")
```

- [ ] **Step 3: App + entry point**

```python
# src/ai_gateway/tui/app.py
from textual.app import App
from ai_gateway.config import Settings
from ai_gateway.db import session as db_session
from ai_gateway.tui.screens.tokens import TokensScreen

class GatewayAdmin(App):
    TITLE = "gateway-admin"
    def on_mount(self) -> None:
        self.push_screen(TokensScreen())

def run() -> None:
    s = Settings()
    db_session.init(s.db_url)
    GatewayAdmin().run()
```

```python
# src/ai_gateway/cli.py
from ai_gateway.tui.app import run as _run

def run() -> None:
    _run()
```

- [ ] **Step 4: Smoke-run the TUI briefly (manual check)**

Run: `uv run gateway-admin` (quit with `q` once it loads).
Expected: TUI launches, shows empty tokens table.

- [ ] **Step 5: Commit**

```bash
git add src/ai_gateway/tui/ src/ai_gateway/cli.py
git commit -m "feat(tui): textual app with tokens screen"
```

---

### Task 26: Add-token modal with raw-token reveal

**Files:**
- Modify: `src/ai_gateway/tui/screens/tokens.py`

- [ ] **Step 1: Append modal**

Add to `src/ai_gateway/tui/screens/tokens.py`:

```python
from textual.widgets import Input, Button, Label
from textual.containers import Vertical, Horizontal
from ai_gateway.auth.tokens import generate_token, hash_token
from uuid import uuid4

class _RawTokenModal(Screen):
    def __init__(self, raw: str):
        super().__init__()
        self.raw = raw
    def compose(self) -> ComposeResult:
        yield Vertical(
            Label("Token created. Copy it now — it won't be shown again."),
            Static(self.raw, id="raw"),
            Button("Close", id="close"),
        )
    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.app.pop_screen()

class AddTokenModal(Screen):
    def compose(self) -> ComposeResult:
        yield Vertical(
            Label("New token"),
            Input(placeholder="name", id="name"),
            Input(placeholder="subject (e.g. student:alice)", id="subject"),
            Input(placeholder="kind (student/dev/service)", id="kind", value="student"),
            Input(placeholder="course (optional)", id="course"),
            Input(placeholder="rpm", id="rpm", value="60"),
            Input(placeholder="concurrency", id="conc", value="2"),
            Horizontal(
                Button("Create", id="create", variant="primary"),
                Button("Cancel", id="cancel"),
            ),
        )

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel":
            self.app.pop_screen(); return
        name = self.query_one("#name", Input).value.strip()
        subject = self.query_one("#subject", Input).value.strip()
        kind = self.query_one("#kind", Input).value.strip() or "student"
        course = self.query_one("#course", Input).value.strip() or None
        rpm = int(self.query_one("#rpm", Input).value or "60")
        conc = int(self.query_one("#conc", Input).value or "2")
        if not name or not subject:
            self.notify("name and subject are required"); return

        raw = generate_token()
        await queries.insert_token(
            id=uuid4(), token_hash=hash_token(raw),
            name=name, subject=subject, kind=kind, course=course,
            rpm_limit=rpm, concurrency_limit=conc,
        )
        self.app.pop_screen()
        await self.app.push_screen(_RawTokenModal(raw))
        # caller screen will re-mount & refresh on next focus
```

Also fix the import at the top of the file so `AddTokenModal` is importable:

```python
# near the top of tokens.py, replace the lazy import in action_add with a direct one:
# (done by the class being defined in the same file)
```

Delete the lazy-import line `from ai_gateway.tui.screens.tokens import AddTokenModal` inside `action_add`; replace with:

```python
    async def action_add(self) -> None:
        await self.app.push_screen(AddTokenModal())
        await self._refresh()
```

- [ ] **Step 2: Smoke-test manually**

Run: `uv run gateway-admin`. Press `a`, fill the form, create, confirm modal shows a `glk_...` token, close, confirm new row appears.

- [ ] **Step 3: Commit**

```bash
git add src/ai_gateway/tui/screens/tokens.py
git commit -m "feat(tui): add-token modal with one-time reveal"
```

---

### Task 27: Models screen

**Files:**
- Create: `src/ai_gateway/tui/screens/models.py`
- Modify: `src/ai_gateway/tui/app.py` (menu between screens)

- [ ] **Step 1: Models screen**

```python
# src/ai_gateway/tui/screens/models.py
from textual.app import ComposeResult
from textual.screen import Screen
from textual.widgets import DataTable, Header, Footer, Input, Button, Label
from textual.containers import Vertical, Horizontal
from textual.binding import Binding
from sqlalchemy import select
from ai_gateway.db import session as db_session
from ai_gateway.db import ModelDeployment
from ai_gateway.tui import queries

class ModelsScreen(Screen):
    BINDINGS = [
        Binding("a", "add", "Add"),
        Binding("t", "toggle_active", "Toggle active"),
        Binding("q", "app.pop_screen", "Back"),
    ]
    def compose(self) -> ComposeResult:
        yield Header()
        self.table = DataTable()
        self.table.cursor_type = "row"
        self.table.add_columns("Canonical", "Provider", "Base URL", "API version", "Key ref", "Active")
        yield self.table
        yield Footer()

    async def on_mount(self) -> None:
        await self._refresh()

    async def _refresh(self) -> None:
        self.table.clear()
        for m in await queries.list_models():
            self.table.add_row(
                m.canonical, m.provider, m.azure_base_url,
                m.azure_api_version, m.azure_key_ref, "yes" if m.active else "no",
            )

    async def action_toggle_active(self) -> None:
        row = self.table.cursor_row
        if row is None: return
        canonical = self.table.get_row_at(row)[0]
        async with db_session.session() as s:
            m = await s.get(ModelDeployment, canonical)
            if m:
                m.active = not m.active
                await s.commit()
        await self._refresh()

    async def action_add(self) -> None:
        await self.app.push_screen(AddModelModal())
        await self._refresh()

class AddModelModal(Screen):
    def compose(self) -> ComposeResult:
        yield Vertical(
            Label("New model deployment"),
            Input(placeholder="canonical (e.g. claude-sonnet-4-6)", id="canonical"),
            Input(placeholder="provider (openai/anthropic)", id="provider"),
            Input(placeholder="azure_base_url", id="url"),
            Input(placeholder="azure_api_version", id="ver"),
            Input(placeholder="azure_key_ref", id="key"),
            Horizontal(Button("Create", id="create"), Button("Cancel", id="cancel")),
        )
    async def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel":
            self.app.pop_screen(); return
        async with db_session.session() as s:
            s.add(ModelDeployment(
                canonical=self.query_one("#canonical", Input).value.strip(),
                provider=self.query_one("#provider", Input).value.strip(),
                azure_base_url=self.query_one("#url", Input).value.strip(),
                azure_api_version=self.query_one("#ver", Input).value.strip(),
                azure_key_ref=self.query_one("#key", Input).value.strip(),
                active=True,
            ))
            await s.commit()
        self.app.pop_screen()
```

- [ ] **Step 2: Add a "go to models" keybind on TokensScreen**

Edit `src/ai_gateway/tui/screens/tokens.py`: append binding `Binding("m", "models", "Models")` and action:

```python
    async def action_models(self) -> None:
        from ai_gateway.tui.screens.models import ModelsScreen
        await self.app.push_screen(ModelsScreen())
```

- [ ] **Step 3: Smoke-test manually** (press `m`, add a model, `t` to toggle, `q` to go back).

- [ ] **Step 4: Commit**

```bash
git add src/ai_gateway/tui/screens/models.py src/ai_gateway/tui/screens/tokens.py
git commit -m "feat(tui): models screen with add and toggle-active"
```

---

### Task 28: Allowlist editor

**Files:**
- Create: `src/ai_gateway/tui/screens/allowlist.py`
- Modify: `src/ai_gateway/tui/screens/tokens.py` (wire `e` to launch it)

- [ ] **Step 1: Screen**

```python
# src/ai_gateway/tui/screens/allowlist.py
from uuid import UUID
from textual.app import ComposeResult
from textual.screen import Screen
from textual.widgets import Checkbox, Header, Footer, Button, Label
from textual.containers import Vertical, Horizontal
from sqlalchemy import select
from ai_gateway.db import session as db_session
from ai_gateway.db import ModelDeployment, TokenModelAllowlist

class AllowlistModal(Screen):
    def __init__(self, token_id: UUID):
        super().__init__()
        self.token_id = token_id
        self._checkboxes: list[tuple[str, Checkbox]] = []

    def compose(self) -> ComposeResult:
        yield Header()
        self.body = Vertical(Label("Allowlist (empty = all allowed)"))
        yield self.body
        yield Horizontal(Button("Save", id="save"), Button("Cancel", id="cancel"))
        yield Footer()

    async def on_mount(self) -> None:
        async with db_session.session() as s:
            models = (await s.execute(select(ModelDeployment))).scalars().all()
            current = {r.model for r in
                       (await s.execute(select(TokenModelAllowlist).where(
                           TokenModelAllowlist.token_id == self.token_id))).scalars()}
        for m in models:
            cb = Checkbox(m.canonical, value=(m.canonical in current))
            self.body.mount(cb)
            self._checkboxes.append((m.canonical, cb))

    async def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel":
            self.app.pop_screen(); return
        chosen = {n for n, cb in self._checkboxes if cb.value}
        async with db_session.session() as s:
            existing = (await s.execute(select(TokenModelAllowlist).where(
                TokenModelAllowlist.token_id == self.token_id))).scalars().all()
            for e in existing:
                if e.model not in chosen:
                    await s.delete(e)
            have = {e.model for e in existing}
            for n in chosen - have:
                s.add(TokenModelAllowlist(token_id=self.token_id, model=n))
            await s.commit()
        self.app.pop_screen()
```

- [ ] **Step 2: Wire `e` on TokensScreen**

Edit `src/ai_gateway/tui/screens/tokens.py`:

```python
    async def action_edit(self) -> None:
        row = self.table.cursor_row
        if row is None: return
        name = self.table.get_row_at(row)[0]
        for t in await queries.list_tokens():
            if t.name == name:
                from ai_gateway.tui.screens.allowlist import AllowlistModal
                await self.app.push_screen(AllowlistModal(t.id))
                await self._refresh()
                return
```

- [ ] **Step 3: Smoke-test** (`e` from tokens list, toggle boxes, save, verify rows in DB).

- [ ] **Step 4: Commit**

```bash
git add src/ai_gateway/tui/screens/allowlist.py src/ai_gateway/tui/screens/tokens.py
git commit -m "feat(tui): allowlist editor"
```

---

### Task 29: Usage screen + CSV export

**Files:**
- Create: `src/ai_gateway/tui/screens/usage.py`
- Modify: `src/ai_gateway/tui/screens/tokens.py` (wire `u`)

- [ ] **Step 1: Screen**

```python
# src/ai_gateway/tui/screens/usage.py
import csv
from io import StringIO
from pathlib import Path
from textual.app import ComposeResult
from textual.screen import Screen
from textual.widgets import DataTable, Header, Footer, Label
from textual.binding import Binding
from ai_gateway.tui import queries

class UsageScreen(Screen):
    BINDINGS = [
        Binding("x", "export_csv", "Export CSV"),
        Binding("q", "app.pop_screen", "Back"),
    ]
    def compose(self) -> ComposeResult:
        yield Header()
        self.table = DataTable()
        self.table.cursor_type = "row"
        self.table.add_columns("ts", "subject", "model", "status", "in", "out", "cr", "cw", "err")
        yield self.table
        self.status = Label("")
        yield self.status
        yield Footer()

    async def on_mount(self) -> None:
        await self._refresh()

    async def _refresh(self) -> None:
        self.table.clear()
        self._rows = await queries.recent_usage(500)
        for e in self._rows:
            self.table.add_row(
                e.ts.strftime("%Y-%m-%d %H:%M:%S"),
                e.subject or "",
                e.model_canonical,
                str(e.status),
                "" if e.input_tokens is None else str(e.input_tokens),
                "" if e.output_tokens is None else str(e.output_tokens),
                "" if e.cache_read_tokens is None else str(e.cache_read_tokens),
                "" if e.cache_write_tokens is None else str(e.cache_write_tokens),
                e.error_code or "",
            )

    async def action_export_csv(self) -> None:
        out = StringIO()
        w = csv.writer(out)
        w.writerow(["ts","subject","session_id","provider","model","status","stream",
                    "in","out","cache_read","cache_write","latency_ms","error_code"])
        for e in self._rows:
            w.writerow([e.ts.isoformat(), e.subject or "", e.session_id or "",
                        e.provider, e.model_canonical, e.status, e.stream,
                        e.input_tokens, e.output_tokens, e.cache_read_tokens,
                        e.cache_write_tokens, e.latency_ms, e.error_code or ""])
        path = Path.home() / "gateway-usage.csv"
        path.write_text(out.getvalue())
        self.status.update(f"Wrote {path}")
```

- [ ] **Step 2: Wire key on TokensScreen**

```python
    async def action_usage(self) -> None:
        from ai_gateway.tui.screens.usage import UsageScreen
        await self.app.push_screen(UsageScreen())
```

- [ ] **Step 3: Commit**

```bash
git add src/ai_gateway/tui/screens/usage.py src/ai_gateway/tui/screens/tokens.py
git commit -m "feat(tui): usage screen and CSV export"
```

---

### Task 30: Status screen

**Files:**
- Create: `src/ai_gateway/tui/screens/status.py`
- Modify: `src/ai_gateway/tui/screens/tokens.py` (wire `s`)

- [ ] **Step 1: Screen**

```python
# src/ai_gateway/tui/screens/status.py
from datetime import datetime, timedelta, timezone
from textual.app import ComposeResult
from textual.screen import Screen
from textual.widgets import Header, Footer, Static
from sqlalchemy import func, select
from ai_gateway.db import session as db_session
from ai_gateway.db import Token, ModelDeployment, UsageEvent

class StatusScreen(Screen):
    BINDINGS = [("q", "app.pop_screen", "Back")]
    def compose(self) -> ComposeResult:
        yield Header()
        self.panel = Static("loading...")
        yield self.panel
        yield Footer()

    async def on_mount(self) -> None:
        one_hour = datetime.now(timezone.utc) - timedelta(hours=1)
        async with db_session.session() as s:
            tokens = (await s.execute(select(func.count(Token.id)))).scalar_one()
            models = (await s.execute(select(func.count(ModelDeployment.canonical)).where(ModelDeployment.active == True))).scalar_one()  # noqa: E712
            requests = (await s.execute(select(func.count(UsageEvent.id)).where(UsageEvent.ts >= one_hour))).scalar_one()
            errors = (await s.execute(select(func.count(UsageEvent.id)).where(
                UsageEvent.ts >= one_hour, UsageEvent.status >= 400
            ))).scalar_one()
            top = (await s.execute(
                select(UsageEvent.subject, func.count(UsageEvent.id).label("n"))
                .where(UsageEvent.ts >= one_hour)
                .group_by(UsageEvent.subject)
                .order_by(func.count(UsageEvent.id).desc())
                .limit(5)
            )).all()
        lines = [
            f"Tokens: {tokens}",
            f"Active models: {models}",
            f"Requests (last 1h): {requests}",
            f"Errors (last 1h): {errors}",
            "",
            "Top consumers (last 1h):",
        ] + [f"  {r.subject or '(anon)'}: {r.n}" for r in top]
        self.panel.update("\n".join(lines))
```

- [ ] **Step 2: Wire on TokensScreen**

```python
    # add binding
    Binding("s", "status", "Status"),
    # and action:
    async def action_status(self) -> None:
        from ai_gateway.tui.screens.status import StatusScreen
        await self.app.push_screen(StatusScreen())
```

- [ ] **Step 3: Commit**

```bash
git add src/ai_gateway/tui/screens/status.py src/ai_gateway/tui/screens/tokens.py
git commit -m "feat(tui): status screen"
```

---

## Phase 10 — Operations

### Task 31: Structured JSON logging

**Files:**
- Create: `src/ai_gateway/logging_conf.py`
- Modify: `src/ai_gateway/main.py`

- [ ] **Step 1: Implement**

```python
# src/ai_gateway/logging_conf.py
import logging
import sys
from pythonjsonlogger import jsonlogger

def configure(level: str = "INFO") -> None:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(jsonlogger.JsonFormatter(
        "%(asctime)s %(name)s %(levelname)s %(message)s",
        rename_fields={"asctime": "ts", "levelname": "level", "name": "logger"},
    ))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level.upper())
```

- [ ] **Step 2: Call in app factory**

Edit `src/ai_gateway/main.py`, at the top of `build_app`:

```python
from ai_gateway.logging_conf import configure as configure_logging
configure_logging()
```

- [ ] **Step 3: Smoke-check**

Run: `uv run python -c "from ai_gateway.main import build_app; build_app()"`
Expected: no errors; any log lines are JSON-formatted.

- [ ] **Step 4: Commit**

```bash
git add src/ai_gateway/logging_conf.py src/ai_gateway/main.py
git commit -m "feat(ops): structured JSON logging"
```

---

### Task 32: Prometheus instrumentation

**Files:**
- Create: `src/ai_gateway/metrics.py`
- Modify: `src/ai_gateway/routes/_handler.py` (increment counters)
- Modify: `src/ai_gateway/metering/writer.py` (failure counter)

- [ ] **Step 1: Define metrics**

```python
# src/ai_gateway/metrics.py
from prometheus_client import Counter, Gauge, Histogram

REQUEST_COUNT = Counter(
    "gateway_requests_total", "Total gateway requests",
    ["route", "provider", "status"],
)
UPSTREAM_LATENCY = Histogram(
    "gateway_upstream_latency_seconds", "Latency from gateway to upstream end",
    ["route", "provider"],
    buckets=(0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60, 120, 300),
)
INFLIGHT = Gauge(
    "gateway_inflight", "In-flight requests per route",
    ["route"],
)
RATE_LIMIT_HITS = Counter(
    "gateway_rate_limit_hits_total", "Total rate-limit rejections",
    ["kind"],  # 'rpm' or 'concurrency'
)
METERING_WRITE_FAILURES = Counter(
    "gateway_metering_write_failures_total", "Usage write failures",
)
```

- [ ] **Step 2: Use in handler**

In `src/ai_gateway/routes/_handler.py`, at the top of the module:

```python
from ai_gateway.metrics import REQUEST_COUNT, UPSTREAM_LATENCY, INFLIGHT, RATE_LIMIT_HITS
```

Wrap the handler body to increment `INFLIGHT`, record the final status via `REQUEST_COUNT.labels(...)`, observe `UPSTREAM_LATENCY`. For rate-limit/concurrency exceptions, call `RATE_LIMIT_HITS.labels(...)`. Best approach: at the top of `handle()`, `INFLIGHT.labels(route=path_tail).inc()` in a `try/finally` that decrements on exit, and in each return point (success and error) record the count + latency.

- [ ] **Step 3: Use in writer**

Edit `src/ai_gateway/metering/writer.py`:

```python
from ai_gateway.metrics import METERING_WRITE_FAILURES
# inside except block in write_usage:
METERING_WRITE_FAILURES.inc()
```

- [ ] **Step 4: Verify /metrics now includes them**

Run the integration test for metrics and assert the new names appear:

```python
# append to tests/integration/test_ops.py
def test_metrics_includes_gateway_series(db_inited):
    from fastapi.testclient import TestClient
    from ai_gateway.main import build_app
    c = TestClient(build_app())
    r = c.get("/metrics")
    text = r.text
    assert "gateway_requests_total" in text
    assert "gateway_upstream_latency_seconds" in text
```

Run: `uv run pytest tests/integration/test_ops.py::test_metrics_includes_gateway_series -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add src/ai_gateway/metrics.py src/ai_gateway/routes/_handler.py src/ai_gateway/metering/writer.py tests/integration/test_ops.py
git commit -m "feat(ops): Prometheus instrumentation"
```

---

### Task 33: systemd unit + secrets example + README runbook

**Files:**
- Create: `ops/ai-gateway.service`
- Create: `ops/secrets.env.example`
- Modify: `README.md`

- [ ] **Step 1: systemd unit**

```ini
# ops/ai-gateway.service
[Unit]
Description=AI Gateway
After=network.target postgresql.service

[Service]
Type=simple
User=gateway
Group=gateway
EnvironmentFile=/etc/ai-gateway/gateway.env
EnvironmentFile=/etc/ai-gateway/secrets.env
WorkingDirectory=/opt/ai-gateway
ExecStartPre=/opt/ai-gateway/.venv/bin/alembic -c /opt/ai-gateway/alembic.ini upgrade head
ExecStart=/opt/ai-gateway/.venv/bin/uvicorn ai_gateway.main:build_app --factory \
    --host 0.0.0.0 --port 8080 --workers 4
Restart=always
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
```

- [ ] **Step 2: Example secrets file**

```bash
# ops/secrets.env.example
# one Azure key per deployment; key names here must match model_deployments.azure_key_ref
AZURE_KEY_CLAUDE_SONNET=replace-me
AZURE_KEY_GPT4O=replace-me
```

- [ ] **Step 3: README runbook**

Append to `README.md`:

```markdown
## Deployment

1. Install the package to `/opt/ai-gateway` with a venv (`uv sync` inside it).
2. Copy `ops/ai-gateway.service` to `/etc/systemd/system/`.
3. Create `/etc/ai-gateway/gateway.env` with at least `GATEWAY_DB_URL`.
4. Copy `ops/secrets.env.example` to `/etc/ai-gateway/secrets.env`, fill in Azure keys, `chmod 0600`.
5. `systemctl daemon-reload && systemctl enable --now ai-gateway`.

## Runbook

- **Rotate Azure key:** edit `/etc/ai-gateway/secrets.env`, `systemctl reload ai-gateway`.
- **Revoke a student token:** `gateway-admin` → Tokens → `r`.
- **Add a model:** TUI → `m` → `a`.
- **Retire a model:** TUI → `m` → `t` (toggle active=false).
- **Diagnose 429s:** TUI → `u` (Usage) → filter by subject → inspect `error_code`.
```

- [ ] **Step 4: Commit**

```bash
git add ops/ README.md
git commit -m "docs: systemd unit, secrets example, and runbook"
```

---

### Task 34: Wire app startup/shutdown hooks

**Files:**
- Modify: `src/ai_gateway/main.py`

- [ ] **Step 1: Add lifespan**

Replace the `build_app` function's return-path in `src/ai_gateway/main.py`:

```python
from contextlib import asynccontextmanager
from ai_gateway.upstream import client as upstream_client

@asynccontextmanager
async def _lifespan(app: FastAPI):
    yield
    await upstream_client.close()

def build_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    configure_logging()
    db_session.init(settings.db_url)
    upstream_client.init(settings.upstream_connect_timeout_s, settings.upstream_read_timeout_s)
    app = FastAPI(title="ai-gateway", lifespan=_lifespan)
    app.state.azure_keys = load_azure_keys(settings.secrets_file)
    app.state.settings = settings
    app.include_router(ops.router)
    from ai_gateway.routes import messages as messages_route, chat_completions as chat_route
    app.include_router(messages_route.router)
    app.include_router(chat_route.router)
    return app
```

- [ ] **Step 2: Run whole test suite**

Run: `uv run pytest -v`
Expected: all tests pass.

- [ ] **Step 3: Commit**

```bash
git add src/ai_gateway/main.py
git commit -m "feat(app): lifespan hook to close upstream client"
```

---

## Self-review checklist (final)

Run these mentally against the spec:

- [ ] Every spec section maps to at least one task.
- [ ] The two proxy endpoints exist and have integration tests for happy path + auth/allowlist/provider errors + upstream errors + streaming.
- [ ] Usage rows for the 13 cases in the Error Handling table of the spec are all implemented (verified by integration tests for the major ones; spot-check the others).
- [ ] TUI covers Tokens/Models/Allowlist/Usage/Status screens as specified.
- [ ] Ops deliverables: systemd unit, secrets file, README runbook, `/healthz` `/readyz` `/metrics`.
- [ ] No `TODO`, `TBD`, or placeholder strings in the tasks.
