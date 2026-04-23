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
