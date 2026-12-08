"""Shared request helpers: auth dependency, access checks, quota, file locations."""
from __future__ import annotations

import ipaddress
import json
import logging
import re
import sqlite3
from pathlib import Path

from fastapi import HTTPException, Request, status

from backend import auth, config, db, ratelimit
from backend.constants import FOLDER_MAX, RATE_DEFAULTS, ROWS_MAX
from backend.services.proxy import client_ip

log = logging.getLogger("typst.main")

COOKIE = auth.COOKIE


ROOT = Path(__file__).resolve().parent.parent


def get_files_dir() -> Path:
    """Return the project file root inside the configured DATA_DIR."""
    return config.load().DATA_DIR / "files"


TEXT_SUFFIX = {".typ", ".bib", ".csv", ".tsv", ".json", ".yaml", ".yml", ".toml", ".xml", ".txt", ".csl"}


# Long-cached shell assets. Immutable only where the URL carries a
# ?v= cache-buster (vendor-cm.js?v=4, manifest.json?v=2, icons, icon.svg?v=3);
# keep ?v in sync on redeploy or a stale bundle lingers in HTTP cache
# (content-hashed filenames = proper fix).
# sw.js is gone (worker dropped 2026-10-03): .js stays no-store for future scripts.
IMMUTABLE_SHELL = frozenset({"vendor-cm.js", "manifest.json", "icon-192.png", "icon-512.png", "icon.svg"})


