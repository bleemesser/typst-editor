"""Agent review side: proposal packages, comments and the inbox.

Every write the caller may not make directly lands here as an operation; the server computes
base, content and per-change hunks itself, so the agent only says what it wants and a human
accepts single hunks, files or the whole package in the existing review mode.
"""
from __future__ import annotations

import asyncio
import base64
import difflib
import json
import time
from collections import OrderedDict

from fastapi import HTTPException

from backend import db
from backend import mcp_fs as fs
from backend.mcp_fs import (
    Ctx,
    apply_edits,
    err,
    fake_request,
    is_text,
    need_key_package,
    need_write,
    resolve,
    version,
)
from backend.mcp_view import View, rebase
from backend.services import change_packages as cp
from backend.services import project_files, projects, tree

CLIP = 300  # characters of a change shown when reading a package
INBOX_MAX = 50
WAIT_MAX = 25.0


def hunks(base: str, new: str) -> list[dict]:
    """Changes turning base into new: line diff, each old text widened until it occurs exactly once."""
    a, b = base.splitlines(True), new.splitlines(True)
    ops = [o for o in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes() if o[0] != "equal"]
    spans = []
    for _, i1, i2, j1, j2 in ops:
        lo, hi = i1, i2
        while True:
            old = "".join(a[lo:hi])
            if (old and base.count(old) == 1) or (lo == 0 and hi == len(a)):
                break
            lo, hi = max(0, lo - 1), min(len(a), hi + 1)
        spans.append([lo, hi, [(i1, i2, j1, j2)]])
    merged: list[list] = []
    for s in spans:
        if merged and s[0] < merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], s[1])
            merged[-1][2] += s[2]
        else:
            merged.append(s)
    out = []
    for lo, hi, parts in merged:
        lo = min(lo, parts[0][0])
        hi = max(hi, parts[-1][1])
        new_text, at = "", lo
        for i1, i2, j1, j2 in parts:
            new_text += "".join(a[at:i1]) + "".join(b[j1:j2])
            at = i2
        new_text += "".join(a[at:hi])
        out.append({"old_string": "".join(a[lo:hi]), "new_string": new_text})
    return out


def _stub(node: dict) -> dict:
    if "original" in node:
        return node["original"]
    if node["kind"] == "doc":
        return {"kind": "document", "doc_id": node["doc_id"], "path": ""}
    if node["kind"] == "file":
        return {"kind": "file", "path": node["name"]}
    raise err(400, "bad_path", f"{node.get('path', '')} cannot be part of a proposal")


def _b64(data: str | bytes) -> str:
    return base64.b64encode(data.encode() if isinstance(data, str) else data).decode()


def _original(con, pid: str, stub: dict, binary: bool) -> str | None:
    return cp.snapshot(con, pid, {**stub, "action": "modify", "binary": binary})


def _modify(con, pid: str, files: dict, stub: dict, new: str | bytes, binary: bool) -> None:
    k = cp.key(stub)
    cur = files.get(k)
    if cur and cur["action"] == "delete":
        raise err(409, "conflict", "This file is deleted in the same package")
    if cur and cur["action"] == "add":
        cur["content"] = _b64(new) if binary else new
        return
    base = (cur["base"] if cur else _original(con, pid, stub, binary)) or ""
    content = _b64(new) if binary else str(new)
    if content == base and not (cur and cur["action"] == "rename"):
        files.pop(k, None)
        return
    file: dict = {**stub, "action": "modify", "base": base, "content": content, "binary": binary}
    if not binary:
        file["changes"] = hunks(base, content)
    if cur:
        if cur.get("id"):
            file["id"] = cur["id"]
        if cur["action"] == "rename":
            file.update(action="rename", target=cur["target"], original_title=cur.get("original_title", ""), folder=cur.get("folder"))
    files[k] = {x: y for x, y in file.items() if y is not None}


def _working(con, pid: str, files: dict, stub: dict) -> str:
    cur = files.get(cp.key(stub))
    if cur and cur["action"] in ("add", "modify", "rename") and not cur.get("binary"):
        return cur["content"]
    return _original(con, pid, stub, False) or ""


