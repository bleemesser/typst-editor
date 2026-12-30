"""MCP server: the agent's view of the editor, one path grammar.

Mounted in backend/main.py: app.mount("/mcp", _mcp_app).
Auth per request: Authorization Bearer API key only (no cookie fallback, so the /mcp CSRF
bypass carries no ambient auth). Every call counts against RATE_MCP_PER_MIN and is logged
to agent_log. Failures reach the agent as JSON {code, message, hint, ...}.
"""
from __future__ import annotations

import asyncio
import base64
import inspect
import json
import logging
import re
from typing import Literal

from fastapi import HTTPException
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.tools import ToolResult
from fastmcp.utilities.types import Image
from mcp.types import Annotations, ToolAnnotations
from pydantic import BaseModel, Field

from backend import db, mcp_render, mcp_review, mcp_view
from backend import mcp_fs as fs
from backend.routers import change_packages, comments, library_copy, projects, snapshots
from backend.routers import fonts as fonts_router
from backend.routers import share as share_router
from backend.routers import zotero as zr
from backend.schemas import InviteNew, Share, SnapNew, SnapRestore, VersionSettings
from backend.services import agents
from backend.services import change_packages as cp

log = logging.getLogger("typst.mcp")

INSTRUCTIONS = """Typst documents in projects. Each project is one file tree of files at their paths (/P/Chapters/part.typ,
/P/img/a.png). Documents are .typ files with their own preview, shares and comments (ls marks them kind "doc"; main:true is the
main document that the project opens and exports). Quoted paths in a .typ file are relative to its folder ("../img/a.png";
"/img/a.png" from the project root), and a document can #include another .typ file or document. Proposals live under /P/.proposals/, private
templates under /.templates/, deleted things under /.trash/. Foreign projects are "Title@owner". Start with ls.
Check capabilities(project) before writing. Pass base_version when overwriting. Keep related changes in ONE proposal.
Use package=<id> on ls/read/search/render/export and edits to inspect and improve it before review. Use snapshot=<id>
from history(project) for old project states. Review changes with diff; merge only the reviewed revision. You may delete your own
proposals and comments. Large files: upload / export give one-time curl links. inbox shows mentions and review results."""

mcp = FastMCP("typst-editor", instructions=INSTRUCTIONS)

READ_ONLY = ToolAnnotations(read_only_hint=True, idempotent_hint=True)


class Edit(BaseModel):
    old: str = Field(description="Exact text to replace; quote 2-3 lines so it matches once")
    new: str
    all: bool = Field(False, description="Replace every match (renames)")


class Op(BaseModel):
    op: Literal["write", "edit", "move", "delete"]
    path: str
    content: str | None = None
    content_base64: str = ""
    edits: list[Edit] = []
    to: str = ""
    fix_refs: bool = True


def _code(status: int) -> str:
    return {400: "bad_request", 401: "unauthorized", 403: "forbidden", 404: "not_found", 409: "conflict", 410: "gone", 413: "too_large",
            422: "compile_error", 429: "rate_limited", 503: "busy"}.get(status, "error")


def _fail(e: HTTPException) -> ToolError:
    d: dict = dict(e.detail) if isinstance(e.detail, dict) else {"message": str(e.detail)}
    d.setdefault("code", _code(e.status_code))
    if retry := (e.headers or {}).get("Retry-After"):
        d["retry_after"] = int(retry)
    elif e.status_code == 429:
        d["retry_after"] = 60
        d.setdefault("hint", "wait and retry once; the limit is per minute")
    return ToolError(json.dumps(d, ensure_ascii=False))


