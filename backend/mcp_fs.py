"""Agent filesystem: one path grammar over projects, their file trees and templates.

    /                                  projects ("Title"; foreign ones "Title@owner"), /.templates, /.trash
    /{Project}/{folder}/{Title}.typ    a document (the name without .typ is accepted too)
    /{Project}/{path}                  a project file (Chapters/part.typ, img/logo.png)
    /{Project}/.proposals/{id}         proposal package
    /.templates/{name}                 private template
    /.trash/{id}                       deleted entry

Documents and files share one tree: a document is the .typ file at its path, with its own preview, shares
and comments. Folders exist by use. Versions are content hashes. A document compiles at its path, so its
quoted paths are relative to its folder. Writes go through the same services as the UI (quota, locks,
trash, notifications); documents are edited in the live Yjs room as minimal spans so concurrent typing survives.
"""
from __future__ import annotations

import asyncio
import base64
import contextvars
import difflib
import hashlib
import posixpath
import re
from collections.abc import Coroutine
from dataclasses import dataclass, replace
from typing import Any

from fastapi import HTTPException, Request

from backend import db, deps, search, sync
from backend.constants import MAX_TXT, TITLE_MAX
from backend.services import agents, apikeys, project_files, projects, quota, resources, trash, tree
from backend.services import change_packages as packages
from backend.services import snapshots as snapsvc

TEXT = deps.TEXT_SUFFIX
IMAGES = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
TPL, PROP, TRASH = ".templates", ".proposals", ".trash"
FILE_NAME = re.compile(r"\.[A-Za-z][A-Za-z0-9]{0,7}$")  # a new path with a suffix is a file, without one the document <name>.typ
LIST_MAX = 500
SEARCH_MAX = 30
CONTEXT = 2  # lines around an ambiguous anchor

@dataclass
class Ctx:
    user: str
    cap: str = "owner"  # owner = web session
    author: str = ""  # public name, legacy keys fall back to their label
    mode: str = "auto"  # key mode: auto | direct | propose
    scope_project: str = ""  # key sees only this project ('' = all)
    scope_folder: str = ""  # and changes only things inside this folder ('' = whole project)
    key_created: str = ""  # packages older than the key belong to an earlier key of the same name
    key_id: str = ""  # the calling API key


LOOP: contextvars.ContextVar[asyncio.AbstractEventLoop] = contextvars.ContextVar("mcp_loop")


async def run_tool(fn: Any, *args: Any, **kw: Any) -> Any:
    """Run a synchronous tool body in a worker thread, with on_loop available to it."""
    LOOP.set(asyncio.get_running_loop())
    return await asyncio.to_thread(fn, *args, **kw)


def on_loop(coro: Coroutine[Any, Any, Any]) -> Any:
    """Run an async step (sockets, broadcasts) of a tool body on the event loop and wait for it.
    Tool bodies run in a worker thread (mcp_server._run), so their DB and disk work never blocks the loop."""
    return asyncio.run_coroutine_threadsafe(coro, LOOP.get()).result()


def err(status: int, code: str, message: str, **extra) -> HTTPException:
    return HTTPException(status, {"code": code, "message": message, **extra})


def fake_request(user: str) -> Request:
    """Router-backed writes keep their per-user rate limit bucket."""
    return Request({"type": "http", "client": ("mcp:" + user, 0), "headers": []})


def version(data: str | bytes) -> str:
    return hashlib.sha256(data.encode() if isinstance(data, str) else data).hexdigest()[:16]


def is_text(name: str) -> bool:
    return posixpath.splitext(name)[1].lower() in TEXT


# --- resolver -------------------------------------------------------------------------------

def _segs(path: str) -> tuple[list[str], bool]:
    path = path if path.startswith("/") else "/" + (path or "")
    segs = [s for s in path.split("/") if s]
    if any(s in (".", "..") for s in segs):
        raise err(400, "bad_path", "No . or .. in paths")
    return segs, path.endswith("/") and bool(segs)


def visible_projects(con, ctx: Ctx | str) -> list[dict]:
    user = ctx.user if isinstance(ctx, Ctx) else ctx
    scope = ctx.scope_project if isinstance(ctx, Ctx) else ""
    rows = con.execute(
        "SELECT DISTINCT p.id,p.owner,p.title FROM projects p "
        "LEFT JOIN project_members m ON m.project_id=p.id AND m.username=? "
        "LEFT JOIN docs d ON d.project_id=p.id LEFT JOIN shares s ON s.doc_id=d.id AND s.username=? "
        "WHERE p.archived=0 AND (p.owner=? OR m.username IS NOT NULL OR (s.username IS NOT NULL AND d.trashed=0)) "
        "ORDER BY p.title", (user, user, user)).fetchall()
    return [{"id": r["id"], "owner": r["owner"], "title": r["title"],
             "name": r["title"] if r["owner"] == user else f"{r['title']}@{r['owner']}"} for r in rows
            if not scope or r["id"] == scope]


def _project(con, ctx: Ctx, seg: str) -> dict:
    low = seg.lower()
    ps = visible_projects(con, replace(ctx, scope_project=""))
    hit = [p for p in ps if p["name"].lower() == low] or [p for p in ps if p["title"].lower() == low]
    if ctx.scope_project:
        hit = [p for p in hit if p["id"] == ctx.scope_project] if len(hit) == 1 else []
    if len(hit) == 1:
        return hit[0]
    if hit:
        raise err(409, "ambiguous", f"Several projects are called {seg!r}", candidates=[p["name"] for p in hit])
    raise err(404, "not_found", f"No project {seg!r}", hint="ls / lists the projects you can see")


def _project_role(con, ctx: Ctx, pid: str) -> str:
    try:
        role = projects.role(con, pid, ctx.user)
    except HTTPException:
        return "guest"
    return apikeys.cap_min(ctx.cap, role)


def _doc_row(con, pid: str, folder: str, title: str):
    for t in (title, title[:-4] if title.lower().endswith(".typ") else ""):
        if t:
            row = con.execute("SELECT id,title,folder,owner,updated_at FROM docs WHERE project_id=? AND folder=? "
                              "AND title=? COLLATE NOCASE AND trashed=0", (pid, folder, t)).fetchone()
            if row:
                return row


def _fmt(p: dict, rest: list[str]) -> str:
    return "/" + "/".join([p["name"], *rest])


def _new_file(base: dict, raw: str) -> dict:
    name = project_files.clean(raw)
    return {**base, "kind": "new_file", "name": name, "path": "/" + base["pname"] + "/" + name}


def _new_doc(base: dict, folder: str, name: str) -> dict:
    try:
        title = tree.clean_title(name)
    except HTTPException:
        raise err(400, "bad_path", f"Document name: 1-{TITLE_MAX} characters") from None
    if folder:
        from backend.routers.project_folders import folder_path
        folder = folder_path(folder)
    return {**base, "kind": "new_doc", "title": title, "folder": folder, "path": "/" + base["pname"] + "/" + tree.doc_path(folder, title)}


