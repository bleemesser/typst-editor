"""One namespace per project: documents (folder/Title.typ) and project files share it."""
from __future__ import annotations

import posixpath
import sqlite3
from collections.abc import Iterable

from backend import db

DOC_SUFFIX = ".typ"
FREE_NAME_TRIES = 1000


def doc_path(folder: str, title: str) -> str:
    """Return the project path of a document."""
    return posixpath.join(folder or "", (title or "") + DOC_SUFFIX)


def split_doc_path(path: str) -> tuple[str, str]:
    """Return (folder, title) for a document path, with the `.typ` suffix stripped when present."""
    folder, name = posixpath.split(path.strip("/"))
    if name.lower().endswith(DOC_SUFFIX):
        name = name[:-len(DOC_SUFFIX)]
    return folder, name


def strip_typ(title: str) -> str:
    """Drop a trailing `.typ` (any case) from a document title."""
    t = (title or "").strip()
    while t.lower().endswith(DOC_SUFFIX):
        t = t[:-len(DOC_SUFFIX)].rstrip()
    return t


def live_docs(con: sqlite3.Connection, project_id: str) -> list[sqlite3.Row]:
    """Live documents of a project ordered by path."""
    rows = con.execute("SELECT id,title,folder,content,updated_at,created_at FROM docs WHERE project_id=? AND trashed=0",
                       (project_id,)).fetchall()
    return sorted(rows, key=lambda d: doc_path(d["folder"], d["title"]).casefold())


def doc_paths(con: sqlite3.Connection, project_id: str) -> dict[str, str]:
    """Map the path of every live document to its id."""
    return {doc_path(d["folder"], d["title"]): d["id"] for d in con.execute(
        "SELECT id,title,folder FROM docs WHERE project_id=? AND trashed=0", (project_id,))}


def taken(con: sqlite3.Connection, project_id: str, path: str, *, doc_id: str = "", file: str = "") -> str | None:
    """Return the entry that blocks `path`, or None. Skip the document `doc_id` and the file `file` (the mover).

    A path is blocked by a file or document of the same name (case-insensitive), by a file or document below
    it (it is a folder), or by a file or document where one of its parent folders would be.
    """
    low = path.strip("/").casefold()
    for p in _names(con, project_id, doc_id, file):
        q = p.casefold()
        if q == low or q.startswith(low + "/") or low.startswith(q + "/"):
            return p
    for (p,) in con.execute("SELECT path FROM project_folders WHERE project_id=?", (project_id,)):
        if p.casefold() == low:
            return p
    return None


def parent_taken(con: sqlite3.Connection, project_id: str, path: str) -> str | None:
    """Return the file or document that sits where a parent folder of `path` would be, or None."""
    low = path.strip("/").casefold()
    return next((p for p in _names(con, project_id) if low.startswith(p.casefold() + "/")), None)


def require_parent_free(con: sqlite3.Connection, project_id: str, path: str) -> None:
    """Raise 409 when a parent folder of `path` is a file or document: no other name in that folder is free."""
    from fastapi import HTTPException
    hit = parent_taken(con, project_id, path)
    if hit:
        raise HTTPException(409, f"Name already exists in this project: {hit}")


def resolve_entry(con: sqlite3.Connection, project_id: str, path: str) -> tuple[str, str] | None:
    """Return ('doc', id) or ('file', path) for a project path, or None. A document matches with or without `.typ`."""
    p = path.strip("/")
    if con.execute("SELECT 1 FROM project_files WHERE project_id=? AND path=?", (project_id, p)).fetchone():
        return ("file", p)
    docs = doc_paths(con, project_id)
    want = p.casefold()
    alt = (p + DOC_SUFFIX).casefold()
    for dp, did in docs.items():
        if dp.casefold() in (want, alt):
            return ("doc", did)
    row = con.execute("SELECT path FROM project_files WHERE project_id=? AND path=? COLLATE NOCASE", (project_id, p)).fetchone()
    return ("file", row[0]) if row else None


def doc_texts(con: sqlite3.Connection, project_id: str) -> dict[str, str]:
    """Return the live text of every live document by its path."""
    from backend.services.project_files import doc_text
    return {doc_path(d["folder"], d["title"]): doc_text(d["id"], d["content"] or "") for d in con.execute(
        "SELECT id,title,folder,content FROM docs WHERE project_id=? AND trashed=0", (project_id,))}


def texts_all(con: sqlite3.Connection, project_id: str) -> dict[str, str]:
    """Return live module texts and live document texts by path."""
    from backend.services.project_files import texts
    return {**doc_texts(con, project_id), **texts(con, project_id)}


def main_path(con: sqlite3.Connection, project_id: str) -> tuple[str, str]:
    """Return (main_doc, main_path) of a project. Both are empty when there is no live main document."""
    row = con.execute("SELECT d.id,d.title,d.folder FROM projects p JOIN docs d ON d.id=p.main_doc "
                      "WHERE p.id=? AND d.project_id=p.id AND d.trashed=0", (project_id,)).fetchone()
    return (row["id"], doc_path(row["folder"], row["title"])) if row else ("", "")