def _auth() -> tuple[fs.Ctx, str, str]:
    """(ctx, key id, public base url) from the Bearer key; 401/429 as tool errors."""
    from fastmcp.server.dependencies import get_http_headers, get_http_request

    from backend import deps
    from backend.services import apikeys
    from backend.services.proxy import _proxy_trusted

    authz = get_http_headers(include={"authorization"}).get("authorization", "")
    if not authz.lower().startswith("bearer "):
        raise _fail(HTTPException(401, "Bearer API key required"))
    hit = apikeys.verify_api_key(authz[7:].strip())
    if not hit:
        raise _fail(HTTPException(401, "Invalid API key"))
    req = get_http_request()
    try:
        deps.limited(req, "mcp", f"{hit['user']}:{hit['id']}")
    except HTTPException as e:
        raise _fail(e) from None
    scheme = req.url.scheme
    if _proxy_trusted(req) and req.headers.get("x-forwarded-proto"):
        scheme = req.headers["x-forwarded-proto"].split(",")[-1].strip()
    base = f"{scheme}://{req.headers.get('host', req.url.netloc)}"
    ctx = fs.Ctx(user=hit["user"], cap=hit["role"], author=(hit.get("key_name") or "").strip() or hit["user"],
                 mode=hit.get("mode", "auto"), scope_project=hit["scope_project"], scope_folder=hit["scope_folder"],
                 key_created=hit["created_at"], key_id=hit["id"])
    return ctx, hit["id"], base


def _log(key_id: str, tool: str, path: str, ok: bool) -> None:
    try:
        con = db.connect()
        try:
            con.execute("INSERT INTO agent_log (key_id,tool,path,ok,at) VALUES (?,?,?,?,?)", (key_id, tool, path[:300], int(ok), db.now_iso()))
            con.execute("DELETE FROM agent_log WHERE key_id=? AND id NOT IN (SELECT id FROM agent_log WHERE key_id=? ORDER BY id DESC LIMIT 500)", (key_id, key_id))
            con.commit()
        finally:
            con.close()
    except Exception as e:
        log.warning("agent log failed: %s", e)


_READER_TOOLS = frozenset({"ls", "read", "search", "render", "export", "diff", "history", "capabilities", "inbox", "fonts"})


async def _run(tool: str, path: str, call):
    """Authenticate, run the tool and log it. Synchronous tool bodies (DB, disk) run in a worker;
    an async tool returns a coroutine there, which then runs on the loop."""
    ctx, key_id, base = await asyncio.to_thread(_auth)
    try:
        if ctx.cap == "reader" and tool not in _READER_TOOLS:
            raise fs.err(403, "forbidden", "This agent is read-only")
        out = await fs.run_tool(call, ctx, base)
        if inspect.isawaitable(out):
            out = await out
    except HTTPException as e:
        await asyncio.to_thread(_log, key_id, tool, path, False)
        raise _fail(e) from None
    await asyncio.to_thread(_log, key_id, tool, path, True)
    return out


def _project(c: fs.Ctx, path: str, manage: bool = False) -> str:
    node = fs.resolve(c, path)
    if node["kind"] != "project":
        raise fs.err(400, "bad_path", "Use a project path")
    fs.need_write(node)
    if c.mode != "direct" or (manage and (c.cap != "manager" or node["owner"] != c.user)):
        raise fs.err(403, "forbidden", "Requires a project manager" if manage else "Requires direct editing rights")
    return node["project_id"]


@mcp.tool(annotations=READ_ONLY)
async def ls(path: str = "/", depth: int = 1, versions: bool = False, package: str = "", snapshot: str = "") -> dict:
    """List a path. / = projects; a project or folder = its documents, files, folders, proposals (depth 0 = everything below). A document shows its version and, with versions=true, saved snapshots."""
    return await _run("ls", path, lambda c, b: mcp_view.View(c, path, package, snapshot).entries(path, depth) if package or snapshot else fs.ls(c, path, depth, versions))