def _home(node: dict) -> str | None:
    """Folder a node lives in; None for the project itself and its proposals."""
    kind = node["kind"]
    if kind in ("doc", "new_doc"):
        return node["folder"]
    if kind in ("file", "new_file"):
        return posixpath.dirname(node["name"])
    if kind in ("folder", "new_folder"):
        return posixpath.dirname(node["folder"])
    return None


def _one_project() -> HTTPException:
    return err(403, "forbidden", "This key only works in one project", hint="ls / shows it")


def _inside(ctx: Ctx, home: str | None) -> bool:
    scope = ctx.scope_folder
    return not scope or (home is not None and (home == scope or home.startswith(scope + "/")))


def fence_refs(ctx: Ctx, node: dict, dest: dict, fix_refs: bool) -> None:
    """A folder-scoped key may not rewrite references in texts outside its folder."""
    if not (ctx.scope_folder and fix_refs and node["kind"] in ("doc", "file", "folder")):
        return
    from backend.routers.project_folders import _folder_moves, folder_path
    stored = node.get("name") if node["kind"] == "file" else node["folder"] if node["kind"] == "folder" else None
    if stored is not None and stored != (project_files.clean(stored, new=False) if node["kind"] == "file" else folder_path(stored, new=False)):
        raise err(403, "forbidden", "This path has an old-style name that the move would clean first; rename it in the app, or move with fix_refs=false")
    con = db.connect()
    try:
        if _project_role(con, ctx, node["project_id"]) == "guest":
            if node["kind"] == "doc" and dest.get("folder", node["folder"]) == node["folder"]:
                return
            raise err(403, "forbidden", "Only project members can move this", hint="ask the owner to add you to the project")
        if node["kind"] == "folder":
            files, docs = _folder_moves(con, node["project_id"], node["folder"], dest["folder"])
        elif node["kind"] == "file":
            files, docs = {node["name"]: dest["name"]}, {}
        else:
            files, docs = {}, {node["doc_id"]: tree.doc_path(dest.get("folder", node["folder"]), dest.get("title", node["title"]))}
        outside = sorted({c["in"] for c in project_files.ref_changes(con, node["project_id"], files, docs, with_dir=True) if not _inside(ctx, c["dir"])})
    finally:
        con.close()
    if outside:
        raise err(403, "forbidden", f"This move would rewrite references outside /{node['pname']}/{ctx.scope_folder}/",
                  texts=[f"/{node['pname']}/{t}" for t in outside], hint="move with fix_refs=false and ask a human to fix those texts")


def resolve(ctx: Ctx, path: str, create: bool = False, folder_only: bool = False) -> dict:
    """Node for a path. With create=True a missing path yields kind new_* instead of 404.
    A scoped key sees one project; outside its folder a node is read-only (fenced)."""
    if not ctx.scope_project:
        return _resolve(ctx, path, create, folder_only)
    segs, _ = _segs(path)
    if segs and segs[0] in (TPL, TRASH):
        raise _one_project()
    node = _resolve(ctx, path, create, folder_only)
    if "project_id" not in node and node["kind"] != "root":
        raise _one_project()
    return _fence(ctx, node)


def _fence(ctx: Ctx, node: dict) -> dict:
    """Mark a node outside the key's folder as read-only."""
    if ctx.scope_folder and "project_id" in node and not _inside(ctx, _home(node)):
        return {**node, "role": apikeys.cap_min("reviewer", node["role"]), "fenced": f"/{node['pname']}/{ctx.scope_folder}/"}
    return node


def _resolve(ctx: Ctx, path: str, create: bool, folder_only: bool = False) -> dict:
    segs, slash = _segs(path)
    if not segs:
        return {"kind": "root", "path": "/"}
    if segs[0] == TPL:
        return _template_node(ctx, segs, create)
    if segs[0] == TRASH:
        return {"kind": "trash" if len(segs) == 1 else "trash_item", "path": "/" + "/".join(segs), "id": "/".join(segs[1:])}
    con = db.connect()
    try:
        try:
            p = _project(con, ctx, segs[0])
        except HTTPException as e:
            if create and e.status_code == 404 and len(segs) == 1:
                title = segs[0].strip()
                if not title or len(title) > TITLE_MAX or "@" in title:
                    raise err(400, "bad_path", f"Project name: 1-{TITLE_MAX} characters, no @") from None
                return {"kind": "new_project", "title": title, "path": "/" + title}
            raise
        rest, pid = segs[1:], p["id"]
        base = {"project_id": pid, "owner": p["owner"], "pname": p["name"], "role": _project_role(con, ctx, pid)}
        if not rest:
            return {**base, "kind": "project", "path": _fmt(p, [])}
        if rest[0] == PROP:
            return {**base, "kind": "proposals" if len(rest) == 1 else "proposal", "id": "/".join(rest[1:]), "path": _fmt(p, rest)}
        full = "/".join(rest)
        hit = None if folder_only else con.execute("SELECT path FROM project_files WHERE project_id=? AND path=? COLLATE NOCASE", (pid, full)).fetchone()
        if hit and (base["role"] != "guest" or hit[0] in (project_files.visible(con, pid, ctx.user) or set())):
            return {**base, "kind": "file", "name": hit[0], "path": _fmt(p, hit[0].split("/"))}
        row = None if folder_only else _doc_row(con, pid, "/".join(rest[:-1]), rest[-1])
        if row:
            role = apikeys.cap_min(ctx.cap, db.role_on(con, ctx.user, row["id"]) or "")
            if not role:
                raise err(404, "not_found", f"No document {full!r}")
            return {**base, "role": role, "doc_id": row["id"], "title": row["title"], "folder": row["folder"] or "",
                    "doc_owner": row["owner"], "kind": "doc", "path": _fmt(p, tree.doc_path(row["folder"] or "", row["title"]).split("/"))}
        is_folder = con.execute("SELECT 1 FROM project_folders WHERE project_id=? AND path=? UNION ALL SELECT 1 FROM docs WHERE project_id=? "
                                "AND trashed=0 AND (folder=? OR substr(folder,1,?)=?) UNION ALL SELECT 1 FROM project_files WHERE project_id=? "
                                "AND substr(path,1,?)=? LIMIT 1", (pid, full, pid, full, len(full) + 1, full + "/", pid, len(full) + 1, full + "/")).fetchone()
        if slash or (is_folder and not create):
            if not (create or is_folder):
                raise err(404, "not_found", f"No folder {full!r}")
            folder = full
            if not is_folder:
                from backend.routers.project_folders import folder_path
                folder = folder_path(folder)
            return {**base, "kind": "folder" if is_folder else "new_folder", "folder": folder, "path": _fmt(p, folder.split("/"))}
        if not create:
            raise err(404, "not_found", f"Nothing at {path!r}", hint=f"ls {_fmt(p, rest[:-1])}")
        if FILE_NAME.search(rest[-1]):
            return _new_file(base, full)
        return _new_doc(base, "/".join(rest[:-1]), rest[-1])
    finally:
        con.close()


