"""Project membership, creation and the sidebar payload."""
from __future__ import annotations

import json
import posixpath
import sqlite3

from fastapi import HTTPException

from backend import db
from backend.services import tree, zotero_client


def role(con: sqlite3.Connection, project_id: str, user: str) -> str:
    p = con.execute("SELECT owner,archived FROM projects WHERE id=?", (project_id,)).fetchone()
    if not p or p["archived"]:
        raise HTTPException(404, "Project not found")
    if p["owner"] == user:
        return "owner"
    m = con.execute("SELECT role FROM project_members WHERE project_id=? AND username=?",
                    (project_id, user)).fetchone()
    if not m:
        raise HTTPException(404, "Project not found")
    return m["role"]


def require(con: sqlite3.Connection, project_id: str, user: str, edit: bool = False,
            owner: bool = False, note: bool = True) -> str:
    r = role(con, project_id, user)
    if edit and con.execute("SELECT archived FROM projects WHERE id=?", (project_id,)).fetchone()[0]:
        raise HTTPException(410, "Project is in trash; restore a document first")
    if (owner and r != "owner") or (edit and r not in ("owner", "editor")):
        raise HTTPException(403, "Insufficient project permissions")
    if edit and note:
        from backend.services.notifications import note_editor
        note_editor(project_id, user)
    return r


def keep_file_comments(con: sqlite3.Connection, doc_id: str) -> None:
    """Module-file comments are stored under the document they were written from:
    hand them to another live document of the project before that one leaves it."""
    d = con.execute("SELECT project_id FROM docs WHERE id=?", (doc_id,)).fetchone()
    other = d and d[0] and con.execute("SELECT id FROM docs WHERE project_id=? AND id<>? AND trashed=0 ORDER BY created_at LIMIT 1",
                                       (d[0], doc_id)).fetchone()
    if other:
        con.execute("UPDATE comments SET doc_id=? WHERE doc_id=? AND path<>''", (other[0], doc_id))


def notify(project_id: str) -> None:
    from backend.services.sidebar import emit, emit_doc, notify_sidebar

    con = db.connect()
    try:
        p = con.execute("SELECT owner,archived FROM projects WHERE id=?", (project_id,)).fetchone()
        users = [r[0] for r in con.execute("SELECT username FROM project_members WHERE project_id=?", (project_id,))]
        docs = [r[0] for r in con.execute("SELECT id FROM docs WHERE project_id=?", (project_id,))]
    finally:
        con.close()
    if p:
        from backend.services.project_history import auto
        auto(project_id)
        guests = {r for did in docs for r in _guests(did)}
        for user in [p["owner"], *users]:
            notify_sidebar(user)
        for user in {p["owner"], *users, *guests}:
            emit(user, "project", project_id)
        for doc_id in docs:
            emit_doc(doc_id, "file")


def _guests(doc_id: str) -> list[str]:
    from backend.services.sidebar import doc_users
    return doc_users(doc_id)


def create(con, owner: str, title: str, archived: bool = False) -> str:
    base, suffix = title, 2
    while con.execute("SELECT 1 FROM projects WHERE owner=? AND title=? COLLATE NOCASE", (owner, title)).fetchone():
        tail = f" ({suffix})"
        title = base[:100-len(tail)] + tail
        suffix += 1
    pid = db.new_id("p_")
    con.execute("INSERT INTO projects(id,owner,title,created_at,archived) VALUES (?,?,?,?,?)",
                (pid, owner, title, db.now_iso(), int(archived)))
    return pid


