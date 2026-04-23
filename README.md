# AI Gateway

Proxies OpenAI and Anthropic API calls to Azure Foundry. See
`docs/superpowers/specs/2026-04-23-ai-gateway-proxy-design.md` for design.

## Development

    uv sync --all-extras
    uv run pytest

## Deployment

1. Install the package to `/opt/ai-gateway` with a venv (`uv sync` inside it).
2. Create `/var/log/ai-gateway` and set ownership: `mkdir -p /var/log/ai-gateway && chown gateway: /var/log/ai-gateway`.
3. Copy `ops/ai-gateway.service` to `/etc/systemd/system/`.
4. Create `/etc/ai-gateway/gateway.env` with at least `GATEWAY_DB_URL`.
5. Copy `ops/secrets.env.example` to `/etc/ai-gateway/secrets.env`, fill in Azure keys, `chmod 0600`.
6. `systemctl daemon-reload && systemctl enable --now ai-gateway`.

## Runbook

- **Rotate Azure key:** edit `/etc/ai-gateway/secrets.env`, `systemctl reload ai-gateway`.
- **Revoke a student token:** `gateway-admin` → Tokens → `r`.
- **Add a model:** TUI → `m` → `a`.
- **Retire a model:** TUI → `m` → `t` (toggle active=false).
- **Diagnose 429s:** TUI → `u` (Usage) → filter by subject → inspect `error_code`.
