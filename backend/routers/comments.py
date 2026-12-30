"""Comment routes."""
from __future__ import annotations

import asyncio
import logging
import sqlite3

from fastapi import APIRouter, Depends, HTTPException, Request

from backend import db, deps
from backend.schemas import AnchorSet, CommentEdit, CommentNew, ResolveSet, SuggestionBatch, SuggestionNew
from backend.services import change_packages as packages
from backend.services import notifications, project_files, projects
from backend.services.sidebar import emit_doc

router = APIRouter()
log = logging.getLogger("typst.main")

# List payload only: the DB keeps the full suggestion_old (accept reads it
# there); oversized values just degrade here so N comments cannot ship
# 20 KB rows each.
_SUGGESTION_VIEW_CAP = 4000


def _need_package(con: sqlite3.Connection, doc_id: str, package_id: str, user: str, write: bool = False) -> sqlite3.Row | None:
    if not package_id:
        return None
    row = con.execute(
        f"SELECT d.project_id, s.author, {packages.OPEN_SQL} AS open FROM docs d JOIN suggestion_packages s ON s.project_id=d.project_id "
        "WHERE d.id=? AND s.id=?", (doc_id, package_id),
    ).fetchone()
    if not row:
        raise HTTPException(404, "Package not found")
    projects.require(con, row["project_id"], user)
    if write and not row["open"]:
        raise HTTPException(409, "This proposal is completed")
    return row


def _file_scope(con: sqlite3.Connection, doc_id: str, path: str, user: str) -> str:
    """A module file of this document's project: comments on it are for project members only."""
    d = con.execute("SELECT project_id FROM docs WHERE id=?", (doc_id,)).fetchone()
    if not d or not d["project_id"]:
        raise HTTPException(404, "File not found")
    projects.require(con, d["project_id"], user)
    if not con.execute("SELECT 1 FROM project_files WHERE project_id=? AND path=?", (d["project_id"], path)).fetchone():
        raise HTTPException(404, "File not found")
    return d["project_id"]


def _home(con: sqlite3.Connection, doc_id: str, cid: str, user: str) -> str:
    """The document a comment is stored under: this one, or for a module-file comment any document of the project."""
    r = con.execute("SELECT c.doc_id, c.path, d.project_id FROM comments c JOIN docs d ON d.id=c.doc_id WHERE c.id=?", (cid,)).fetchone()
    if not r:
        raise HTTPException(404, "Comment gone")
    if r["doc_id"] != doc_id:
        here = con.execute("SELECT project_id FROM docs WHERE id=?", (doc_id,)).fetchone()
        if not r["path"] or not here or here["project_id"] != r["project_id"]:
            raise HTTPException(404, "Comment gone")
    if r["path"]:
        projects.require(con, r["project_id"], user)
    return r["doc_id"]


def _emit(con: sqlite3.Connection, doc_id: str, user: str) -> None:
    """Comment event of a module file: it concerns every document of the project (members only)."""
    p = con.execute("SELECT project_id FROM docs WHERE id=?", (doc_id,)).fetchone()
    for (did,) in con.execute("SELECT id FROM docs WHERE project_id=?", (p[0],)).fetchall():
        emit_doc(did, "comment", exclude=user, guests=False)


def _suggestion_view(row: sqlite3.Row) -> dict:
    d = dict(row)
    # Uniqueness: the client matches suggestion_old verbatim against the
    # current text before accept, so an oversized value must degrade to ""
    # (client falls back to the anchor line + conflict hint) - a truncated
    # copy could double-match and fail the accept check.
    if d["suggestion_old"] and len(d["suggestion_old"]) > _SUGGESTION_VIEW_CAP:
        d["suggestion_old"] = ""
    if d["replacement"] and len(d["replacement"]) > _SUGGESTION_VIEW_CAP:
        d["replacement"] = d["replacement"][:_SUGGESTION_VIEW_CAP]  # render-only
    return d


@router.post("/api/docs/{doc_id}/suggestions")
def add_suggestion(doc_id: str, b: SuggestionNew, req: Request, user: str = Depends(deps.me)) -> dict:
    from backend.services import suggestions
    deps.check_doc_id(doc_id)
    deps.limited(req, "comments")
    return suggestions.create(user, doc_id, b)


