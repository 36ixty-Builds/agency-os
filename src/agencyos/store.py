"""Small persistence adapter: SQLite locally, Supabase PostgREST when configured."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx

TABLE_FIELDS: dict[str, tuple[str, ...]] = {
    "leads": ("id", "name", "company", "website", "website_status", "email", "phone", "address",
              "city", "country", "category", "source", "score", "temperature", "signals", "notes",
              "created_at", "archived_at"),
    "clients": ("id", "name", "company", "email", "phone", "status", "notes", "created_at", "archived_at"),
    "projects": ("id", "client_id", "name", "description", "status", "due_date", "created_at", "archived_at"),
    "proposals": ("id", "client_id", "title", "amount_cents", "currency", "status", "scope",
                  "content", "created_at", "archived_at"),
    "outreach_messages": ("id", "lead_id", "channel", "recipient", "subject", "body", "status",
                          "scheduled_for", "sent_at", "created_at", "archived_at"),
    "activities": ("id", "kind", "message", "entity_id", "created_at"),
    "support_tickets": ("id", "client_id", "title", "body", "status", "priority", "created_at", "archived_at"),
}

SQLITE_SCHEMA = """
CREATE TABLE IF NOT EXISTS leads (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, company TEXT, website TEXT,
 website_status TEXT NOT NULL DEFAULT 'UNKNOWN', email TEXT, phone TEXT, address TEXT,
 city TEXT, country TEXT, category TEXT, source TEXT NOT NULL DEFAULT 'manual',
 score INTEGER NOT NULL DEFAULT 0, temperature TEXT NOT NULL DEFAULT 'LOW',
 signals TEXT NOT NULL DEFAULT '[]', notes TEXT, created_at TEXT NOT NULL, archived_at TEXT
);
CREATE TABLE IF NOT EXISTS clients (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, company TEXT, email TEXT, phone TEXT,
 status TEXT NOT NULL DEFAULT 'prospect', notes TEXT, created_at TEXT NOT NULL, archived_at TEXT
);
CREATE TABLE IF NOT EXISTS projects (
 id TEXT PRIMARY KEY, client_id TEXT, name TEXT NOT NULL, description TEXT,
 status TEXT NOT NULL DEFAULT 'discovery', due_date TEXT, created_at TEXT NOT NULL, archived_at TEXT
);
CREATE TABLE IF NOT EXISTS proposals (
 id TEXT PRIMARY KEY, client_id TEXT, title TEXT NOT NULL, amount_cents INTEGER NOT NULL DEFAULT 0,
 currency TEXT NOT NULL DEFAULT 'USD', status TEXT NOT NULL DEFAULT 'draft',
 scope TEXT NOT NULL DEFAULT '', content TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, archived_at TEXT
);
CREATE TABLE IF NOT EXISTS outreach_messages (
 id TEXT PRIMARY KEY, lead_id TEXT, channel TEXT NOT NULL DEFAULT 'email', recipient TEXT,
 subject TEXT NOT NULL DEFAULT '', body TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending_review',
 scheduled_for TEXT, sent_at TEXT, created_at TEXT NOT NULL, archived_at TEXT
);
CREATE TABLE IF NOT EXISTS activities (
 id TEXT PRIMARY KEY, kind TEXT NOT NULL, message TEXT NOT NULL, entity_id TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS support_tickets (
 id TEXT PRIMARY KEY, client_id TEXT, title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '',
 status TEXT NOT NULL DEFAULT 'open', priority TEXT NOT NULL DEFAULT 'normal', created_at TEXT NOT NULL, archived_at TEXT
);
CREATE INDEX IF NOT EXISTS leads_score_idx ON leads(score DESC);
CREATE INDEX IF NOT EXISTS leads_created_idx ON leads(created_at DESC);
CREATE INDEX IF NOT EXISTS outreach_status_idx ON outreach_messages(status);
CREATE INDEX IF NOT EXISTS projects_status_idx ON projects(status);
"""


def _runtime_value(name: str) -> str | None:
    """Read a secret from Cloudflare's env binding or the local process environment."""
    try:
        from workers import env as worker_env  # type: ignore[import-not-found]

        value = getattr(worker_env, name, None)
        if value is not None:
            return str(value)
    except (ImportError, AttributeError, RuntimeError):
        pass
    return os.getenv(name)


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


class Database:
    """Synchronous data access used by FastAPI sync endpoints."""

    def __init__(self) -> None:
        self.url = (_runtime_value("SUPABASE_URL") or "").rstrip("/")
        self.key = _runtime_value("SUPABASE_SERVICE_ROLE_KEY") or ""
        self.remote = bool(self.url and self.key)
        self.path = _runtime_value("AGENCYOS_DB_PATH") or "./data/agencyos.db"
        if not self.remote:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            with self._connect() as conn:
                conn.executescript(SQLITE_SCHEMA)
                # Upgrade existing local SQLite workspaces safely.
                for table in ("leads", "clients", "projects", "proposals", "outreach_messages", "support_tickets"):
                    columns = {row["name"] for row in conn.execute(f'PRAGMA table_info("{table}")')}
                    if "archived_at" not in columns:
                        conn.execute(f'ALTER TABLE "{table}" ADD COLUMN archived_at TEXT')

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    def _remote(self, method: str, table: str, *, params: dict[str, str] | None = None,
                payload: dict[str, Any] | None = None) -> Any:
        headers = {
            "apikey": self.key,
            "Authorization": f"Bearer {self.key}",
            "Content-Type": "application/json",
        }
        if method in {"POST", "PATCH"}:
            headers["Prefer"] = "return=representation"
        response = httpx.request(
            method,
            f"{self.url}/rest/v1/{table}",
            params=params,
            json=payload,
            headers=headers,
            timeout=20.0,
        )
        response.raise_for_status()
        if response.status_code == 204 or not response.content:
            return None
        return response.json()

    @staticmethod
    def _validate_table(table: str) -> None:
        if table not in TABLE_FIELDS:
            raise ValueError("Unsupported data collection.")

    @staticmethod
    def _normalise(row: dict[str, Any]) -> dict[str, Any]:
        result = dict(row)
        if isinstance(result.get("signals"), str):
            try:
                result["signals"] = json.loads(result["signals"])
            except json.JSONDecodeError:
                result["signals"] = []
        return result

    def list(self, table: str, *, limit: int = 100, query: str | None = None,
             archived: bool = False) -> list[dict[str, Any]]:
        self._validate_table(table)
        limit = max(1, min(limit, 250))
        searchable = {
            "leads": ("name", "company", "email", "website", "city", "country", "category"),
            "clients": ("name", "company", "email", "phone", "status"),
            "projects": ("name", "description", "status"),
            "proposals": ("title", "scope", "content", "status"),
            "outreach_messages": ("recipient", "subject", "body", "status"),
            "support_tickets": ("title", "body", "status", "priority"),
            "activities": ("kind", "message"),
        }[table]
        term = re.sub(r"[^a-zA-Z0-9 @._+\\-]", " ", query or "").strip()[:100]
        if self.remote:
            params = {"select": "*", "order": "created_at.desc", "limit": str(limit)}
            if table != "activities":
                params["archived_at"] = "not.is.null" if archived else "is.null"
            if term:
                params["or"] = "(" + ",".join(f"{field}.ilike.*{term}*" for field in searchable) + ")"
            rows = self._remote("GET", table, params=params) or []
            return [self._normalise(row) for row in rows]
        clauses: list[str] = []
        values: list[Any] = []
        if table != "activities":
            clauses.append("archived_at IS NOT NULL" if archived else "archived_at IS NULL")
        if term:
            clauses.append("(" + " OR ".join(f'"{field}" LIKE ?' for field in searchable) + ")")
            values.extend([f"%{term}%"] * len(searchable))
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        values.append(limit)
        with self._connect() as conn:
            rows = conn.execute(
                f'SELECT * FROM "{table}"{where} ORDER BY created_at DESC LIMIT ?', values
            ).fetchall()
            return [self._normalise(dict(row)) for row in rows]

    def get(self, table: str, record_id: str) -> dict[str, Any] | None:
        self._validate_table(table)
        if self.remote:
            rows = self._remote("GET", table, params={"select": "*", "id": f"eq.{record_id}",
                                                       "limit": "1"}) or []
            return self._normalise(rows[0]) if rows else None
        with self._connect() as conn:
            row = conn.execute(f'SELECT * FROM "{table}" WHERE id = ?', (record_id,)).fetchone()
            return self._normalise(dict(row)) if row else None

    def insert(self, table: str, values: dict[str, Any]) -> dict[str, Any]:
        self._validate_table(table)
        allowed = set(TABLE_FIELDS[table])
        if not set(values).issubset(allowed):
            raise ValueError("Unexpected data field.")
        row = {"id": str(uuid4()), "created_at": utc_now(), **values}
        if table == "leads" and isinstance(row.get("signals"), (list, dict)) and not self.remote:
            row["signals"] = json.dumps(row["signals"])
        if self.remote:
            rows = self._remote("POST", table, payload=row) or []
            return self._normalise(rows[0] if rows else row)
        columns = list(row)
        marks = ", ".join("?" for _ in columns)
        with self._connect() as conn:
            conn.execute(
                f'INSERT INTO "{table}" ({", ".join(columns)}) VALUES ({marks})',
                tuple(row[column] for column in columns),
            )
        return self._normalise(row)

    def update(self, table: str, record_id: str, values: dict[str, Any]) -> dict[str, Any] | None:
        self._validate_table(table)
        allowed = set(TABLE_FIELDS[table]) - {"id", "created_at"}
        if not values or not set(values).issubset(allowed):
            raise ValueError("Unexpected or empty update.")
        changes = dict(values)
        if table == "leads" and isinstance(changes.get("signals"), (list, dict)) and not self.remote:
            changes["signals"] = json.dumps(changes["signals"])
        if self.remote:
            rows = self._remote("PATCH", table, params={"id": f"eq.{record_id}"},
                                payload=changes) or []
            return self._normalise(rows[0]) if rows else None
        assignments = ", ".join(f'"{column}" = ?' for column in changes)
        with self._connect() as conn:
            cursor = conn.execute(
                f'UPDATE "{table}" SET {assignments} WHERE id = ?',
                (*changes.values(), record_id),
            )
            if not cursor.rowcount:
                return None
        return self.get(table, record_id)

    def count(self, table: str) -> int:
        self._validate_table(table)
        if self.remote:
            params = {"select": "id", "limit": "1000"}
            if table != "activities":
                params["archived_at"] = "is.null"
            rows = self._remote("GET", table, params=params) or []
            return len(rows)
        clause = "" if table == "activities" else " WHERE archived_at IS NULL"
        with self._connect() as conn:
            return int(conn.execute(f'SELECT COUNT(*) FROM "{table}"{clause}').fetchone()[0])


def log_activity(db: Database, kind: str, message: str, entity_id: str | None = None) -> None:
    db.insert("activities", {"kind": kind, "message": message, "entity_id": entity_id})
