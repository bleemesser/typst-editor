from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import sqlite3 as _sqlite3
import threading as _threading
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit

from backend import config, db
from backend.constants import PBKDF2_ROUNDS

log = logging.getLogger(__name__)

# PBKDF2 rounds bumped to >= 600k (was 300k). Old hashes keep working;
# create_session() rehashes on successful login (see needs_rehash).
HASH_ROUNDS = 600_000
CURRENT_ROUNDS = max(int(PBKDF2_ROUNDS), HASH_ROUNDS)

_FALLBACK_SESSION_SECONDS = 14 * 24 * 3600
COOKIE = "typst_session"
LOGIN_TOKEN_PREFIX = "tpl_"
LOGIN_TOKEN_RE = re.compile(r"^tpl_[0-9a-f]{64}$")
DUMMY_HASH = f"pbkdf2${CURRENT_ROUNDS}$" + "00" * 16 + "$" + "00" * 32
OIDC_HASH_SENTINEL = "!oidc"


def has_password(stored_hash: str) -> bool:
    """True when a stored hash represents a usable local password."""
    return bool(stored_hash) and not stored_hash.startswith("!")


def provision_user(
    con: _sqlite3.Connection,
    name: str,
    password_hash: str,
    oidc_issuer: str = "",
    oidc_sub: str = "",
) -> None:
    """Insert a new user row along with the starter Tutorial document."""
    from backend.services import projects
    from backend.services.tutorial import TUTORIAL

    con.execute(
        "INSERT INTO users (name, hash, oidc_issuer, oidc_sub) VALUES (?,?,?,?)",
        (name, password_hash, oidc_issuer, oidc_sub),
    )
    did, now = db.new_id("d_"), db.now_iso()
    con.execute(
        "INSERT INTO docs (id, owner, title, content, created_at, updated_at) VALUES (?,?,?,?,?,?)",
        (did, name, "Tutorial", TUTORIAL, now, now),
    )
    projects.attach_doc(con, did, check_quota=False)

# Session cleanup runs in a background daemon thread: verify_session is
# read-only, never DELETEs. Interval is short enough to bound the sessions
# table, long enough to stay off the hot path.
SESSION_CLEANUP_INTERVAL_S = 300.0

_TLS = _threading.local()
_CLEANUP_THREAD: _threading.Thread | None = None
_CLEANUP_LOCK = _threading.Lock()


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, CURRENT_ROUNDS)
    return f"pbkdf2${CURRENT_ROUNDS}${salt.hex()}${digest.hex()}"


def _parse_hash(stored: str) -> tuple[str, int] | None:
    try:
        algo, rounds, _salt_hex, _expected = stored.split("$", 3)
        return algo, int(rounds)
    except (ValueError, TypeError, AttributeError):
        return None


def needs_rehash(stored: str) -> bool:
    """True when a stored hash uses fewer rounds than CURRENT_ROUNDS."""
    parsed = _parse_hash(stored)
    if parsed is None:
        return True
    algo, rounds = parsed
    if algo != "pbkdf2":
        return True
    return rounds < CURRENT_ROUNDS


def check_password(password: str, stored: str) -> bool:
    try:
        algo, rounds, salt_hex, expected = stored.split("$", 3)
        if algo != "pbkdf2" or not 10_000 <= int(rounds) <= 1_000_000:
            return False
        salt = bytes.fromhex(salt_hex)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, int(rounds))
        return hmac.compare_digest(digest.hex(), expected)
    except (ValueError, TypeError, AttributeError):
        return False