def _template_node(ctx: Ctx, segs: list[str], create: bool) -> dict:
    if len(segs) == 1:
        return {"kind": "templates", "path": "/" + TPL}
    name = "/".join(segs[1:])
    con = db.connect()
    try:
        row = con.execute("SELECT updated_at FROM templates WHERE owner=? AND name=?", (ctx.user, name)).fetchone()
    finally:
        con.close()
    node = {"kind": "template", "name": name, "role": apikeys.cap_min(ctx.cap, "owner"), "path": f"/{TPL}/{name}"}
    if not row:
        if not create:
            raise err(404, "not_found", f"No template {name!r}", hint=f"ls /{TPL}")
        node["kind"] = "new_template"
    return node


# --- reading ----------------------------------------------------------------------------------

def need_write(node: dict) -> None:
    if node.get("fenced"):
        raise err(403, "forbidden", f"This key may only change things inside {node['fenced']}",
                  hint="read, search, render and comment work everywhere in the project")
    if node.get("role") not in ("owner", "editor", "manager"):
        raise err(403, "forbidden", "Your key or role may only read, comment and propose")


def need_key_package(ctx: Ctx, project_id: str, package: str) -> None:
    """A key touches only the packages it handed in itself unless permitted."""
    con = db.connect()
    try:
        row = con.execute("SELECT author,author_name,created_at FROM suggestion_packages WHERE id=? AND project_id=?", (package, project_id)).fetchone()
    finally:
        con.close()
    if row and (row[0] != ctx.user or row[1] != ctx.author or row[2] < ctx.key_created):
        raise err(403, "forbidden", "This key may only change its own proposals", hint="start a new package")


def doc_text(doc_id: str) -> str:
    live = sync.room_text(doc_id)
    if live is not None:
        return live
    con = db.connect()
    try:
        row = con.execute("SELECT content FROM docs WHERE id=?", (doc_id,)).fetchone()
    finally:
        con.close()
    if not row:
        raise err(404, "not_found", "Document gone")
    return row["content"] or ""


def read_bytes(node: dict, user: str = "") -> bytes:
    if node.get("data") is not None:
        return node["data"]
    kind = node["kind"]
    if kind == "doc":
        return doc_text(node["doc_id"]).encode()
    if kind == "file":
        return project_files.read(node["project_id"], node["name"])
    if kind != "template":
        raise err(400, "not_readable", f"{node['path']} is not a file", hint="ls it instead")
    con = db.connect()
    try:
        row = con.execute("SELECT content FROM templates WHERE owner=? AND name=?", (user, node["name"])).fetchone()
    finally:
        con.close()
    if not row:
        raise err(404, "not_found", "Gone")
    return (row["content"] or "").encode()


def text_of(ctx: Ctx, node: dict) -> str:
    if node["kind"] == "file" and not is_text(node["name"]):
        raise err(400, "binary", f"{node['path']} is binary", hint="read shows images; export or upload move other files")
    return read_bytes(node, ctx.user).decode("utf-8", errors="replace")


HEADING = re.compile(r"^(=+)\s+(.*)$")
LABEL = re.compile(r"<([\w:.-]+)>")
LET = re.compile(r"^\s*#let\s+([\w-]+)")
IMPORT = re.compile(r'#?(?:include|import|image|bibliography|csv|json|yaml|toml|xml|read)\s*\(?\s*"([^"\n]+)"')


def outline(node: dict, text: str, paths: set[str] | None = None) -> dict:
    """Headings, labels, lets and imports (with the project file they resolve to) of a document."""
    if paths is None:
        con = db.connect()
        try:
            paths = project_files.all_paths(con, node["project_id"])
        finally:
            con.close()
    out: dict = {"headings": [], "labels": [], "lets": [], "imports": []}
    for n, line in enumerate(text.split("\n"), 1):
        if m := HEADING.match(line):
            out["headings"].append({"line": n, "level": len(m[1]), "text": m[2].strip()})
        out["labels"] += [{"line": n, "label": x} for x in LABEL.findall(line)]
        if m := LET.match(line):
            out["lets"].append({"line": n, "name": m[1]})
        for ref in IMPORT.findall(line):
            hit = resources.resolve(node["folder"], ref)
            to = f"/{node['pname']}/{hit}" if hit in paths else "package" if ref.startswith("@") else None
            out["imports"].append({"line": n, "ref": ref, "resolves_to": to})
    return out


def open_comments(doc_id: str, package: str = "") -> list[dict]:
    con = db.connect()
    try:
        rows = con.execute("SELECT id,username,author,anchor,quote,text,parent_id,created_at,suggestion_status,suggestion_old,replacement FROM comments "
                           "WHERE doc_id=? AND package_id=? AND path='' AND resolved=0 ORDER BY created_at", (doc_id, package)).fetchall()
    finally:
        con.close()
    threads: dict[str, dict] = {}
    for r in rows:
        who = r["author"] or r["username"]
        if not r["parent_id"]:
            threads[r["id"]] = {"id": r["id"], "line": r["anchor"], "quote": r["quote"], "by": who, "text": r["text"],
                                "owner": r["username"], "agent": r["author"], "replies": []}
            if r["suggestion_status"] == "pending":
                threads[r["id"]]["suggestion"] = {"old": r["suggestion_old"], "new": r["replacement"]}
    for r in rows:
        if r["parent_id"] in threads:
            threads[r["parent_id"]]["replies"].append({"id": r["id"], "by": r["author"] or r["username"], "text": r["text"],
                                                        "owner": r["username"], "agent": r["author"]})
    return list(threads.values())


def _window(text: str, offset: int, limit: int) -> tuple[str, int]:
    lines = text.split("\n") if text else []
    sel = lines[max(offset, 1) - 1:] if not limit else lines[max(offset, 1) - 1:max(offset, 1) - 1 + limit]
    return "\n".join(sel), len(lines) - (1 if lines and lines[-1] == "" else 0)  # the newline that ends the last line starts no line


