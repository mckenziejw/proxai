# AI Gateway Proxy — Design

**Status:** Draft
**Date:** 2026-04-23
**Author:** Jeff McKenzie

## Problem

Training courses deliver hands-on labs from a private VMware cloud. As AI agents become part of those labs, every student needs access to frontier models. Issuing and rotating scoped API keys per student on Azure Foundry is operationally untenable, and Foundry's own usage telemetry is inadequate: it ignores cache hits, arrives only as daily aggregates, and offers no per-session granularity.

We will build a self-hosted HTTP gateway that:

1. Accepts OpenAI and Anthropic API calls from student lab agents using locally issued bearer tokens.
2. Forwards those calls to Azure Foundry using a small number of centrally managed, scoped, budgeted, rotating Azure keys.
3. Records per-request usage (including cache reads/writes) for accurate, granular monitoring.

## Goals

- Replace per-student Azure key provisioning with per-student gateway tokens.
- Track usage at per-request granularity, including cache hits, attributable to a student (and optionally a session).
- Keep the failure model simple: if the gateway is up and Foundry is up, the student's SDK works with no code changes.

## Non-Goals

- High availability across multiple VMs.
- A web admin interface.
- Body-level request/response logging.
- Request translation between provider wire formats (Foundry speaks native OpenAI format for GPT deployments and native Anthropic format for Claude deployments).
- Automatic upstream retries.
- Embeddings, images, batches, or other non-chat endpoints.

## Constraints and Context

- Single VM deployment on internal LAN. Target peak concurrency ~50–300 students.
- Python stack (team familiarity; lab team must be able to maintain it).
- Postgres as the single source of truth. Grafana reads directly from Postgres; admin TUI writes directly to Postgres.
- LAN-only exposure; no WAF/DDoS layer.

## Architecture

Three processes on one VM:

1. **Gateway** — FastAPI application served by uvicorn with ~4 workers. Stateless except for in-memory rate-limit and concurrency counters. Listens directly (no reverse proxy); TLS terminated by uvicorn using a cert from the internal CA, or plain HTTP if LAN policy allows.
2. **Postgres** — authoritative store for tokens, allowlists, model mappings, usage events.
3. **Admin TUI** (`gateway-admin`) — Textual-based terminal UI run over SSH; connects directly to Postgres.

External actors:
- **Lab VMs** → HTTPS → **Gateway** (Anthropic or OpenAI SDK configured with gateway base URL and a gateway-issued bearer token).
- **Gateway** → HTTPS → **Azure Foundry** (native OpenAI endpoints for GPT deployments, native Anthropic endpoints for Claude deployments, Azure credential injected by gateway).
- **Grafana** → Postgres (read-only role).

```
lab agents ──HTTPS──▶ [FastAPI gateway] ──HTTPS──▶ Azure Foundry
                            │
                            ▼
                       [Postgres]  ◀── [Admin TUI over SSH]
                            ▲
                            └──────── [Grafana read-only]
```

### Gateway Module Layout

- `auth/` — token lookup, allowlist enforcement, model resolution.
- `limits/` — token-bucket rate limiter and per-token concurrency semaphore.
- `upstream/` — provider clients (OpenAI-format, Anthropic-format), each wrapping `httpx.AsyncClient`.
- `metering/` — usage-event writer (best-effort, logs on DB failure).
- `routes/` — two thin handlers: `/v1/chat/completions`, `/v1/messages`.
- `config/` — Azure credential loading (from env file) and static settings.
- `db/` — SQLAlchemy models and Alembic migrations, shared with the TUI.

Each module has one purpose and a narrow interface. Route handlers orchestrate; they do not contain business logic.

## API Surface

Two endpoints only, both accepting POST:

- `POST /v1/chat/completions` — OpenAI wire format. Targets OpenAI-provider models on Foundry.
- `POST /v1/messages` — Anthropic wire format. Targets Anthropic-provider models on Foundry.

Both support streaming via SSE, tool use, and everything the underlying Foundry endpoints support. Request bodies are passed through unchanged with one exception: for OpenAI-format streaming requests, `stream_options.include_usage` is set to `true` if the client did not already specify it (required for terminal-chunk usage reporting).