def attach_doc(con, doc_id: str, project_id: str | None = None, *, check_quota: bool = True) -> str:
    """Put a document into a project (a new one named after it unless given). Private templates it
    quotes are snapshotted as project files where the reference resolves; existing files win."""
    from backend.services import project_files, quota, resources
    d = con.execute("SELECT * FROM docs WHERE id=?", (doc_id,)).fetchone()
    if d["project_id"] and not project_id:
        return d["project_id"]
    if d["project_id"] and d["project_id"] != project_id:
        raise HTTPException(409, "Document belongs to another project")
    pid = project_id
    if not pid:
        title = d["folder"].split("/")[0] if d["folder"] else d["title"]
        if d["folder"]:
            row = con.execute("SELECT project_id FROM legacy_project_folders WHERE owner=? AND folder=?",
                              (d["owner"], title)).fetchone()
            pid = row[0] if row else None
        pid = pid or create(con, d["owner"], title, bool(d["trashed"]))
    if d["folder"] and not project_id:
        con.execute("INSERT OR IGNORE INTO legacy_project_folders VALUES (?,?,?)", (d["owner"], d["folder"].split("/")[0], pid))
    folder = d["folder"].partition("/")[2] if not project_id else d["folder"]
    shelf = {r[0]: r[1] for r in con.execute("SELECT name,content FROM templates WHERE owner=?", (d["owner"],))}
    present = {r[0].casefold() for r in con.execute("SELECT path FROM project_files WHERE project_id=?", (pid,))}
    added: dict[str, str] = {}
    queue = [(folder, d["content"] or "")]
    while queue and len(added) < resources.REACHABLE_MAX:
        base, text = queue.pop()
        for m in resources.REF_RE.finditer(text):
            name, path = m.group(1).strip().lstrip("/"), resources.resolve(base, m.group(1))
            if name in shelf and path and path.casefold() not in present and path not in added:
                added[path] = shelf[name]
                if path.lower().endswith(".typ"):
                    queue.append((posixpath.dirname(path), shelf[name]))
    if check_quota:
        quota.check_quota(d["owner"], sum(len(c.encode("utf-8")) for c in added.values()), con)
    backups: project_files.Backups = {}
    try:
        for path, content in added.items():
            project_files.put(con, pid, project_files.clean(path, new=False), content.encode(), backups)
    except Exception:
        project_files.undo(backups)
        raise
    con.execute("UPDATE docs SET project_id=?,folder=? WHERE id=?", (pid, folder, doc_id))
    if not d["trashed"]:
        con.execute("UPDATE projects SET archived=0 WHERE id=?", (pid,))
    return pid


def payload(con, project_id: str, user: str) -> dict:
    from backend.services import project_files
    p = con.execute("SELECT * FROM projects WHERE id=? AND archived=0", (project_id,)).fetchone()
    if not p:
        raise HTTPException(404, "Project not found")
    try:
        r = role(con, project_id, user)
    except HTTPException:
        r = "guest"
    if r == "guest" and not any(db.role_on(con, user, d[0]) for d in con.execute(
            "SELECT id FROM docs WHERE project_id=? AND trashed=0", (project_id,))):
        raise HTTPException(404, "Project not found")
    allowed = project_files.visible(con, project_id, user)
    cols = ("library_type", "library_name", "collection_name", "linked_by", "last_synced_at", "auto_sync", "direction", "last_error")
    access = {r[0]: json.loads(r[1] or "{}") for r in con.execute(
        "SELECT username, access FROM zotero_accounts WHERE username IN (SELECT linked_by FROM zotero_links WHERE project_id=?)", (project_id,))}
    links = {r["path"]: {**{k: r[k] for k in cols}, "can_push": zotero_client.can_write(access.get(r["linked_by"]), r["library_type"], r["library_id"])}
             for r in con.execute(f"SELECT path,library_id,{','.join(cols)} FROM zotero_links WHERE project_id=?", (project_id,))}
    folders = [x[0] for x in con.execute("SELECT path FROM project_folders WHERE project_id=? ORDER BY path COLLATE NOCASE", (project_id,))] if r != "guest" else []
    main_doc, main = tree.main_path(con, project_id)
    entries = tree.entries(con, project_id, user, r, allowed, links)
    if r == "guest" and not any(e.get("doc_id") == main_doc for e in entries):
        main_doc, main = "", ""
    return {**dict(p), "role": r, "can_edit_library": r in ("owner", "editor"),
            "main_doc": main_doc, "main_path": main, "entries": entries, "folders": folders}


def summary(con, project_id: str, user: str) -> dict | None:
    """Return the switcher row of a project, or None when `user` cannot see it."""
    from backend.services import project_files
    p = con.execute("SELECT id,title,owner FROM projects WHERE id=? AND archived=0", (project_id,)).fetchone()
    if not p:
        return None
    try:
        r = role(con, project_id, user)
    except HTTPException:
        r = "guest"
    docs = con.execute("SELECT id,updated_at FROM docs WHERE project_id=? AND trashed=0", (project_id,)).fetchall()
    if r == "guest":
        docs = [d for d in docs if db.role_on(con, user, d["id"])]
        if not docs:
            return None
    main_doc, main = tree.main_path(con, project_id)
    if r == "guest" and not any(d["id"] == main_doc for d in docs):
        main_doc, main = "", ""
    files = con.execute("SELECT COUNT(*), MAX(updated_at) FROM project_files WHERE project_id=?", (project_id,)).fetchone()
    stamps = [d["updated_at"] for d in docs] + ([files[1]] if files[1] and r != "guest" else [])
    n = len(docs) + (files[0] if r != "guest" else len(project_files.visible(con, project_id, user) or ()))
    return {"id": p["id"], "title": p["title"], "owner": p["owner"], "role": r, "updated_at": max(stamps, default=""),
            "main_doc": main_doc, "main_path": main, "n_entries": n}