def read(ctx: Ctx, path: str, offset: int = 1, limit: int = 0, want_outline: bool = False, snapshot: str = "", view: Any = None):
    if offset < 1 or limit < 0:
        raise err(400, "bad_request", "offset starts at 1, limit is 0 (all) or a line count")
    if view and snapshot:
        raise err(400, "bad_request", "Choose one version")
    node = view.resolve(path) if view else resolve(ctx, path)
    kind = node["kind"]
    if kind == "proposal":
        from backend.mcp_review import read_proposal
        return read_proposal(ctx, node)
    if kind == "file" and not is_text(node["name"]):
        data = read_bytes(node)
        meta = {"path": node["path"], "binary": True, "size": len(data), "version": version(data), **(view.meta if view else {})}
        if posixpath.splitext(node["name"])[1].lower() in IMAGES:
            return meta, data
        if len(data) <= 128 * 1024:
            meta["content_base64"] = base64.b64encode(data).decode()
        else:
            meta["hint"] = "Large binary: use export to get a download link"
        return meta, None
    if snapshot:
        if kind != "doc":
            raise err(400, "bad_request", "Only documents keep versions")
        con = db.connect()
        try:
            row = con.execute("SELECT content,label,created_at FROM snapshots WHERE id=? AND doc_id=?", (snapshot, node["doc_id"])).fetchone()
        finally:
            con.close()
        if not row:
            raise err(404, "not_found", "No such version", hint="ls the document with versions=true")
        text = row["content"] or ""
    else:
        text = text_of(ctx, node)
    content, total = _window(text, offset, limit)
    out = {"path": node["path"], "kind": kind, "version": version(text), "total_lines": total, "content": content}
    if view:
        out.update(view.meta)
        if kind == "doc" and "package" in view.meta:
            out["comments"] = open_comments(node["doc_id"], view.meta["package"])
        if want_outline:
            out["outline"] = outline(node, text, set(view.nodes))
    elif kind == "doc" and not snapshot:
        out["live"] = sync.room_text(node["doc_id"]) is not None
        out["comments"] = open_comments(node["doc_id"])
        if want_outline:
            out["outline"] = outline(node, text)
    return out, None


# --- listing ----------------------------------------------------------------------------------

def _entries(con, ctx: Ctx, node: dict) -> list[dict]:
    pid = node["project_id"]
    guest = node["role"] == "guest"
    out = []
    open_c = {r[0]: r[1] for r in con.execute(
        "SELECT c.doc_id,COUNT(*) FROM comments c JOIN docs d ON d.id=c.doc_id WHERE d.project_id=? AND c.package_id='' AND c.path='' AND c.resolved=0 AND c.parent_id IS NULL GROUP BY c.doc_id", (pid,))}
    main_doc = tree.main_path(con, pid)[0]
    for r in con.execute("SELECT id,title,folder,length(content) AS size,updated_at FROM docs WHERE project_id=? AND trashed=0", (pid,)):
        if guest and not db.role_on(con, ctx.user, r["id"]):
            continue
        e = {"path": tree.doc_path(r["folder"], r["title"]), "kind": "doc", "size": r["size"], "updated_at": r["updated_at"]}
        if r["id"] == main_doc:
            e["main"] = True
        if open_c.get(r["id"]):
            e["open_comments"] = open_c[r["id"]]
        out.append(e)
    allowed = project_files.visible(con, pid, ctx.user) if guest else None
    out += [{"path": f["path"], "kind": "file", "size": f["size"], "version": f["version"]}
            for f in project_files.listing(con, pid) if allowed is None or f["path"] in allowed]
    if not guest:
        out += [{"path": r[0], "kind": "folder"} for r in con.execute("SELECT path FROM project_folders WHERE project_id=?", (pid,))]
        n = con.execute(f"SELECT COUNT(*) FROM suggestion_packages s WHERE project_id=? AND {packages.OPEN_SQL}", (pid,)).fetchone()[0]
        out.append({"path": PROP, "kind": "proposals", "count": n})
    return out


def _tree(entries: list[dict], prefix: str, depth: int) -> list[dict]:
    base = prefix.strip("/") + "/" if prefix.strip("/") else ""
    known = {e["path"] for e in entries}
    out, seen = [], set()
    for e in sorted(entries, key=lambda e: e["path"].casefold()):
        if not e["path"].startswith(base) or e["path"] == base.rstrip("/"):
            continue
        rel = e["path"][len(base):].split("/")
        if depth and len(rel) > depth:
            d = base + "/".join(rel[:depth])
            if d not in known and d not in seen:
                seen.add(d)
                out.append({"path": d, "kind": "folder"})
            continue
        out.append(e)
    return out


def ls(ctx: Ctx, path: str = "/", depth: int = 1, versions: bool = False) -> dict:
    node = resolve(ctx, path)
    kind = node["kind"]
    con = db.connect()
    try:
        if kind == "root":
            items = [{"path": "/" + p["name"], "kind": "project", "role": _project_role(con, ctx, p["id"])} for p in visible_projects(con, ctx)]
            if not ctx.scope_project:
                items += [{"path": "/" + TPL, "kind": "templates"}, {"path": "/" + TRASH, "kind": "trash"}]
            return {"path": "/", "entries": items}
        if kind == "templates":
            rows = con.execute("SELECT name,length(content) AS size,updated_at FROM templates WHERE owner=? ORDER BY name", (ctx.user,)).fetchall()
            return {"path": node["path"], "entries": [{"path": f"/{TPL}/{r['name']}", "kind": "template", "size": r["size"], "updated_at": r["updated_at"]} for r in rows]}
        if kind == "trash":
            return {"path": node["path"], "entries": _trash_entries(con, ctx)}
        if kind in ("proposals", "proposal"):
            from backend.mcp_review import list_proposals
            return list_proposals(ctx, node)
        if kind in ("project", "folder", "doc", "new_folder"):
            ents = _entries(con, ctx, node)
            prefix = "" if kind == "project" else node["path"].split("/", 2)[2] if node["path"].count("/") > 1 else ""
            top = "/" + node["pname"] + "/"
            out = {"path": node["path"], "entries": [{**e, "path": top + e["path"]} for e in _tree(ents, prefix, depth)[:LIST_MAX]]}
            if kind == "doc":
                out["version"] = version(doc_text(node["doc_id"]))
                if versions:
                    rows = con.execute("SELECT id,label,created_at FROM snapshots WHERE doc_id=? ORDER BY created_at DESC LIMIT 30", (node["doc_id"],)).fetchall()
                    out["versions"] = [dict(r) for r in rows]
            return out
        if kind == "file":
            data = read_bytes(node)
            return {"path": node["path"], "entries": [{"path": node["path"], "kind": "file", "size": len(data), "version": version(data)}]}
        return {"path": node["path"], "entries": [{"path": node["path"], "kind": kind}]}
    finally:
        con.close()


def _trash_entries(con, ctx: Ctx) -> list[dict]:
    out = [{"path": f"/{TRASH}/{r['id']}", "kind": "doc", "name": r["title"] + tree.DOC_SUFFIX, "deleted_at": r["updated_at"]}
           for r in con.execute("SELECT id,title,updated_at FROM docs WHERE owner=? AND trashed=1 ORDER BY updated_at DESC", (ctx.user,))]
    out += [{"path": f"/{TRASH}/{r['id']}", "kind": "template" if r["kind"] == "personal" else r["kind"], "name": r["name"], "deleted_at": r["created_at"]}
            for r in con.execute("SELECT id,kind,name,created_at FROM trash_entries WHERE owner=? ORDER BY created_at DESC", (ctx.user,))]
    return out