@mcp.tool(annotations=READ_ONLY, output_schema=None)
async def read(path: str, offset: int = 1, limit: int = 0, outline: bool = False, version: str = "", package: str = "", snapshot: str = "") -> ToolResult | dict:
    """Read a document, text file, template or proposal. Returns content, version (pass it as base_version when writing), total_lines and for documents the open comments (id, line, quote, text). outline=true adds headings, labels, #let names and imports with what they resolve to. version=<snapshot id> reads an older document version. Images come back as images."""
    out, image = await _run("read", path, lambda c, b: fs.read(c, path, offset, limit, outline, version, mcp_view.View(c, path, package, snapshot) if package or snapshot else None))
    if image is None:
        return out
    fmt = path.rsplit(".", 1)[-1].lower().replace("jpg", "jpeg")
    return ToolResult(content=[json.dumps(out), Image(data=image, format=fmt, annotations=Annotations(audience=["assistant"]))], structured_content=out)


@mcp.tool()
async def write(path: str, content: str | None = None, content_base64: str = "", copy_from: str = "", base_version: str = "",
                force: bool = False, package: str = "", main: bool = False) -> dict:
    """Create or overwrite. /Project = new project; /P/Folder/ = folder; /P/Folder/Name (no suffix) = the document Name.typ; /P/Folder/file.typ or /P/img/a.png = project file (content_base64 for binaries); /.templates/x.typ = template. main=true makes the .typ file the main document (a plain .typ file becomes a document first). The first document of a project without one becomes main. copy_from=<path> copies server-side (also across projects). Overwriting needs base_version from read (or force=true). In shared projects this becomes a proposal."""
    return await _run("write", path, lambda c, b: fs.write(c, path, content, content_base64, copy_from, base_version, force, package, main))


@mcp.tool()
async def edit(path: str, edits: list[Edit], base_version: str = "", package: str = "") -> dict:
    """Exact-text edits on a document, text file or template, all applied atomically against the text as it is now. old must match once (2-3 lines of context) or set all=true. Errors list the matches or the closest line. Edits keep concurrent typing of people in the open editor."""
    return await _run("edit", path, lambda c, b: fs.edit(c, path, [e.model_dump() for e in edits], base_version, package))


@mcp.tool()
async def move(path: str, to: str, fix_refs: bool = True, package: str = "") -> dict:
    """Rename or move inside one project: a document or file (to another path; a document keeps the .typ suffix), a folder (end both paths with /; to a folder path keeps the name), a project (/NewTitle), a template, or restore /.trash/<id> (to="/"; it returns to its original place). Quoted references to a moved document or file are rewritten when fix_refs is true."""
    return await _run("move", path, lambda c, b: fs.move(c, path, to, fix_refs, package))


@mcp.tool()
async def delete(path: str, package: str = "") -> dict:
    """Delete to the trash (recoverable under /.trash): document, file, template, project, folder with everything below it (path ends with /), or one of your own proposals (/P/.proposals/<id>). Comments are deleted with the comment tool."""
    return await _run("delete", path, lambda c, b: fs.delete(c, path, package))


@mcp.tool(annotations=READ_ONLY)
async def search(query: str, path: str = "/", kind: str = "", package: str = "", snapshot: str = "") -> dict:
    """Search titles and text of documents, file names and texts, templates and the trash you can see. Hits carry path, kind, line, snippet and match count. path limits to a project or folder, kind to doc|file|template|trash."""
    return await _run("search", path, lambda c, b: mcp_view.View(c, path, package, snapshot).search(path, query, kind) if package or snapshot else fs.find(c, query, path, kind))


@mcp.tool(annotations=READ_ONLY, output_schema=None)
async def render(path: str, pages: str = "", scale: float = 1.0, package: str | list[str] = "", snapshot: str = "") -> ToolResult | dict:
    """Compile live, a proposal (or a list of compatible proposals together), or a project snapshot. Omit pages for diagnostics; pages="1-3" for images (max 20, scale 0.5-3)."""
    return await _run("render", path, lambda c, b: mcp_render.render_doc(c, path, pages, scale, mcp_view.View(c, path, package, snapshot) if package or snapshot else None))


