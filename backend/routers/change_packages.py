"""Project proposal packages."""

from __future__ import annotations

import asyncio
import logging
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, ValidationError

from backend import db, deps, sync
from backend.constants import MAX_REQUEST_BYTES
from backend.services import change_packages as packages
from backend.services import projects

log = logging.getLogger("typst.main")

router = APIRouter()


class Change(BaseModel):
    id: str = ""
    old_string: str = Field(max_length=200000)
    new_string: str = Field(max_length=200000)
    at: int | None = Field(default=None, ge=0)  # offset of old_string in the file base


class ProposalFile(BaseModel):
    id: str = ""
    kind: Literal["document", "file"]  # file = project file at `path`, never with doc_id
    doc_id: str = Field(default="", max_length=100)
    path: str = Field(default="", max_length=240)
    action: Literal["modify", "add", "delete", "rename"]
    target: str = Field(default="", max_length=240)
    original_title: str = Field(default="", max_length=100)
    folder: str | None = Field(default=None, max_length=240)
    base: str | None = Field(default=None, max_length=14000000)
    content: str | None = Field(default=None, max_length=14000000)
    initial_content: str | None = Field(default=None, max_length=14000000)
    binary: bool = False
    changes: list[Change] = Field(default_factory=list, max_length=500)


class DraftComment(BaseModel):
    client_id: str = Field(default="", max_length=100)
    doc_id: str = Field(max_length=100)
    anchor: int = Field(ge=1, le=10000000)
    text: str = Field(default="", max_length=2000)
    quote: str = Field(default="", max_length=500)
    anchor_quote: str = Field(default="", max_length=500)
    parent_id: str | None = Field(default=None, max_length=100)
    replaces_id: str | None = Field(default=None, max_length=100)
    deleted: bool = False
    resolved: bool | None = None
    base: str | None = Field(default=None, max_length=2000)  # live text when the change was drafted