def _working_node(ctx: Ctx, path: str, files: dict, create: bool = False) -> dict:
    node = resolve(ctx, path, create=True)
    if node["kind"] not in ("doc", "file", "new_doc", "new_file"):
        return node
    requested = "/".join(fs._segs(path)[0][1:]).casefold()
    alias = None
    for f in files.values():
        if f["action"] not in ("add", "rename"):
            continue
        if f["kind"] == "document":
            folder = f.get("folder") or ""
            target = tree.doc_path(folder, f["target"])
            bare = target[:-len(tree.DOC_SUFFIX)]
            if requested in (target.casefold(), bare.casefold()):
                proposed = {**node, "kind": "doc", "doc_id": f["doc_id"], "title": f["target"], "folder": folder,
                            "path": f"/{node['pname']}/{target}"}
                if requested == target.casefold():
                    return proposed
                alias = proposed
        else:
            target = f.get("target") or f["path"]
            if requested == target.casefold():
                return {**node, "kind": "file", "name": target, "path": f"/{node['pname']}/{target}",
                        "original": {"kind": "file", "path": f["path"]}}
    if alias and node["kind"] in ("new_doc", "new_file"):
        return alias
    if node["kind"] in ("new_doc", "new_file") and not create:
        raise err(404, "not_found", "Not in the proposal", path=path)
    if node["kind"] in ("doc", "file"):
        cur = files.get(cp.key(_stub(node)))
        if cur and cur["action"] in ("delete", "rename"):
            if alias:
                return alias
            if create and node["kind"] == "doc" and cur["action"] == "delete":
                return {**node, "kind": "new_doc"}
            raise err(404, "not_found", "Deleted or moved in this proposal", path=path)
    return node


def _move_op(con, ctx: Ctx, pid: str, op: dict, files: OrderedDict, node: dict) -> None:
    dest = fs._dest(ctx, node, op["to"])
    if dest.get("project_id") != pid or dest.get("fenced"):
        raise err(403, "forbidden", "Move outside the project or key scope")
    stub = _stub(node)
    if dest["kind"] == "doc" and files.get(cp.key(_stub(dest)), {}).get("action") == "delete":
        files.move_to_end(cp.key(_stub(dest)), last=False)
        dest = {**dest, "kind": "new_doc"}
    if dest["kind"] in ("new_doc", "new_file"):
        existing = _working_node(ctx, dest["path"], files, True)
        if existing["kind"] == dest["kind"].removeprefix("new_"):
            raise err(409, "conflict", "The proposed destination already exists")
    fs._need_typ(node, dest)
    undo = (dest["kind"] == node["kind"] and _stub(dest) == stub and files.get(cp.key(stub), {}).get("action") == "rename")
    if not undo:
        fs._check_move(node, dest)
    if op.get("fix_refs", True):
        view = View(ctx, node["path"])
        docs = {n["doc_id"]: p for p, n in view.nodes.items() if n["kind"] == "doc"}
        for f in files.values():
            view.overlay(con, docs, f)
        paths = set(view.nodes)
        if node["kind"] == "file":
            moves = {node["name"]: dest["name"]}
        else:
            moves = {tree.doc_path(node["folder"], node["title"]): tree.doc_path(dest["folder"], dest["title"])}
        for p, n in view.nodes.items():
            if n["kind"] == "file" and not p.endswith(".typ"):
                continue
            moving = n["path"] == node["path"]
            folder = fs._home(dest) if moving else n["folder"]
            text = fs.text_of(ctx, n)
            changed = project_files.relocate_refs(text, n["folder"], folder or "", moves, paths)
            if changed != text:
                if not fs._inside(ctx, n["folder"]):
                    raise err(403, "forbidden", "Move would edit references outside the key scope")
                _modify(con, pid, files, _stub(_working_node(ctx, n["path"], files)), changed, False)
    if undo:
        original = files[cp.key(stub)]
        if cp.snapshot(con, pid, original) != original["base"]:
            raise err(409, "conflict", "Original changed during the proposed move")
        if original["base"] == original["content"]:
            files.pop(cp.key(stub))
        else:
            original["action"] = "modify"
            for field in ("target", "folder", "original_title"):
                original.pop(field, None)
            if not original.get("binary"):
                original["changes"] = hunks(original["base"], original["content"])
        return
    cur = files.get(cp.key(stub))
    binary = node["kind"] == "file" and not is_text(node["name"])
    if cur is None:
        base = _original(con, pid, stub, binary)
        cur = {**stub, "base": base, "content": base, "binary": binary}
    if cur.get("action") != "add":
        cur["action"] = "rename"
    if node["kind"] == "doc":
        cur.update(target=dest["title"], folder=dest["folder"])
        if cur["action"] == "rename":
            cur["original_title"] = cur.get("original_title") or node["title"]
    elif cur["action"] == "add":
        files.pop(cp.key(stub))
        cur["path"] = dest["name"]
    else:
        cur["target"] = dest["name"]
    files[cp.key(cur)] = cur


