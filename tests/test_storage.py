"""Storage tests: the file copy alone, and the Postgres mirror.

No real database is needed. ``app.pg`` is replaced with fakes, so these test the
choosing and safety logic in ``app.db``.
"""
from __future__ import annotations

import json

import pytest

from app import db, pg


@pytest.fixture(autouse=True)
def _clean(monkeypatch, tmp_path):
    monkeypatch.setenv("DB_FILE", str(tmp_path / "db.json"))
    monkeypatch.setattr(db.config, "DB_FILE", tmp_path / "db.json")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    db.reset_cache()
    yield
    db.reset_cache()


def test_file_only_mode(tmp_path):
    state = db.db()
    state["users"].append({"id": "u_1", "email": "a@example.com"})
    db.save()

    assert pg.enabled() is False
    assert db.storage_mode() == "file"
    written = json.loads((tmp_path / "db.json").read_text(encoding="utf-8"))
    assert written["users"][0]["email"] == "a@example.com"


def test_postgres_row_wins_at_startup(monkeypatch):
    remote = {"users": [{"id": "u_remote", "email": "remote@example.com"}], "meta": {"order_seq": 7}}
    calls = []

    monkeypatch.setenv("DATABASE_URL", "postgresql://example")
    monkeypatch.setattr(pg, "load_state", lambda: remote)
    monkeypatch.setattr(pg, "save_state", lambda state: calls.append(state) or True)

    state = db.db()

    assert state["users"][0]["id"] == "u_remote"
    assert state["meta"]["order_seq"] == 7
    assert calls == []  # loading a row must not write it back
    assert db.storage_mode() == "postgres"


def test_empty_database_is_seeded_once(monkeypatch):
    calls = []

    monkeypatch.setenv("DATABASE_URL", "postgresql://example")
    monkeypatch.setattr(pg, "load_state", lambda: None)
    monkeypatch.setattr(pg, "save_state", lambda state: calls.append(state) or True)

    db.db()
    db.save()

    assert len(calls) >= 1
    assert "users" in calls[0]


def test_save_mirrors_to_postgres(monkeypatch):
    saved = []

    monkeypatch.setenv("DATABASE_URL", "postgresql://example")
    monkeypatch.setattr(pg, "load_state", lambda: {"users": []})
    monkeypatch.setattr(pg, "save_state", lambda state: saved.append(state) or True)

    db.db()["users"].append({"id": "u_2"})
    db.save()

    assert saved and saved[-1]["users"][0]["id"] == "u_2"


def test_failed_load_is_not_overwritten(monkeypatch):
    def boom():
        raise RuntimeError("no route to host")

    writes = []
    monkeypatch.setenv("DATABASE_URL", "postgresql://example")
    monkeypatch.setattr(pg, "load_state", boom)
    monkeypatch.setattr(pg, "save_state", lambda state: writes.append(state) or True)

    state = db.db()
    state["users"].append({"id": "u_3"})
    db.save()

    assert writes == []  # the remote data could not be read, so it must not be replaced
    assert db.storage_mode() == "file"


def test_save_survives_a_write_failure(monkeypatch, tmp_path):
    monkeypatch.setenv("DATABASE_URL", "postgresql://example")
    monkeypatch.setattr(pg, "load_state", lambda: {"users": []})
    monkeypatch.setattr(pg, "save_state", lambda state: False)

    db.db()["users"].append({"id": "u_4"})
    db.save()  # must not raise

    written = json.loads((tmp_path / "db.json").read_text(encoding="utf-8"))
    assert written["users"][0]["id"] == "u_4"
