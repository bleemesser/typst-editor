"""Project files: one file tree per project, next to its documents.

Bytes live at <files>/<project_id>/<path> (docfiles.store keyed by the project id), one row per file in
project_files (quota and listings read the rows). Documents share the namespace (services/tree.py) and compile
at their path F/Title.typ, so quoted references resolve like Typst does: relative to the quoting file, "/x" from the root.
Mutations hold the named lock "files:<project_id>" and call projects.notify only after releasing it
(the checkpoint in notify takes the same lock).
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import posixpath
import re
import sqlite3
import time

from fastapi import HTTPException
from pycrdt import Doc, Text

from backend import config, db, deps, sync
from backend.constants import ENTRY, MAX_BIB_TXT, MAX_TXT, TITLE_MAX, UPLOAD_MAX
from backend.services import fonts as fonts_svc
from backend.services import projects, quota, resources, trash, tree
from backend.services.docfiles import check_depth, file_type, safe_name, safe_rename_target, store
from backend.services.locks import _named_lock
from backend.services.sidebar import notify_sidebar

log = logging.getLogger("typst.main")

Backups = dict[tuple[str, str], bytes | None]

GUEST_REFS_MAX = 2000


def version(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def lock(project_id: str):
    return _named_lock(f"files:{project_id}")


def clean(path: str, *, new: bool = True) -> str:
    p = safe_name(path, new=new)
    if any(s.lower() == ENTRY for s in p.split("/")):
        raise HTTPException(400, f"The name {ENTRY} is reserved")
    return p


def is_text(path: str) -> bool:
    return posixpath.splitext(path)[1].lower() in deps.TEXT_SUFFIX


def listing(con: sqlite3.Connection, project_id: str) -> list[dict]:
    return [dict(r) for r in con.execute(
        "SELECT path,size,version,updated_at FROM project_files WHERE project_id=? ORDER BY path", (project_id,))]


def read(project_id: str, path: str) -> bytes:
    """The file's bytes; a text file open in a live room reads as its live text (the room saves it within seconds)."""
    try:
        data = store.get(project_id, path)
    except FileNotFoundError:
        raise HTTPException(404, "File not found") from None
    key = f"{sync.FILE_ROOM}{project_id}/{path}"
    r, live = sync.rooms.get(key), sync.room_text(key)
    if r is None or live is None:
        return data
    if r.base == version(data):
        return live.encode("utf-8")
    try:  # written elsewhere since the room last saw it: read what the flusher will merge, so neither side is undone
        return sync.merge3(r.file_text, data.decode("utf-8"), live).encode("utf-8")
    except UnicodeDecodeError:
        return data


def texts(con: sqlite3.Connection, project_id: str, suffixes: tuple[str, ...] = (".typ",)) -> dict[str, str]:
    out = {}
    for (path,) in con.execute("SELECT path FROM project_files WHERE project_id=?", (project_id,)):
        if path.lower().endswith(suffixes):
            try:
                out[path] = read(project_id, path).decode("utf-8", errors="replace")
            except (OSError, HTTPException):
                continue
    return out


def doc_text(doc_id: str, stored: str) -> str:
    live = sync.room_text(doc_id)
    return stored if live is None else live


def entry(folder: str) -> str:
    """Compile path of a document in `folder`."""
    return posixpath.join(folder, ENTRY) if folder else ENTRY


def doc_refs(folder: str, text: str) -> set[str]:
    """Project paths that the quoted references of a document text in `folder` name, whether or not the files exist."""
    return {p for m in resources.REF_RE.finditer(text or "") if (p := resources.resolve(folder, m.group(1)))}


def trusted_refs(raw: str | None) -> set[str] | None:
    """Decode docs.guest_refs. None means the column was never set."""
    if raw is None:
        return None
    try:
        got = json.loads(raw)
    except ValueError:
        return set()
    return {p for p in got if isinstance(p, str)} if isinstance(got, list) else set()


def _member(con: sqlite3.Connection, project_id: str, user: str | None) -> bool:
    return bool(user) and bool(con.execute(
        "SELECT 1 FROM projects WHERE id=? AND owner=? UNION ALL SELECT 1 FROM project_members WHERE project_id=? AND username=?",
        (project_id, user, project_id, user)).fetchone())


def has_guest_writer(con: sqlite3.Connection, project_id: str, doc_id: str) -> bool:
    """True when someone outside the project can edit the document through a share."""
    return bool(con.execute(
        "SELECT 1 FROM shares s WHERE s.doc_id=? AND s.role='editor' "
        "AND s.username NOT IN (SELECT owner FROM projects WHERE id=?) "
        "AND s.username NOT IN (SELECT username FROM project_members WHERE project_id=?)",
        (doc_id, project_id, project_id)).fetchone())