@router.post("/api/docs/{doc_id}/suggestions/batch")
def add_suggestion_batch(doc_id: str, b: SuggestionBatch, req: Request, user: str = Depends(deps.me)) -> dict:
    from backend.services import suggestions
    deps.check_doc_id(doc_id)
    deps.limited(req, "comments")
    return {"suggestions": suggestions.create_batch(user, doc_id, b.changes)}


@router.post("/api/docs/{doc_id}/suggestions/{cid}/accept")
async def accept_suggestion(doc_id: str, cid: str, req: Request, user: str = Depends(deps.me)) -> dict:
    from backend import sync
    from backend.services import suggestions
    deps.check_doc_id(doc_id)
    deps.limited(req, "comments")
    room, update = await asyncio.to_thread(suggestions.accept, user, doc_id, cid)
    await sync.bcast(room.conns, None, sync.update_msg(update))
    return {"ok": True}


@router.post("/api/docs/{doc_id}/suggestions/{cid}/reject")
def reject_suggestion(doc_id: str, cid: str, req: Request, user: str = Depends(deps.me)) -> dict:
    from backend.services import suggestions
    deps.check_doc_id(doc_id)
    deps.limited(req, "comments")
    return suggestions.reject(user, doc_id, cid)


_COLS = ("id, username, author, anchor, quote, text, parent_id, resolved, created_at, suggestion_old, replacement, "
         "suggestion_status, package_id, anchor_quote, anchor_range, replaces_id, deleted, resolve, path")


@router.get("/api/docs/{doc_id}/comments")
def list_comments(doc_id: str, req: Request, package_id: str = "", path: str = "", user: str = Depends(deps.me)) -> dict:
    deps.limited(req, "files_list")
    deps.check_doc_id(doc_id)
    deps.need_access(user, doc_id)
    pkg = package_id.strip()
    con = db.connect()
    try:
        if path:  # a module file: its comments from every document of the project
            project_id = _file_scope(con, doc_id, path, user)
            rows = con.execute(f"SELECT {_COLS} FROM comments WHERE path=? AND package_id='' AND doc_id IN "
                               "(SELECT id FROM docs WHERE project_id=?) ORDER BY created_at", (path, project_id)).fetchall()
            pkg = ""
        else:
            _need_package(con, doc_id, pkg, user)
            rows = con.execute(f"SELECT {_COLS} FROM comments WHERE doc_id=? AND package_id=? AND path='' ORDER BY created_at",
                               (doc_id, pkg)).fetchall()
        tops = []
        reps: dict[str, list] = {}
        changes = []
        for r in rows:
            d = _suggestion_view(r)
            d["deleted"] = bool(d["deleted"])
            if d["replaces_id"]:
                changes.append(d)
            elif d["parent_id"]:
                reps.setdefault(d["parent_id"], []).append(d)
            else:
                tops.append(d)
        ids = {t["id"] for t in tops}
        for t in tops:
            t["replies"] = reps.get(t["id"], [])
        for parent, replies in reps.items():
            if parent not in ids:
                changes.extend(replies)
        return {"comments": tops, "changes": changes} if pkg else {"comments": tops}
    finally:
        con.close()