# --- editing ----------------------------------------------------------------------------------

def apply_edits(text: str, edits: list[dict]) -> tuple[str, int]:
    """All edits match the text as it is now (none sees another's result). Returns (new text, replaced)."""
    spans = []
    for e in edits:
        old, new = e["old"], e["new"]
        if not old:
            raise err(400, "bad_request", "old must not be empty", hint="quote 2-3 lines around the change")
        starts = [m.start() for m in re.finditer(re.escape(old), text)]
        if not starts:
            near = difflib.get_close_matches(old.strip().split("\n")[0], text.split("\n"), n=1, cutoff=0.6)
            hit = {"closest": {"line": text.split("\n").index(near[0]) + 1, "text": near[0]}} if near else {}
            raise err(409, "anchor_gone", "old was not found; read the document again", **hit)
        if len(starts) > 1 and not e.get("all"):
            cand = [{"line": text[:s].count("\n") + 1, "context": "\n".join(text.split("\n")[max(0, text[:s].count("\n") - CONTEXT):text[:s].count("\n") + CONTEXT + 1])} for s in starts[:5]]
            raise err(409, "anchor_ambiguous", f"old matches {len(starts)} times; add context or set all=true", candidates=cand)
        spans += [(s, s + len(old), new) for s in (starts if e.get("all") else starts[:1])]
    spans.sort()
    if any(a[1] > b[0] for a, b in zip(spans, spans[1:], strict=False)):
        raise err(400, "bad_request", "Edits overlap")
    for start, end, new in reversed(spans):
        text = text[:start] + new + text[end:]
    return text, len(spans)


def _fresh(base_version: str, text: str, strict: bool) -> bool:
    """True when the caller saw an older version; strict (write) refuses, edit only reports."""
    changed = bool(base_version) and base_version != version(text)
    if changed and strict:
        raise err(409, "stale_version", "The text changed since you read it", version=version(text), hint="read again and redo the change")
    return changed


def set_doc(ctx: Ctx, doc_id: str, fn) -> tuple[str, str]:
    owner = quota.doc_owner(doc_id, ctx.user)

    def guarded(old: str) -> str:
        new = fn(old)
        if len(new.encode()) > MAX_TXT:
            raise err(413, "too_large", f"A document holds at most {MAX_TXT // 1000} KB of text")
        quota.check_quota(owner, len(new.encode()) - len(old.encode()))
        return new

    con = db.connect()
    try:
        row = con.execute("SELECT trashed FROM docs WHERE id=?", (doc_id,)).fetchone()
        role = apikeys.cap_min(ctx.cap, db.role_on(con, ctx.user, doc_id) or "")
    finally:
        con.close()
    if not row:
        raise err(404, "not_found", "Document gone")
    if row["trashed"]:
        raise err(410, "gone", "The document is in the trash; restore it first")
    if role not in ("owner", "editor"):
        raise err(403, "forbidden", "Your role may only read, comment and propose")
    old, new = on_loop(sync.edit_doc(doc_id, guarded, ctx.user))
    if old != new:
        try:
            snapsvc.auto_snap(doc_id, old, label=agents.actor(ctx.user, ctx.author))
        except HTTPException:
            pass
    return old, new


def _save_template(ctx: Ctx, node: dict, text: str) -> None:
    from backend.routers import templates as rt
    from backend.schemas import TplSave

    if len(text.encode()) > MAX_TXT:
        raise err(413, "too_large", f"Text files hold at most {MAX_TXT // 1000} KB")
    rt.save_template(TplSave(name=node["name"], content=text), fake_request(ctx.user), ctx.user)


def _save_file(ctx: Ctx, node: dict, data: bytes, seen: bytes | None) -> str:
    """Write a project file; seen = the bytes the caller checked (the write fails if they changed since)."""
    r = project_files.write(node["project_id"], node["name"], data, ctx.user, version_=None if seen is None else version(seen))
    return r["version"]


def _proposing(ctx: Ctx, node: dict) -> bool:
    """Reviewers and shared projects (key mode auto) hand changes in as proposals."""
    if node["kind"] in ("template", "new_template", "new_project", "templates"):
        return False
    if node.get("role") not in ("owner", "editor"):
        return True
    if ctx.mode != "auto":
        return ctx.mode == "propose"
    con = db.connect()
    try:
        return con.execute("SELECT 1 FROM project_members WHERE project_id=?", (node["project_id"],)).fetchone() is not None
    finally:
        con.close()


def _no_proposal(ctx: Ctx, node: dict, what: str, hint: str) -> None:
    """Refuse a change that a proposal cannot carry when this key must propose."""
    if _proposing(ctx, node):
        raise err(403, "propose_only", f"{what} cannot be proposed, and this key hands changes in as proposals", hint=hint)


def propose(ctx: Ctx, node: dict, op: dict, package: str = "") -> dict:
    from backend import mcp_review

    return mcp_review.propose(ctx, node["project_id"], [op], package=package)


def source(ctx: Ctx, content: str | None, content_base64: str, from_path: str) -> tuple[bytes | None, bool]:
    """(bytes, came as text) from exactly one of content, content_base64 or an existing path."""
    if sum(x not in (None, "") for x in (content, content_base64, from_path)) > 1:
        raise err(400, "bad_request", "Give only one of content, content_base64 and copy_from")
    if content_base64:
        try:
            return base64.b64decode(content_base64, validate=True), False
        except ValueError:
            raise err(400, "bad_request", "content_base64 is not valid base64") from None
    if from_path:
        src = resolve(ctx, from_path)
        data = read_bytes(src, ctx.user)
        return data, src["kind"] != "file" or is_text(src["name"])
    return (content.encode() if content is not None else None), True


def check_restore_target(node: dict, expected: str) -> None:
    if expected and node["kind"].removeprefix("new_") != expected:
        raise err(409, "conflict", "Restore would replace a different kind of entry", path=node["path"])


def package_op(ctx: Ctx, path: str, package: str, op: str, **kwargs) -> dict:
    from backend.mcp_view import project
    return propose(ctx, project(ctx, path), {"op": op, "path": path, **kwargs}, package)


async def write(ctx: Ctx, path: str, content: str | None = None, content_base64: str = "", from_path: str = "",
                base_version: str = "", force: bool = False, package: str = "", main: bool = False, *, restore_kind: str = "") -> dict:
    """Create or overwrite a document, file, template, folder or project (see the write tool)."""
    if main and content is None and not content_base64 and not from_path:
        return await run_tool(_make_main, ctx, path)
    out = await run_tool(_write, ctx, path, content, content_base64, from_path, base_version, force, package, restore_kind)
    if main and "proposal" not in out:
        out = {**out, **await run_tool(_make_main, ctx, out.get("path", path))}
    return out


