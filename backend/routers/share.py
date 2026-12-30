"""Sharing, members and invite routes."""
from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request

from backend import auth, db, deps, sync
from backend.constants import INVITE_SECONDS
from backend.schemas import InviteNew, JoinBody, Share
from backend.services import agents, notifications, project_files, projects
from backend.services.sidebar import notify_sidebar

router = APIRouter()


@router.post("/api/docs/{doc_id}/share")
async def share_doc(doc_id: str, b: Share, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.check_doc_id(doc_id)
    deps.limited(req, "share")
    if deps.need_access(user, doc_id) != "owner":
        raise HTTPException(403, "Only owner can invite")
    if b.role not in ("editor", "reviewer"):
        raise HTTPException(400, "role must be editor or reviewer")
    downgraded = False
    # Single tx with the owner check on the tx connection (the outer
    # need_access is a fast-path only); invite/share writes commit atomically.
    with db.tx() as con:
        if deps._tx_role(con, user, doc_id) != "owner":
            raise HTTPException(403, "Only owner can invite")
        if not con.execute("SELECT 1 FROM users WHERE name=?", (b.username,)).fetchone():
            raise HTTPException(400, "Sharing failed")
        prev = con.execute("SELECT role, via FROM shares WHERE doc_id=? AND username=?",
                           (doc_id, b.username)).fetchone()
        con.execute("INSERT INTO shares (doc_id, username, role, via) VALUES (?,?,?,'') "
                    "ON CONFLICT (doc_id, username) DO UPDATE SET role=excluded.role",
                    (doc_id, b.username, b.role))
        project_files.init_guest_refs(con, doc_id)
        if prev and prev["role"] == "editor" and b.role == "reviewer":
            downgraded = True
            drop_doc_invites(con, doc_id, prev["via"], editor_only=True)
    sync.drop_role_cache(b.username)
    if downgraded:
        await sync.kick_user(doc_id, b.username)
    notify_sidebar(b.username)  # sharee's list changed
    if not prev:
        notifications.notify_share(b.username, user, doc_id=doc_id, role=b.role)
    return {"ok": True}


@router.delete("/api/docs/{doc_id}/share/{username}")
async def unshare_doc(doc_id: str, username: str, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.check_doc_id(doc_id)
    deps.limited(req, "share")
    if deps.need_access(user, doc_id) != "owner":
        raise HTTPException(403, "Only owner can remove")
    # single tx with the owner check on the tx connection (the outer need_access is a fast path only)
    with db.tx() as con:
        if deps._tx_role(con, user, doc_id) != "owner":
            raise HTTPException(403, "Only owner can remove")
        row = con.execute("SELECT via FROM shares WHERE doc_id=? AND username=?", (doc_id, username)).fetchone()
        if not row:
            raise HTTPException(404, "Not shared")
        con.execute("DELETE FROM shares WHERE doc_id=? AND username=?", (doc_id, username))
        drop_doc_invites(con, doc_id, row["via"])
    await sync.kick_user(doc_id, username)
    notify_sidebar(username)  # ex-sharee's list changed
    return {"ok": True}


@router.post("/api/docs/{doc_id}/invite")
def make_invite(doc_id: str, b: InviteNew, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.check_doc_id(doc_id)
    deps.limited(req, "invite")
    if deps.need_access(user, doc_id) != "owner":
        raise HTTPException(403, "Only owner can invite")
    if b.role not in ("editor", "reviewer"):
        raise HTTPException(400, "role must be editor or reviewer")
    tok = db.new_id("")
    # hint is an independent random id for listing/deleting invites: it must
    # NOT derive from the token (tok[:8] would leak 48 bits and help guessing).
    hint = secrets.token_hex(4)
    con = db.connect()
    try:
        cut = (datetime.now(UTC) - timedelta(seconds=INVITE_SECONDS)).isoformat()
        if con.execute("SELECT COUNT(*) AS n FROM invites WHERE doc_id=? AND created_at>?",
                       (doc_id, cut)).fetchone()["n"] >= 20:
            raise HTTPException(400, "Too many invites")
        con.execute("INSERT INTO invites (token, doc_id, role, hint, created_at) VALUES (?,?,?,?,?)",
                    (auth.sha(tok), doc_id, b.role, hint, db.now_iso()))
        con.commit()
        # Link invites are intentionally multi-use: redeeming does NOT delete
        # the invite (see redeem); owners revoke via DELETE invites.
        return {"token": tok}
    finally:
        con.close()


@router.get("/api/docs/{doc_id}/invites")
def list_invites(doc_id: str, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.limited(req, "files_list")
    deps.check_doc_id(doc_id)
    if deps.need_access(user, doc_id) != "owner":
        raise HTTPException(403, "Only owner")
    con = db.connect()
    try:
        cut = (datetime.now(UTC) - timedelta(seconds=INVITE_SECONDS)).isoformat()
        rows = con.execute("SELECT hint, role, created_at FROM invites WHERE doc_id=? AND created_at>? "
                           "ORDER BY created_at", (doc_id, cut)).fetchall()
        return {"invites": [dict(r) for r in rows]}
    finally:
        con.close()


@router.delete("/api/docs/{doc_id}/invites/{hint}")
def drop_invite(doc_id: str, hint: str, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.check_doc_id(doc_id)
    deps.limited(req, "invite")
    if deps.need_access(user, doc_id) != "owner":
        raise HTTPException(403, "Only owner")
    con = db.connect()
    try:
        n = con.execute("SELECT COUNT(*) AS n FROM invites WHERE doc_id=? AND hint=?", (doc_id, hint)).fetchone()["n"]
        if n != 1:
            raise HTTPException(409, "Ambiguous hint - recreate invites one by one")
        con.execute("DELETE FROM invites WHERE doc_id=? AND hint=?", (doc_id, hint))
        con.commit()
        return {"ok": True}
    finally:
        con.close()


@router.post("/api/projects/{project_id}/invite")
def make_project_invite(project_id: str, b: InviteNew, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.limited(req, "invite")
    if b.role not in ("editor", "reviewer"):
        raise HTTPException(400, "role must be editor or reviewer")
    tok, hint = db.new_id(""), secrets.token_hex(4)  # hint: independent of the token, see make_invite
    with db.tx() as con:
        projects.require(con, project_id, user, owner=True)
        if con.execute("SELECT COUNT(*) FROM project_invites WHERE project_id=? AND created_at>?",
                       (project_id, _invite_cut())).fetchone()[0] >= 20:
            raise HTTPException(400, "Too many invites")
        con.execute("INSERT INTO project_invites (token, project_id, role, hint, created_at) VALUES (?,?,?,?,?)",
                    (auth.sha(tok), project_id, b.role, hint, db.now_iso()))
    return {"token": tok}


@router.get("/api/projects/{project_id}/invites")
def list_project_invites(project_id: str, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.limited(req, "files_list")
    con = db.connect()
    try:
        projects.require(con, project_id, user, owner=True)
        rows = con.execute("SELECT hint, role, created_at FROM project_invites WHERE project_id=? AND created_at>? "
                           "ORDER BY created_at", (project_id, _invite_cut())).fetchall()
        return {"invites": [dict(r) for r in rows]}
    finally:
        con.close()


@router.delete("/api/projects/{project_id}/invites/{hint}")
def drop_project_invite(project_id: str, hint: str, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.limited(req, "invite")
    with db.tx() as con:
        projects.require(con, project_id, user, owner=True)
        if con.execute("DELETE FROM project_invites WHERE project_id=? AND hint=?", (project_id, hint)).rowcount != 1:
            raise HTTPException(404, "Invite gone")
    return {"ok": True}


def drop_doc_invites(con, doc_id: str, via: str | None, editor_only: bool = False) -> None:
    """End the doc invite link a removed grant came through (`via`), so its holder cannot rejoin.

    via '' is a direct share (no link to end). via None is a grant from before links were recorded:
    every link of the document ends (only editor links with editor_only).
    """
    if via:
        con.execute("DELETE FROM invites WHERE doc_id=? AND token=?" + (" AND role='editor'" if editor_only else ""), (doc_id, via))
    elif via is None:
        con.execute("DELETE FROM invites WHERE doc_id=?" + (" AND role='editor'" if editor_only else ""), (doc_id,))


def drop_project_invites(con, project_id: str, via: str | None, editor_only: bool = False) -> None:
    """Project counterpart of drop_doc_invites."""
    if via:
        con.execute("DELETE FROM project_invites WHERE project_id=? AND token=?" + (" AND role='editor'" if editor_only else ""), (project_id, via))
    elif via is None:
        con.execute("DELETE FROM project_invites WHERE project_id=?" + (" AND role='editor'" if editor_only else ""), (project_id,))


def _invite_cut() -> str:
    return (datetime.now(UTC) - timedelta(seconds=INVITE_SECONDS)).isoformat()


def redeem(con, token: str, user: str) -> dict:
    """Grant a live doc or project invite link inside the caller's transaction; call joined() after commit.

    Link invites are intentionally multi-use (no delete after redeem): anyone with the
    link joins; only expiry, trash or owner revoke invalidates.
    """
    h, cut = auth.sha(token), _invite_cut()
    inv = con.execute("SELECT project_id, role, created_at FROM project_invites WHERE token=?", (h,)).fetchone()
    if inv:
        if inv["created_at"] < cut:
            raise HTTPException(404, "Invite invalid")
        pid = inv["project_id"]
        p = con.execute("SELECT owner, archived FROM projects WHERE id=?", (pid,)).fetchone()
        if p["archived"]:
            raise HTTPException(410, "In trash - restore first")
        # Never an upgrade: an existing member keeps their role (like doc invites).
        added = p["owner"] != user and con.execute(
            "INSERT INTO project_members (project_id, username, role, via) VALUES (?,?,?,?) "
            "ON CONFLICT (project_id, username) DO NOTHING", (pid, user, inv["role"], h)).rowcount == 1
        first = con.execute("SELECT id FROM docs WHERE project_id=? AND trashed=0 ORDER BY folder, title LIMIT 1",
                            (pid,)).fetchone()
        return {"id": first["id"] if first else None, "project": pid,
                "_notify": (p["owner"], inv["role"]) if added else None}
    inv = con.execute("SELECT doc_id, role, created_at FROM invites WHERE token=?", (h,)).fetchone()
    if not inv or (inv["created_at"] or "") < cut:
        raise HTTPException(404, "Invite invalid")
    d = con.execute("SELECT owner, trashed FROM docs WHERE id=?", (inv["doc_id"],)).fetchone()
    if not d:
        raise HTTPException(404, "Doc gone")
    if d["trashed"]:
        raise HTTPException(410, "In trash - restore first")
    if d["owner"] != user:
        con.execute("INSERT INTO shares (doc_id, username, role, via) VALUES (?,?,?,?) "
                    "ON CONFLICT (doc_id, username) DO NOTHING", (inv["doc_id"], user, inv["role"], h))
        project_files.init_guest_refs(con, inv["doc_id"])
    return {"id": inv["doc_id"]}


def joined(res: dict, user: str) -> dict:
    """Side effects of a committed redeem(); returns the client payload."""
    note = res.pop("_notify", None)
    sync.drop_role_cache(user)
    if "project" not in res:
        notify_sidebar(user)  # joiner's shared list changed
    elif note:
        notifications.notify_share(note[0], user, project_id=res["project"], role=note[1], joined=True)
        projects.notify(res["project"])
    return res


@router.post("/api/join")
def join_doc_body(b: JoinBody, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.limited(req, "join")
    with db.tx() as con:
        res = redeem(con, b.token.strip(), user)
    return joined(res, user)


@router.get("/api/docs/{doc_id}/members")
def list_members(doc_id: str, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.limited(req, "files_list")
    deps.check_doc_id(doc_id)
    deps.need_access(user, doc_id)
    con = db.connect()
    try:
        d = con.execute("SELECT owner,project_id FROM docs WHERE id=?", (doc_id,)).fetchone()
        if not d:
            raise HTTPException(404, "Doc gone")
        project_id = d["project_id"]
        if d["owner"] != user and not con.execute("SELECT 1 FROM project_members WHERE project_id=? AND username=?", (project_id, user)).fetchone():
            project_id = None
        rows = con.execute("SELECT username FROM shares WHERE doc_id=? UNION SELECT username FROM project_members WHERE project_id=? ORDER BY username", (doc_id, project_id)).fetchall()
        return {"members": [d["owner"], *[r["username"] for r in rows if r["username"] != d["owner"]]],
                "agents": [a for a in agents.members(con, project_id) if a["owner"] == user] if project_id else []}
    finally:
        con.close()