def entries(con: sqlite3.Connection, project_id: str, user: str, role: str, allowed: set[str] | None,
            zotero: dict[str, dict] | None = None) -> list[dict]:
    """Return the tree entries `user` may see, sorted case-insensitively by path."""
    from backend.services import project_files
    main_doc, _ = main_path(con, project_id)
    out: list[dict] = []
    for d in live_docs(con, project_id):
        r = db.role_on(con, user, d["id"])
        if role == "guest" and not r:
            continue
        data = project_files.doc_text(d["id"], d["content"] or "").encode("utf-8")
        e = {"path": doc_path(d["folder"], d["title"]), "size": len(data), "version": project_files.version(data),
             "updated_at": d["updated_at"], "doc_id": d["id"], "role": r}
        if d["id"] == main_doc:
            e["main"] = True
        out.append(e)
    for f in project_files.listing(con, project_id):
        if allowed is None or f["path"] in allowed:
            e = {k: f[k] for k in ("path", "size", "version", "updated_at")}
            if zotero and f["path"] in zotero:
                e["zotero"] = zotero[f["path"]]
            out.append(e)
    out.sort(key=lambda e: e["path"].casefold())
    return out


def adopt_main(con: sqlite3.Connection, project_id: str, doc_id: str) -> None:
    """Make `doc_id` the main document when the project has no live one."""
    if not main_path(con, project_id)[0]:
        con.execute("UPDATE projects SET main_doc=? WHERE id=?", (doc_id, project_id))


def clean_title(raw: str) -> str:
    """Return a file-name-safe document title without `.typ`. Raise 400 when nothing is left."""
    from fastapi import HTTPException

    from backend.constants import ENTRY, TITLE_MAX
    from backend.services.resources import clean_segment
    t = strip_typ(clean_segment(strip_typ(raw)))
    if not t or len(t) > TITLE_MAX:
        raise HTTPException(400, f"Title: 1-{TITLE_MAX} chars")
    if (t + DOC_SUFFIX).lower() == ENTRY:
        raise HTTPException(400, f"The name {ENTRY} is reserved")
    return t


def check_free(con: sqlite3.Connection, project_id: str, folder: str, title: str, *, doc_id: str = "", file: str = "") -> None:
    """Raise 409 when the document path folder/title.typ is taken in the project."""
    from fastapi import HTTPException
    hit = taken(con, project_id, doc_path(folder, title), doc_id=doc_id, file=file)
    if hit:
        raise HTTPException(409, f"Name already exists in this project: {hit}")


def free_title(con: sqlite3.Connection, project_id: str, folder: str, title: str, *, doc_id: str = "") -> str:
    """Return `title`, or `title (n)` when its path is taken."""
    from fastapi import HTTPException

    from backend.constants import TITLE_MAX
    require_parent_free(con, project_id, doc_path(folder, title))
    out = title
    for n in range(2, FREE_NAME_TRIES + 2):
        if not taken(con, project_id, doc_path(folder, out), doc_id=doc_id):
            return out
        tail = f" ({n})"
        out = title[:TITLE_MAX - len(tail)] + tail
    raise HTTPException(409, "No free name left in this folder")


def place_docs(docs: list[tuple[str, str]], files: Iterable[str], folders: Iterable[str] = ()) -> list[tuple[str, str]]:
    """Give each (folder, title) a free document path in order, as migration v48 does; return (folder, title) pairs.

    Titles pass stored_title. A path taken by a file, a folder or an earlier document gets `title (n)`. A folder
    segment that is a file or an earlier document gets `segment (n)`, and every document of that folder follows.
    """
    taken_paths = [f.casefold() for f in files]
    folder_set = {f.casefold() for f in folders}
    moved: dict[str, str] = {}

    def blocked(path: str) -> bool:
        low = path.casefold()
        return low in folder_set or any(q == low or q.startswith(low + "/") or low.startswith(q + "/") for q in taken_paths)

    def free_folder(folder: str) -> str:
        if folder not in moved:
            out = ""
            for seg in folder.split("/"):
                cand, n = seg, 2
                while posixpath.join(out, cand).casefold() in taken_paths:
                    cand, n = f"{seg} ({n})", n + 1
                out = posixpath.join(out, cand)
            moved[folder] = out
        return moved[folder]

    out: list[tuple[str, str]] = []
    for folder, title in docs:
        folder = free_folder(folder) if folder else ""
        base = stem = stored_title(title)
        n = 2
        while blocked(doc_path(folder, stem)):
            stem, n = f"{base} ({n})", n + 1
        taken_paths.append(doc_path(folder, stem).casefold())
        out.append((folder, stem))
    return out


def doc_text_of(con: sqlite3.Connection, doc_id: str) -> str | None:
    """Return the live text of a live document, or None."""
    from backend.services.project_files import doc_text
    row = con.execute("SELECT content FROM docs WHERE id=? AND trashed=0", (doc_id,)).fetchone()
    return doc_text(doc_id, row[0] or "") if row else None


def stored_title(raw: str) -> str:
    """Return a document title as v48 stores it: file-name safe, no `.typ`, "Untitled" when empty."""
    from backend.services.resources import clean_segment
    return strip_typ(clean_segment(strip_typ(raw or ""))) or "Untitled"


def _names(con: sqlite3.Connection, project_id: str, doc_id: str = "", file: str = "") -> list[str]:
    names = [p for (p,) in con.execute("SELECT path FROM project_files WHERE project_id=?", (project_id,)) if p != file]
    return names + [p for p, did in doc_paths(con, project_id).items() if did != doc_id]