def _make_main(ctx: Ctx, path: str) -> dict:
    """Promote the .typ file at `path` to a document when needed and make it the main document."""
    node = resolve(ctx, path)
    if node["kind"] not in ("doc", "file") or (node["kind"] == "file" and not node["name"].lower().endswith(tree.DOC_SUFFIX)):
        raise err(400, "bad_path", "Only a .typ file can be the main document")
    need_write(node)
    _no_proposal(ctx, node, "Setting the main document", "ask a person to set it in the web app")
    if node["kind"] == "file":
        on_loop(project_files.promote(node["project_id"], node["name"], ctx.user))
        node = resolve(ctx, path)
    got = project_files.set_main(node["project_id"], tree.doc_path(node["folder"], node["title"]), ctx.user)
    return {"path": node["path"], "main": got["main_path"] == tree.doc_path(node["folder"], node["title"]), "id": node["doc_id"]}


def _write(ctx: Ctx, path: str, content: str | None, content_base64: str, from_path: str,
           base_version: str, force: bool, package: str, restore_kind: str = "") -> dict:
    data: bytes | None
    if package and from_path:
        from backend.mcp_view import View, project
        if content is not None or content_base64:
            raise err(400, "bad_request", "Choose content or copy_from")
        view = View(ctx, path, package)
        if project(ctx, from_path)["project_id"] != view.pid:
            raise err(400, "bad_path", "Package copies stay in one project")
        original = view.resolve(from_path)
        data, as_text = read_bytes(original), original["kind"] == "doc" or is_text(original["name"])
    else:
        data, as_text = source(ctx, content, content_base64, from_path)
    if package:
        return package_op(ctx, path, package, "write", data=data, text=as_text, base_version=base_version, restore_kind=restore_kind)
    node = resolve(ctx, path, create=True)
    check_restore_target(node, restore_kind)
    kind = node["kind"]
    created = kind.startswith("new_")
    if kind == "new_project":
        need_write({"role": ctx.cap})
        from backend.routers.projects import ProjectNew, create_project
        r = create_project(ProjectNew(title=node["title"]), fake_request(ctx.user), ctx.user)
        return {"path": "/" + node["title"], "id": r["id"], "created": True}
    if kind in ("new_folder", "folder"):
        need_write(node)
        _no_proposal(ctx, node, "A folder", "write a document or file into it instead; its folder comes with the proposal")
        from backend.routers.project_folders import FolderPath, create_folder
        req = fake_request(ctx.user)
        req.state.folder_floor = ctx.scope_folder
        create_folder(node["project_id"], FolderPath(path=node["folder"]), req, ctx.user)
        return {"path": node["path"], "created": True}
    if kind not in ("doc", "new_doc", "file", "new_file", "template", "new_template"):
        raise err(400, "bad_path", f"{node['path']} cannot be written", hint="name a document, file, template or folder")
    if _proposing(ctx, node):
        return propose(ctx, node, {"op": "write", "path": path, "node": node, "data": data, "text": as_text, "base_version": base_version, "restore_kind": restore_kind}, package)
    need_write(node)
    data = b"" if data is None else data

    def check(current: bytes) -> None:
        if not force and base_version != version(current):
            raise err(409, "stale_version", "It changed since you read it" if base_version else "base_version is missing: overwriting needs the version from read",
                      version=version(current), hint="read it first, or pass force=true")

    def replaced(old: str) -> str:
        check(old.encode())
        return text

    if kind in ("file", "new_file"):
        current = read_bytes(node) if kind == "file" else None
        if current is not None:
            check(current)
        return {"path": node["path"], "created": created, "version": _save_file(ctx, node, data, current)}
    if len(data) > MAX_TXT:
        raise err(413, "too_large", f"Text holds at most {MAX_TXT // 1000} KB, files 10 MB; use upload for large files")
    text = data.decode("utf-8", errors="replace")
    if kind == "new_doc":
        from backend.routers.projects import ProjectDoc, create_document
        req = fake_request(ctx.user)
        req.state.no_templates = bool(ctx.scope_project)
        r = create_document(node["project_id"], ProjectDoc(title=node["title"], folder=node["folder"], content=text), req, ctx.user)
        return {"path": node["path"], "id": r["id"], "created": True, "version": version(text)}
    if kind == "doc":
        set_doc(ctx, node["doc_id"], replaced)
    else:
        if kind == "template":
            check(read_bytes(node, ctx.user))
        _save_template(ctx, node, text)
    return {"path": node["path"], "created": created, "version": version(text)}


def edit(ctx: Ctx, path: str, edits: list[dict], base_version: str = "", package: str = "") -> dict:
    if package:
        return package_op(ctx, path, package, "edit", edits=edits, base_version=base_version)
    node = resolve(ctx, path)
    if node["kind"] not in ("doc", "file", "template"):
        raise err(400, "bad_path", f"{node['path']} is not an editable text")
    if _proposing(ctx, node):
        return propose(ctx, node, {"op": "edit", "path": path, "edits": edits, "base_version": base_version}, package)
    need_write(node)
    done: dict = {}

    def run(old: str) -> str:
        done["changed"] = _fresh(base_version, old, False)
        new, done["replaced"] = apply_edits(old, edits)
        return new

    if node["kind"] == "doc":
        _, new = set_doc(ctx, node["doc_id"], run)
    elif node["kind"] == "file":
        old = text_of(ctx, node)
        new = run(old)
        _save_file(ctx, node, new.encode(), old.encode())
    else:
        new = run(text_of(ctx, node))
        _save_template(ctx, node, new)
    out = {"path": node["path"], "replaced": done["replaced"], "version": version(new)}
    if done["changed"]:
        out["changed_since"] = True
    return out


# --- move / delete ---------------------------------------------------------------------------

def ref_edits(node: dict, new_path: str) -> list[tuple[dict, str]]:
    """(text, rewritten content) for every document and .typ file that quotes a moved file."""
    pid, old = node["project_id"], node["name"]
    con = db.connect()
    try:
        docs = con.execute("SELECT id,folder FROM docs WHERE project_id=? AND trashed=0", (pid,)).fetchall()
        typ = project_files.texts(con, pid)
    finally:
        con.close()
    out = []
    for d in docs:
        text = doc_text(d["id"])
        if (new := project_files.rewrite(text, d["folder"], old, new_path)) != text:
            out.append(({"kind": "doc", "doc_id": d["id"]}, new))
    for p, text in typ.items():
        if p != old and (new := project_files.rewrite(text, posixpath.dirname(p), old, new_path)) != text:
            out.append(({"kind": "file", "name": p}, new))
    return out