def init_guest_refs(con: sqlite3.Connection, doc_id: str) -> None:
    """Seed docs.guest_refs from the stored text when it was never set. Call before a guest gets the document."""
    con.execute("UPDATE docs SET guest_refs=? WHERE id=? AND guest_refs IS NULL",
                (json.dumps(sorted(_seed(con, doc_id))), doc_id))


def _seed(con: sqlite3.Connection, doc_id: str) -> set[str]:
    d = con.execute("SELECT folder,content FROM docs WHERE id=?", (doc_id,)).fetchone()
    return doc_refs(d["folder"], d["content"]) if d else set()


def note_doc_save(con: sqlite3.Connection, doc_id: str, old_text: str, new_text: str,
                  actors: frozenset[str] | None = None) -> None:
    """Update the references guests of a document may follow, inside the transaction that saves new_text.

    A reference becomes trusted when it first appears in a save that no guest can have written: `actors` (the
    users who wrote this change) are all owners or members, or, when the writers are unknown (None), the
    document has no guest with the editor role. Text a guest writes never adds a trusted reference.
    """
    d = con.execute("SELECT project_id,folder,guest_refs FROM docs WHERE id=?", (doc_id,)).fetchone()
    if not d or not d["project_id"]:
        return
    pid, folder = d["project_id"], d["folder"]
    before = doc_refs(folder, old_text)
    trusted = trusted_refs(d["guest_refs"])
    if trusted is None:
        trusted = set(before)
    new = doc_refs(folder, new_text)
    if actors is None:
        ok = not has_guest_writer(con, pid, doc_id)
    else:
        ok = bool(actors) and all(_member(con, pid, u) for u in actors)
    got = trusted | (new - before) if ok else set(trusted)
    if len(got) > GUEST_REFS_MAX:
        got &= new
    if got != trusted or d["guest_refs"] is None:
        con.execute("UPDATE docs SET guest_refs=? WHERE id=?", (json.dumps(sorted(got)), doc_id))


def remap_guest_refs(con: sqlite3.Connection, project_id: str, moves: dict[str, str]) -> None:
    """Trusted references follow files that members move (old -> new path)."""
    for d in con.execute("SELECT id,guest_refs FROM docs WHERE project_id=? AND guest_refs IS NOT NULL", (project_id,)).fetchall():
        old = trusted_refs(d["guest_refs"]) or set()
        new = {moves.get(p, p) for p in old}
        if new != old:
            con.execute("UPDATE docs SET guest_refs=? WHERE id=?", (json.dumps(sorted(new)), d["id"]))


_VISIBLE_CACHE: dict[tuple, tuple[float, frozenset[str]]] = {}
_VISIBLE_TTL = 30.0


def visible(con: sqlite3.Connection, project_id: str, user: str) -> set[str] | None:
    """Paths `user` may read in the project. None means every file (owner or member).

    A guest of single documents sees the fonts and what the trusted references of those documents reach,
    through the project's .typ files (which only members can write). A reference is trusted only when it
    first appeared in a save no guest can have written (note_doc_save), and it counts only while the stored
    document text still quotes it. So text a guest types never widens what any guest can read.
    """
    try:
        projects.role(con, project_id, user)
        return None
    except HTTPException:
        pass
    docs = [d for d in con.execute("SELECT id,folder,content,guest_refs,updated_at FROM docs WHERE project_id=? AND trashed=0 ORDER BY id",
                                   (project_id,)) if db.role_on(con, user, d["id"])]
    if not docs:
        raise HTTPException(404, "Project not found")
    return _guest_reach(con, project_id, docs)


def doc_reach(con: sqlite3.Connection, doc_id: str) -> set[str]:
    """Paths a guest of this one document may read (the visible() rule for a single document)."""
    d = con.execute("SELECT id,project_id,folder,content,guest_refs,updated_at FROM docs WHERE id=?", (doc_id,)).fetchone()
    if not d or not d["project_id"]:
        return set()
    return _guest_reach(con, d["project_id"], [d])


def _guest_reach(con: sqlite3.Connection, project_id: str, docs: list[sqlite3.Row]) -> set[str]:
    stamp = con.execute("SELECT COUNT(*), MAX(updated_at) FROM project_files WHERE project_id=?", (project_id,)).fetchone()
    key = (project_id, tuple((d["id"], d["updated_at"], d["guest_refs"]) for d in docs), tuple(stamp))
    now = time.monotonic()
    hit = _VISIBLE_CACHE.get(key)
    if hit and now - hit[0] < _VISIBLE_TTL:
        return set(hit[1])
    paths = {r[0] for r in con.execute("SELECT path FROM project_files WHERE project_id=?", (project_id,))}
    roots: set[str] = set()
    for d in docs:
        trusted = trusted_refs(d["guest_refs"])
        quoted = doc_refs(d["folder"], d["content"])
        roots |= quoted if trusted is None else quoted & trusted
    got: set[str] = {p for p in paths if fonts_svc.is_font_path(p)}
    if roots & paths:
        got |= resources.reachable(paths, texts(con, project_id), "", "\n".join(f'"/{p}"' for p in sorted(roots)))
    if len(_VISIBLE_CACHE) > 500:
        _VISIBLE_CACHE.clear()
    _VISIBLE_CACHE[key] = (now, frozenset(got))
    return got


