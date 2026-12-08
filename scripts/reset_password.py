#!/usr/bin/env python3
"""Set a new password for a user who is locked out.

Run this with the same DATA_DIR as the app. The new password is read from a
prompt (or stdin with --stdin), never from the command line, so it does not
end up in the shell history. All sessions and login links of the user stop working.
"""
from __future__ import annotations

import argparse
import getpass
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from backend import auth, db  # noqa: E402
from backend.constants import MAX_PW, MIN_PW  # noqa: E402


def reset_password(username: str, password: str) -> str:
    """Store the new password, end all sessions and login links, and return the canonical name."""
    if not MIN_PW <= len(password) <= MAX_PW:
        raise SystemExit("password: %d-%d characters" % (MIN_PW, MAX_PW))
    con = db.connect()
    try:
        row = con.execute("SELECT name FROM users WHERE name=? COLLATE NOCASE", (username,)).fetchone()
        if not row:
            raise SystemExit("unknown user: %s" % username)
        con.execute("UPDATE users SET hash=? WHERE name=?", (auth.hash_password(password), row["name"]))
        con.execute("DELETE FROM sessions WHERE username=?", (row["name"],))
        con.execute("DELETE FROM login_tokens WHERE username=?", (row["name"],))
        con.commit()
        return row["name"]
    finally:
        con.close()


def main() -> None:
    ap = argparse.ArgumentParser(description="Set a new password for a user and sign out all their sessions.")
    ap.add_argument("username")
    ap.add_argument("--stdin", action="store_true", help="Read the new password from the first line of stdin.")
    a = ap.parse_args()
    db.init_db()
    if a.stdin:
        password = sys.stdin.readline().rstrip("\r\n")
    else:
        password = getpass.getpass("New password: ")
        if getpass.getpass("Repeat: ") != password:
            raise SystemExit("passwords do not match")
    print("password reset: %s" % reset_password(a.username, password))


if __name__ == "__main__":
    main()