Three operational endpoints:

- `GET /healthz` — liveness; 200 if the process is up. No DB call.
- `GET /readyz` — readiness; 200 only if Postgres is reachable and at least one active `model_deployments` row exists.
- `GET /metrics` — Prometheus metrics.

## Request Lifecycle

1. **Authenticate** (`auth/`): read `Authorization: Bearer <token>`, SHA-256 the raw value, look up in `tokens` by `token_hash`. Reject (401) if missing, not found, revoked, or expired.
2. **Resolve model** (`auth/`): read `model` from the request body. Reject (400) if missing. Check against the token's allowlist (empty allowlist = allow any active model); reject (403) if denied. Look up `model_deployments`; reject (400) if not found or `active=false`. Reject (400) if the deployment's provider does not match the route.
3. **Gate on limits** (`limits/`): acquire a token-bucket slot against `rpm_limit` (429 with `Retry-After` if exceeded); acquire a concurrency semaphore bounded by `concurrency_limit` (429 if at cap). Release in `finally`.
4. **Forward** (`upstream/`): build the upstream request. Strip client `Authorization`. Inject Azure auth (provider-specific header). Append `api-version` query param. URL = `azure_base_url` + path tail. For OpenAI streaming, inject `stream_options: {include_usage: true}` if absent to guarantee terminal usage chunk. Call `httpx.AsyncClient.stream(...)` with connect/read timeouts (5s / 300s).
5. **Relay and meter** (`routes/` + `metering/`): for non-streaming, await the response, parse usage from the body, return, write the usage row. For streaming, return a `StreamingResponse` whose generator forwards raw chunks unchanged while a parallel `UsageParser` accumulates usage. On generator close (clean, upstream error, or client disconnect), write the usage row in `finally`.
6. **Usage row write** (`metering/`): insert with a short `statement_timeout` (~2s). On failure, log the full row payload at ERROR level and continue. Never surface DB failures to the client.

### Pseudocode

```python
async def handle(request, provider):
    token = await auth.authenticate(request)
    body = await request.json()
    model = auth.resolve_model(token, body, provider)
    deployment = model.deployment

    async with limits.gate(token):
        started = monotonic()
        try:
            upstream_resp = await upstream.open(deployment, body, stream=body.get("stream"))
            return StreamingResponse(
                meter.tee(upstream_resp, token, deployment, started,
                          session_id=request.headers.get("X-Lab-Session"))
            )
        except UpstreamError as e:
            meter.record_failure(token, deployment, started, e)
            raise
```

### Explicitly out of scope for v1

- Automatic retries on upstream 5xx.
- Request/response body translation.
- Multi-region failover.

## Streaming and Usage Capture

The gateway forwards stream bytes unchanged and extracts usage as a side effect. A single async generator tees the upstream response: each chunk is passed to a `UsageParser` and yielded immediately to the client. Parsing is best-effort and never blocks or alters forwarding.

```python
async def tee(upstream_resp, token, deployment, started, session_id):
    parser = UsageParser.for_provider(deployment.provider)
    status, error_code = 200, None
    try:
        async for raw_chunk in upstream_resp.aiter_raw():
            parser.feed(raw_chunk)
            yield raw_chunk
    except httpx.StreamError:
        status, error_code = 502, "upstream_stream_error"
    except asyncio.CancelledError:
        error_code = "client_disconnect"
        raise
    finally:
        await upstream_resp.aclose()
        await metering.write(
            token=token, deployment=deployment, started=started,
            status=status, stream=True, usage=parser.snapshot(),
            session_id=session_id, error_code=error_code,
        )
```

### Provider-specific parsers

- **OpenAI-format.** Parses `data: {...}` SSE lines. With `stream_options.include_usage=true` (injected by the gateway when absent), the penultimate chunk carries `usage.prompt_tokens`, `usage.completion_tokens`, and `usage.prompt_tokens_details.cached_tokens`. Parser captures these on first sighting.
- **Anthropic-format.** Parses named events. `message_start` carries input tokens and cache read/write counters in `message.usage`. `message_delta` events carry running `usage.output_tokens`. Snapshot returns latest observed values.

