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
