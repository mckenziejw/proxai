# AI Gateway

Self-hosted HTTP gateway proxying OpenAI- and Anthropic-format API calls
to a configurable upstream — Azure Foundry, OpenAI direct, or Anthropic
direct, selected per-deployment via the `endpoint_style` column.
Authenticates with locally issued bearer tokens, rate-limits per token,
and records per-request usage (including cache hits) in Postgres.

## Source of truth

The two docs under `docs/superpowers/` describe the original 34-task build
and remain useful as historical reference:

- **Design spec:** `docs/superpowers/specs/2026-04-23-ai-gateway-proxy-design.md`
- **Implementation plan:** `docs/superpowers/plans/2026-04-23-ai-gateway-proxy.md`

Note: those docs predate the multi-upstream rename. Where they refer to
`azure_base_url`, `azure_api_version`, `azure_key_ref`, `app.state.azure_keys`,
`load_azure_keys`, or `usage_events.azure_deployment`, the current code uses
`base_url`, `api_version`, `key_ref`, `app.state.upstream_keys`,
`load_upstream_keys`, and `usage_events.upstream_url` respectively, plus a
new `endpoint_style` column on `model_deployments`.

## Environment prerequisites (verify before Task 1)

The plan assumes a stack that is **not installed by default in this sandbox**.
Resolve these before running any `uv run ...` command from the plan:

1. **Python 3.12+.** `python3` here is 3.11.2. Plan's `pyproject.toml` sets
   `requires-python = ">=3.12"`. Either install 3.12 (`uv` will fetch it) or
   lower the constraint in Task 1 to `">=3.11"`.
2. **`uv`.** Not on PATH. Install with `pipx install uv` (or
   `curl -LsSf https://astral.sh/uv/install.sh | sh`) before Task 1 Step 5.
3. **Postgres.** Not installed. Required by Task 5 (`alembic upgrade head`),
   Task 6 (test fixtures), and every integration test. Either:
   - run Postgres in Docker: `docker run -d --name pg -p 5432:5432 -e POSTGRES_USER=gateway -e POSTGRES_PASSWORD=gateway -e POSTGRES_DB=gateway postgres:16` and also create `gateway_test`, or
   - install `postgresql` via apt and `createdb gateway gateway_test`.

## Known plan issues to fix during execution

- **Task 1 `pyproject.toml` — httpx needs `h2`.** Task 15 sets
  `httpx.AsyncClient(http2=True)`, which requires the optional `h2` package.
  Change the dep to `"httpx[http2]>=0.27"`, **or** drop `http2=True` in
  `upstream/client.py`. Without either change, `init()` raises `ImportError`.
- **Task 24 `app` fixture** (`tests/integration/test_chat_completions_route.py`)
  is missing the `monkeypatch.setenv("GATEWAY_DB_URL", ...)` line that the
  analogous Task 23 fixture has. Without it, `build_app()` re-initializes the
  DB session against the default `localhost/gateway` URL and tests write to
  the wrong DB. Add the monkeypatch when implementing Task 24.
- **Task 6 `db_inited` fixture** accepts `monkeypatch` but never uses it —
  the parameter can be dropped, or used to set `GATEWAY_DB_URL` so the app
  factory can't silently re-point the session factory elsewhere.

## Development loop

Once prerequisites are in place, the plan's standard loop is:

    uv sync --all-extras
    GATEWAY_TEST_DB_URL="postgresql+asyncpg://gateway:gateway@localhost/gateway_test" \
        uv run pytest -v

Each task in the plan ends with a `git commit` — follow them as written so the
history reads cleanly phase-by-phase.

## Architecture

    src/ai_gateway/
      config.py          settings + upstream key loader
      errors.py          exception hierarchy
      main.py            FastAPI app factory
      db/                SQLAlchemy models, async session, Alembic
      auth/              token auth + model resolver
      limits/            token-bucket RPM + concurrency gate
      upstream/          httpx forwarder + request builder (branches on endpoint_style)
      metering/          SSE parsers + streaming tee + best-effort writer
      routes/            /v1/messages, /v1/chat/completions, ops endpoints
      tui/               Textual admin (tokens, models, allowlist, usage, status)

## Non-obvious design points

- Metering writes are **best-effort**. A DB failure must never fail or block a
  proxy request — log and drop the row.
- The streaming path tees bytes through a provider-specific SSE parser to
  capture `usage` without materializing the full response body.
- For OpenAI streaming, the request builder **must inject**
  `stream_options: {include_usage: true}` (overwriting any `false` the client
  sent) so the final `usage` event appears in the stream. This is a function
  of the *provider* (wire format), not the *endpoint_style* (where to send) —
  direct OpenAI streaming gets the inject too.
- `endpoint_style` and `provider` are related but not identical. `provider`
  drives wire-format choices (which route accepts the request, which SSE
  parser, whether stream_options injection runs). `endpoint_style` drives
  URL composition and auth header. Validation in `request_builder.py` rejects
  combinations that can never produce a working request
  (`openai_direct` × `provider=anthropic`, etc).

## Coding conventions

