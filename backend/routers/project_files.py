"""Project file routes: one file tree per project (see services/project_files.py)."""
from __future__ import annotations

import asyncio
import mimetypes
import posixpath
from typing import Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from backend import db, deps, sync
from backend.constants import MAX_TXT, UPLOAD_MAX
from backend.services import project_files, projects, tree

router = APIRouter()


class FileMove(BaseModel):
    path: str = Field(min_length=1, max_length=240)
    target: str = Field(min_length=1, max_length=240)
    version: str = ""
    fix_refs: bool = True


@router.get("/api/projects/{project_id}/files")
def list_files(project_id: str, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.limited(req, "files_list")
    con = db.connect()
    try:
        allowed = project_files.visible(con, project_id, user)
        try:
            readonly = projects.role(con, project_id, user) not in ("owner", "editor")
        except HTTPException:
            readonly = True
        files = [f for f in project_files.listing(con, project_id) if allowed is None or f["path"] in allowed]
    finally:
        con.close()
    return {"files": files, "readonly": readonly}


class PathBody(BaseModel):
    path: str = Field(default="", max_length=240)


class RefsBody(BaseModel):
    paths: list[str] = Field(default_factory=list, max_length=1000)


def _entry_at(project_id: str, path: str, user: str) -> tuple[str, str] | None:
    """Resolve a project path for `user`: ('doc', id) for a document they may see, ('file', path), or None."""
    con = db.connect()
    try:
        hit = tree.resolve_entry(con, project_id, path.strip("/"))
        if hit and hit[0] == "doc" and not db.role_on(con, user, hit[1]):
            raise HTTPException(404, "File not found")
        return hit
    finally:
        con.close()


def _doc_file(doc_id: str) -> tuple[bytes, str]:
    con = db.connect()
    try:
        d = con.execute("SELECT title,folder,content FROM docs WHERE id=?", (doc_id,)).fetchone()
    finally:
        con.close()
    return project_files.doc_text(doc_id, d["content"] or "").encode("utf-8"), tree.doc_path(d["folder"], d["title"])


@router.get("/api/projects/{project_id}/files/{path:path}")
def get_file(project_id: str, path: str, req: Request, user: str = Depends(deps.me)) -> Response:
    """Return the bytes of a file, or the live text of a document (with X-Doc-Id)."""
    deps.limited(req, "file_read")  # the preview loads every file; not the upload bucket
    extra: dict[str, str] = {}
    hit = _entry_at(project_id, path, user)
    if hit and hit[0] == "doc":
        data, path = _doc_file(hit[1])
        extra["X-Doc-Id"] = hit[1]
    else:
        path = project_files.clean(path, new=False)
        con = db.connect()
        try:
            allowed = project_files.visible(con, project_id, user)
            if allowed is not None and path not in allowed:
                raise HTTPException(404, "File not found")
        finally:
            con.close()
        data = project_files.read(project_id, path)
    name = posixpath.basename(path)
    mime = "application/octet-stream" if name.lower().endswith(".svg") else mimetypes.guess_type(name)[0] or "application/octet-stream"
    return Response(data, media_type=mime, headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(name)}",
                                                    "X-File-Version": project_files.version(data),  # the exact bytes sent: a tab saves against them
                                                    "X-Content-Type-Options": "nosniff", "Cache-Control": "no-store", **extra})


def _free_name(project_id: str, path: str) -> str:
    stem, suffix = posixpath.splitext(path)
    con = db.connect()
    try:
        tree.require_parent_free(con, project_id, path)
        for n in range(2, tree.FREE_NAME_TRIES + 2):
            if not tree.taken(con, project_id, path):
                return path
            path = f"{stem}-{n}{suffix}"
        raise HTTPException(409, "No free name left in this folder")
    finally:
        con.close()


def _require_edit(project_id: str, user: str) -> None:
    con = db.connect()
    try:
        projects.require(con, project_id, user, edit=True, note=False)
    finally:
        con.close()


def _exists(project_id: str, path: str) -> dict | None:
    con = db.connect()
    try:
        hit = tree.resolve_entry(con, project_id, path)
        if hit and hit[0] == "file" and hit[1] != path and hit[1].casefold() != path.casefold():
            hit = None
        if not hit:
            other = tree.taken(con, project_id, path)
            return {"code": "exists", "path": other} if other else None
        if hit[0] == "doc":
            d = con.execute("SELECT title,folder,content FROM docs WHERE id=?", (hit[1],)).fetchone()
            data = project_files.doc_text(hit[1], d["content"] or "").encode("utf-8")
            return {"code": "exists", "path": tree.doc_path(d["folder"], d["title"]), "version": project_files.version(data),
                    "size": len(data), "doc_id": hit[1]}
        row = con.execute("SELECT path,version,size FROM project_files WHERE project_id=? AND path=?", (project_id, hit[1])).fetchone()
        return {"code": "exists", "path": row["path"], "version": row["version"], "size": row["size"]}
    finally:
        con.close()


