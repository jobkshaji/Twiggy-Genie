"""Passwords (scrypt) and bearer tokens (HMAC-SHA256, JWT-like format)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any

from . import config
from .db import db, save


def _b64url(data: bytes | str) -> str:
    if isinstance(data, str):
        data = data.encode("utf-8")
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64url(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode(data + pad)


def _secret() -> str:
    store = db()
    if not store["meta"].get("secret"):
        store["meta"]["secret"] = config.AUTH_SECRET or secrets.token_hex(32)
        save()
    return config.AUTH_SECRET or store["meta"]["secret"]


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16).hex()
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt.encode("ascii"), n=16384, r=8, p=1, dklen=32)
    return f"scrypt${salt}${digest.hex()}"


def verify_password(password: str, stored: str | None) -> bool:
    if not stored:
        return False
    parts = stored.split("$")
    if len(parts) != 3 or parts[0] != "scrypt":
        return False
    scheme, salt, digest = parts
    candidate = hashlib.scrypt(password.encode("utf-8"), salt=salt.encode("ascii"), n=16384, r=8, p=1, dklen=32)
    return hmac.compare_digest(candidate, bytes.fromhex(digest))


def sign_token(user_id: str, ttl_seconds: int | None = None) -> str:
    ttl = config.TOKEN_TTL_SECONDS if ttl_seconds is None else ttl_seconds
    header = _b64url(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")))
    now = int(time.time())
    payload = _b64url(json.dumps({"sub": user_id, "iat": now, "exp": now + ttl}, separators=(",", ":")))
    sig = hmac.new(_secret().encode("utf-8"), f"{header}.{payload}".encode("ascii"), hashlib.sha256).digest()
    return f"{header}.{payload}.{_b64url(sig)}"


def verify_token(token: str) -> dict[str, Any] | None:
    if not token:
        return None
    parts = token.split(".")
    if len(parts) != 3:
        return None
    header, payload, sig = parts
    expected = hmac.new(_secret().encode("utf-8"), f"{header}.{payload}".encode("ascii"), hashlib.sha256).digest()
    try:
        given = _unb64url(sig)
    except Exception:
        return None
    if not hmac.compare_digest(given, expected):
        return None
    try:
        data = json.loads(_unb64url(payload))
    except Exception:
        return None
    if not data.get("sub") or not isinstance(data.get("exp"), int):
        return None
    if data["exp"] < int(time.time()):
        return None
    return data


def bearer_from_header(header: str | None) -> str:
    if not header:
        return ""
    value = header.strip()
    if value.lower().startswith("bearer "):
        return value[7:].strip()
    return ""


def user_from_token(token: str) -> dict[str, Any] | None:
    payload = verify_token(token)
    if not payload:
        return None
    for user in db()["users"]:
        if user["id"] == payload["sub"]:
            return user
    return None


def public_user(user: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": user["id"],
        "email": user["email"],
        "name": user["name"],
        "is_eval": user["is_eval"],
        "profile": user["profile"],
        "created_at": user["createdAt"],
    }