def _apply_op(con, ctx: Ctx, pid: str, op: dict, files: OrderedDict) -> None:
    kind = op["op"]
    node = op.get("node") or _working_node(ctx, op["path"], files, create=kind == "write")
    if node.get("project_id") != pid:
        raise err(400, "bad_path", f"{op['path']} is not in this project", hint="every op path starts with the project path")
    if node.get("fenced"):
        need_write(node)
    if kind == "write":
        fs.check_restore_target(node, op.get("restore_kind", ""))
        _write_op(con, pid, op, node, files)
    elif kind == "edit":
        stub = _stub(node)
        current = _working(con, pid, files, stub)
        if op.get("base_version") and op["base_version"] != version(current):
            raise err(409, "stale_version", "Read the proposal again", version=version(current))
        new, _ = apply_edits(current, op["edits"])
        _modify(con, pid, files, stub, new, False)
    elif kind == "delete":
        stub = _stub(node)
        cur = files.get(cp.key(stub))
        if cur and cur["action"] == "add":
            files.pop(cp.key(stub))
            return
        binary = node["kind"] == "file" and not is_text(node["name"])
        base = cur["base"] if cur and cur.get("base") is not None else _original(con, pid, stub, binary)
        files[cp.key(stub)] = {**stub, "action": "delete", "base": base, **({"binary": True} if binary else {})}
    elif kind == "move":
        _move_op(con, ctx, pid, op, files, node)
    else:
        raise err(400, "bad_request", f"Unknown operation {kind!r}", hint="write, edit, move or delete")


def _write_op(con, pid: str, op: dict, node: dict, files: dict) -> None:
    data = op["data"] or b""
    kind = node["kind"]
    if op.get("base_version") and kind in ("new_doc", "new_file"):
        raise err(409, "stale_version", "The entry no longer exists", hint="Read the proposal again")
    binary = kind in ("file", "new_file") and not is_text(node["name"])
    if not binary:
        try:
            data.decode()
        except UnicodeDecodeError:
            raise err(400, "bad_request", "Text files must be UTF-8") from None
    if kind == "new_doc":
        did = db.new_id("d_")
        files[("document", did, "")] = {"kind": "document", "doc_id": did, "path": "", "action": "add", "target": node["title"],
                                        "folder": node["folder"], "content": data.decode()}
        return
    if kind == "new_file":
        stub = {"kind": "file", "path": node["name"]}
        content = _b64(data) if binary else data.decode()
        files[cp.key(stub)] = {**stub, "action": "add", "content": content, **({"binary": True} if binary else {})}
        return
    stub = _stub(node)
    if op.get("base_version"):
        pending = files.get(cp.key(stub))
        current = pending["content"] if pending else _original(con, pid, stub, binary)
        actual = version(base64.b64decode(current) if binary else current) if current is not None else ""
        if op["base_version"] != actual:
            raise err(409, "stale_version", "The content changed since you read it", version=actual, hint="read it again")
    _modify(con, pid, files, stub, data if binary else data.decode(), binary)


