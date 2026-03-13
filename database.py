"""
Database Layer (stdlib sqlite3)
================================
Pure Python sqlite3 — no third-party ORM required.

Tables:
  users  – GitHub OAuth users (github_id, username, access_token)
  labs   – one lab per student, tracks repo + CI results
"""

import sqlite3
from contextlib import contextmanager

DB_PATH = "lab.db"


# ---------------------------------------------------------------------------
# Connection helper
# ---------------------------------------------------------------------------

@contextmanager
def get_conn():
    """Yield a sqlite3 connection with row_factory set to dict-like rows."""
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Schema initialisation
# ---------------------------------------------------------------------------

def init_db(app=None):
    """Create tables if they don't exist yet. Safe to call on every start."""
    with get_conn() as conn:
        conn.executescript("""
            CREATE TABLE IF NOT EXISTS users (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                github_id       TEXT    UNIQUE NOT NULL,
                github_username TEXT    NOT NULL,
                access_token    TEXT    NOT NULL,
                created_at      TEXT    DEFAULT (datetime('now'))
            );

            CREATE TABLE IF NOT EXISTS labs (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id         INTEGER NOT NULL REFERENCES users(id),
                repo_name       TEXT    NOT NULL,
                repo_url        TEXT    NOT NULL,
                repo_full_name  TEXT    NOT NULL,
                status          TEXT    DEFAULT 'active',
                created_at      TEXT    DEFAULT (datetime('now')),
                last_push_at    TEXT,
                workflow_run_id TEXT,
                ci_conclusion   TEXT,
                tests_passed    INTEGER,
                tests_total     INTEGER,
                score           REAL
            );
        """)


# ---------------------------------------------------------------------------
# User helpers
# ---------------------------------------------------------------------------

def upsert_user(github_id: str, github_username: str, access_token: str) -> dict:
    """Create user on first login; update token on subsequent logins."""
    user_id = None
    with get_conn() as conn:
        existing = conn.execute(
            "SELECT id FROM users WHERE github_id = ?", (github_id,)
        ).fetchone()

        if existing:
            user_id = dict(existing)["id"]
            conn.execute(
                "UPDATE users SET access_token = ?, github_username = ? WHERE github_id = ?",
                (access_token, github_username, github_id),
            )
        else:
            cur = conn.execute(
                "INSERT INTO users (github_id, github_username, access_token) VALUES (?,?,?)",
                (github_id, github_username, access_token),
            )
            user_id = cur.lastrowid
    # Read back after commit so we see the updated values
    return get_user_by_id(user_id)


def get_user_by_id(user_id: int):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        return dict(row) if row else None


# ---------------------------------------------------------------------------
# Lab helpers
# ---------------------------------------------------------------------------

def create_lab(user_id: int, repo_name: str, repo_url: str, repo_full_name: str) -> dict:
    with get_conn() as conn:
        cur = conn.execute(
            """INSERT INTO labs (user_id, repo_name, repo_url, repo_full_name, status)
               VALUES (?,?,?,?,'active')""",
            (user_id, repo_name, repo_url, repo_full_name),
        )
        lab_id = cur.lastrowid
    return get_lab_by_id(lab_id)


def get_lab_by_id(lab_id: int):
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM labs WHERE id = ?", (lab_id,)).fetchone()
        return dict(row) if row else None


def get_latest_lab_for_user(user_id: int):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM labs WHERE user_id = ? ORDER BY created_at DESC LIMIT 1",
            (user_id,),
        ).fetchone()
        return dict(row) if row else None


def get_active_lab_for_user(user_id: int):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM labs WHERE user_id = ? AND status = 'active' LIMIT 1",
            (user_id,),
        ).fetchone()
        return dict(row) if row else None


def get_lab_by_repo(repo_full_name: str):
    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM labs WHERE repo_full_name = ? LIMIT 1",
            (repo_full_name,),
        ).fetchone()
        return dict(row) if row else None


def update_lab(lab_id: int, **kwargs):
    """Generic update: pass column=value keyword args."""
    if not kwargs:
        return
    cols = ", ".join(f"{k} = ?" for k in kwargs)
    vals = list(kwargs.values()) + [lab_id]
    with get_conn() as conn:
        conn.execute(f"UPDATE labs SET {cols} WHERE id = ?", vals)