def _dest(ctx: Ctx, node: dict, to: str) -> dict:
    """Move target; a folder path (ending in /) keeps the name. A document moves to a .typ path or a bare name."""
    dest = resolve(ctx, to, create=True)
    if dest["kind"] in ("folder", "new_folder") and node["kind"] in ("doc", "file"):
        dest = resolve(ctx, dest["path"] + "/" + (node["title"] + tree.DOC_SUFFIX if node["kind"] == "doc" else posixpath.basename(node["name"])), create=True)
    if node["kind"] == "doc" and dest["kind"] == "new_file" and dest["name"].lower().endswith(tree.DOC_SUFFIX):
        base = {k: dest[k] for k in ("project_id", "owner", "pname", "role")}
        folder, title = tree.split_doc_path(dest["name"])
        return _fence(ctx, _new_doc(base, folder, title))
    if node["kind"] == "doc" and dest["kind"] == "doc" and dest["doc_id"] == node["doc_id"] and dest["path"].casefold() == node["path"].casefold() and dest["path"] != node["path"]:
        base = {k: dest[k] for k in ("project_id", "owner", "pname", "role")}
        return _fence(ctx, _new_doc(base, *tree.split_doc_path("/".join(_segs(to)[0][1:]))))
    return dest


def _check_move(node: dict, dest: dict) -> None:
    kind = node["kind"]
    if dest.get("project_id") != node["project_id"]:
        raise err(400, "bad_path", "Moves stay inside one project; copy with write(copy_from=...) and delete across projects")
    if kind == "doc" and dest["kind"] != "new_doc":
        raise err(400, "bad_path", "A document moves to another .typ path")
    if kind == "file" and dest["kind"] != "new_file":
        raise err(400, "bad_path", "A file moves to another file path")
    if kind not in ("doc", "file"):
        raise err(400, "bad_path", f"{node['path']} cannot be moved")


def _need_typ(node: dict, dest: dict) -> None:
    """A file keeps being a file: a target without a suffix is refused."""
    if node["kind"] == "file" and dest["kind"] == "new_doc":
        raise err(400, "bad_path", "A file moves to another file path with its suffix", hint="write(main=true) or the web app turn a .typ file into a document")


def move_ops(ctx: Ctx, path: str, to: str, fix_refs: bool = True) -> list[dict]:
    """The move plus the reference rewrites it needs, as proposal operations."""
    node = resolve(ctx, path)
    dest = _dest(ctx, node, to)
    _need_typ(node, dest)
    _check_move(node, dest)
    refs = ref_edits(node, dest["name"]) if fix_refs and node["kind"] == "file" else []
    return [{"op": "move", "path": node["path"], "to": dest["path"], "dest": dest}] + [{"op": "replace", "target": t, "new": new} for t, new in refs]


def move(ctx: Ctx, path: str, to: str, fix_refs: bool = True, package: str = "") -> dict:
    if package:
        return package_op(ctx, path, package, "move", to=to, fix_refs=fix_refs)
    from backend.routers import projects as rp
    from backend.routers import templates as rt
    from backend.routers.project_folders import FolderRename, rename_folder
    from backend.schemas import TplRename

    node = resolve(ctx, path, create=path.endswith("/") and path != "/")
    kind = node["kind"]
    if kind == "trash_item":
        need_write({"role": ctx.cap})
        return _restore(ctx, node)
    dest = _dest(ctx, node, to)
    if dest.get("fenced"):
        need_write(dest)
    if dest["kind"] in ("doc", "file", "template", "project"):
        raise err(409, "exists", f"{dest['path']} already exists")
    req = fake_request(ctx.user)
    if kind == "project":
        if dest["kind"] != "new_project":
            raise err(400, "bad_path", "A project is renamed to /NewTitle")
        need_write(node)
        _no_proposal(ctx, node, "A project rename", "ask a person to rename it in the web app")
        rp.rename_project(node["project_id"], rp.ProjectTitle(title=dest["title"]), req, ctx.user)
        return {"path": dest["path"]}
    if kind == "template":
        if dest["kind"] != "new_template":
            raise err(400, "bad_path", f"A template is renamed to /{TPL}/name")
        need_write(node)
        rt.rename_template(node["name"], TplRename(name=dest["name"]), req, ctx.user)
        return {"path": dest["path"]}
    if kind in ("folder", "new_folder"):
        if dest["kind"] not in ("folder", "new_folder") or dest["project_id"] != node["project_id"]:
            raise err(400, "bad_path", "A folder moves to another folder of the same project; end both paths with /")
        need_write(node)
        _no_proposal(ctx, node, "A folder move", "move the documents and files inside it one by one; each move becomes part of your proposal")
        fence_refs(ctx, node, dest, fix_refs)
        req.state.folder_floor = ctx.scope_folder
        r = on_loop(rename_folder(node["project_id"], FolderRename(path=node["folder"], target=dest["folder"], fix_refs=fix_refs), req, ctx.user))
        return {"path": dest["path"], "updated_references": r["updated_references"]}
    _need_typ(node, dest)
    _check_move(node, dest)
    if _proposing(ctx, node):
        if node.get("fenced"):
            need_write(node)
        from backend import mcp_review

        return mcp_review.propose(ctx, node["project_id"], [{"op": "move", "path": path, "to": to, "fix_refs": fix_refs}])
    need_write(node)
    fence_refs(ctx, node, dest, fix_refs)
    if kind == "doc":
        r = on_loop(project_files.move_doc(node["project_id"], node["doc_id"], tree.doc_path(dest["folder"], dest["title"]), ctx.user,
                                           force=True, fix_refs=fix_refs))
        return {"path": dest["path"], "updated_references": r["updated_references"]}
    r = on_loop(project_files.move(node["project_id"], node["name"], dest["name"], ctx.user, force=True, fix_refs=fix_refs))
    if not fix_refs:  # the move keeps the texts as they are, but references that members wrote stay trusted for guests
        with db.tx() as con:
            project_files.remap_guest_refs(con, node["project_id"], {node["name"]: dest["name"]})
    return {"path": dest["path"], "updated_references": r["updated_references"]}


def _restore(ctx: Ctx, node: dict) -> dict:
    entry = node["id"]
    con = db.connect()
    try:
        doc = con.execute("SELECT id FROM docs WHERE id=? AND owner=? AND trashed=1", (entry, ctx.user)).fetchone()
    finally:
        con.close()
    if doc:
        from backend.routers.docs import restore_doc
        restore_doc(entry, fake_request(ctx.user), ctx.user)
        con = db.connect()
        try:
            r = con.execute("SELECT d.title,d.folder,p.title AS pt FROM docs d JOIN projects p ON p.id=d.project_id WHERE d.id=?", (entry,)).fetchone()
        finally:
            con.close()
        where = "/" + "/".join(x for x in (r["pt"], tree.doc_path(r["folder"], r["title"])) if x) if r else ""
        return {"restored": entry, "path": where, "note": "restored to its original place; `to` is ignored"}
    return {"restored": entry, "note": "restored to its original place; `to` is ignored", **trash.restore(ctx.user, entry)}


