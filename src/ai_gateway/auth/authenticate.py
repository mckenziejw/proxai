from datetime import datetime, timezone
from typing import TYPE_CHECKING

from sqlalchemy import select

from ai_gateway.errors import AuthError

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

from ai_gateway.db import Token
from ai_gateway.auth.tokens import hash_token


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