@router.post("/api/docs/{doc_id}/comments")
def add_comment(doc_id: str, b: CommentNew, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.check_doc_id(doc_id)
    deps.limited(req, "comments")
    role = deps.need_access(user, doc_id)
    text = "" if b.deleted else b.text.strip()
    if (not text and not b.replaces_id) or len(b.text) > 2000 or (b.deleted and not b.replaces_id):
        raise HTTPException(400, "Comment: 1-2000 chars")
    if b.anchor < 0:
        raise HTTPException(400, "Anchor < 0")
    cid = db.new_id("c_")
    ref = cid
    pkg = b.package_id.strip()
    if b.path and (pkg or b.replaces_id):
        raise HTTPException(400, "Module comments are live comments")
    if b.replaces_id:
        if not pkg or b.parent_id:
            raise HTTPException(400, "Comment changes belong to a proposal")
        with db.tx() as con:
            role = deps._tx_role(con, user, doc_id)
            row = _need_package(con, doc_id, pkg, user, write=True)
            if not row or row["author"] != user:
                raise HTTPException(403, "Only the proposal's author proposes comment changes")
            change = packages.stage_comment_change(con, user, role, pkg, doc_id, b.replaces_id, text, b.resolved, b.deleted, b.base)
            package = packages.meta(con, pkg)
        projects.notify(row["project_id"])
        emit_doc(doc_id, "comment", exclude=user, guests=False)
        return {"id": change, "package": package}
    path = b.path
    with db.tx() as con:
        deps._tx_role(con, user, doc_id)  # the role on this write tx: an unshare or trash after the early check must not let it commit
        if path and not b.parent_id:
            path = project_files.clean(path, new=False)
            _file_scope(con, doc_id, path, user)
        if b.parent_id:
            doc_id = _home(con, doc_id, b.parent_id, user)  # a reply lives next to its thread
            p = con.execute("SELECT parent_id, package_id, replaces_id, path FROM comments WHERE id=? AND doc_id=?",
                            (b.parent_id, doc_id)).fetchone()
            if not p:
                raise HTTPException(404, "Thread gone")
            path = p["path"]
            if p["parent_id"] or p["replaces_id"]:
                raise HTTPException(400, "Nested replies not allowed")
            if p["package_id"]:
                if pkg and pkg != p["package_id"]:
                    raise HTTPException(400, "Reply belongs to another proposal")
                pkg = p["package_id"]
            if not pkg:
                # The inbox renders whole threads: point a live reply mention at the thread root.
                ref = b.parent_id
        proposal = _need_package(con, doc_id, pkg, user, write=True)
        revision = getattr(req.state, "review_revision", 0)
        if revision and proposal and packages.get(con, proposal["project_id"], pkg)["revision"] != revision:
            raise HTTPException(409, "Proposal changed; review again")
        agent = getattr(req.state, "agent", "")
        q = b.quote[:500]
        anchor = max(1, b.anchor)  # 1-based (UI); 0 = top alias -> line 1
        con.execute(
            "INSERT INTO comments (id, doc_id, username, author, anchor, quote, text, parent_id, package_id, anchor_quote, "
            "anchor_range, path, created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid, doc_id, user, agent, anchor, q if q.strip() else "", text, b.parent_id, pkg,
             b.anchor_quote, None if pkg or b.parent_id else b.anchor_range, path, db.now_iso()),
        )
        if path:
            _emit(con, doc_id, user)
    mentioned, keys = notifications.notify_mentions(doc_id, user, text, ref, agent=agent)
    notifications.notify_comment(doc_id, user, text, ref, parent_id=b.parent_id, skip=mentioned, skip_keys=keys, agent=agent)
    if not path:
        emit_doc(doc_id, "comment", exclude=user, guests=not pkg)
    return {"id": cid}


