# AI Gateway

> **⚠️ ARCHIVED — 2026-04-26.** Replaced by [LiteLLM
> Proxy](https://github.com/BerriAI/litellm), which covers the same
> ground (per-key auth, rate limits, model allowlists, spend tracking,
> Prometheus, multi-provider routing, streaming, admin UI) as a mature
> funded project with hundreds of contributors and 12-hour load-tested
> release images.  This repo is kept as a reference snapshot of the
> design space — pull individual pieces JIT if needed, but don't try
> to run it.
>
> The code below was working and tested as of the final commit; the
> rest of the README describes the system as it stood when development
> stopped.
>
> ---

Self-hosted HTTP gateway that fronts OpenAI- and Anthropic-format API calls
and forwards them to a configurable upstream — Azure Foundry, OpenAI direct,
or Anthropic direct. Issues per-student bearer tokens, rate-limits and
concurrency-caps per token, and records every request (including cache hits)
to Postgres for billing and analytics.

Built for hands-on AI training labs where per-student vendor key
provisioning is operationally untenable and the upstream's aggregate usage
telemetry is too coarse for cost attribution.

## Features

- **Drop-in API shim.** OpenAI SDKs (`/v1/chat/completions`) and Anthropic SDKs
  (`/v1/messages`) work unchanged — just point them at the gateway and use a
  `glk_…` bearer token instead of a vendor key.
- **Multi-upstream.** Each model deployment row has an `endpoint_style`
  (`azure_foundry`, `openai_direct`, or `anthropic_direct`). The gateway
  composes the right URL and auth header per style, so the same gateway
  process can fan out to a mix of upstreams.
- **Streaming passthrough.** SSE is forwarded byte-for-byte (`aiter_raw`); a
  parallel tee parses `usage` events for metering without buffering the
  response.
- **Per-token authorization.** Tokens are SHA-256 hashed on insert; an
  optional per-token model allowlist (empty = any active model) is enforced
  before the upstream call.
- **Per-token limits.** Token-bucket RPM + concurrency semaphore per token,
  configurable at issue time. Overflow returns `429` with `Retry-After`.
- **Best-effort metering.** Every request writes a `usage_events` row with
  prompt/completion/cache token counts, latency, status, and error code. DB
  failures are logged — never surfaced to the client.
- **Admin TUI.** `gateway-admin` (Textual) for issuing/revoking tokens,
  managing model deployments, browsing usage, and exporting CSV.
- **Systemd-native.** Single-process uvicorn with 4 workers, hardened unit
  file (`ProtectSystem=strict`, `NoNewPrivileges`), alembic migrations in
  `ExecStartPre`.

## API surface

| Method | Path                       | Notes                                     |
| ------ | -------------------------- | ----------------------------------------- |
| POST   | `/v1/messages`             | Anthropic message format. Streaming ok.   |
| POST   | `/v1/chat/completions`     | OpenAI chat completion format. Streaming ok. |
| GET    | `/healthz`                 | Liveness. 200 if the process is up.       |
| GET    | `/readyz`                  | Readiness. 503 if DB unreachable or no active model deployments. |
| GET    | `/metrics`                 | Prometheus text format. Multi-worker safe via multiprocess mode (see below). |

Auth header: `Authorization: Bearer glk_<base64url>`. Optional
`X-Lab-Session: <id>` attributes the request to a session for analytics.

Error responses follow the provider's own shape
(`{"error": {"type": "...", "message": "..."}}`). Status codes:

| Status | When                                                  |
| ------ | ----------------------------------------------------- |
| 401    | Missing / malformed / unknown / revoked / expired token |
| 403    | Model not in the token's allowlist                    |
| 400    | Model unknown, disabled, or wrong provider format     |
| 429    | RPM or concurrency limit exceeded                     |
| 502    | Upstream Azure unreachable or returned an error       |
| 504    | Upstream timeout                                      |
| 500    | Internal gateway error                                |

## Quickstart (Docker)

Prerequisites: Docker Engine 24+ with the compose plugin.

```bash
# One-time setup
cp .env.example .env                              # set POSTGRES_PASSWORD
cp docker/secrets.env.example docker/secrets.env  # add upstream API keys

# Build + start the stack (gateway + postgres)
docker compose up -d --build

# Tail logs
docker compose logs -f gateway

# Open the admin TUI to add deployments + issue tokens.
# This runs `gateway-admin` against the live postgres without spinning up
# a second gateway container; migrations are skipped for ad-hoc commands.
docker compose run --rm gateway gateway-admin
```

The gateway is reachable on `127.0.0.1:8080` by default (loopback only).
Change `GATEWAY_HOST_PORT` in `.env`, or edit the host binding in
`docker-compose.yml`, if you need LAN access.

Postgres data persists in the `pgdata` named volume.  `docker compose
down -v` wipes it; `docker compose down` keeps it.

## Quickstart (host development, no Docker)

Prerequisites: Python ≥3.12, [`uv`](https://docs.astral.sh/uv/), Postgres 16.

```bash
# One-time setup
createdb gateway
createdb gateway_test
uv sync --all-extras
alembic upgrade head

# Run the server (defaults to 127.0.0.1:8080)
uv run gateway

# Run the admin TUI (connects to the same DB)
uv run gateway-admin

# Tests
GATEWAY_TEST_DB_URL="postgresql+asyncpg://gateway:gateway@localhost/gateway_test" \
    uv run pytest -v
```

## Configuration

All runtime settings come from `GATEWAY_*` environment variables
(`src/ai_gateway/config.py`):

| Variable                                 | Default                                               | Purpose                              |
| ---------------------------------------- | ----------------------------------------------------- | ------------------------------------ |
| `GATEWAY_DB_URL`                         | `postgresql+asyncpg://gateway:gateway@localhost/gateway` | Async SQLAlchemy URL                 |
| `GATEWAY_BIND_HOST`                      | `127.0.0.1`                                           | uvicorn listen address               |
| `GATEWAY_BIND_PORT`                      | `8080`                                                | uvicorn listen port                  |
| `GATEWAY_SECRETS_FILE`                   | `/etc/ai-gateway/secrets.env`                         | Azure key file path                  |
| `GATEWAY_DEFAULT_RPM`                    | `60`                                                  | Default per-token RPM for new tokens |
| `GATEWAY_DEFAULT_CONCURRENCY`            | `2`                                                   | Default per-token concurrency cap    |
| `GATEWAY_UPSTREAM_CONNECT_TIMEOUT_S`     | `5.0`                                                 | httpx connect timeout (s)            |
| `GATEWAY_UPSTREAM_READ_TIMEOUT_S`        | `300.0`                                               | httpx read timeout (s)               |
| `GATEWAY_METERING_STATEMENT_TIMEOUT_MS`  | `2000`                                                | Postgres statement_timeout for usage writes |

### Upstream keys

The secrets file is a plain `KEY=VALUE` list — no shell expansion, no quotes.
`#` starts a comment. File mode must be `0600`.

```
OPENAI_API_KEY=sk-...
ANTHROPIC_API_KEY=sk-ant-...
# Azure Foundry — one entry per deployment
# AZURE_KEY_CLAUDE_SONNET=...
# AZURE_KEY_GPT4O=...
```

Key names must match the `key_ref` column on `model_deployments` rows.
Keys live only in RAM (`app.state.upstream_keys`); they are never logged
or persisted. **The secrets file is read once at process startup**, so
key rotation requires `systemctl restart ai-gateway` (a few seconds of
downtime; in-flight requests drain via the systemd `Type=simple`
default plus uvicorn's graceful shutdown).

### Model deployments

Each row in `model_deployments` declares one upstream target:

| Column           | Notes                                                          |
| ---------------- | -------------------------------------------------------------- |
| `canonical`      | The model name clients send in the request body (`gpt-4o`, …) |
| `provider`       | Wire format: `openai` or `anthropic`                           |
| `endpoint_style` | `azure_foundry` \| `openai_direct` \| `anthropic_direct`       |
| `base_url`       | URL prefix; for Foundry this includes the deployment path      |
| `api_version`    | Required for `azure_foundry`; nullable for direct              |
| `key_ref`        | Env-var name in `secrets.env` whose value is the upstream key  |
| `active`         | Inactive rows are not selectable                               |

URL composition by style:

- `azure_foundry`: `{base_url}{path_tail}?api-version={api_version}`,
  auth via `api-key` (OpenAI shape) or `x-api-key` (Anthropic shape).
- `openai_direct`: `{base_url}{path_tail}`,
  auth via `Authorization: Bearer {key}`. Set `base_url=https://api.openai.com/v1`.
- `anthropic_direct`: `{base_url}{path_tail}`,
  auth via `x-api-key` + `anthropic-version`. Set `base_url=https://api.anthropic.com`.

## Tokens and allowlists

A token is opaque: `glk_` + 32 bytes base64url. The raw value is shown exactly
once in the TUI when it is created, then discarded; the DB only stores the
SHA-256 hash.

Each token has:

- `subject` — who/what the token is for (denormalized into every usage row so
  attribution survives token deletion).
- `rpm_limit`, `concurrency_limit` — per-token guardrails.
- An optional **allowlist** of canonical model names. **Empty** allowlist =
  any active model; non-empty = strict whitelist.

The RPM bucket and concurrency semaphore live in each worker's memory. With
4 workers, the effective per-token RPM is `4 × rpm_limit` — acceptable as a
guardrail, not a billing boundary (the upstream's own spend cap is the
hard limit).

## Metering

Every request that reaches the route handler writes one row to
`usage_events` (fire-and-forget; the writer runs in a background task with a
2 s statement timeout). Columns:

| Column               | Notes                                                       |
| -------------------- | ----------------------------------------------------------- |
| `ts`                 | Request completion time (indexed DESC)                      |
| `token_id`, `subject`| Subject is denormalized so analytics survive token deletion |
| `session_id`         | From `X-Lab-Session`                                        |
| `provider`           | `openai` or `anthropic`                                     |
| `model_canonical`, `upstream_url`     | Which model / upstream base URL served this |
| `status`             | HTTP status returned to client                              |
| `stream`             | Was this a streaming request                                |
| `input_tokens`, `output_tokens`       | Prompt / completion token counts            |
| `cache_read_tokens`, `cache_write_tokens` | Cache hits / writes (Anthropic has both; OpenAI only reports reads) |
| `latency_ms`         | `time.monotonic()` elapsed                                  |
| `error_code`         | Short tag for failures (`allowlist_denied`, `rate_limited`, `client_disconnect`, `upstream_stream_error`, …) |

**DB write failures never fail the client request.** They are logged at
ERROR with the full payload and dropped.

Cache capture:

- OpenAI streams: the gateway injects `stream_options.include_usage: true`
  (overwriting any `false` the client sent) so the final SSE chunk carries
  `usage.prompt_tokens_details.cached_tokens`.
- Anthropic streams: `message_start` carries `cache_read_input_tokens` and
  `cache_creation_input_tokens`; `message_delta` updates output tokens as the
  response accrues.

## Admin TUI

`gateway-admin` is a Textual TUI that connects directly to Postgres. SSH is
the authentication boundary — the TUI has no login of its own.

Default screen is **Tokens**. Global keybinds:

| Key | Action                                       |
| --- | -------------------------------------------- |
| `a` | Add a new token (form modal, raw token shown once) |
| `r` | Revoke selected token                        |
| `e` | Edit selected token's model allowlist        |
| `u` | Usage screen (paginated `usage_events`; `x` to export CSV) |
| `m` | Models screen (`a` add deployment, `t` toggle active) |
| `s` | Status screen (token counts, active models, top consumers) |
| `?` | Help                                         |
| `q` | Quit / back                                  |

## Architecture

```
            ┌─────────────┐
Client ───▶ │  FastAPI    │ ──▶ auth ──▶ limits ──▶ upstream ──▶ Azure Foundry
            │  (4 workers)│       │         │           │              ── or ──
            └─────────────┘       ▼         ▼           ▼              api.openai.com
                          ┌─────────────────────────────────┐          api.anthropic.com
                          │          metering (tee)         │
                          └─────────────────┬───────────────┘
                                            ▼
                                        Postgres
                                            ▲
                                            │
                                   gateway-admin (TUI, over SSH)
```

The upstream is selected per request from the model deployment row's
`endpoint_style` column.

Per-module layout (`src/ai_gateway/`):

```
auth/           Bearer token lookup, allowlist, model resolver
limits/         Token-bucket RPM + concurrency semaphore
upstream/       httpx client + request builder (header scrub, stream_options injection)
metering/       SSE parsers (OpenAI, Anthropic), streaming tee, best-effort writer
routes/         /v1/messages, /v1/chat/completions, ops endpoints; shared _handler
db/             SQLAlchemy models + Alembic migrations
tui/            Textual admin app (tokens, models, usage, status, allowlist modal)
config.py       Settings + upstream key loader
main.py         FastAPI factory + lifespan
cli.py          gateway-admin entrypoint
errors.py       GatewayError hierarchy
logging_conf.py JSON structured logging
metrics.py      Prometheus collectors
```

Non-obvious design points:

- **Best-effort metering.** A DB failure never fails or blocks the proxy
  request. Writes run in a background task with a 2 s statement timeout.
- **Raw-body passthrough.** Non-streaming requests forward the client's bytes
  verbatim. Only streaming OpenAI requests are re-serialized, and only to
  inject `stream_options`.
- **`stream_options.include_usage` is forced true** for OpenAI streaming so
  the gateway can always capture usage, even if the client omitted or
  disabled it.
- **Errors go through `routes/_handler.py`, not `HTTPException`.** The
  handler needs to record a usage row before returning, which
  `HTTPException` short-circuits.

The authoritative design and sequencing live in `docs/superpowers/` — see
`specs/2026-04-23-ai-gateway-proxy-design.md` (design) and
`plans/2026-04-23-ai-gateway-proxy.md` (34-task implementation plan with
commit messages).

## Deployment

1. `uv sync` into `/opt/ai-gateway/.venv`.
2. Copy `ops/ai-gateway.service` to `/etc/systemd/system/`.
3. Copy `ops/gateway.env.example` to `/etc/ai-gateway/gateway.env`,
   set `GATEWAY_DB_URL`, optionally override `GATEWAY_BIND_HOST`
   (default `0.0.0.0`), `GATEWAY_BIND_PORT` (default `8080`),
   `GATEWAY_WORKERS` (default `4`).
4. Copy `ops/secrets.env.example` to `/etc/ai-gateway/secrets.env`, fill in
   the upstream keys you need (Azure keys, `OPENAI_API_KEY`,
   `ANTHROPIC_API_KEY`), `chmod 0600`.
5. `systemctl daemon-reload && systemctl enable --now ai-gateway`.

The unit runs `${GATEWAY_WORKERS}` uvicorn workers as `gateway:gateway`,
runs `alembic upgrade head` in `ExecStartPre`, and hardens the process
with `NoNewPrivileges`, `ProtectSystem=strict`, `ProtectHome`,
`PrivateTmp`, and `LimitNOFILE=65536`.

Logs are JSON-structured to **stdout**, captured by systemd into
journald.  View with `journalctl -u ai-gateway -f`; structured fields
are searchable via `journalctl -u ai-gateway -o json`.  No file-based
log rotation is configured; let journald manage retention via
`journald.conf`.

## Runbook

- **Rotate an upstream key.** Edit `/etc/ai-gateway/secrets.env`,
  `systemctl restart ai-gateway`.  The secrets file is read once at
  startup; live reload is not implemented.  systemd brings the service
  back in a few seconds and uvicorn's graceful-shutdown drains
  in-flight requests before the process exits.
- **Revoke a token.** `gateway-admin` → Tokens → `r`.
- **Add a model.** `gateway-admin` → Models (`m`) → `a`.
- **Retire a model.** `gateway-admin` → Models (`m`) → `t` (toggle active).
- **Diagnose 429s.** `gateway-admin` → Usage (`u`), filter by subject,
  inspect `error_code` (`rate_limited` vs `concurrency_cap`).
- **Investigate a slow request.** Check `latency_ms` in `usage_events`; cross-
  reference the `gateway_upstream_latency_seconds` (non-streaming, full
  response) or `gateway_upstream_ttfb_seconds` (streaming, headers
  received) Prometheus histogram depending on the route.

## Prometheus multiprocess mode

The systemd unit and Docker image both run uvicorn with multiple
workers (`--workers 4` and `--workers 2` respectively).  Each worker is
its own process with its own counter/gauge/histogram values; without
multiprocess mode every `/metrics` scrape would only see one worker's
metrics, undercounting requests, inflight, and rate-limit hits.

The fix:

- `PROMETHEUS_MULTIPROC_DIR` is set in both deployments
  (`/tmp/prometheus-multiproc`).  prometheus_client writes
  per-process file shards there instead of in-process state.
- `/metrics` builds a fresh `CollectorRegistry` on every scrape and
  uses `MultiProcessCollector` to aggregate the shards across all
  live workers.
- The container entrypoint and the systemd `ExecStartPre` both
  ensure the dir exists and is wiped of stale shards before uvicorn
  starts.
- Each worker's lifespan teardown calls
  `multiprocess.mark_process_dead(getpid())` so its shards are
  dropped from future scrapes.

If `PROMETHEUS_MULTIPROC_DIR` is unset (single-process dev runs,
unit tests), `/metrics` falls back to the default in-process registry.
