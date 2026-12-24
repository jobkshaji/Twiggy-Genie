"""Optional Postgres storage for the state document.

The app keeps its whole state in one JSON document (see ``app/db.py``). When
``DATABASE_URL`` is set, that same document is also stored in one Postgres row,
so users and orders survive a restart or redeploy on a host with no disk.

Design notes:
- One row, one column: no schema churn when the state gains a field.
- Every call opens a short connection and closes it. Traffic is low, and this
  avoids a broken pooled connection after the database sleeps.
- Nothing here is imported at startup unless ``DATABASE_URL`` is set, so the
  app still runs with no Postgres driver installed.
"""
from __future__ import annotations

import json
import os
import sys
import time
from typing import Any

TABLE = "twiggy_state"
ROW_ID = "main"
CONNECT_TIMEOUT_SECONDS = 10


def database_url() -> str:
    return (os.environ.get("DATABASE_URL") or "").strip()


def enabled() -> bool:
    return bool(database_url())


def _log(message: str) -> None:
    print(f"[storage] {message}", file=sys.stderr, flush=True)


def _connect():
    import psycopg  # imported here so a missing driver only affects Postgres mode

    return psycopg.connect(database_url(), connect_timeout=CONNECT_TIMEOUT_SECONDS, autocommit=True)


def _ensure_schema(conn) -> None:
    conn.execute(
        f"create table if not exists {TABLE} ("
        "id text primary key, "
        "data jsonb not null, "
        "saved_at timestamptz not null default now())"
    )


def load_state(attempts: int = 2) -> dict[str, Any] | None:
    """Return the saved document, or None when the table has no row yet.

    Raises after the last attempt, so the caller can decide to keep the file
    copy instead of overwriting good remote data with an empty state.
    """
    last: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            with _connect() as conn:
                _ensure_schema(conn)
                row = conn.execute(f"select data from {TABLE} where id = %s", (ROW_ID,)).fetchone()
            if not row:
                return None
            data = row[0]
            if isinstance(data, str):  # driver returned text, not jsonb
                data = json.loads(data)
            return data if isinstance(data, dict) else None
        except Exception as exc:  # noqa: BLE001 - retry any failure
            last = exc
            _log(f"load attempt {attempt}/{attempts} failed: {exc}")
            if attempt < attempts:
                time.sleep(2 * attempt)
    raise RuntimeError(f"could not load state from Postgres: {last}")


def save_state(state: dict[str, Any], attempts: int = 2) -> bool:
    """Write the document to Postgres. Returns False if every attempt failed."""
    payload = json.dumps(state, ensure_ascii=False)
    for attempt in range(1, attempts + 1):
        try:
            with _connect() as conn:
                _ensure_schema(conn)
                conn.execute(
                    f"insert into {TABLE} (id, data, saved_at) values (%s, %s::jsonb, now()) "
                    "on conflict (id) do update set data = excluded.data, saved_at = excluded.saved_at",
                    (ROW_ID, payload),
                )
            return True
        except Exception as exc:  # noqa: BLE001 - retry any failure
            _log(f"save attempt {attempt}/{attempts} failed: {exc}")
            if attempt < attempts:
                time.sleep(2 * attempt)
    return False