def propose(ctx: Ctx, project_id: str, ops: list[dict], title: str = "", package: str = "", base_revision: int = 0,
            from_package: str = "") -> dict:
    """Turn tool operations into one proposal package (new, updated, or forked from_package)."""
    con = db.connect()
    try:
        try:
            role = projects.require(con, project_id, ctx.user)
        except HTTPException:
            raise err(403, "forbidden", "Only project members can propose; ask the owner to add you") from None
        if package and (ctx.scope_folder or ctx.mode != "direct" or ctx.cap not in ("editor", "manager") or role == "reviewer"):
            need_key_package(ctx, project_id, package)
        if from_package and (package or ctx.scope_folder):
            raise err(400, "bad_request", "Fork a proposal with a project-wide key and no destination package")
        prev = cp.get(con, project_id, package or from_package) if package or from_package else None
        if prev and (not prev["open"] or (base_revision and base_revision != prev["revision"])):
            raise err(409, "stale_revision", "Reopen the current proposal", revision=prev["revision"])
        if from_package and prev:
            title = title or "Alternative: " + prev["title"]
            for f in prev["files"]:
                if f["kind"] == "document" and f["action"] == "add":
                    f["doc_id"] = db.new_id("d_")
        files: OrderedDict = OrderedDict((cp.key(f), f) for f in (prev["files"] if prev else []))
        for f in files.values():
            if f["kind"] == "document" and f["action"] == "rename" and f.get("folder") is None:
                row = con.execute("SELECT folder FROM docs WHERE id=? AND project_id=?", (f["doc_id"], project_id)).fetchone()
                if not row:
                    raise err(409, "conflict", "Original document gone")
                f["folder"] = row["folder"]
            if f["action"] == "modify" and not f.get("binary"):
                current = cp.snapshot(con, project_id, f)
                if current != f["base"]:
                    f["content"] = rebase(f, current)
                    f["base"] = current
        for op in ops:
            _apply_op(con, ctx, project_id, op, files)
    finally:
        con.close()
    if not files and not prev:
        raise err(400, "bad_request", "Nothing to propose: the change equals the current text")
    title = (title or (prev["title"] if prev else "") or (f"{len(ops)} changes by {ctx.author}" if ctx.author and len(ops) > 1 else
                                                          f"Changes by {ctx.author or 'agent'}"))[:100]
    saved = cp.save(ctx.user, project_id, title, list(files.values()), package, prev["revision"] if prev else 0, ctx.author, rebased=True)
    return {"proposal": saved["id"], "revision": saved["revision"], "title": saved["title"], "files": len(saved["files"]),
            "changes": sum(max(len(f.get("changes", [])), 1) for f in saved["files"]),
            "next": "Read, render and refine the proposed state with package=" + saved["id"]}


# --- reading ----------------------------------------------------------------------------------

def _doc_paths(con, project_id: str) -> dict[str, str]:
    return {r["id"]: tree.doc_path(r["folder"], r["title"])
            for r in con.execute("SELECT id,title,folder FROM docs WHERE project_id=?", (project_id,))}


def read_proposal(ctx: Ctx, node: dict):
    from backend.routers.change_packages import read_package

    pkg = read_package(node["project_id"], node["id"], ctx.user)
    con = db.connect()
    try:
        docs = _doc_paths(con, node["project_id"])
    finally:
        con.close()
    files = []
    for f in pkg["files"]:
        name = f["path"] or f.get("target", "")
        entry = {"id": f["id"], "action": f["action"], "kind": f["kind"],
                 "path": f"/{node['pname']}/" + (docs.get(f.get("doc_id", ""), "") if f["kind"] == "document" else f["path"])}
        if f["kind"] == "document" and f["action"] in ("add", "rename"):
            entry["path"] = f"/{node['pname']}/" + tree.doc_path(f.get("folder") or "", f["target"])
        if f["action"] == "rename" and f["kind"] != "document":
            entry["to"] = f"/{node['pname']}/{f['target']}"
        if f.get("changes"):
            entry["changes"] = [{"id": c["id"], "old": c["old_string"][:CLIP], "new": c["new_string"][:CLIP]} for c in f["changes"]]
        if name and f["action"] == "add" and f["kind"] != "document":
            entry["size"] = len(f.get("content") or "")
        files.append(entry)
    return {"path": node["path"], "title": pkg["title"], "by": pkg["author_name"] or pkg["author"], "owner": pkg["author"],
            "agent": pkg["author_name"], "revision": pkg["revision"], "open": pkg["open"], "comment_changes": pkg["comment_changes"],
            "accepted_changes": pkg["accepted"], "files": files}, None


def list_proposals(ctx: Ctx, node: dict) -> dict:
    from backend.routers.change_packages import list_packages

    rows = list_packages(node["project_id"], ctx.user)["packages"]
    return {"path": node["path"], "entries": [
        {"path": f"{node['path']}/{r['id']}", "kind": "proposal", "id": r["id"], "owner": r["author"], "agent": r["author_name"],
         "title": r["title"], "by": r["author_name"] or r["author"], "files": r["file_count"], "changes": r["change_count"],
         "revision": r["revision"], "updated_at": r["updated_at"]} for r in rows]}


# --- comments ---------------------------------------------------------------------------------