@router.delete("/api/docs/{doc_id}/comments/{cid}")
def delete_comment(doc_id: str, cid: str, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.check_doc_id(doc_id)
    deps.limited(req, "comments")
    role = deps.need_access(user, doc_id)
    changed = False  # the proposals' pending comment changes moved
    with db.tx() as con:
        role = deps._tx_role(con, user, doc_id)
        doc_id = _home(con, doc_id, cid, user)
        t = con.execute("SELECT username, parent_id, suggestion_status, package_id, replaces_id, path FROM comments WHERE id=? AND doc_id=?",
                        (cid, doc_id)).fetchone()
        if not t:
            raise HTTPException(404, "Comment gone")
        _need_package(con, doc_id, t["package_id"], user, write=True)
        if role != "owner" and t["username"] != user:
            raise HTTPException(403, "Only author or owner")
        top = cid if not t["parent_id"] else t["parent_id"]
        a = con.execute("SELECT suggestion_status FROM comments WHERE id=?", (top,)).fetchone()
        if a and a["suggestion_status"] == "pending":
            raise HTTPException(400, "Use accept/reject for suggestions")
        out: dict = {"ok": True}
        if not t["package_id"]:
            changed = packages.delete_live_comment(con, cid) > 0
        elif t["replaces_id"]:  # withdraw a proposed comment change
            con.execute("DELETE FROM comments WHERE id=?", (cid,))
            out["package"] = packages.meta(con, t["package_id"])
            changed = True
        else:
            con.execute("DELETE FROM comments WHERE id=? OR parent_id=?", (cid, cid))
        project = con.execute("SELECT project_id FROM docs WHERE id=?", (doc_id,)).fetchone()
        if t["path"]:
            _emit(con, doc_id, user)
    if changed and project and project[0]:
        projects.notify(project[0])
    if not t["path"]:
        emit_doc(doc_id, "comment", exclude=user, guests=not t["package_id"])
    return out


@router.post("/api/docs/{doc_id}/comments/{cid}/anchor")
def move_comment(doc_id: str, cid: str, b: AnchorSet, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.check_doc_id(doc_id)
    deps.limited(req, "files_list")  # background anchor shifts on edit: must not starve comment writes
    role = deps.need_access(user, doc_id)
    if b.anchor < 0:
        raise HTTPException(400, "Anchor < 0")
    with db.tx() as con:
        role = deps._tx_role(con, user, doc_id)
        doc_id = _home(con, doc_id, cid, user)
        r = con.execute("SELECT username, suggestion_status, package_id FROM comments WHERE id=? AND doc_id=? AND parent_id IS NULL",
                        (cid, doc_id)).fetchone()
        if not r:
            raise HTTPException(404, "Comment gone")
        _need_package(con, doc_id, r["package_id"], user, write=True)
        if r["username"] != user and not (b.anchor_range and not r["package_id"] and role in ("owner", "editor")):
            raise HTTPException(403, "Only author")
        if r["suggestion_status"] == "pending":
            raise HTTPException(400, "Use accept/reject for suggestions")
        if b.anchor_range:
            con.execute("UPDATE comments SET anchor=?,anchor_range=? WHERE id=? AND anchor_range IS ?",
                        (max(1, b.anchor), b.anchor_range, cid, b.previous_range))
        else:
            con.execute("UPDATE comments SET anchor=? WHERE id=?", (max(1, b.anchor), cid))
    return {"ok": True}


@router.post("/api/docs/{doc_id}/comments/{cid}/edit")
def edit_comment(doc_id: str, cid: str, b: CommentEdit, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.check_doc_id(doc_id)
    deps.limited(req, "comments")
    deps.need_access(user, doc_id)
    if not b.text.strip() or len(b.text.strip()) > 2000:
        raise HTTPException(400, "Comment: 1-2000 chars")
    with db.tx() as con:
        deps._tx_role(con, user, doc_id)
        doc_id = _home(con, doc_id, cid, user)
        r = con.execute("SELECT username, package_id, replaces_id, path FROM comments WHERE id=? AND doc_id=?",
                        (cid, doc_id)).fetchone()
        if not r or r["replaces_id"]:
            raise HTTPException(404, "Comment gone")
        _need_package(con, doc_id, r["package_id"], user, write=True)
        if r["username"] != user:
            raise HTTPException(403, "Only author")
        before = con.execute("SELECT text FROM comments WHERE id=?", (cid,)).fetchone()["text"]
        con.execute("UPDATE comments SET text=? WHERE id=?", (b.text.strip(), cid))
        if r["path"]:
            _emit(con, doc_id, user)
    notifications.notify_mentions(doc_id, user, b.text, cid, before)
    if not r["path"]:
        emit_doc(doc_id, "comment", exclude=user, guests=not r["package_id"])
    return {"ok": True}


@router.post("/api/docs/{doc_id}/comments/{cid}/resolve")
def resolve_comment(doc_id: str, cid: str, b: ResolveSet, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.check_doc_id(doc_id)
    deps.limited(req, "comments")
    role = deps.need_access(user, doc_id)
    with db.tx() as con:
        role = deps._tx_role(con, user, doc_id)
        doc_id = _home(con, doc_id, cid, user)
        r = con.execute("SELECT username, parent_id, package_id, replaces_id, path FROM comments WHERE id=? AND doc_id=?",
                        (cid, doc_id)).fetchone()
        if not r or r["replaces_id"]:
            raise HTTPException(404, "Comment gone")
        _need_package(con, doc_id, r["package_id"], user, write=True)
        top = cid if not r["parent_id"] else r["parent_id"]
        a = con.execute("SELECT username,suggestion_status,package_id FROM comments WHERE id=?", (top,)).fetchone()
        if a and a["package_id"] != r["package_id"]:
            raise HTTPException(400, "Resolve the thread itself, not a proposal's reply")
        if role != "owner" and (not a or a["username"] != user):
            raise HTTPException(403, "Only author or owner")
        if a and a["suggestion_status"]:
            raise HTTPException(400, "Use accept/reject for suggestions")
        con.execute("UPDATE comments SET resolved=? WHERE id=?", (1 if b.resolved else 0, top))
        if r["path"]:
            _emit(con, doc_id, user)
    if not r["path"]:
        emit_doc(doc_id, "comment", exclude=user, guests=not r["package_id"])
    return {"ok": True}
