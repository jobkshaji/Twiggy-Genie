"""State persistence.

The state is one JSON document. It is always written to a local file
(``data/db.json`` by default, atomic temp file + rename).

If ``DATABASE_URL`` is set, the same document is also stored in Postgres
(``app/pg.py``), so a host with no disk keeps users and orders across restarts.
Postgres is the source of truth at startup; the file is a local copy.

Set ``DATABASE_URL`` to empty to run with the file only, as before.
"""
from __future__ import annotations

import json
import os
import secrets
import sys
import threading
from datetime import datetime, timezone
from typing import Any

from . import config, pg

_store: dict[str, Any] | None = None
_lock = threading.RLock()
# off: no DATABASE_URL. ok: row loaded. empty: no row yet. error: load failed.
_pg_state = "off"


def now_iso() -> str:
    return datetime.now().astimezone().isoformat()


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


def _merge(parsed: dict[str, Any]) -> dict[str, Any]:
    base = fresh_db()
    meta = {**base["meta"], **(parsed.get("meta") or {})}
    return {**base, **parsed, "meta": meta}


def _read_file() -> dict[str, Any] | None:
    path = config.DB_FILE
    if not path.exists():
        return None
    try:
        return _merge(json.loads(path.read_text(encoding="utf-8")))
    except Exception:
        return None


def _write_file(state: dict[str, Any]) -> None:
    path = config.DB_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


def db() -> dict[str, Any]:
    global _store, _pg_state
    if _store is not None:
        return _store

    remote: dict[str, Any] | None = None
    if pg.enabled():
        try:
            remote = pg.load_state()
            _pg_state = "ok" if remote else "empty"
        except Exception as exc:  # noqa: BLE001 - keep serving with the file copy
            _pg_state = "error"
            print(f"[storage] Postgres unavailable at startup: {exc}. Using the file copy.", file=sys.stderr, flush=True)

    if remote:
        _store = _merge(remote)
        return _store

    _store = _read_file() or fresh_db()
    if _pg_state == "empty":
        # First run with an empty database: seed it with the starting state.
        pg.save_state(_store)
    return _store


def save() -> None:
    global _pg_state
    if _store is None:
        return
    with _lock:
        _write_file(_store)
        # Never write to Postgres after a failed load, or an empty state could
        # replace the users and orders that are already there.
        if pg.enabled() and _pg_state in ("ok", "empty"):
            if pg.save_state(_store):
                _pg_state = "ok"


def storage_mode() -> str:
    """Where state is kept: 'postgres' or 'file'."""
    return "postgres" if pg.enabled() and _pg_state in ("ok", "empty") else "file"


def reset_cache() -> None:
    """Test helper: drop the in-memory cache and reload from file or Postgres."""
    global _store, _pg_state
    _store = None
    _pg_state = "off"


def public_session(session: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": session["id"],
        "messages": session.get("messages", []),
        "pending": session.get("pending"),
        "updated_at": session.get("updated_at"),
    }