def sha(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def cookie_name(host: str) -> str:
    """Session cookie name scoped to the request port.

    Browsers scope cookies by host, not port: two dev servers on the same
    host would otherwise overwrite each other's session. Default ports keep
    the plain name so production URLs and existing cookies stay unchanged.
    """
    try:
        port = urlsplit("//" + (host or "")).port
    except ValueError:
        return COOKIE
    if not port or port in (80, 443):
        return COOKIE
    return f"{COOKIE}_{port}"


def cookie_token(cookies: dict[str, str], host: str) -> str:
    """Read the port-scoped session cookie, falling back to a pre-scoped one."""
    name = cookie_name(host)
    token = cookies.get(name, "")
    if token or name == COOKIE:
        return token
    return cookies.get(COOKIE, "")


def _cached_conn() -> _sqlite3.Connection:
    """Return this thread's reused connection to the current database (verify_session runs on every request)."""
    path = str(db.get_db_path())
    con = getattr(_TLS, "con", None)
    if con is not None and getattr(_TLS, "path", None) == path:
        return con
    if con is not None:
        try:
            con.close()
        except _sqlite3.Error as e:
            log.warning("auth cached conn close failed: %s", e)
    _TLS.con, _TLS.path = db.connect(), path
    return _TLS.con


def cleanup_expired_sessions() -> int:
    """Delete expired sessions. Called by the background thread."""
    try:
        con = db.connect()
    except Exception as e:
        log.warning("session cleanup connect failed: %s", e)
        return 0
    try:
        try:
            cur = con.execute("DELETE FROM sessions WHERE expires < ?",
                              (datetime.now(UTC).isoformat(),))
            con.commit()
            n = cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else 0
            if n:
                log.info("session cleanup removed %d expired", n)
            return n
        except Exception as e:
            log.warning("session cleanup failed: %s", e)
            return 0
    finally:
        try:
            con.close()
        except Exception as e:
            log.warning("session cleanup close failed: %s", e)


def _cleanup_loop(interval_s: float) -> None:
    try:
        while True:
            try:
                import time as _time
                _time.sleep(interval_s)
            except Exception as e:
                log.warning("session cleanup sleep interrupted: %s", e)
                break
            try:
                cleanup_expired_sessions()
            except Exception as e:
                log.warning("session cleanup loop failed: %s", e)
    except Exception as e:
        log.warning("session cleanup thread died: %s", e)


def ensure_cleanup_thread(interval_s: float = SESSION_CLEANUP_INTERVAL_S) -> None:
    """Start the daemon cleanup thread once (idempotent)."""
    global _CLEANUP_THREAD
    with _CLEANUP_LOCK:
        if _CLEANUP_THREAD is not None and _CLEANUP_THREAD.is_alive():
            return
        try:
            t = _threading.Thread(target=_cleanup_loop, args=(interval_s,),
                                  name="session-cleanup", daemon=True)
            t.start()
            _CLEANUP_THREAD = t
        except Exception as e:
            log.warning("session cleanup thread start failed: %s", e)


_CH_OS = {
    "windows": "Windows", "macos": "macOS", "mac os x": "macOS", "os x": "macOS",
    "ios": "iOS", "ipados": "iPadOS", "android": "Android",
    "chrome os": "ChromeOS", "chromeos": "ChromeOS", "chromium os": "ChromeOS",
    "linux": "Linux", "freebsd": "FreeBSD", "openbsd": "OpenBSD", "netbsd": "NetBSD",
}
_UA_OS = (
    ("iphone", "iOS"), ("ipod", "iOS"), ("ipad", "iPadOS"),
    ("android", "Android"), ("cros", "ChromeOS"),
    ("windows", "Windows"), ("win64", "Windows"), ("win32", "Windows"),
    ("mac os x", "macOS"), ("macintosh", "macOS"),
    ("freebsd", "FreeBSD"), ("openbsd", "OpenBSD"), ("netbsd", "NetBSD"),
    ("linux", "Linux"),
)


def detect_os(headers: Mapping[str, str] | None) -> str:
    """Best-effort OS name from Client Hints or User-Agent; '' when unknown."""
    if not headers:
        return ""
    ch = (headers.get("sec-ch-ua-platform") or headers.get("Sec-CH-UA-Platform") or "").strip().strip('"').strip("'").lower()
    if ch in _CH_OS:
        return _CH_OS[ch]
    ua = (headers.get("user-agent") or headers.get("User-Agent") or "").lower()
    for needle, label in _UA_OS:
        if needle in ua:
            return label
    return ""


def mint(username: str, os_name: str = "") -> str:
    token = secrets.token_urlsafe(32)
    try:
        seconds = int(config.load().SESSION_SECONDS)
    except Exception as e:
        log.warning("mint SESSION_SECONDS fallback: %s", e)
        seconds = _FALLBACK_SESSION_SECONDS
    seconds = min(max(seconds, 3600), 7776000)
    expires = (datetime.now(UTC) + timedelta(seconds=seconds)).isoformat()
    ensure_cleanup_thread()
    con = db.connect()
    try:
        con.execute("INSERT INTO sessions (token_hash, username, expires, os) VALUES (?,?,?,?)",
                    (sha(token), username, expires, (os_name or "")[:40]))
        con.execute("DELETE FROM sessions WHERE username=? AND token_hash NOT IN "
                    "(SELECT token_hash FROM sessions WHERE username=? ORDER BY expires DESC, rowid DESC LIMIT 20)",
                    (username, username))
        con.commit()
        return token
    finally:
        try:
            con.close()
        except Exception as e:
            log.warning("mint close failed: %s", e)


def mint_login_token(username: str) -> tuple[str, str]:
    """Create a reusable URL login token. Only its hash is stored."""
    tid = db.new_id("lt_")
    token = LOGIN_TOKEN_PREFIX + secrets.token_hex(32)
    con = db.connect()
    try:
        con.execute("INSERT INTO login_tokens (id, username, token_hash, created_at) VALUES (?,?,?,?)",
                    (tid, username, sha(token), db.now_iso()))
        con.commit()
        return tid, token
    finally:
        try:
            con.close()
        except Exception as e:
            log.warning("mint_login_token close failed: %s", e)


def verify_login_token(token: str) -> dict | None:
    if not token or not LOGIN_TOKEN_RE.fullmatch(token):
        return None
    con = db.connect()
    try:
        row = con.execute("SELECT id, username FROM login_tokens WHERE token_hash=?",
                          (sha(token),)).fetchone()
        if not row:
            return None
        try:
            con.execute("UPDATE login_tokens SET last_used=? WHERE id=?",
                        (db.now_iso(), row["id"]))
            con.commit()
        except Exception as e:
            log.warning("verify_login_token last_used failed: %s", e)
        return {"id": row["id"], "username": row["username"]}
    finally:
        try:
            con.close()
        except Exception as e:
            log.warning("verify_login_token close failed: %s", e)


def list_login_tokens(username: str) -> list[dict]:
    """List a user's login tokens without their secrets."""
    con = db.connect()
    try:
        rows = con.execute("SELECT id, created_at, last_used FROM login_tokens "
                           "WHERE username=? ORDER BY created_at", (username,)).fetchall()
        return [dict(r) for r in rows]
    finally:
        try:
            con.close()
        except Exception as e:
            log.warning("list_login_tokens close failed: %s", e)


def revoke_login_token(tid: str, username: str = "") -> bool:
    """Delete a login token, limited to `username` when given.

    Only the link dies: a session minted from it earlier is a normal session
    and stays valid until it expires or is revoked in the app.
    """
    con = db.connect()
    try:
        if username:
            cur = con.execute("DELETE FROM login_tokens WHERE id=? AND username=?", (tid, username))
        else:
            cur = con.execute("DELETE FROM login_tokens WHERE id=?", (tid,))
        con.commit()
        return cur.rowcount > 0
    finally:
        try:
            con.close()
        except Exception as e:
            log.warning("revoke_login_token close failed: %s", e)


def create_session(username: str, password: str, os_name: str = "") -> str | None:
    con = db.connect()
    try:
        row = con.execute("SELECT name, hash FROM users WHERE name=? COLLATE NOCASE", (username,)).fetchone()
        ok = check_password(password, row["hash"] if row else DUMMY_HASH)
        if not row or not ok:
            return None
        canonical = row["name"]
        stored = row["hash"]
        # Rehash-on-login when stored rounds are stale. Best-effort:
        # a failed rehash never fails the login.
        if needs_rehash(stored):
            try:
                con.execute("UPDATE users SET hash=? WHERE name=?",
                            (hash_password(password), canonical))
                con.commit()
            except Exception as e:
                log.warning("create_session rehash failed for %s: %s", canonical, e)
        # No expired-session DELETE here (background job owns cleanup).
    finally:
        try:
            con.close()
        except Exception as e:
            log.warning("create_session close failed: %s", e)
    return mint(canonical, os_name)


def verify_session(token: str) -> str | None:
    # Read-only. Expired rows are left for the background cleanup thread
    # (cleanup_expired_sessions) so the WS hot path never blocks on writes.
    if not token or len(token) < 32:
        return None
    try:
        con = _cached_conn()
    except Exception as e:
        log.warning("verify_session connect failed: %s", e)
        return None
    try:
        row = con.execute("SELECT username, expires FROM sessions WHERE token_hash=?",
                          (sha(token),)).fetchone()
    except Exception as e:
        log.warning("verify_session select failed: %s", e)
        return None
    if not row:
        return None
    try:
        exp = datetime.fromisoformat(row["expires"])
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=UTC)
    except (ValueError, TypeError) as e:
        log.warning("verify_session bad expiry, treat as expired: %s", e)
        return None
    if exp < datetime.now(UTC):
        return None
    return row["username"]


def delete_session(token: str) -> None:
    con = db.connect()
    try:
        con.execute("DELETE FROM sessions WHERE token_hash=?", (sha(token),))
        con.commit()  # failures propagate: a logout must not report success while the session lives on
    finally:
        try:
            con.close()
        except Exception as e:
            log.warning("delete_session close failed: %s", e)