def _folder_deletes(ctx: Ctx, node: dict) -> list[dict]:
    """A folder's documents and files as proposal delete operations."""
    folder, top = node["folder"], "/" + node["pname"] + "/"
    con = db.connect()
    try:
        entries = _entries(con, ctx, node)
    finally:
        con.close()
    paths = [e["path"] for e in entries if e["kind"] in ("doc", "file") and e["path"].startswith(folder + "/")]
    if not paths:
        raise err(404, "not_found", f"{node['path']} holds no documents or files")
    return [{"op": "delete", "path": top + p} for p in paths]


def _package_delete(ctx: Ctx, path: str, package: str) -> dict:
    """Add a delete to a proposal; a folder expands to its entries in the proposed tree."""
    from backend import mcp_review
    from backend.mcp_view import View

    segs, slash = _segs(path)
    view = View(ctx, path, package)
    if len(segs) > 1 and (slash or not view.lookup(path)):
        prefix = "/".join(segs[1:]).casefold() + "/"
        ops = [{"op": "delete", "path": n["path"]} for p, n in view.nodes.items() if p.casefold().startswith(prefix)]
        if ops:
            return mcp_review.propose(ctx, view.pid, ops, package=package)
        if slash:
            raise err(404, "not_found", f"{path} holds no documents or files in this proposal")
    return package_op(ctx, path, package, "delete")


def delete(ctx: Ctx, path: str, package: str = "") -> dict:
    if package:
        return _package_delete(ctx, path, package)
    from backend.routers import projects as rp
    from backend.routers import templates as rt
    from backend.routers.change_packages import delete_package
    from backend.routers.docs import trash_doc
    from backend.routers.project_folders import delete_folder

    node = resolve(ctx, path, create=path.endswith("/") and path != "/")
    kind, req = node["kind"], fake_request(ctx.user)
    if kind == "proposal":
        need_key_package(ctx, node["project_id"], node["id"])
        delete_package(node["project_id"], node["id"], req, ctx.user)
        return {"deleted": node["path"], "note": "proposals are removed for good"}
    if kind == "new_folder":
        raise err(404, "not_found", f"No folder {node['path']!r}")
    if node.get("fenced"):
        need_write(node)
    if kind == "folder" and _proposing(ctx, node):
        from backend import mcp_review

        return mcp_review.propose(ctx, node["project_id"], _folder_deletes(ctx, node), package=package)
    if kind == "folder":
        need_write(node)
        on_loop(delete_folder(node["project_id"], node["folder"], req, ctx.user))
    elif kind in ("doc", "file") and _proposing(ctx, node):
        return propose(ctx, node, {"op": "delete", "path": path}, package)
    elif kind == "template":
        need_write(node)
        rt.delete_template(node["name"], req, ctx.user)
    elif kind == "project":
        if node["role"] != "owner":
            raise err(403, "forbidden", "Deleting a project is for people in the web app, not for keys", hint="delete its documents instead")
        _no_proposal(ctx, node, "Deleting a project", "delete its documents instead; they become a proposal")
        on_loop(rp.trash_project_documents(node["project_id"], req, ctx.user))
    elif kind == "doc":
        need_write(node)
        on_loop(trash_doc(node["doc_id"], req, ctx.user))
    elif kind == "file":
        need_write(node)
        project_files.delete(node["project_id"], node["name"], ctx.user, force=True)
    else:
        raise err(400, "bad_path", f"{node['path']} cannot be deleted")
    return {"deleted": node["path"], "recover": f"/{TRASH}"}


# --- search -----------------------------------------------------------------------------------

def _hit(text: str, q: str) -> tuple[int, str]:
    i = text.lower().find(q.lower())
    if i < 0:
        return 0, ""
    return text[:i].count("\n") + 1, text.split("\n")[text[:i].count("\n")].strip()[:160]


def find(ctx: Ctx, query: str, path: str = "/", kind: str = "") -> dict:
    q = search.normalize_query(query)
    if len(q) < search.MIN_Q:
        raise err(400, "bad_request", "Search needs at least 2 characters")
    if kind and kind not in ("doc", "file", "template", "trash"):
        raise err(400, "bad_request", "kind is one of doc, file, template, trash")
    prefix = resolve(ctx, path, create=path.endswith("/"))["path"].rstrip("/") if path.strip("/") else ""
    con = db.connect()
    try:
        files_dir = deps.get_files_dir()
        entries = search.content_visible(ctx.user, q, con, files_dir, sync.room_text)
        named = search.search_visible(ctx.user, q, con, files_dir, sync.room_text)
        names = {p["id"]: p["name"] for p in visible_projects(con, ctx)}
        marks = ",".join("?" * len(names))
        docs = {r["id"]: r for r in con.execute(f"SELECT id,title,folder,project_id FROM docs WHERE project_id IN ({marks})", tuple(names))} if names else {}

        def doc_path(doc_id: str) -> str:
            d = docs.get(doc_id)
            if not d or d["project_id"] not in names:
                return ""
            return "/" + names[d["project_id"]] + "/" + tree.doc_path(d["folder"], d["title"])

        hits, seen = [], set()
        for e in entries:
            k = e["kind"]
            if k == "doc":
                p, text = doc_path(e["doc_id"]), doc_text(e["doc_id"])
            elif k == "file":  # content_visible lists the files of owners and members only
                if e["project_id"] not in names:
                    continue
                p, text = f"/{names[e['project_id']]}/{e['name']}", project_files.read(e["project_id"], e["name"]).decode("utf-8", errors="replace")
            elif k == "template":
                p = f"/{TPL}/{e['name']}"
                row = con.execute("SELECT content FROM templates WHERE owner=? AND name=?", (ctx.user, e["name"])).fetchone()
                text = row[0] if row else ""
            else:
                p, text, k = f"/{TRASH}/{e.get('doc_id') or e.get('id')}", "", "trash"
            if not p:
                continue
            line, snippet = _hit(text, q)
            seen.add(p)
            hits.append({"path": p, "kind": k, "count": e["count"], "line": line, "snippet": snippet})
        for pid, pname in names.items():
            allowed = project_files.visible(con, pid, ctx.user)
            for f in project_files.listing(con, pid):
                p = f"/{pname}/{f['path']}"
                if q.lower() in f["path"].lower() and p not in seen and (allowed is None or f["path"] in allowed):
                    seen.add(p)
                    hits.append({"path": p, "kind": "file", "count": 0, "line": 0, "snippet": ""})
        for h in named:  # title hits only: search_visible also matches any file name of the project, which guests may not see
            p = doc_path(h["id"])
            if p and p not in seen and q.lower() in docs[h["id"]]["title"].lower():
                hits.append({"path": p, "kind": "doc", "count": 0, "line": 0, "snippet": h["snippet"]})
    finally:
        con.close()
    hits = [h for h in hits if (not prefix or h["path"] == prefix or h["path"].startswith(prefix + "/")) and (not kind or h["kind"] == kind)]
    hits.sort(key=lambda h: -h["count"])
    return {"query": q, "hits": hits[:SEARCH_MAX], "total": len(hits)}