Each parser exposes: `feed(bytes) -> None`, `snapshot() -> UsageSnapshot`. Any internal exception is caught, logged, and the parser stops updating for the remainder of the stream; forwarding continues normally.

### Client disconnect

Starlette raises `asyncio.CancelledError` in the generator when the client goes away. The gateway catches it, marks `error_code=client_disconnect`, writes a usage row with whatever was captured, and re-raises so Starlette can clean up. `finally` closes the upstream response.

### Non-streaming path

`await upstream.post(...)`, parse the `usage` block from the completed JSON body (both providers always include it), return the response, write the usage row. No state machine needed.

## Data Model

All timestamps UTC.

### `tokens`

| column | type | notes |
|---|---|---|
| id | uuid pk | |
| token_hash | bytea, unique | SHA-256 of raw token; raw shown once at issuance and never stored |
| name | text | human label, e.g. `student:alice@course-42-spring` |
| subject | text | stable identity, e.g. `student:alice` or `dev:mckenzie`; denormalized into usage rows |
| kind | enum | `student` / `dev` / `service` |
| course | text, nullable | cohort tag |
| rpm_limit | int | per-minute request cap |
| concurrency_limit | int | max in-flight requests |
| created_at | timestamptz | |
| expires_at | timestamptz, nullable | natural expiry |
| revoked_at | timestamptz, nullable | hard kill; auth rejects if set |

Raw token format: `glk_` prefix + 32 random bytes base64url-encoded.

### `token_model_allowlist`

| column | type | notes |
|---|---|---|
| token_id | fk tokens.id | |
| model | text | canonical name, e.g. `claude-sonnet-4-6` |
| (pk: token_id, model) | | |

If a token has zero rows, it can call any active model. Any rows = strict whitelist.

### `model_deployments`

| column | type | notes |
|---|---|---|
| canonical | text pk | e.g. `claude-sonnet-4-6` |
| provider | enum | `openai` / `anthropic` |
| azure_base_url | text | full URL including deployment segment |
| azure_api_version | text | Foundry API version |
| azure_key_ref | text | name of env variable holding Azure key |
| active | bool | soft-disable without deleting |

Azure keys never live in the database; only a reference name does.

### `usage_events`

| column | type | notes |
|---|---|---|
| id | bigserial pk | |
| ts | timestamptz | request completion time |
| token_id | uuid, nullable | null when auth failed |
| subject | text, nullable | denormalized copy; survives token deletion |
| session_id | text, nullable | from `X-Lab-Session` header |
| provider | enum | `openai` / `anthropic` |
| model_canonical | text | requested model |
| azure_deployment | text | deployment actually hit |
| status | smallint | HTTP status returned to client |
| stream | bool | was this SSE |
| input_tokens | int, nullable | |
| output_tokens | int, nullable | |
| cache_read_tokens | int, nullable | |
| cache_write_tokens | int, nullable | |
| latency_ms | int | |
| error_code | text, nullable | short tag for failures |

Indexes: `(ts DESC)`, `(subject, ts DESC)`, `(token_id, ts DESC)`.

Rate-limit counters and concurrency semaphores live in memory per uvicorn worker. A token's "60 rpm" is thus effectively up to `workers * 60` rpm cluster-wide. Acceptable: limits are abuse guardrails, not billing.

## Rate Limits and Guardrails

- **Per-token RPM** (`rpm_limit`): token bucket, default configurable, override per token.
- **Per-token concurrency** (`concurrency_limit`): semaphore, default configurable, override per token.

No per-token daily token-count budget in v1. The scoped Azure key's budget is the hard ceiling; weekly usage review in Grafana catches anomalies.

## Admin TUI

Textual-based, one binary (`gateway-admin`), run over SSH, connects directly to Postgres.

### Screens

1. **Tokens** (default) — table of all tokens. Vim-style nav, `/` to filter, sort on any column. Keybinds:
   - `a` add (form → generate raw token, store hash, show raw once in modal).
   - `r` revoke (confirm).
   - `e` edit limits and allowlist.
   - `u` jump to Usage filtered to this token.