def _load_vendor_manifest(name: str) -> frozenset[str]:
    # Self-hosted CDN replacements (scripts/vendor.py) and the built Typst engine
    # (wasm/build.sh): content-hash names, served under /vendor/ with immutable caching.
    # Missing/unreadable manifest -> serve nothing (fail closed, never directory truth).
    try:
        raw = json.loads((ROOT / "vendor" / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return frozenset()
    if not isinstance(raw, dict):
        return frozenset()
    files = raw.get("files", [])
    if not isinstance(files, list):
        return frozenset()
    return frozenset(n for n in files if isinstance(n, str) and "/" not in n and ".." not in n)


VENDOR_FILES = _load_vendor_manifest("manifest.json") | _load_vendor_manifest("engine.json")


def cookie_name(req: Request) -> str:
    return auth.cookie_name(req.headers.get("host", ""))


def session_token(req: Request) -> str:
    return auth.cookie_token(req.cookies, req.headers.get("host", ""))


def me(req: Request) -> str:
    user = auth.verify_session(session_token(req))
    if not user:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Not signed in")
    return user


def need_access(user: str, doc_id: str, allow_trashed: bool = False) -> str:
    r = db.doc_role(user, doc_id)
    if not r:
        raise HTTPException(404, "Document not found")
    if not allow_trashed and db.is_trashed(doc_id):
        raise HTTPException(410, "In trash - restore first")
    return r


def rate(scope: str) -> tuple[int, int]:
    """Return (limit, window seconds) of a rate-limit scope from the live config."""
    s = scope.lower()
    try:
        cfg = config.load()
        if s == "register":
            return int(cfg.RATE_REGISTER_PER_HOUR), 3600
        return int(getattr(cfg, f"RATE_{s.upper()}_PER_MIN", RATE_DEFAULTS.get(s, (30, 60))[0])), 60
    except Exception as e:
        log.warning("limited config fallback for %s: %s", scope, e)
        return RATE_DEFAULTS.get(s, (30, 60))


def client_net(req: Request) -> str:
    """Return the client address, widened to its /64 for IPv6 (one host often holds a whole /64)."""
    ip = client_ip(req)
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if addr.version == 6:
        return str(ipaddress.ip_network(f"{ip}/64", strict=False))
    return ip


def limited(req: Request, scope: str, key: str = "") -> None:
    lim, win = rate(scope)
    if not ratelimit.allow(f"{scope}:{client_ip(req)}", lim, win):
        log.warning("rate-limit %s (ip-bucket)", scope)
        raise HTTPException(429, "Too many requests - try again shortly")
    if key and not ratelimit.allow(f"{scope}:user:{key}", lim, win):
        log.warning("rate-limit %s (user-bucket)", scope)
        raise HTTPException(429, "Too many requests - try again shortly")


def req_lang(req: Request) -> str:
    """UI language for generated copy names (the API stays English by default)."""
    raw = (req.headers.get("accept-language") or "").strip().lower()
    return "de" if raw.startswith("de") else "en"


def busy_503(what: str, e: Exception) -> HTTPException:
    log.warning("%s busy: %s", what, e)
    return HTTPException(503, "Database busy, try again")


async def read_capped_body(request: Request, cap: int) -> bytes:
    """Read the raw body, 413 past `cap`. main.BodyLimit caps every route already, this sets a tighter cap."""
    buf = bytearray()
    async for chunk in request.stream():
        buf += chunk
        if len(buf) > cap:
            raise HTTPException(413, "Request body too large")
    return bytes(buf)


def need_edit(user: str, doc_id: str) -> str:
    # Returns the role like need_access (consistent); callers need the check only.
    # need_access already rejects trashed docs (410), no re-check here.
    role = need_access(user, doc_id)
    if role not in ("owner", "editor"):
        raise HTTPException(403, "Reviewer can only comment")
    return role


def _tx_role(con: sqlite3.Connection, user: str, doc_id: str) -> str:
    # Authoritative role re-check ON the tx connection. need_access /
    # need_edit open their own connection, so a pre-tx check can go stale
    # between the check and BEGIN IMMEDIATE (owner unshares/downgrades in
    # the gap). Call this as the first statement of every mutating db.tx()
    # block; the outer check stays as a cheap fast-path only. Same
    # fail-closed codes as need_access (404 hides existence, 410 trash).
    d = con.execute("SELECT owner, trashed FROM docs WHERE id=?", (doc_id,)).fetchone()
    if not d:
        raise HTTPException(404, "Document not found")
    if d["trashed"]:
        raise HTTPException(410, "In trash - restore first")
    r = db.role_on(con, user, doc_id)
    if not r:
        raise HTTPException(404, "Document not found")
    return r


def _folder_counts(con: sqlite3.Connection, owner: str) -> list[dict]:
    # Template folders: counted names from the templates table merged with
    # explicitly created (maybe empty) folders from the folders table.
    rows = con.execute("SELECT folder, COUNT(*) AS n FROM templates WHERE owner=? AND folder<>'' "
                       "GROUP BY folder ORDER BY folder", (owner,)).fetchall()
    counts = {r["folder"]: r["n"] for r in rows}
    for r in con.execute("SELECT name FROM folders WHERE owner=? AND kind='tpl' ORDER BY name",
                         (owner,)).fetchall():
        counts.setdefault(r["name"], 0)
    return [{"folder": f, "n": counts[f]} for f in sorted(counts)]


def ensure_folder(con, user: str, kind: str, name: str) -> None:
    """Record a folder of `kind` for the user (idempotent), within ROWS_MAX folders."""
    n = name.strip()[:FOLDER_MAX]
    if n:
        if not con.execute("SELECT 1 FROM folders WHERE owner=? AND kind=? AND name=?", (user, kind, n)).fetchone() and \
                con.execute("SELECT COUNT(*) FROM folders WHERE owner=? AND kind=?", (user, kind)).fetchone()[0] >= ROWS_MAX:
            raise HTTPException(400, "Too many folders")
        con.execute("INSERT OR IGNORE INTO folders (owner, kind, name, created_at) VALUES (?,?,?,?)",
                    (user, kind, n, db.now_iso()))


def check_folder_name(name: str) -> str:
    n0 = name.strip()
    if len(n0) > FOLDER_MAX:
        raise HTTPException(400, "Folder name too long")
    n = n0[:FOLDER_MAX]
    if not n:
        raise HTTPException(400, "Empty folder name")
    return n


DOC_ID_RE = re.compile(r"^d_[A-Za-z0-9_-]+$")


def check_doc_id(doc_id: str) -> None:
    if not DOC_ID_RE.fullmatch(doc_id or ""):
        raise HTTPException(404, "Document not found")
