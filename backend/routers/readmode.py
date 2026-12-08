"""Account-less reading via token (read_tokens table, web UI at /?read=<token>)."""
from __future__ import annotations

import logging
import mimetypes
import posixpath
import secrets
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from backend import auth, db, deps
from backend.constants import READ_LINKS_MAX
from backend.services import project_files

log = logging.getLogger("typst.main")

router = APIRouter()

READ_TOKEN_DAYS_MAX = 365


class ReadTokenNew(BaseModel):
    expires_in_days: int | None = Field(default=None, ge=1, le=365)


def check_read_token(token: str) -> dict:
    """Validate a read token (check + expiry + trash). Raises 404."""
    tok = (token or "").strip()
    if not tok or len(tok) > 200:
        raise HTTPException(404, "Link invalid")
    con = db.connect()
    try:
        row = con.execute("SELECT doc_id, expires_at FROM read_tokens WHERE token_hash=?",
                          (auth.sha(tok),)).fetchone()
        if not row:
            raise HTTPException(404, "Link invalid")
        if row["expires_at"]:
            try:
                exp = datetime.fromisoformat(row["expires_at"])
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=UTC)
            except (ValueError, TypeError):
                exp = None
            if exp is None or exp < datetime.now(UTC):
                con.execute("DELETE FROM read_tokens WHERE token_hash=?", (auth.sha(tok),))
                con.commit()
                raise HTTPException(404, "Link invalid")
        d = con.execute("SELECT id, title, content, owner, updated_at, trashed, folder, project_id FROM docs WHERE id=?",
                        (row["doc_id"],)).fetchone()
        if not d:
            raise HTTPException(404, "Doc gone")
        if d["trashed"]:
            # 404 like a dead link: no validity oracle for the unauthenticated.
            raise HTTPException(404, "Link invalid")
        return {"id": d["id"], "title": d["title"], "content": d["content"],
                "owner": d["owner"], "updated_at": d["updated_at"], "folder": d["folder"], "project_id": d["project_id"]}
    finally:
        con.close()


@router.post("/api/docs/{doc_id}/read-token")
def make_read_token(doc_id: str, b: ReadTokenNew, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.check_doc_id(doc_id)
    deps.limited(req, "invite")  # like other link tokens: tight bucket, exists in config
    if deps.need_access(user, doc_id) != "owner":
        raise HTTPException(403, "Only owner can share read links")
    tok = secrets.token_urlsafe(32)
    hint = secrets.token_hex(4)
    now = db.now_iso()
    exp = ""
    if b.expires_in_days:
        exp = (datetime.now(UTC) + timedelta(days=min(b.expires_in_days, READ_TOKEN_DAYS_MAX))).isoformat()
    con = db.connect()
    try:
        con.execute("DELETE FROM read_tokens WHERE doc_id=? AND expires_at<>'' AND expires_at<?", (doc_id, now))
        if con.execute("SELECT COUNT(*) FROM read_tokens WHERE doc_id=?", (doc_id,)).fetchone()[0] >= READ_LINKS_MAX:
            raise HTTPException(400, "Too many read links")
        con.execute("INSERT INTO read_tokens (token_hash, doc_id, hint, created_at, expires_at) "
                    "VALUES (?,?,?,?,?)", (auth.sha(tok), doc_id, hint, now, exp))
        con.commit()
        return {"token": tok, "hint": hint, "expires_at": exp}
    finally:
        con.close()


@router.get("/api/docs/{doc_id}/read-tokens")
def list_read_tokens(doc_id: str, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.limited(req, "files_list")
    deps.check_doc_id(doc_id)
    if deps.need_access(user, doc_id) != "owner":
        raise HTTPException(403, "Only owner")
    con = db.connect()
    try:
        rows = con.execute("SELECT hint, created_at, expires_at FROM read_tokens WHERE doc_id=? "
                           "ORDER BY created_at", (doc_id,)).fetchall()
        return {"tokens": [dict(r) for r in rows]}
    finally:
        con.close()


@router.delete("/api/docs/{doc_id}/read-tokens/{hint}")
def drop_read_token(doc_id: str, hint: str, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.check_doc_id(doc_id)
    deps.limited(req, "invite")
    if deps.need_access(user, doc_id) != "owner":
        raise HTTPException(403, "Only owner")
    con = db.connect()
    try:
        n = con.execute("SELECT COUNT(*) AS n FROM read_tokens WHERE doc_id=? AND hint=?",
                        (doc_id, hint)).fetchone()["n"]
        if n != 1:
            raise HTTPException(409, "Ambiguous hint - recreate tokens one by one")
        con.execute("DELETE FROM read_tokens WHERE doc_id=? AND hint=?", (doc_id, hint))
        con.commit()
        return {"ok": True}
    finally:
        con.close()


@router.get("/api/r/{token}")
def read_public(token: str, req: Request) -> dict:
    # No account: one charge on the IP bucket plus one on the per-token
    # bucket, so a hot link cannot starve other readers (RATE_READ_PER_MIN,
    # default 30/min, via deps.limited scope "read").
    deps.limited(req, "read", key=(token or "")[:16])
    d = check_read_token(token)
    allowed, rows = _shared_files(d)
    return {**{k: v for k, v in d.items() if k != "project_id"},
            "files": [{"path": r["path"], "version": r["version"]} for r in rows if r["path"] in allowed]}


@router.get("/api/r/{token}/files/{path:path}")
def read_public_file(token: str, path: str, req: Request) -> Response:
    """Serve a project file that the shared document may read (the guest rule of project_files.visible)."""
    deps.limited(req, "read", key=(token or "")[:16])
    d = check_read_token(token)
    allowed, _rows = _shared_files(d)
    if path not in allowed:
        raise HTTPException(404, "File not found")
    data = project_files.read(d["project_id"], path)
    name = posixpath.basename(path)
    mime = "application/octet-stream" if name.lower().endswith(".svg") else mimetypes.guess_type(name)[0] or "application/octet-stream"
    return Response(data, media_type=mime, headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}",
                                                    "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store"})


def _shared_files(d: dict) -> tuple[set[str], list]:
    if not d["project_id"]:
        return set(), []
    con = db.connect()
    try:
        return project_files.doc_reach(con, d["id"]), project_files.listing(con, d["project_id"])
    finally:
        con.close()
