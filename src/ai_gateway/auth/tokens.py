import hashlib
import secrets
from base64 import urlsafe_b64encode

PREFIX = "glk_"

def generate_token() -> str:
    return PREFIX + urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode("ascii")

def hash_token(raw: str) -> bytes:
    return hashlib.sha256(raw.encode("utf-8")).digest()
