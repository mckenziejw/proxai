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
    session.add(token)
    await session.commit()
    with pytest.raises(ModelError):
        await resolve_model(token, {}, route_provider="anthropic", session=session)

@pytest.mark.asyncio
async def test_unknown_model_raises(session):
    token = _make_token()
    session.add(token)
    await session.commit()
    with pytest.raises(ModelError):
        await resolve_model(token, {"model": "unknown"}, route_provider="anthropic", session=session)

@pytest.mark.asyncio
async def test_inactive_model_raises(session):
    token = _make_token()
    dep = ModelDeployment(canonical="m", provider="anthropic", endpoint_style="azure_foundry",
                          base_url="https://test.example/x", api_version="v", key_ref="K", active=False)
    session.add_all([token, dep])
    await session.commit()
    with pytest.raises(ModelError):
        await resolve_model(token, {"model": "m"}, route_provider="anthropic", session=session)

@pytest.mark.asyncio
async def test_provider_mismatch_raises(session):
    token = _make_token()
    dep = ModelDeployment(canonical="m", provider="openai", endpoint_style="azure_foundry",
                          base_url="https://test.example/x", api_version="v", key_ref="K", active=True)
    session.add_all([token, dep])
    await session.commit()
    with pytest.raises(ModelError) as ei:
        await resolve_model(token, {"model": "m"}, route_provider="anthropic", session=session)
    assert "provider" in str(ei.value).lower()

@pytest.mark.asyncio
async def test_empty_allowlist_allows_any(session):
    token = _make_token()
    dep = ModelDeployment(canonical="m", provider="anthropic", endpoint_style="azure_foundry",
                          base_url="https://test.example/x", api_version="v", key_ref="K", active=True)
    session.add_all([token, dep])
    await session.commit()
    got = await resolve_model(token, {"model": "m"}, route_provider="anthropic", session=session)
    assert got.canonical == "m"

@pytest.mark.asyncio
async def test_populated_allowlist_restricts(session):
    token = _make_token()
    dep = ModelDeployment(canonical="m", provider="anthropic", endpoint_style="azure_foundry",
                          base_url="https://test.example/x", api_version="v", key_ref="K", active=True)
    session.add_all([token, dep])
    await session.flush()
    session.add(TokenModelAllowlist(token_id=token.id, model="other"))
    await session.commit()
    with pytest.raises(AllowlistError):
        await resolve_model(token, {"model": "m"}, route_provider="anthropic", session=session)