def _old(project_id: str, path: str) -> bytes | None:
    try:
        return store.get(project_id, path)
    except FileNotFoundError:
        return None


def max_size(path: str) -> int:
    if path.lower().endswith(".bib"):
        return MAX_BIB_TXT
    return MAX_TXT if is_text(path) else UPLOAD_MAX


def put_metadata(con: sqlite3.Connection, project_id: str, path: str, data: bytes) -> str:
    """Validate and record one file's metadata without writing bytes to disk."""
    if len(data) > max_size(path):
        raise HTTPException(413, "File too large (text 200 KB, .bib 2 MB, other files 10 MB)")
    row = con.execute("SELECT path FROM project_files WHERE project_id=? AND path=? COLLATE NOCASE", (project_id, path)).fetchone()
    if row and row[0] != path:
        raise HTTPException(409, f"Name already exists in this project: {row[0]}")
    if not row:
        if con.execute("SELECT COUNT(*) FROM project_files WHERE project_id=?", (project_id,)).fetchone()[0] >= config.load().MAX_FILES_PER_DOC:
            raise HTTPException(400, "Too many files in this project")
        if (hit := next((d for d in tree.doc_paths(con, project_id) if d.casefold() == path.casefold()
                         or d.casefold().startswith(path.casefold() + "/") or path.casefold().startswith(d.casefold() + "/")), None)):
            raise HTTPException(409, f"Name already exists in this project: {hit}")
        # A file cannot sit where a folder of other files is, nor below another file.
        if con.execute("SELECT 1 FROM project_files WHERE project_id=? AND (substr(lower(path),1,?)=lower(?)||'/' OR substr(lower(?),1,length(path)+1)=lower(path)||'/')",
                       (project_id, len(path) + 1, path, path)).fetchone():
            raise HTTPException(409, "A file and a folder cannot share a name")
    v = version(data)
    con.execute("INSERT INTO project_files(project_id,path,size,mtime,type,version,updated_at) VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(project_id,path) DO UPDATE SET size=excluded.size,mtime=excluded.mtime,version=excluded.version,updated_at=excluded.updated_at",
                (project_id, path, len(data), time.time(), file_type(path), v, db.now_iso()))
    return v


def put(con: sqlite3.Connection, project_id: str, path: str, data: bytes, backups: Backups) -> str:
    """Write one file inside the caller's transaction (no permission or quota check); backups keeps the old bytes for undo()."""
    v = put_metadata(con, project_id, path, data)
    backups.setdefault((project_id, path), _old(project_id, path))
    store.put(project_id, path, data)
    if path.lower().endswith(".bib"):
        from backend.services.zotero import abort_writes
        abort_writes(project_id=project_id, path=path)
    return v


def remove_metadata(con: sqlite3.Connection, project_id: str, path: str) -> None:
    """Remove one file's database metadata without deleting disk bytes."""
    con.execute("DELETE FROM project_files WHERE project_id=? AND path=?", (project_id, path))
    con.execute("DELETE FROM zotero_links WHERE project_id=? AND path=?", (project_id, path))
    con.execute("DELETE FROM file_rooms WHERE project_id=? AND path=?", (project_id, path))


def remove(con: sqlite3.Connection, project_id: str, path: str, backups: Backups) -> bytes:
    """Delete one file inside the caller's transaction; returns its bytes."""
    data = read(project_id, path)
    remove_metadata(con, project_id, path)
    backups.setdefault((project_id, path), _old(project_id, path))  # disk bytes: read() may serve a live room's text
    store.delete(project_id, path)
    db.after_commit(con, lambda: sync.retire_file_room(project_id, path))
    if path.lower().endswith(".bib"):
        from backend.services.zotero import abort_writes
        abort_writes(project_id=project_id, path=path)
    return data


def undo(backups: Backups) -> None:
    # New files first: one may sit in a folder where an original file has to come back.
    for (project_id, path), data in sorted(backups.items(), key=lambda b: b[1] is not None):
        try:
            if data is None:
                store.delete(project_id, path)
            else:
                store.put(project_id, path, data)
        except OSError as e:
            log.warning("project file undo %s/%s failed: %s", project_id, path, e)


def owner_of(con: sqlite3.Connection, project_id: str) -> str:
    return con.execute("SELECT owner FROM projects WHERE id=?", (project_id,)).fetchone()[0]