@mcp.tool(annotations=READ_ONLY)
async def export(path: str, format: str = "pdf", pdf_standard: str = "none", pages: str = "", ppi: int = 0, package: str = "", snapshot: str = "") -> dict:
    """Export a document as pdf, svg, png (several pages arrive as a zip) or zip (sources), or fetch any file/template. ppi 72-300 for png. Returns a download url valid for 5 minutes (curl it) and, when small, content_base64."""
    return await _run("export", path, lambda c, b: mcp_render.export(c, path, b, format, pdf_standard, pages, ppi, mcp_view.View(c, path, package, snapshot) if package or snapshot else None))


@mcp.tool()
async def upload(path: str, package: str = "") -> dict:
    """Get a one-time upload url for a file of up to 10 MB: curl -T <local-file> <url> writes it to path (document, file or template, new or existing; replaces it). Use this instead of content_base64 for anything big."""
    return await _run("upload", path, lambda c, b: mcp_render.upload(c, path, b, package))


@mcp.tool()
async def comment(path: str, text: str = "", quote: str = "", line: int = 0, reply_to: str = "", id: str = "",
                  resolved: bool | None = None, delete: bool = False, package: str = "") -> dict:
    """Comment on a document: text plus quote (the marked passage, moves with the text) or line; reply_to=<thread id> answers a thread. With id: resolved=true/false closes or reopens a thread, delete=true removes your own comment. @name mentions people or keys."""
    return await _run("comment", path, lambda c, b: mcp_review.comment(c, path, text, quote, line, reply_to, id, resolved, delete, package))


@mcp.tool()
async def propose(project: str, ops: list[Op], title: str = "", package: str = "", base_revision: int = 0, from_package: str = "") -> dict:
    """Hand in write/edit/move/delete ops together. package updates an existing proposal, from_package forks its pending files. Pass base_revision to check freshness."""
    def call(c: fs.Ctx, b: str):
        node = fs.resolve(c, project)
        if node["kind"] != "project":
            raise fs.err(400, "bad_path", "project must be a project path like /Report")
        internal: list[dict] = []
        for o in ops:
            if o.op == "write":
                data, as_text = fs.source(c, o.content, o.content_base64, "")
                internal.append({"op": "write", "path": o.path, "data": data, "text": as_text})
            elif o.op == "edit":
                internal.append({"op": "edit", "path": o.path, "edits": [e.model_dump() for e in o.edits]})
            elif o.op == "move":
                internal.append(o.model_dump())
            else:
                internal.append({"op": "delete", "path": o.path})
        return mcp_review.propose(c, node["project_id"], internal, title, package, base_revision, from_package)

    return await _run("propose", project, call)


@mcp.tool(annotations=READ_ONLY)
async def capabilities(project: str) -> dict:
    """Current agent identity and effective rights at a project or path."""
    def call(c: fs.Ctx, b: str):
        node = fs.resolve(c, project)
        editor = node.get("role") == "editor" and not node.get("fenced")
        direct = editor and c.mode == "direct"
        return {"agent": c.author, "owner": c.user, "role": c.cap, "project_role": node.get("role"),
                "scope_folder": c.scope_folder, "can_propose": c.cap != "reader" and node.get("role") != "guest" and not node.get("fenced"),
                "direct": editor and not fs._proposing(c, {**node, "kind": "doc"}),
                "merge": direct and not c.scope_folder, "manage": direct and not c.scope_folder and c.cap == "manager" and node.get("owner") == c.user}

    return await _run("capabilities", project, call)


@mcp.tool(annotations=READ_ONLY)
async def diff(path: str, after: str, before: str = "live", context: int = 3) -> dict:
    """Compare live, package:<id> or snapshot:<id>. Project/folder returns a summary; file or document includes a unified diff."""
    return await _run("diff", path, lambda c, b: mcp_view.diff(c, path, before, after, context))