2. **Allowlist** (modal from `e`) — checkbox list of active `model_deployments.canonical`.
3. **Models** — CRUD on `model_deployments`. `azure_key_ref` is shown; actual key value is never loaded into the TUI.
4. **Usage** — paginated `usage_events` view. Filters: subject, token, model, date range, status. `x` exports CSV of the current filter.
5. **Status** — at-a-glance panel: gateway `/healthz` probe result, row counts, recent error rate, top consumers in the last hour.

Global: `?` help, `q` quit, confirmation modal on all writes.

### Explicitly out of scope for v1

- TUI-level authentication (host-level SSH is the boundary).
- Bulk token issuance from CSV (scriptable via the shared SQLAlchemy models).
- Admin action audit log.

### Packaging

Single Python project, two console-script entry points (`gateway`, `gateway-admin`). Shared SQLAlchemy models and Alembic migrations.

## Error Handling

| Failure | Status to client | Usage row written? | `error_code` |
|---|---|---|---|
| Missing/malformed Authorization | 401 | No | — |
| Token not found / revoked / expired | 401 | No | — |
| Body missing `model` or unparseable JSON | 400 | No | — |
| Model not in token allowlist | 403 | Yes, 0 tokens | `allowlist_denied` |
| Model not in `model_deployments` or inactive | 400 | Yes | `unknown_model` |
| Wrong provider for route | 400 | Yes | `provider_mismatch` |
| Rate limit exceeded | 429 + `Retry-After` | Yes | `rate_limited` |
| Concurrency cap hit | 429 | Yes | `concurrency_cap` |
| Upstream connect timeout / DNS / TCP reset | 502 | Yes, 0 tokens | `upstream_unreachable` |
| Upstream HTTP 4xx | proxy status + body | Yes | `upstream_4xx` |
| Upstream HTTP 5xx | proxy status + body | Yes | `upstream_5xx` |
| Upstream stream broken mid-response | stream terminated | Yes, partial tokens | `upstream_stream_error` |
| Client disconnects mid-stream | n/a | Yes, partial tokens | `client_disconnect` |
| Metering DB write failure | already returned | No; ERROR log with payload | — |

### Principles

- Record early and often. Anything past auth writes a row, including errors.
- Pass upstream errors through verbatim. Do not rewrap.
- Never fail a student's request because of metering.
- One exception class per category (`AuthError`, `AllowlistError`, `RateLimitError`, `UpstreamError(status, body)`); each maps 1:1 to a response.

### Notable edge cases

- **Revoke during in-flight stream:** existing response finishes; next request is rejected. No proactive stream kill.
- **Clock skew:** `expires_at` compared against Postgres `now()` to avoid divergence.
- **Per-worker concurrency race:** two workers may each admit one request past a `concurrency_limit=1` token; acceptable.
- **SDK retry on 5xx:** may produce two rows. Correct (Azure was billed twice); dashboards should be aware.
- **`stream_options.include_usage=false` collision:** gateway overwrites to `true`. Documented in README.
- **Byte-level forwarding:** no decode/re-encode of stream chunks.

## Testing Strategy

TDD throughout; each unit begins with a red test.

### Unit (fast, in-process, no network)

- **Parsers** are the highest-value targets. For each provider, run recorded byte-level SSE streams (split at realistic boundaries) through the parser and assert final snapshots. Include: truncated streams, malformed JSON inside valid SSE frames, streams with cache-hit usage.
- `auth.authenticate`: hash lookup, revocation, expiry, against a transactional test DB.
- `auth.resolve_model`: empty allowlist = allow-all, populated allowlist = restrict, provider mismatch, unknown model.
- `limits.gate`: token-bucket math (time-based), concurrency semaphore including release-on-exception.
- `upstream.build_request`: header stripping, Azure header injection, URL assembly, `stream_options` injection including the overwrite case.

### Integration (real Postgres, mocked upstream via `respx` or `httpx.MockTransport`)

