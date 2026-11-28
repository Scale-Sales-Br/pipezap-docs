"""SQLite: estado técnico (sessões, dedupe, change_log, reminders)."""
from __future__ import annotations

import json
import os
import sqlite3
import threading
from dataclasses import dataclass
from enum import Enum
from datetime import date, datetime, timedelta
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  phone            TEXT PRIMARY KEY,
  state            TEXT NOT NULL DEFAULT 'idle',
  action_id        INTEGER,
  draft_json       TEXT,
  updated_at       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS processed_messages (
  wamid       TEXT PRIMARY KEY,
  received_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS change_log (
  id          INTEGER PRIMARY KEY AUTOINCREMENT,
  ts          TEXT NOT NULL,
  action_id   INTEGER NOT NULL,
  phone       TEXT NOT NULL,
  field       TEXT NOT NULL,
  old_value   TEXT,
  new_value   TEXT,
  source      TEXT,
  raw_input   TEXT
);
CREATE TABLE IF NOT EXISTS reminders (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  phone        TEXT NOT NULL,
  action_ids   TEXT NOT NULL,
  kind         TEXT NOT NULL,
  sent_at      TEXT NOT NULL,
  answered_at  TEXT,
  escalated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_reminders_phone ON reminders(phone);
"""

STATES = {"idle", "awaiting_update", "awaiting_confirm", "creating_action", "choosing_action"}


@dataclass
class Session:
    phone: str
    state: str = "idle"
    action_id: int | None = None
    draft: dict[str, Any] | None = None
    updated_at: datetime | None = None


@dataclass
class Reminder:
    id: int
    phone: str
    action_ids: list[int]
    kind: str
    sent_at: datetime
    answered_at: datetime | None
    escalated_at: datetime | None


def _iso(dt: datetime) -> str:
    return dt.isoformat(timespec="seconds")


def _dt(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


class DB:
    def __init__(self, path: str):
        if path != ":memory:":
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._conn.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.executescript(SCHEMA)
            cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(reminders)")}
            if "escalated_at" not in cols:  # migração de bancos criados com o schema original
                self._conn.execute("ALTER TABLE reminders ADD COLUMN escalated_at TEXT")

    def _exec(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            return self._conn.execute(sql, params)

    def _all(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    # ---------- dedupe ----------

    def mark_processed(self, wamid: str, at: datetime) -> bool:
        """True se é a primeira vez que vemos o wamid."""
        cur = self._exec(
            "INSERT OR IGNORE INTO processed_messages (wamid, received_at) VALUES (?, ?)",
            (wamid, _iso(at)),
        )
        return cur.rowcount == 1

    def cleanup_processed(self, older_than: datetime) -> None:
        self._exec("DELETE FROM processed_messages WHERE received_at < ?", (_iso(older_than),))

    # ---------- sessions ----------

    def get_session(self, phone: str) -> Session:
        rows = self._all("SELECT * FROM sessions WHERE phone = ?", (phone,))
        if not rows:
            return Session(phone=phone)
        r = rows[0]
        return Session(
            phone=r["phone"],
            state=r["state"],
            action_id=r["action_id"],
            draft=json.loads(r["draft_json"]) if r["draft_json"] else None,
            updated_at=_dt(r["updated_at"]),
        )

    def save_session(
        self,
        phone: str,
        state: str,
        at: datetime,
        action_id: int | None = None,
        draft: dict[str, Any] | None = None,
    ) -> None:
        assert state in STATES, state
        self._exec(
            """INSERT INTO sessions (phone, state, action_id, draft_json, updated_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(phone) DO UPDATE SET state=excluded.state, action_id=excluded.action_id,
                 draft_json=excluded.draft_json, updated_at=excluded.updated_at""",
            (phone, state, action_id, json.dumps(draft, default=str) if draft else None, _iso(at)),
        )

    def reset_session(self, phone: str, at: datetime) -> None:
        self.save_session(phone, "idle", at)

    # ---------- change_log ----------

    def log_change(
        self,
        at: datetime,
        action_id: int,
        phone: str,
        field: str,
        old: Any,
        new: Any,
        source: str,
        raw: str | None,
    ) -> None:
        self._exec(
            """INSERT INTO change_log (ts, action_id, phone, field, old_value, new_value, source, raw_input)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (_iso(at), action_id, phone, field, _s(old), _s(new), source, raw),
        )

    def changes_for(self, action_id: int) -> list[sqlite3.Row]:
        return self._all("SELECT * FROM change_log WHERE action_id = ? ORDER BY id", (action_id,))

    # ---------- reminders ----------

    def add_reminder(self, phone: str, action_ids: list[int], kind: str, at: datetime) -> int:
        cur = self._exec(
            "INSERT INTO reminders (phone, action_ids, kind, sent_at) VALUES (?, ?, ?, ?)",
            (phone, json.dumps(action_ids), kind, _iso(at)),
        )
        return int(cur.lastrowid)

    def mark_answered(self, phone: str, at: datetime) -> None:
        self._exec(
            "UPDATE reminders SET answered_at = ? WHERE phone = ? AND answered_at IS NULL "
            "AND kind NOT IN ('escalation', 'weekly')",
            (_iso(at), phone),
        )

    def mark_escalated(self, reminder_id: int, at: datetime) -> None:
        self._exec("UPDATE reminders SET escalated_at = ? WHERE id = ?", (_iso(at), reminder_id))

    def reminders(self, since: datetime | None = None) -> list[Reminder]:
        sql, params = "SELECT * FROM reminders", ()
        if since:
            sql, params = sql + " WHERE sent_at >= ?", (_iso(since),)
        return [
            Reminder(
                id=r["id"],
                phone=r["phone"],
                action_ids=json.loads(r["action_ids"]),
                kind=r["kind"],
                sent_at=_dt(r["sent_at"]),
                answered_at=_dt(r["answered_at"]),
                escalated_at=_dt(r["escalated_at"]),
            )
            for r in self._all(sql + " ORDER BY id", params)
        ]

    def pending_escalations(self, older_than: datetime) -> list[Reminder]:
        return [
            r
            for r in self.reminders(since=older_than - timedelta(days=14))
            if r.kind not in ("escalation", "weekly")
            and r.answered_at is None
            and r.escalated_at is None
            and r.sent_at <= older_than
        ]

    def last_reminded(self) -> dict[int, date]:
        """Último dia em que cada ação foi cobrada (para não repetir cobrança)."""
        out: dict[int, date] = {}
        for r in self.reminders():
            if r.kind in ("escalation", "weekly"):
                continue
            for aid in r.action_ids:
                d = r.sent_at.date()
                if aid not in out or d > out[aid]:
                    out[aid] = d
        return out

    def phones_reminded_on(self, day: date) -> set[str]:
        return {
            r.phone
            for r in self.reminders(since=datetime.combine(day, datetime.min.time()) - timedelta(days=1))
            if r.sent_at.date() == day and r.kind not in ("escalation", "weekly")
        }


def _s(v: Any) -> str | None:
    if v is None:
        return None
    if isinstance(v, Enum):
        return v.value
    return str(v)