@mcp.tool(annotations=READ_ONLY)
async def history(path: str, limit: int = 30, offset: int = 0) -> dict:
    """List versions newest first. Project IDs go in snapshot=; document version IDs in read(version=)."""
    def call(c: fs.Ctx, b: str):
        n = fs.resolve(c, path)
        req = fs.fake_request(c.user)
        if n["kind"] == "project":
            result = snapshots.list_project_snaps(n["project_id"], req, c.user)
        elif n["kind"] == "doc":
            result = snapshots.list_snaps(n["doc_id"], req, c.user)
        else:
            raise fs.err(400, "bad_path", "Choose a project or document")
        rows = result["snapshots"]
        return {"total": len(rows), "versions": rows[max(0, offset):max(0, offset) + max(1, min(limit, 100))]}

    return await _run("history", path, call)


@mcp.tool()
async def snapshot(path: str, label: str = "") -> dict:
    """Save a named project or document version."""
    def call(c: fs.Ctx, b: str):
        n = fs.resolve(c, path)
        req, body = fs.fake_request(c.user), SnapNew(label=label or agents.actor(c.user, c.author))
        if n["kind"] == "doc" and c.mode == "direct":
            fs.need_write(n)
            return snapshots.make_snap(n["doc_id"], body, req, c.user)
        return snapshots.make_project_snap(_project(c, path), body, req, c.user)

    return await _run("snapshot", path, call)


@mcp.tool()
async def restore(path: str, snapshot: str, as_proposal: bool = True) -> dict:
    """Recover one entry or a project from a project snapshot. Defaults to a proposal. Direct whole-project restore uses the editor's restore checks."""
    def call(c: fs.Ctx, b: str):
        if not snapshot:
            raise fs.err(400, "bad_request", "Select a project snapshot")
        saved = mcp_view.View(c, path, "", snapshot)
        whole = len(fs._segs(path)[0]) == 1
        if not as_proposal and whole:
            return snapshots.restore_project_snap(_project(c, path), snapshot, SnapRestore(), fs.fake_request(c.user), c.user)
        if not whole:
            node = saved.resolve(path)
            data = fs.read_bytes(node)
            text = node["kind"] == "doc" or fs.is_text(node["name"])
            if not as_proposal:
                dest = fs.resolve(c, path, create=True)
                fs.need_write(dest)
                if c.mode != "direct":
                    raise fs.err(403, "forbidden", "Requires direct editing rights")
                return fs.write(c, node["path"], content=data.decode() if text else None,
                                content_base64="" if text else base64.b64encode(data).decode(), force=True, restore_kind=node["kind"])
            ops = [{"op": "write", "path": node["path"], "data": data, "text": text, "restore_kind": node["kind"]}]
        else:
            ops = mcp_view.restore_ops(c, saved)
        return mcp_review.propose(c, saved.pid, ops, "Restore " + snapshot)

    return await _run("restore", path, call)


@mcp.tool()
async def review(path: str, package: str, revision: int, verdict: Literal["approve", "request_changes", "comment"], text: str) -> dict:
    """Leave a revision-specific verdict in an existing document's proposal discussion. Never merges."""
    def call(c: fs.Ctx, b: str):
        if not package or revision < 1 or not text.strip():
            raise fs.err(400, "bad_request", "Specify proposal, revision and feedback")
        return mcp_review.comment(c, path, f"[{verdict} · r{revision}] {text}", package=package, revision=revision)

    return await _run("review", path, call)