class PackageSave(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    files: list[ProposalFile] = Field(max_length=100)
    revision: int = 0
    comments: list[DraftComment] = Field(default_factory=list, max_length=100)


class Cell(BaseModel):
    row: int = Field(ge=0)
    column: int = Field(ge=0)


class Selection(BaseModel):
    revision: int
    file_id: str = ""
    change_id: str = ""
    cell: Cell | None = None
    field_edit: Change | None = None
    include_dependencies: bool = False


@router.get("/api/projects/{project_id}/proposals")
def list_packages(project_id: str, user: str = Depends(deps.me), include_closed: bool = False) -> dict:
    with db.tx() as con:
        projects.require(con, project_id, user)
        rows = con.execute(
            f"""SELECT id,title,author,author_name,revision,accepted,created_at,updated_at,
               json_array_length(files) AS file_count, {packages.COMMENT_CHANGES_SQL} AS comment_changes, {packages.OPEN_SQL} AS open,
               (SELECT COALESCE(SUM(MAX(COALESCE(json_array_length(value,'$.changes'),0),1)),0)
                FROM json_each(files)) AS change_count
               FROM suggestion_packages s WHERE project_id=? AND ({packages.OPEN_SQL}
                 OR (? AND EXISTS(SELECT 1 FROM comments WHERE package_id=s.id)))
               ORDER BY open DESC, updated_at DESC""",
            (project_id, include_closed),
        ).fetchall()
        return {"packages": [{**dict(row), "open": bool(row["open"])} for row in rows]}


@router.get("/api/proposals/pending")
def pending_packages(user: str = Depends(deps.me)) -> dict:
    """Open proposals per project the user owns or is a member of."""
    with db.tx() as con:
        rows = con.execute(
            f"""SELECT s.project_id, COUNT(*) AS n FROM suggestion_packages s JOIN projects p ON p.id=s.project_id
               LEFT JOIN project_members m ON m.project_id=p.id AND m.username=?
               WHERE p.archived=0 AND (p.owner=? OR m.username IS NOT NULL) AND {packages.OPEN_SQL}
               GROUP BY s.project_id""", (user, user)).fetchall()
    return {"projects": {r["project_id"]: r["n"] for r in rows}}


@router.get("/api/projects/{project_id}/proposals/{package_id}")
def read_package(project_id: str, package_id: str, user: str = Depends(deps.me)) -> dict:
    with db.tx() as con:
        projects.require(con, project_id, user)
        return packages.get(con, project_id, package_id)


async def _package_body(req: Request) -> PackageSave:
    # Manual parse here: the size-capped reader must see the body before any
    # framework buffering, and Invalid-body keeps the clean 400 shape.
    raw = await deps.read_capped_body(req, MAX_REQUEST_BYTES)
    try:
        return PackageSave.model_validate_json(raw)
    except ValidationError:
        raise HTTPException(400, "Invalid request") from None


@router.post("/api/projects/{project_id}/proposals")
async def create_package(project_id: str, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.limited(req, "comments")
    body = await _package_body(req)
    if not body.files and not body.comments:
        raise HTTPException(400, "An empty package cannot be submitted")
    return await asyncio.to_thread(
        packages.save, user, project_id, body.title,
        [f.model_dump(exclude_defaults=True) for f in body.files],
        comments=[comment.model_dump() for comment in body.comments])


@router.patch("/api/projects/{project_id}/proposals/{package_id}")
async def correct_package(
    project_id: str, package_id: str, req: Request, user: str = Depends(deps.me)
) -> dict:
    deps.limited(req, "comments")
    body = await _package_body(req)
    return await asyncio.to_thread(
        packages.save,
        user,
        project_id,
        body.title,
        [f.model_dump(exclude_defaults=True) for f in body.files],
        package_id,
        body.revision,
    )


@router.post("/api/projects/{project_id}/proposals/{package_id}/accept")
async def accept_package(
    project_id: str, package_id: str, body: Selection, req: Request, user: str = Depends(deps.me)
) -> dict:
    deps.limited(req, "comments")
    if (body.change_id or body.cell or body.field_edit) and not body.file_id:
        raise HTTPException(400, "Select the file containing the change")
    if sum(bool(s) for s in (body.change_id, body.cell, body.field_edit)) > 1:
        raise HTTPException(400, "Select either a text change or a cell")
    result, updates, deleted_documents = await asyncio.to_thread(
        packages.accept, user, project_id, package_id, body.revision, body.file_id, body.change_id,
        body.cell.model_dump() if body.cell else None, body.field_edit.model_dump() if body.field_edit else None,
        body.include_dependencies, reviewer_name=getattr(req.state, "agent", "")
    )
    try:
        for room, update, _ in updates:
            await sync.bcast(room.conns, None, sync.update_msg(update))
    except Exception as e:  # committed already: a 500 here would make clients retry into 409
        log.warning("proposal accept bcast: %s", e)
    for document in deleted_documents:
        try:
            await sync.drop(document)
        except Exception as e:
            log.warning("proposal accept disconnect %s: %s", document, e)
    return result


@router.delete("/api/projects/{project_id}/proposals/{package_id}")
def delete_package(project_id: str, package_id: str, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.limited(req, "delete")
    with db.tx() as con:
        role = projects.require(con, project_id, user)
        proposal = packages.get(con, project_id, package_id)
        if proposal["author"] != user and role != "owner":
            raise HTTPException(403, "Only the author or owner may delete the package")
        con.execute("DELETE FROM comments WHERE package_id=?", (package_id,))
        con.execute("DELETE FROM suggestion_packages WHERE id=?", (package_id,))
    projects.notify(project_id)
    from backend.services import notifications
    notifications.notify_reviewed(project_id, user, proposal["author"], package_id, proposal["title"], "discarded",
                                  proposal["author_name"], proposal["created_at"])
    return {"ok": True}