def _current(con: sqlite3.Connection, project_id: str, path: str, version_: str | None, force: bool) -> sqlite3.Row:
    row = con.execute("SELECT path,version FROM project_files WHERE project_id=? AND path=?", (project_id, path)).fetchone()
    if not row:
        raise HTTPException(404, "File not found")
    if not force and version_ != row["version"]:
        raise HTTPException(409, "File changed meanwhile; reload it")
    return row


def write(project_id: str, path: str, data: bytes, user: str, *, version_: str | None = None, force: bool = False) -> dict:
    """Create or overwrite a file. Overwriting needs the current version unless forced."""
    path = clean(path, new=False)
    backups: Backups = {}
    with lock(project_id):
        try:
            with db.tx() as con:
                projects.require(con, project_id, user, edit=True)
                row = con.execute("SELECT version FROM project_files WHERE project_id=? AND path=?", (project_id, path)).fetchone()
                if row and not force and version_ != row["version"]:
                    raise HTTPException(409, "File exists or changed meanwhile; reload it or choose another name")
                if not row:
                    if version_ and not force:
                        raise HTTPException(409, "File removed meanwhile; keep your draft")
                    check_depth(path)
                v = put(con, project_id, path, data, backups)
                owner = owner_of(con, project_id)
                quota.check_quota(owner, 0, con)
        except Exception:
            undo(backups)
            raise
    projects.notify(project_id)
    return {"path": path, "version": v}


def delete(project_id: str, path: str, user: str, *, version_: str | None = None, force: bool = False) -> dict:
    """Move a file to the trash of the project owner."""
    path = clean(path, new=False)
    backups: Backups = {}
    with lock(project_id):
        try:
            with db.tx() as con:
                projects.require(con, project_id, user, edit=True)
                _current(con, project_id, path, version_, force)
                owner = owner_of(con, project_id)
                trash_id = trash.archive(con, owner, "file", path, remove(con, project_id, path, backups), project_id=project_id)
        except Exception:
            undo(backups)
            raise
    projects.notify(project_id)
    for u in {user, owner}:
        notify_sidebar(u)
    return {"ok": True, "trash_id": trash_id}


def relocate_refs(text: str, old_base: str, new_base: str, moves: dict[str, str], paths: set[str]) -> str:
    """References of a text that moves from folder old_base to new_base (or stays: same base) while files move
    per `moves` (old -> new path): each keeps reaching the file it reached. Absolute stays absolute."""
    def fix(m) -> str:
        ref = m.group(1)
        hit = resources.resolve(old_base, ref)
        if hit not in paths:
            return m.group(0)
        target = moves.get(hit, hit)
        if resources.resolve(new_base, ref) == target:
            return m.group(0)
        return '"' + ("/" + target if ref.strip().startswith("/") else posixpath.relpath(target, new_base or ".")) + '"'
    return resources.REF_RE.sub(fix, text)


def rewrite(text: str, base: str, old: str, new: str) -> str:
    """Quoted references from a text in folder `base` to `old` now name `new`."""
    return relocate_refs(text, base, base, {old: new}, {old})


def all_paths(con: sqlite3.Connection, project_id: str) -> set[str]:
    """Return the paths of every project file and live document."""
    return {r[0] for r in con.execute("SELECT path FROM project_files WHERE project_id=?", (project_id,))} | set(tree.doc_paths(con, project_id))


def relocate_files(con: sqlite3.Connection, project_id: str, moves: dict[str, str], backups: Backups, fix_refs: bool = True,
                   doc_moves: dict[str, str] | None = None) -> set[str]:
    """Move files per `moves` inside the caller's transaction. With fix_refs every .typ file (moved or not) keeps
    reaching what it reached, documents moving per `doc_moves` (old -> new path) included. Returns the paths of
    files and documents before the move (the documents' rewrite needs them)."""
    paths = all_paths(con, project_id)
    every = {**moves, **(doc_moves or {})}
    typ = texts(con, project_id) if fix_refs else {}
    saved_links = {
        r["path"]: dict(r)
        for r in con.execute("SELECT * FROM zotero_links WHERE project_id=?", (project_id,))
        if r["path"] in moves
    }
    data = {old: remove(con, project_id, old, backups) for old in moves}
    for old, new in moves.items():
        if old in typ:
            data[old] = relocate_refs(typ.pop(old), posixpath.dirname(old), posixpath.dirname(new), every, paths).encode()
        put(con, project_id, new, data[old], backups)
        if old in saved_links and new.lower().endswith(".bib"):
            lnk = {**saved_links[old], "path": new}
            con.execute(f"INSERT INTO zotero_links({','.join(lnk)}) VALUES ({','.join('?' * len(lnk))})", tuple(lnk.values()))
        con.execute("UPDATE comments SET path=? WHERE path=? AND doc_id IN (SELECT id FROM docs WHERE project_id=?)", (new, old, project_id))
    for p, text in typ.items():
        if (fixed := relocate_refs(text, posixpath.dirname(p), posixpath.dirname(p), every, paths)) != text:
            put(con, project_id, p, fixed.encode(), backups)
    if fix_refs:
        remap_guest_refs(con, project_id, moves)
    return paths


