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
