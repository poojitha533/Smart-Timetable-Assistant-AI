"""Workspace isolation and transactional SQLite storage."""

import hashlib
import os
import secrets
import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

load_dotenv()


def zone():
    return ZoneInfo(os.getenv("TIMEZONE", "Asia/Kolkata"))


def now():
    return datetime.now(zone()).replace(tzinfo=None, second=0, microsecond=0)


@contextmanager
def transaction():
    path = Path(os.getenv("DATABASE_PATH", "data/timetable.sqlite3"))
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    try:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE")
        yield db
        db.commit()
    finally:
        db.close()


def init():
    with transaction() as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, key_hash TEXT UNIQUE NOT NULL,
          name TEXT NOT NULL, opens INTEGER DEFAULT 480, closes INTEGER DEFAULT 1260,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS classes(id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users,
          faculty TEXT, weekdays TEXT, first_day TEXT, last_day TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS events(id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users,
          class_id INTEGER REFERENCES classes ON DELETE SET NULL, kind TEXT NOT NULL, title TEXT NOT NULL,
          subject TEXT, location TEXT, start TEXT NOT NULL, end TEXT NOT NULL, lead INTEGER DEFAULT 60,
          google_id TEXT, etag TEXT, dirty INTEGER DEFAULT 1, deleted INTEGER DEFAULT 0,
          all_day INTEGER DEFAULT 0, updated_at TEXT DEFAULT CURRENT_TIMESTAMP,
          created_at TEXT DEFAULT CURRENT_TIMESTAMP, UNIQUE(user_id, google_id));
        CREATE INDEX IF NOT EXISTS agenda ON events(user_id,start,end);
        CREATE TABLE IF NOT EXISTS assignments(event_id TEXT PRIMARY KEY REFERENCES events ON DELETE CASCADE,
          description TEXT, priority TEXT, status TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS examinations(event_id TEXT PRIMARY KEY REFERENCES events ON DELETE CASCADE,
          preparation TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS study_sessions(event_id TEXT PRIMARY KEY REFERENCES events ON DELETE CASCADE,
          difficulty TEXT, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS reminders(event_id TEXT REFERENCES events ON DELETE CASCADE,
          due TEXT, seen INTEGER DEFAULT 0, created_at TEXT DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(event_id,due));
        CREATE TABLE IF NOT EXISTS google_calendar_tokens(user_id INTEGER PRIMARY KEY REFERENCES users,
          ciphertext TEXT NOT NULL, created_at TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS sync_conflicts(event_id TEXT PRIMARY KEY REFERENCES events);
        CREATE TABLE IF NOT EXISTS google_accounts(user_id INTEGER PRIMARY KEY REFERENCES users, subject TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS email_settings(user_id INTEGER PRIMARY KEY REFERENCES users, address TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS oauth_requests(state TEXT PRIMARY KEY, user_id INTEGER REFERENCES users,
          verifier TEXT NOT NULL, expires INTEGER NOT NULL);
        """)


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def workspace(name="Student"):
    token = secrets.token_urlsafe(32)
    with transaction() as db:
        uid = db.execute(
            "INSERT INTO users(key_hash,name) VALUES(?,?)", (digest(token), name)
        ).lastrowid
    return uid, token


def rows(sql, params=()):
    with transaction() as db:
        return [dict(row) for row in db.execute(sql, params)]


def login(token):
    found = rows("SELECT id FROM users WHERE key_hash=?", (digest(token.strip()),))
    return found[0]["id"] if found else None


JOIN = """SELECT e.*,a.description,a.priority,a.status,x.preparation,s.difficulty,c.faculty
FROM events e LEFT JOIN assignments a ON a.event_id=e.id LEFT JOIN examinations x ON x.event_id=e.id
LEFT JOIN study_sessions s ON s.event_id=e.id LEFT JOIN classes c ON c.id=e.class_id"""


def agenda(uid):
    return rows(
        JOIN + " WHERE e.user_id=? AND e.deleted=0 ORDER BY e.start,e.title", (uid,)
    )


def profile(uid):
    return rows("SELECT * FROM users WHERE id=?", (uid,))[0]