- Happy path for `/v1/messages` and `/v1/chat/completions` (including `stream_options` injection).
- Auth failures, allowlist denial, rate limit, concurrency cap.
- Upstream 4xx/5xx passed through byte-identical.
- Upstream stream broken mid-response.
- Client disconnects mid-stream (client that closes early).
- Metering DB down: request still succeeds, ERROR log emitted.
- Token revoked while stream is in flight.

### End-to-end smoke (manual/nightly)

Point real Anthropic and OpenAI SDKs at the gateway backed by real Foundry. Run scripted interactions (streaming, tool use, cached prompts). Sanity check; not part of PR CI.

### Load / soak (one-off before first course)

k6 or locust script simulating target concurrency with streaming + random pauses for 30 min. Watch p95 latency, DB write lag, FD count, memory. Purpose is catching obvious mistakes, not building a performance practice.

### Coverage principles

- 100% coverage of `metering/` and `upstream/` modules.
- SSE fixtures live in `tests/fixtures/sse/` as raw `.bin` files captured from real Azure interactions.
- Do not mock Postgres in integration tests.
- Do not mock `httpx` below `MockTransport` — stay at the wire level.

### Not tested

- FastAPI/Starlette, SQLAlchemy, httpx internals.
- TUI widget behavior beyond its model/query layer.
- Grafana dashboards.

## Deployment and Operations

### Packaging

Single Python project (`uv`/`pip`/`poetry` — team call). Entry points: `gateway`, `gateway-admin`. Alembic migrations ship with the package.

### Runtime layout

```
/etc/ai-gateway/
  gateway.env       # DB URL, bind address, limit defaults
  secrets.env       # Azure keys, mode 0600, owned by gateway user
/var/log/ai-gateway/
  gateway.log       # structured JSON, daily rotation, 30d retention
/opt/ai-gateway/    # installed package
```

### Secrets

`secrets.env` is loaded at startup into a dict keyed by `azure_key_ref` names. If/when a secrets manager becomes needed, the loader is a single function to swap.

### Process model

Systemd unit: uvicorn, 4 workers, `Restart=always`, `LimitNOFILE=65536`. Postgres runs as the site's standard Postgres (container or host-installed). Alembic `upgrade head` in a pre-start ExecStartPre.

### Logging

Structured JSON to stdout → journald → log file. Always present fields: `ts`, `level`, `event`, `request_id`, `token_subject` (when known), `model`, `status`. No request or response bodies.

### Metrics

Prometheus `/metrics`: request counts by route/status, in-flight concurrency gauge, upstream latency histogram, metering write failures counter, rate-limit hits counter. Grafana reads Prometheus (operational) and Postgres (usage/billing).

### Backups

Nightly `pg_dump` to the site's standard backup target. Usage history is the thing that matters; tokens can be re-issued.

### Rollout

1. Deploy to staging; one dev token; real SDK → real Foundry; verify streams end-to-end; verify cache-read counts populate.
2. Pilot with one small course; watch Grafana for a week.
3. Generalize to all courses.
4. Deprecate any remaining direct Azure key distribution.

### Runbook items (to write alongside v1 code)

- Rotate Azure key: edit `secrets.env`, `systemctl reload gateway`. No client impact.
- Revoke a student token: TUI → Tokens → `r`. Effective on the next request.
- Add a model: TUI → Models → add row. Tokens with empty allowlists pick it up immediately.
- Retire a model: TUI → Models → toggle `active=false`. In-flight requests finish; new ones get 400.
- Diagnose 429s: Usage screen filtered to subject → examine `error_code` distribution.

### Explicitly not in v1

- Containers (systemd on a VM matches the existing infrastructure).
- Multi-VM HA.
- WAF / DDoS layer (LAN-only).
- Admin action audit log.

## Open Questions

None that block implementation. The following will be decided during build:

- Exact choice among `uv` / `pip` / `poetry` (team preference).
- Default values for `rpm_limit` and `concurrency_limit` for each `kind` (tuned after pilot).
- Precise `api-key` vs `Authorization: Bearer` header shape per Foundry endpoint (confirmed at build time by hitting a dev deployment).