async def relocate_docs(docs: list[tuple[str, str, str]], moves: dict[str, str], paths: set[str], label: str) -> int:
    """Documents (id, old folder, new folder) keep reaching the files they reached; live rooms get minimal edits."""
    changed = 0
    for doc_id, old_folder, new_folder in docs:
        def fn(text: str, old_folder: str = old_folder, new_folder: str = new_folder) -> str:
            return relocate_refs(text, old_folder, new_folder, moves, paths)
        old = await asyncio.to_thread(sync.room_text, doc_id)
        if old is None:
            con = db.connect()
            try:
                old = con.execute("SELECT content FROM docs WHERE id=?", (doc_id,)).fetchone()[0]
            finally:
                con.close()
        if fn(old) != old:
            await edit_doc_refs(doc_id, fn, label)
            changed += 1
    return changed


def quoting(con: sqlite3.Connection, project_id: str, targets: set[str]) -> dict[str, list[dict]]:
    """Map each target path to the texts quoting it: [{"in": path of the text, "ref": quoted reference}]."""
    out: dict[str, list[dict]] = {t: [] for t in targets}
    for p, text in sorted(tree.texts_all(con, project_id).items()):
        for m in resources.REF_RE.finditer(text):
            hit = resources.resolve(posixpath.dirname(p), m.group(1))
            if hit in out and hit != p and (item := {"in": p, "ref": m.group(1)}) not in out[hit]:
                out[hit].append(item)
    return out


def referrers(con: sqlite3.Connection, project_id: str, path: str) -> list[str]:
    """Texts quoting `path` as "text/path: ref"."""
    return sorted(f"{x['in']}: {x['ref']}" for x in quoting(con, project_id, {path})[path])


def _target(path: str, target: str) -> str:
    t = safe_rename_target(target, path)
    clean(t, new=False)
    return t


def ref_changes(con: sqlite3.Connection, project_id: str, moves: dict[str, str], doc_moves: dict[str, str] | None = None,
                extra: frozenset[str] = frozenset(), with_dir: bool = False) -> list[dict]:
    """What moving files (`moves`, old -> new path) and documents (`doc_moves`, id -> new path) rewrites:
    {"in": text, "old": quoted ref, "new": quoted ref afterwards} for every quoted reference that changes."""
    doc_moves = doc_moves or {}
    paths = all_paths(con, project_id) | extra
    docs = tree.live_docs(con, project_id)
    every = {**moves, **{tree.doc_path(d["folder"], d["title"]): doc_moves[d["id"]] for d in docs if d["id"] in doc_moves}}
    texts_in = [(tree.doc_path(d["folder"], d["title"]), d["folder"], posixpath.dirname(doc_moves.get(d["id"], tree.doc_path(d["folder"], d["title"]))),
                 doc_text(d["id"], d["content"])) for d in docs]
    texts_in += [(p, posixpath.dirname(p), posixpath.dirname(moves.get(p, p)), text) for p, text in sorted(texts(con, project_id).items())]
    out = []
    for name, old_base, new_base, text in texts_in:
        for m in resources.REF_RE.finditer(text):
            new = relocate_refs(m.group(0), old_base, new_base, every, paths)[1:-1]
            if new != m.group(1) and (change := {"in": name, "old": m.group(1), "new": new, **({"dir": old_base} if with_dir else {})}) not in out:
                out.append(change)
    return out


def _doc_target(target: str) -> tuple[str, str]:
    """Return (folder, title) of a document move target. A target without `.typ` names the title."""
    raw = safe_name(target)
    clean(raw if raw.lower().endswith(tree.DOC_SUFFIX) else raw + tree.DOC_SUFFIX, new=False)
    folder, title = tree.split_doc_path(raw)
    check_depth(tree.doc_path(folder, "x"))
    return folder, tree.clean_title(title)


def _doc_at(con: sqlite3.Connection, project_id: str, path: str) -> sqlite3.Row | None:
    hit = tree.resolve_entry(con, project_id, path)
    if not hit or hit[0] != "doc":
        return None
    return con.execute("SELECT id,title,folder,content FROM docs WHERE id=?", (hit[1],)).fetchone()


def move_preview(project_id: str, path: str, target: str, user: str) -> dict:
    """Return what a move of a file or document would change."""
    con = db.connect()
    try:
        projects.require(con, project_id, user, edit=True, note=False)
        d = _doc_at(con, project_id, path)
        if d:
            folder, title = _doc_target(target)
            old, new = tree.doc_path(d["folder"], d["title"]), tree.doc_path(folder, title)
            data = doc_text(d["id"], d["content"]).encode("utf-8")
            return {"path": new, "version": version(data), "doc_id": d["id"], "references": referrers(con, project_id, old),
                    "changes": ref_changes(con, project_id, {}, {d["id"]: new})}
        path, target = clean(path, new=False), _target(path, target)
        row = _current(con, project_id, path, None, True)
        return {"path": target, "version": row["version"], "references": referrers(con, project_id, path),
                "changes": ref_changes(con, project_id, {path: target})}
    finally:
        con.close()