@mcp.tool()
async def merge(project: str, package: str, revision: int, file_id: str = "", change_id: str = "",
                include_dependencies: bool = False, dry_run: bool = False, cell: change_packages.Cell | None = None,
                field_edit: change_packages.Change | None = None, render_path: str = "", pages: str = "") -> ToolResult | dict:
    """Accept a reviewed revision, file, hunk, cell or field. dry_run plans without writing; optionally render_path previews just that selection."""
    def call(c: fs.Ctx, b: str):
        pid = _project(c, project)
        if not package or revision < 1 or (render_path and not dry_run):
            raise fs.err(400, "bad_request", "Specify a revision and use dry_run with render_path")
        body = change_packages.Selection(revision=revision, file_id=file_id, change_id=change_id, cell=cell,
                                         field_edit=field_edit, include_dependencies=include_dependencies)
        if dry_run:
            if (not file_id and (change_id or cell or field_edit)) or sum(map(bool, [change_id, cell, field_edit])) > 1:
                raise fs.err(400, "bad_request", "Select one change and its file")
            plan, _, _ = cp.accept(c.user, pid, package, **body.model_dump(), dry_run=True)
            if plan.get("stale") or "selected" not in plan:
                raise fs.err(409, "stale_revision", "Reopen the proposal")
            if render_path:
                view = mcp_view.preview(c, project, plan)
                return mcp_render.render_doc(c, render_path, pages, view=view)
            plan["files"] = [f["id"] for f in plan["files"]]
            return plan
        req = fs.fake_request(c.user)
        req.state.agent = c.author
        result = fs.on_loop(change_packages.accept_package(pid, package, body, req, c.user))
        return {"package": package, "revision": result["revision"], "open": result["open"], "accepted": result["accepted"],
                "remaining": len(result["files"]), "stale": [f["id"] for f in result["files"] if f.get("stale")]}

    return await _run("merge", project, call)


@mcp.tool(annotations=READ_ONLY)
async def fonts() -> dict:
    """List installed server fonts and families."""
    return await _run("fonts", "/", lambda c, b: fonts_router.list_fonts(fs.fake_request(c.user), c.user))


@mcp.tool()
async def suggestion(path: str, id: str, action: Literal["accept", "reject"]) -> dict:
    """Decide a pending single-document suggestion from read(). Use merge for proposal packages."""
    def call(c: fs.Ctx, b: str):
        n = fs.resolve(c, path)
        fs.need_write(n)
        if n["kind"] != "doc" or c.mode != "direct":
            raise fs.err(403, "forbidden", "Requires direct editing rights on a document")
        req = fs.fake_request(c.user)
        if action == "accept":
            return comments.accept_suggestion(n["doc_id"], id, req, c.user)
        return comments.reject_suggestion(n["doc_id"], id, req, c.user)

    return await _run("suggestion", path, call)


@mcp.tool()
async def library(source: str, to: str, preview: str = "") -> dict:
    """Copy a module or template including dependencies. Inspect first, then pass the returned preview hash to apply."""
    def call(c: fs.Ctx, b: str):
        src, dest = fs.resolve(c, source), fs.resolve(c, to, create=True)
        fs.need_write(dest)
        if c.scope_folder or c.mode != "direct" or src["kind"] not in ("file", "template") or dest["kind"] not in ("new_file", "new_template"):
            raise fs.err(403, "forbidden", "Choose a module and a new path with project-wide direct rights")
        pull = library_copy.Pull(source_scope="personal" if src["kind"] == "template" else "project",
                                 source_project_id=src.get("project_id", ""), source=src["name"],
                                 scope="personal" if dest["kind"] == "new_template" else "project",
                                 project_id=dest.get("project_id", ""), name=dest["name"], preview=preview)
        fn = library_copy.pull_module if preview else library_copy.pull_preview
        return fn(pull, fs.fake_request(c.user), c.user)

    return await _run("library", to, call)


@mcp.tool()
async def git(project: str, action: Literal["status", "link", "commit", "push"] = "status",
              snapshot: str = "", remote: str = "", branch: str = "main") -> dict:
    """Manager: link GitHub (HTTPS repository URL, credentials set in the editor), inspect status, commit or push a saved version."""
    def call(c: fs.Ctx, b: str):
        pid, req = _project(c, project, manage=True), fs.fake_request(c.user)
        if action in ("commit", "push"):
            return snapshots.git_version(pid, snapshot, action, req, c.user)
        status = snapshots.get_versioning(pid, req, c.user)
        if action == "status":
            return status
        if not re.fullmatch(r"https://github\.com/[\w.-]+/[\w.-]+", remote):
            raise fs.err(400, "bad_request", "Use https://github.com/owner/repository")
        settings = VersionSettings(**{**status, "git": True, "remote": remote, "branch": branch, "push": False})
        return snapshots.set_versioning(pid, settings, req, c.user)

    return await _run("git", project, call)


