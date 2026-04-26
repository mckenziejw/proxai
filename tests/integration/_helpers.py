from uuid import uuid4
from ai_gateway.auth.tokens import generate_token, hash_token
from ai_gateway.db import Token, ModelDeployment, TokenModelAllowlist

async def make_token(session, *, rpm=60, conc=2, allowlist=None) -> tuple[str, Token]:
    raw = generate_token()
    t = Token(
        id=uuid4(), token_hash=hash_token(raw), name="t", subject="student:x",
        kind="student", rpm_limit=rpm, concurrency_limit=conc,
    )
    session.add(t)
    await session.flush()
    if allowlist:
        for m in allowlist:
            session.add(TokenModelAllowlist(token_id=t.id, model=m))
    await session.commit()
    return raw, t

async def make_deployment(
    session, *,
    canonical="claude-3", provider="anthropic",
    endpoint_style="azure_foundry",
) -> ModelDeployment:
    d = ModelDeployment(
        canonical=canonical, provider=provider,
        endpoint_style=endpoint_style,
        base_url="https://foundry.test/anthropic/deployments/" + canonical,
        api_version="2024-05-01",
        key_ref="K_TEST", active=True,
    )
    session.add(d)
    await session.commit()
    return d