def comment(ctx: Ctx, path: str, text: str = "", quote: str = "", line: int = 0, reply_to: str = "",
            id: str = "", resolved: bool | None = None, delete: bool = False, package: str = "", revision: int = 0) -> dict:
    from backend.routers import comments as rc
    from backend.schemas import CommentNew, ResolveSet

    node = View(ctx, path, package).resolve(path) if package else resolve(ctx, path)
    if node["kind"] != "doc":
        raise err(400, "bad_path", "Comments live on documents")
    req = fake_request(ctx.user)
    if delete or resolved is not None:
        if not id:
            raise err(400, "bad_request", "id of the comment is required (read the document to see them)")
        con = db.connect()
        try:
            live = con.execute("SELECT username,author,created_at FROM comments WHERE id=? AND doc_id=? AND package_id=?",
                               (id, node["doc_id"], package)).fetchone()
        finally:
            con.close()
        if not live:
            raise err(404, "not_found", "That comment is gone")
        if delete:
            if live["username"] != ctx.user or live["author"] != ctx.author or live["created_at"] < ctx.key_created:
                raise err(403, "forbidden", "Only your own comments can be deleted")
            return rc.delete_comment(node["doc_id"], id, req, ctx.user)
        return rc.resolve_comment(node["doc_id"], id, ResolveSet(resolved=bool(resolved)), req, ctx.user)
    if not text.strip() or len(text) > 2000:
        raise err(400, "bad_request", "Comment text: 1-2000 characters")
    if id:
        raise err(400, "bad_request", "id is for resolved=true/false or delete=true; reply with reply_to=<thread id>")
    anchor = line
    doc = fs.text_of(ctx, node)
    if quote:
        if quote not in doc:
            raise err(400, "bad_request", "quote is not in the document", hint="copy it from read, or use line")
        anchor = doc[:doc.find(quote)].count("\n") + 1 if not line else line
    if line > len(doc.split("\n")):
        raise err(400, "bad_request", f"line {line} is past the end ({len(doc.splitlines())} lines)")
    req.state.agent = ctx.author
    req.state.review_revision = revision
    body = CommentNew(text=text, quote=quote[:500], anchor=max(1, anchor), parent_id=reply_to or None, package_id=package)
    return {**rc.add_comment(node["doc_id"], body, req, ctx.user), "line": body.anchor}


# --- inbox ------------------------------------------------------------------------------------

def _unread(ctx: Ctx, since: str) -> list[dict]:
    con = db.connect()
    try:
        names = {p["id"]: p["name"] for p in fs.visible_projects(con, ctx)}
        rows = con.execute("SELECT n.*,d.folder,d.title FROM agent_inbox n LEFT JOIN docs d ON d.id=n.doc_id "
                           "AND d.project_id=n.project_id AND d.trashed=0 WHERE n.key_id=? AND n.created_at>? ORDER BY n.created_at",
                           (ctx.key_id, since))
        packages: dict[str, list[dict]] = {}
        out = []
        for r in rows:
            pid = r["project_id"]
            if pid not in names or (r["doc_id"] and (not r["title"] or not db.role_on(con, ctx.user, r["doc_id"]))):
                continue
            if r["package_id"] and fs._project_role(con, ctx, pid) == "guest":
                continue
            folder, title = r["folder"], r["title"]
            if r["doc_id"] and r["package_id"]:
                if r["package_id"] not in packages:
                    found = con.execute("SELECT files FROM suggestion_packages WHERE id=? AND project_id=?", (r["package_id"], pid)).fetchone()
                    packages[r["package_id"]] = json.loads(found[0]) if found else []
                for f in packages[r["package_id"]]:
                    if f.get("doc_id") == r["doc_id"] and f["action"] == "rename":
                        title = f["target"]
                        if f.get("folder") is not None:
                            folder = f["folder"]
                        break
            rel = tree.doc_path(folder or "", title) if title else ".proposals"
            path = f"/{names[pid]}/{rel}"
            out.append({"id": r["id"], "type": r["type"], "text": r["text"], "path": path, "ref": r["ref"],
                        "package": r["package_id"], "by": r["actor"], "at": r["created_at"]})
            if len(out) == INBOX_MAX:
                break
        return out
    finally:
        con.close()


def _ack(ctx: Ctx, ids: list[str]) -> None:
    with db.tx() as con:
        con.executemany("DELETE FROM agent_inbox WHERE key_id=? AND id=?", [(ctx.key_id, nid) for nid in ids])


async def inbox(ctx: Ctx, since: str = "", wait: float = 0, ack: list[str] | None = None) -> dict:
    if ack:
        await asyncio.to_thread(_ack, ctx, ack)
    end = time.monotonic() + min(max(wait, 0), WAIT_MAX)
    while True:
        items = await asyncio.to_thread(_unread, ctx, since)
        if items or time.monotonic() >= end:
            return {"items": items, "since": items[-1]["at"] if items else since}
        await asyncio.sleep(0.5)