async def _write_doc(doc_id: str, data: bytes, user: str, version_: str | None, force: bool) -> dict:
    from backend.services.snapshots import auto_snap

    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(400, "A document holds UTF-8 text") from None
    if len(data) > MAX_TXT:
        raise HTTPException(413, "File too large (text 200 KB)")
    deps.need_edit(user, doc_id)

    def fn(old: str) -> str:
        if version_ and not force and project_files.version(old.encode("utf-8")) != version_:
            raise HTTPException(409, "File changed meanwhile; reload it")
        return text

    old, new = await sync.edit_doc(doc_id, fn, user)
    if old != new:
        try:
            auto_snap(doc_id, old, label="replace", actor=user)
        except HTTPException:
            pass
    body, path = await asyncio.to_thread(_doc_file, doc_id)
    return {"path": path, "version": project_files.version(body), "doc_id": doc_id}


@router.put("/api/projects/{project_id}/files/{path:path}")
async def put_file(project_id: str, path: str, req: Request, version: str = "", force: bool = False,
                   conflict: Literal["fail", "replace", "rename"] = "fail", user: str = Depends(deps.me)) -> dict:
    """Create or overwrite a file or a document's text.

    An existing entry needs its `version`, or conflict=replace (overwrite) or conflict=rename (store as name-2.ext).
    Without either the answer is 409 with detail {code: "exists", path, version, size, doc_id?}.
    """
    # Text tabs autosave at the document cadence; uploads share the tight files bucket.
    deps.limited(req, "save" if project_files.is_text(path) else "files")
    data = await deps.read_capped_body(req, UPLOAD_MAX)
    force = force or conflict == "replace"
    hit = await asyncio.to_thread(_entry_at, project_id, path, user)
    if hit and hit[0] == "doc" and (version or force or conflict != "rename"):
        if not version and not force:
            await asyncio.to_thread(deps.need_edit, user, hit[1])
            raise HTTPException(409, await asyncio.to_thread(_exists, project_id, path.strip("/")))
        return await _write_doc(hit[1], data, user, version or None, force)
    await asyncio.to_thread(_require_edit, project_id, user)  # before any lookup: no metadata for people who cannot write here
    if hit and hit[0] == "doc":
        path = await asyncio.to_thread(_free_name, project_id, path.strip("/"))
    elif not version and not force:
        clash = await asyncio.to_thread(_exists, project_id, project_files.clean(path, new=False))
        if clash:
            if conflict == "rename":
                path = await asyncio.to_thread(_free_name, project_id, project_files.clean(path, new=False))
            else:
                raise HTTPException(409, clash)
    return await asyncio.to_thread(project_files.write, project_id, path, data, user, version_=version or None, force=force)


@router.delete("/api/projects/{project_id}/files/{path:path}")
async def delete_file(project_id: str, path: str, req: Request, version: str = "", user: str = Depends(deps.me)) -> dict:
    """Move a file, or the document at that path, to the trash."""
    hit = await asyncio.to_thread(_entry_at, project_id, path, user)
    if hit and hit[0] == "doc":
        from backend.routers.docs import trash_doc
        return {**await trash_doc(hit[1], req, user), "doc_id": hit[1]}
    deps.limited(req, "files")
    return await asyncio.to_thread(project_files.delete, project_id, path, user, version_=version)


@router.post("/api/projects/{project_id}/files-move-preview")
def move_preview(project_id: str, b: FileMove, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.limited(req, "files_list")
    return project_files.move_preview(project_id, b.path, b.target, user)


@router.post("/api/projects/{project_id}/files-move")
async def move_file(project_id: str, b: FileMove, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.limited(req, "rename")
    return await project_files.move(project_id, b.path, b.target, user, version_=b.version, fix_refs=b.fix_refs)


@router.post("/api/projects/{project_id}/files-promote")
async def promote_file(project_id: str, b: PathBody, req: Request, user: str = Depends(deps.me)) -> dict:
    """Make a .typ module a document at the same path. Its live room closes with code 4410."""
    deps.limited(req, "move")
    return await project_files.promote(project_id, b.path, user)


@router.put("/api/projects/{project_id}/main")
async def set_main(project_id: str, b: PathBody, req: Request, user: str = Depends(deps.me)) -> dict:
    """Set the main document by path ('' clears it). A .typ module is promoted first."""
    deps.limited(req, "move")
    path = b.path.strip("/")
    hit = await asyncio.to_thread(_entry_at, project_id, path, user) if path else None
    if path and hit is None:
        raise HTTPException(404, "File not found")
    if hit and hit[0] == "file":
        await project_files.promote(project_id, hit[1], user)
    return await asyncio.to_thread(project_files.set_main, project_id, path, user)


@router.post("/api/projects/{project_id}/refs")
def file_refs(project_id: str, b: RefsBody, req: Request, user: str = Depends(deps.me)) -> dict:
    """Map each path to the texts that quote it: {refs: {path: [{in, ref}]}}. A folder path expands to the entries below it."""
    deps.limited(req, "files_list")
    con = db.connect()
    try:
        projects.require(con, project_id, user, note=False)
        every = project_files.all_paths(con, project_id)
        targets: set[str] = set()
        for raw in b.paths:
            p = raw.strip("/")
            hit = tree.resolve_entry(con, project_id, p)
            if hit:
                targets.add(p if hit[0] == "file" else next(k for k, v in tree.doc_paths(con, project_id).items() if v == hit[1]))
            else:
                targets |= {q for q in every if q.startswith(p + "/")}
        got = project_files.quoting(con, project_id, targets)
        return {"refs": {k: v for k, v in got.items() if v}}
    finally:
        con.close()
