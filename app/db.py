"""JSON-file persistence.

State is one JSON document (data/db.json by default) written atomically
(temp file + rename). Small and dependency-free; swap this module for a
database later without touching commerce, MCP or the agent.
"""
from __future__ import annotations

import json
import os
import secrets
import threading
from datetime import datetime, timezone
from typing import Any

from . import config

_store: dict[str, Any] | None = None
_lock = threading.RLock()


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def new_id(prefix: str, nbytes: int = 9) -> str:
    import base64

    raw = base64.urlsafe_b64encode(secrets.token_bytes(nbytes)).decode("ascii").rstrip("=")
    return f"{prefix}_{raw}"


def fresh_db() -> dict[str, Any]:
    return {
        "meta": {"secret": "", "order_seq": 0, "created_at": now_iso()},
        "users": [],
        "carts": {},
        "orders": [],
        "confirmations": {},
        "sessions": {},
    }


def db() -> dict[str, Any]:
    global _store
    if _store is not None:
        return _store
    path = config.DB_FILE
    if path.exists():
        try:
            parsed = json.loads(path.read_text(encoding="utf-8"))
            base = fresh_db()
            meta = {**base["meta"], **(parsed.get("meta") or {})}
            _store = {**base, **parsed, "meta": meta}
        except Exception:
            _store = fresh_db()
    else:
        _store = fresh_db()
    return _store


def save() -> None:
    if _store is None:
        return
    with _lock:
        config.DB_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = config.DB_FILE.with_name(f"{config.DB_FILE.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(_store, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, config.DB_FILE)


def reset_cache() -> None:
    """Test helper: drop the in-memory cache and reload from disk."""
    global _store
    _store = None


def public_session(session: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": session["id"],
        "messages": session.get("messages", []),
        "pending": session.get("pending"),
        "updated_at": session.get("updated_at"),
    }