Project-specific rules and library gotchas. Ruff covers style; this section is
for things ruff won't catch.

### Python 3.12

- PEP 604 unions and built-in generics throughout: `str | None`,
  `dict[str, int]`, `list[Token]`. Not `Optional[...]`, `Dict[...]`,
  `List[...]`.
- `@dataclass` for internal value objects (`UsageSnapshot`, `UpstreamRequest`,
  `UsageRowPayload`). Pydantic only at trust boundaries (settings, future
  request schemas) — it's not needed inside the process.

### FastAPI

- Gateway errors are returned as manually-constructed `Response` objects
  from `routes/_handler.py`. Do **not** use `HTTPException` — the handler
  must record a usage row before returning, which `HTTPException` short-
  circuits through FastAPI's own error handler.
- Use `lifespan=` in the `FastAPI(...)` constructor (Task 34). The
  `@app.on_event("startup"/"shutdown")` decorators are deprecated.
- Endpoints that return `StreamingResponse` must not be wrapped in additional
  middleware that reads the body — it breaks the tee.

### httpx

- **One `AsyncClient` per process.** `upstream/client.py` owns it; call
  sites `await upstream_client.post(...)` or `async with upstream_client
  .stream(...)`. Never construct a client per request.
- Streaming uses `aiter_raw()`, **not** `aiter_bytes()`. `aiter_bytes`
  decodes transfer-encodings; SSE needs verbatim passthrough so the
  downstream client can parse it.
- Always set `httpx.Timeout(connect=, read=, write=, pool=)` explicitly —
  httpx's defaults are too short for long-generating Anthropic streams.
- `ConnectError` and `TimeoutException` are caught in `upstream/client.py`
  and converted to `UpstreamError(502/504)`. Route code should only see
  `UpstreamError`, not raw httpx exceptions.

### SQLAlchemy 2.x async

- `async_sessionmaker(..., expire_on_commit=False)` is mandatory. Without
  it, accessing any attribute on a persisted object after `commit()`
  triggers an implicit reload — in async code that often happens after
  the session is closed and blows up.
- Use 2.x-style querying only: `await session.execute(select(...))` then
  `.scalars().all()` / `.scalar_one_or_none()`. The 1.x `session.query(...)`
  API exists but does not work with `AsyncSession`.
- DB URLs: `postgresql+asyncpg://...` for the app runtime;
  `postgresql+psycopg2://...` for Alembic (it is synchronous). The plan's
  `env.py` converts between them via string replace — don't introduce
  async-native Alembic unless you also refactor `env.py`.
- Lazy relationship loading (e.g. `Token.allowlist`) **requires an open
  session**. If the object outlives the `async with db_session.session()`
  block, eager-load at query time with
  `select(Token).options(selectinload(Token.allowlist))`.

### Pydantic v2 / pydantic-settings

- Settings classes use `model_config = SettingsConfigDict(env_prefix=...)`.
  The v1 `class Config:` nested-class style silently does nothing in v2 —
  settings will appear to "work" but env vars won't be read.
- `BaseSettings` lives in the `pydantic-settings` package, not `pydantic`.

### Textual

- Event handlers and `action_*` methods can be `async def` — use that to
  await DB queries directly. Don't run sync blocking IO from a sync
  handler; it freezes the UI.
- `self.query_one("#id", WidgetType)` with both selector **and** type —
  the type is what narrows `.value` for the type checker.

### Metering

- `write_usage(...)` is fire-and-forget. All DB error handling lives
  **inside** the writer. Callers must not wrap it in try/except or use
  its return to signal — there is no return. Logs on failure; never
  raises.
- Streaming tee's `finally:` block is the only place `write_usage` is
  called for streaming paths. Don't add a second call in routes.

### Secrets & logging

- Raw tokens only appear once: in the TUI's `_RawTokenModal`. Everywhere
  else we have `token_hash: bytes` (SHA-256, 32 bytes). Never log a raw
  token, never store one.
- The request builder's `_STRIPPED` header set removes `authorization`,
  `host`, `content-length` before forwarding. If you need a new
  passthrough header, add it to an explicit allowlist, not by trimming
  `_STRIPPED`.
- Upstream keys (Azure, OpenAI, Anthropic) are loaded from the secrets file
  into `app.state.upstream_keys` (RAM only). Never put them in `UsageEvent`,
  a log line, or the DB.

### Tests

- `pytest-asyncio` runs in `auto` mode (see `pyproject.toml` in Task 1),
  so `async def test_...` needs **no** `@pytest.mark.asyncio` decorator.
  Async fixtures still need `@pytest_asyncio.fixture`.
- `respx.mock(assert_all_called=False)` is the right default. Strict mode
  (`assert_all_called=True`, the default) fails tests that short-circuit
  on auth/allowlist/model errors before the upstream is touched.
- The test DB is a distinct Postgres database (`gateway_test`). The
  session-scoped `_engine` fixture does `drop_all`/`create_all` once,
  and the autouse `_clean_tables` fixture truncates between tests —
  don't add per-test migrations.
- Integration tests use `TestClient(app)` inside `with` blocks so
  lifespan runs. Don't construct a client without the context manager.