@mcp.tool()
async def share(project: str, action: Literal["members", "set", "remove", "invite", "invites", "revoke"] = "members",
                username: str = "", role: Literal["reviewer", "editor"] = "reviewer", hint: str = "") -> dict:
    """Manager: list project members, set/remove a member, create/list/revoke invitation links."""
    def call(c: fs.Ctx, b: str):
        pid, req = _project(c, project, manage=True), fs.fake_request(c.user)
        if action == "members":
            with db.tx() as con:
                rows = con.execute("SELECT username,role FROM project_members WHERE project_id=?", (pid,))
                return {"owner": c.user, "members": [dict(r) for r in rows], "agents": agents.members(con, pid)}
        if action == "set":
            return projects.set_member(pid, Share(username=username, role=role), req, c.user)
        if action == "remove":
            return projects.remove_member(pid, username, req, c.user)
        if action == "invite":
            return share_router.make_project_invite(pid, InviteNew(role=role), req, c.user)
        if action == "revoke":
            return share_router.drop_project_invite(pid, hint, req, c.user)
        return share_router.list_project_invites(pid, req, c.user)

    return await _run("share", project, call)


@mcp.tool()
async def zotero(action: Literal["libraries", "collections", "search", "item", "sync", "link", "cite", "unlink"],
                 project: str = "", path: str = "", query: str = "", library_type: Literal["user", "group"] = "user",
                 library_id: str = "", item_key: str = "", collection_key: str = "", version: str = "") -> dict:
    """Use connected Zotero. item returns BibLaTeX for proposals. sync/link/cite/unlink write live. To link an existing .bib, pass its reviewed version from read."""
    def call(c: fs.Ctx, b: str):
        req = fs.fake_request(c.user)
        if action == "sync":
            return zr.project_zotero_sync(_project(c, project), zr.ZoteroSyncReq(path=path), req, c.user)
        if c.scope_project:
            raise fs.err(403, "forbidden", "Personal Zotero access requires an unscoped agent")
        if action == "libraries":
            return zr.zotero_libraries(req, c.user)
        if action == "collections":
            return zr.zotero_collections(library_type, library_id, req, c.user)
        if action == "search":
            return zr.zotero_search(req, query, library_type if library_id else "all", library_id, collection_key, 25, c.user)
        if action == "item":
            return zr.zotero_item(library_type, library_id, item_key, req, c.user)
        pid = _project(c, project, manage=action != "cite")
        if action == "cite":
            cite = zr.ZoteroCiteReq(library_type=library_type, library_id=library_id, item_key=item_key, bib_path=path)
            return zr.project_zotero_cite(pid, cite, req, c.user)
        if action == "unlink":
            return zr.project_zotero_unlink(pid, req, path, c.user)
        link = zr.ZoteroLinkCreate(path=path, library_type=library_type, library_id=library_id, collection_key=collection_key, version=version)
        return zr.project_zotero_link(pid, link, req, c.user)

    return await _run("zotero", project or "/", call)


@mcp.tool()
async def inbox(since: str = "", wait: float = 0, ack: list[str] | None = None) -> dict:
    """This agent's mentions, replies, proposal feedback and outcomes. wait holds for up to 25 seconds; ack=[ids] removes handled items; since only returns newer ones."""
    return await _run("inbox", "", lambda c, b: mcp_review.inbox(c, since, wait, ack))


# Single instance: main mounts this object and runs its lifespan inside the parent lifespan.
mcp_http_app = mcp.http_app(path="/", stateless_http=True)
