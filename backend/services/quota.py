"""Quota accounting: single source for main + sync (no import cycle).

user_bytes/check_quota lived in backend.main, which sync could only reach
via a lazy ``from backend import deps`` import. This module owns the logic;
main keeps thin wrappers for backwards compat (tests use main.user_bytes).
"""
from __future__ import annotations

import logging
import sqlite3

from fastapi import HTTPException

log = logging.getLogger(__name__)

def quota_cap() -> int:
    try:
        from backend import config as _cfg

        return int(_cfg.load().MAX_BYTES_PER_USER)
    except Exception:
        return 524288000


def user_bytes(user: str, con: sqlite3.Connection | None = None) -> int:
    # File sizes come from the project_files table, never from a filesystem
    # walk (every write goes through services/project_files).
    # Signatures stay put: sync.py reads quota through these (short-lived
    # cache there, Interna here).
    from backend import db as _db

    owns_connection = con is None
    con = con if con is not None else _db.connect()
    try:
        r = con.execute(
            "SELECT COALESCE(SUM(LENGTH(CAST(content AS BLOB))),0)"
            " + COALESCE(SUM(LENGTH(yjs)),0) AS n FROM docs WHERE owner=?",
            (user,),
        ).fetchone()
        total = int(r["n"] or 0)
        s = con.execute(
            "SELECT COALESCE(SUM(LENGTH(CAST(s.content AS BLOB))),0) AS n"
            " FROM snapshots s JOIN docs d ON d.id=s.doc_id WHERE d.owner=?",
            (user,),
        ).fetchone()
        total += int(s["n"] or 0)
        t = con.execute(
            "SELECT COALESCE(SUM(LENGTH(CAST(content AS BLOB))),0) AS n"
            " FROM templates WHERE owner=?",
            (user,),
        ).fetchone()
        total += int(t["n"] or 0)
        pr = con.execute(
            "SELECT COALESCE(SUM(f.size),0) AS n "
            "FROM project_files f JOIN projects p ON p.id=f.project_id WHERE p.owner=?", (user,)
        ).fetchone()
        total += int(pr["n"] or 0)
        total += int(con.execute("SELECT COALESCE(SUM(LENGTH(fr.yjs)),0) FROM file_rooms fr JOIN projects p ON p.id=fr.project_id WHERE p.owner=?", (user,)).fetchone()[0])
        ps = con.execute("SELECT COALESCE(SUM(LENGTH(CAST(s.content AS BLOB))),0) AS n FROM project_snapshots s JOIN projects p ON p.id=s.project_id WHERE p.owner=?", (user,)).fetchone()
        total += int(ps["n"] or 0)
        total += int(con.execute("SELECT COALESCE(SUM(LENGTH(content)),0) FROM trash_entries WHERE owner=?", (user,)).fetchone()[0])
        total += int(con.execute("SELECT COALESCE(SUM(LENGTH(CAST(s.files AS BLOB))),0) FROM suggestion_packages s JOIN projects p ON p.id=s.project_id WHERE p.owner=?", (user,)).fetchone()[0])
        a = con.execute("SELECT avatar FROM users WHERE name=?", (user,)).fetchone()
        if a and a["avatar"]:
            total += len(a["avatar"].encode("utf-8"))
        c = con.execute("SELECT COALESCE(SUM(LENGTH(CAST(c.suggestion_old AS BLOB)) + "
                        "LENGTH(CAST(c.replacement AS BLOB))),0) AS n FROM comments c "
                        "JOIN docs d ON d.id=c.doc_id WHERE d.owner=?", (user,)).fetchone()
        total += int(c["n"] or 0)
    finally:
        if owns_connection:
            con.close()
    return total


def is_over_quota(user: str) -> bool:
    """True when the user is over quota. Lets OperationalError through."""
    return user_bytes(user) > user_cap(user)


def migration_allowance(user: str, con: sqlite3.Connection | None = None) -> int:
    from backend import db

    own = con is None
    con = db.connect() if con is None else con
    try:
        row = con.execute("SELECT migration_bytes FROM users WHERE name=?", (user,)).fetchone()
        return int(row[0]) if row else 0
    finally:
        if own:
            con.close()


def user_cap(user: str, con: sqlite3.Connection | None = None) -> int:
    return quota_cap() + migration_allowance(user, con)


def doc_owner(doc_id: str, fallback: str = "") -> str:
    from backend import db as _db

    con = _db.connect()
    try:
        r = con.execute("SELECT owner FROM docs WHERE id=?", (doc_id,)).fetchone()
        return r["owner"] if r else fallback
    finally:
        con.close()


def check_quota(user: str, extra: int, con: sqlite3.Connection | None = None) -> None:
    """Raise 413 when usage plus extra bytes passes the cap. A write that shrinks storage (extra < 0) always passes.

    With extra=0 this is a post-check: call it after the write inside the same transaction.
    """
    if extra < 0:
        return
    current = user_bytes(user) if con is None else user_bytes(user, con)
    if current + extra > user_cap(user, con):
        raise HTTPException(413, "Quota exceeded")

