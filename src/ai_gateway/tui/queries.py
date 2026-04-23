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