def _move_files(project_id: str, path: str, target: str, user: str, version_: str | None, force: bool, fix_refs: bool) -> tuple[list[tuple[str, str, str]], set[str], str]:
    backups: Backups = {}
    with lock(project_id):
        try:
            with db.tx() as con:
                projects.require(con, project_id, user, edit=True)
                _current(con, project_id, path, version_, force)
                if target.lower() != path.lower() and (hit := tree.taken(con, project_id, target, file=path)):
                    raise HTTPException(409, f"Name already exists in this project: {hit}")
                paths = relocate_files(con, project_id, {path: target}, backups, fix_refs)
                docs = [(d["id"], d["folder"], d["folder"]) for d in con.execute("SELECT id,folder FROM docs WHERE project_id=? AND trashed=0", (project_id,))] if fix_refs else []
                owner = owner_of(con, project_id)
                quota.check_quota(owner, 0, con)
        except Exception:
            undo(backups)
            raise
    return docs, paths, owner


async def edit_doc_refs(doc_id: str, fn, label: str) -> None:
    from backend.services import snapshots

    try:
        old, new = await sync.edit_doc(doc_id, fn)
    except HTTPException as e:  # the rewrite is live and the flusher retries it: the committed move must not stop halfway
        log.warning("reference rewrite of %s not saved yet: %s", doc_id, e.detail)
        return
    if old != new:
        try:
            snapshots.auto_snap(doc_id, old, label=label)
        except HTTPException:
            pass


async def move(project_id: str, path: str, target: str, user: str, *, version_: str | None = None, force: bool = False,
               fix_refs: bool = True) -> dict:
    """Rename or move a file or document; with fix_refs every text quoting it (and its own relative references) follows."""
    con = db.connect()
    try:
        hit = tree.resolve_entry(con, project_id, path.strip("/"))
    finally:
        con.close()
    if hit and hit[0] == "doc":
        return await move_doc(project_id, hit[1], target, user, version_=version_, force=force, fix_refs=fix_refs)
    path, target = clean(path, new=False), _target(path, target)
    if target == path:
        return {"path": path, "updated_references": 0}
    docs, paths, owner = await asyncio.to_thread(_move_files, project_id, path, target, user, version_, force, fix_refs)
    changed = await relocate_docs(docs, {path: target}, paths, "move")
    await asyncio.to_thread(projects.notify, project_id)
    return {"path": target, "updated_references": changed}


async def move_doc(project_id: str, doc_id: str, target: str, user: str, *, version_: str | None = None, force: bool = False,
                   fix_refs: bool = True) -> dict:
    """Move or rename a document to the path `target`; references to it and its own relative references follow."""
    folder, title = _doc_target(target)
    new = tree.doc_path(folder, title)

    def run() -> tuple[list[tuple[str, str, str]], set[str], str]:
        backups: Backups = {}
        with lock(project_id):
            try:
                with db.tx() as con:
                    projects.require(con, project_id, user, edit=True)
                    d = con.execute("SELECT title,folder,content FROM docs WHERE id=? AND project_id=? AND trashed=0", (doc_id, project_id)).fetchone()
                    if not d:
                        raise HTTPException(404, "Document not found")
                    if version_ and not force and version_ != version(doc_text(doc_id, d["content"]).encode("utf-8")):
                        raise HTTPException(409, "File changed meanwhile; reload it")
                    old = tree.doc_path(d["folder"], d["title"])
                    tree.check_free(con, project_id, folder, title, doc_id=doc_id)
                    paths = relocate_files(con, project_id, {}, backups, fix_refs, {old: new}) if fix_refs else all_paths(con, project_id)
                    docs = [(i, f, folder if i == doc_id else f) for i, f in con.execute(
                        "SELECT id,folder FROM docs WHERE project_id=? AND trashed=0", (project_id,))] if fix_refs else []
                    con.execute("UPDATE docs SET folder=?,title=?,updated_at=? WHERE id=?", (folder, title, db.now_iso(), doc_id))
                    quota.check_quota(owner_of(con, project_id), 0, con)
            except Exception:
                undo(backups)
                raise
        return docs, paths, old

    docs, paths, old = await asyncio.to_thread(run)
    changed = await relocate_docs(docs, {old: new}, paths, "move") if old != new else 0
    await asyncio.to_thread(projects.notify, project_id)
    for u in await asyncio.to_thread(_doc_audience, doc_id):
        notify_sidebar(u)
    return {"path": new, "doc_id": doc_id, "updated_references": changed}


def _doc_audience(doc_id: str) -> list[str]:
    from backend.services.sidebar import doc_users
    return doc_users(doc_id)


async def doc_to_file(project_id: str, doc_id: str, user: str) -> dict:
    """A document becomes the module <folder>/<Title>.typ at the same path; the document goes to the trash."""
    def run() -> tuple[str, str]:
        backups: Backups = {}
        with lock(project_id):
            try:
                with db.tx() as con:
                    projects.require(con, project_id, user, edit=True)
                    d = con.execute("SELECT title,folder,content FROM docs WHERE id=? AND project_id=? AND trashed=0", (doc_id, project_id)).fetchone()
                    if not d:
                        raise HTTPException(404, "Document not found")
                    path = clean(tree.doc_path(d["folder"], d["title"]), new=False)
                    con.execute("UPDATE docs SET trashed=1,updated_at=? WHERE id=?", (db.now_iso(), doc_id))
                    if hit := tree.taken(con, project_id, path):
                        raise HTTPException(409, f"Name already exists in this project: {hit}")
                    put(con, project_id, path, doc_text(doc_id, d["content"]).encode(), backups)
                    owner = owner_of(con, project_id)
                    quota.check_quota(owner, 0, con)
            except Exception:
                undo(backups)
                raise
        return path, owner

    path, owner = await asyncio.to_thread(run)
    await sync.drop(doc_id)
    await asyncio.to_thread(projects.notify, project_id)
    return {"path": path, "broken": []}


async def promote(project_id: str, path: str, user: str) -> dict:
    """Make the module at `path` a document at the same path: its live state, text and comments move over.

    The file row goes away (not to the trash) and its live room closes with code 4410.
    """
    path = clean(path, new=False)
    if not path.lower().endswith(tree.DOC_SUFFIX):
        raise HTTPException(400, "Only .typ files can become documents")
    folder, title = tree.split_doc_path(path)
    if not title or len(title) > TITLE_MAX:
        raise HTTPException(400, f"Title: 1-{TITLE_MAX} chars")
    key = f"{sync.FILE_ROOM}{project_id}/{path}"

    def gate() -> None:
        con = db.connect()
        try:
            projects.require(con, project_id, user, edit=True, note=False)
        finally:
            con.close()

    await asyncio.to_thread(gate)
    if not await sync.flush_files(project_id):
        raise HTTPException(503, "Unsaved module edits could not be saved yet; try again")

    def run() -> str:
        backups: Backups = {}
        with lock(project_id):
            try:
                with db.tx() as con:
                    projects.require(con, project_id, user, edit=True)
                    row = con.execute("SELECT version FROM project_files WHERE project_id=? AND path=?", (project_id, path)).fetchone()
                    if not row:
                        raise HTTPException(404, "File not found")
                    owner = owner_of(con, project_id)
                    if con.execute("SELECT COUNT(*) FROM docs WHERE owner=?", (owner,)).fetchone()[0] >= config.load().MAX_DOCS_PER_USER:
                        raise HTTPException(400, "Too many docs")
                    live = sync.rooms.get(key)
                    yjs: bytes | None
                    if live is not None:  # the live state, not the last save: typing since the flush comes along
                        if live.base != row["version"]:
                            raise HTTPException(503, "The module changed meanwhile; try again")
                        yjs, text = sync.snapshot_of(live)  # doc_lock only: save_lock is taken before the files lock
                    else:
                        try:
                            text = read(project_id, path).decode("utf-8")
                        except UnicodeDecodeError:
                            raise HTTPException(400, "The file is not UTF-8 text") from None
                        st = con.execute("SELECT yjs,version FROM file_rooms WHERE project_id=? AND path=?", (project_id, path)).fetchone()
                        yjs = bytes(st["yjs"]) if st and st["version"] == row["version"] else None
                    remove(con, project_id, path, backups)
                    did, now = db.new_id("d_"), db.now_iso()
                    con.execute("INSERT INTO docs(id,owner,title,content,yjs,folder,project_id,created_at,updated_at,guest_refs) VALUES (?,?,?,?,?,?,?,?,?,?)",
                                (did, owner, title, text, yjs, folder, project_id, now, now, json.dumps(sorted(doc_refs(folder, text)))))
                    con.execute("UPDATE comments SET doc_id=?, path='' WHERE path=? AND doc_id IN (SELECT id FROM docs WHERE project_id=?)",
                                (did, path, project_id))
                    tree.adopt_main(con, project_id, did)
                    quota.check_quota(owner, 0, con)
            except Exception:
                undo(backups)
                raise
        return did

    did = await asyncio.to_thread(run)
    await sync.close_room(key, 4410)
    await asyncio.to_thread(projects.notify, project_id)
    return {"doc_id": did, "path": path}


def set_main(project_id: str, path: str, user: str) -> dict:
    """Make the document at `path` the main document ('' clears it). The caller promotes a module first."""
    with db.tx() as con:
        projects.require(con, project_id, user, edit=True)
        did = ""
        if path.strip("/"):
            hit = tree.resolve_entry(con, project_id, path)
            if not hit:
                raise HTTPException(404, "File not found")
            if hit[0] != "doc":
                raise HTTPException(400, "Only .typ files can be the main document")
            did = hit[1]
        con.execute("UPDATE projects SET main_doc=? WHERE id=?", (did, project_id))
        main_doc, main = tree.main_path(con, project_id)
    projects.notify(project_id)
    return {"main_doc": main_doc, "main_path": main}


FOLDER_BAD = re.compile(r'[\\:*?"<>|\x00-\x1f]')


def doc_folder(raw: str | None) -> str:
    """A document folder as stored: no empty segments, no outer spaces. ValueError for "..", "." or characters
    a file system cannot hold: the document compiles at <folder>/__doc__.typ inside the compile root."""
    parts = [s.strip() for s in (raw or "").split("/") if s.strip()]
    if any(s in (".", "..") or FOLDER_BAD.search(s) for s in parts):
        raise ValueError(f"bad folder: {raw!r}")
    return "/".join(parts)


# --- the layout before project files (migration v34, old project checkpoints) ---

def _free(path: str, taken: set[str], spelled: dict[str, str]) -> str:
    """A free spot for `path`: a file never sits where a folder is or below another file (casefolded `taken`
    holds files as "a/b.png" and folders as "a/"). A folder keeps the spelling it has; a file in its way makes it
    seg-2. A taken file name gets -2, -3, ... before its suffix."""
    *dirs, leaf = [s for s in path.split("/") if s]
    parent = ""
    for seg in dirs:
        cand, n = seg, 2
        while posixpath.join(parent, cand).casefold() in taken:
            cand, n = f"{seg}-{n}", n + 1
        here = posixpath.join(parent, cand)
        parent = spelled.setdefault(here.casefold(), here)
        taken.add(parent.casefold() + "/")
    stem, suffix = posixpath.splitext(leaf)
    out, n = posixpath.join(parent, leaf), 2
    while out.casefold() in taken or out.casefold() + "/" in taken or posixpath.basename(out).lower() == ENTRY:
        out, n = posixpath.join(parent, f"{stem}-{n}{suffix}"), n + 1
    taken.add(out.casefold())
    return out


def legacy_paths(existing: list[str], modules: list[str], docs: list[tuple[str, str, list[str]]],
                 folders: list[str] | None = None) -> tuple[dict[str, str], dict[str, dict[str, str]]]:
    """Old project modules (at their name) and attachments of each (doc id, folder F, paths) at F/path, one tree
    next to the `existing` project files. Document and empty `folders` stay folders: a file in their way yields.
    Deterministic for the same input."""
    taken: set[str] = set()
    spelled: dict[str, str] = {}
    for folder in sorted({f for f in [*(folders or []), *(d[1] for d in docs)] if f}):
        parent = ""
        for seg in folder.split("/"):
            parent = spelled.setdefault(posixpath.join(parent, seg).casefold(), posixpath.join(parent, seg))
            taken.add(parent.casefold() + "/")
    for path in existing:
        _free(path, taken, spelled)
    module_map = {n: _free(n, taken, spelled) for n in sorted(modules)}
    doc_maps = {did: {p: _free(posixpath.join(folder, p), taken, spelled) for p in sorted(paths)} for did, folder, paths in docs}
    return module_map, doc_maps


def legacy_refs(text: str, old_dir: str, new_dir: str, local: dict[str, str], modules: dict[str, str]) -> str:
    """Old compiles put the document at the root and every module and attachment at /path (attachments won).
    A reference that reached a file then and would miss its new path now becomes "/<new path>"."""
    def fix(m) -> str:
        hit = resources.resolve(old_dir, m.group(1))
        new = local.get(hit or "") or modules.get(hit or "")
        if not new or resources.resolve(new_dir, m.group(1)) == new:
            return m.group(0)
        return f'"/{new}"'
    return resources.REF_RE.sub(fix, text)


def yjs_with(yjs: bytes | None, text: str) -> bytes | None:
    """Stored CRDT state carrying `text`: only the changed spans enter it (never rebuilt from scratch)."""
    if yjs is None:
        return None
    doc: Doc = Doc()
    doc.apply_update(yjs)
    t = doc.get("typst", type=Text)
    old = str(t)
    with doc.transaction():
        sync.apply_spans(t, old, sync.text_spans(old, text))
    return doc.get_update()


def stored_text(content: str, yjs: bytes | None) -> str:
    if yjs is None:
        return content
    doc: Doc = Doc()
    doc.apply_update(yjs)
    return str(doc.get("typst", type=Text))

