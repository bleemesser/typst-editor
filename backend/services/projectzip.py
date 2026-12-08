"""Source ZIP import: validate first, then publish documents and project files at their ZIP paths."""
from __future__ import annotations

import io
import json
import posixpath
import sqlite3
import stat
import zipfile
from pathlib import PurePosixPath

from fastapi import HTTPException

from backend import config, db, deps
from backend.constants import EXPORT_MAX, MAX_TXT, TITLE_MAX, UPLOAD_MAX
from backend.services import project_files, projects, quota, resources, tree
from backend.services.docfiles import safe_name
from backend.services.sidebar import notify_sidebar


def _entries(archive: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    entries = [e for e in archive.infolist() if not e.is_dir()]
    if len(entries) > config.load().MAX_FILES_PER_DOC + 1:
        raise HTTPException(400, "Too many files in ZIP")
    if sum(e.file_size for e in entries) > EXPORT_MAX:
        raise HTTPException(413, "Uncompressed ZIP too large (max 100 MB)")
    return entries


def _is_git(name: str) -> bool:
    return name.startswith(".git/")


def _typ_texts(archive: zipfile.ZipFile) -> dict[str, str]:
    out = {}
    for e in _entries(archive):
        if e.filename.lower().endswith(".typ") and e.file_size <= MAX_TXT and not _is_git(e.filename):
            with archive.open(e) as stream:
                out[e.filename] = stream.read(MAX_TXT + 1).decode("utf-8", errors="replace")
    return out


def zip_preview(data: bytes) -> dict:
    """What the import dialog offers: every .typ file (the ones nobody includes ticked, the others with their
    first includer) and the names of all other files, which become project files."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            texts = _typ_texts(archive)
            others = sorted(e.filename for e in _entries(archive) if e.filename not in texts and not _is_git(e.filename))
            git = {e.filename[5:]: archive.read(e) for e in _entries(archive) if e.filename in (".git/config", ".git/HEAD") and e.file_size <= 65536}
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError, EOFError) as e:
        raise HTTPException(400, "Invalid or unsupported ZIP") from e
    included_by: dict[str, str] = {}
    for name, text in sorted(texts.items()):
        for m in resources.REF_RE.finditer(text):
            target = resources.resolve(posixpath.dirname(name), m.group(1))
            if target in texts and target != name:
                included_by.setdefault(target, name)
    from backend.services.project_git import remote_of

    out = {"entries": sorted(texts), "suggested": sorted(n for n in texts if n not in included_by),
           "included_by": included_by, "others": others}
    if git:  # a project ZIP with its .git: a new project takes over history, remote and branch
        remote, branch = remote_of(git)
        out["git"] = {"history": True, "remote": remote, "branch": branch if remote else ""}
    return out


def listed(raw: str) -> list[str]:
    """The `documents` form field: a JSON list of ZIP entry paths (may be empty)."""
    try:
        value = json.loads(raw or "[]")
    except ValueError:
        value = None
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise HTTPException(400, "documents must be a JSON list of ZIP paths")
    return value


def zip_folders(data: bytes) -> list[str]:
    """Return the directory entries of a ZIP as clean folder paths (no .git, no unsafe names)."""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = [e.filename.strip("/") for e in archive.infolist() if e.is_dir()]
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError, EOFError):
        return []
    out = []
    for n in names:
        if n and not _is_git(n + "/") and ".." not in PurePosixPath(n).parts and "\\" not in n:
            try:
                if safe_name(n) == n:
                    out.append(n)
            except HTTPException:
                continue
    return sorted(set(out))


def pick_main(docs: list[tuple[str, str, str]], files: dict[str, str], base: str, project_title: str) -> int:
    """Return the index of the main document among (folder, title, text): main.typ at the base folder, then a
    base-folder document named like the project, then the one that reaches the most files, then the first by path."""
    if not docs:
        return -1
    root = [i for i, (f, _, _) in enumerate(docs) if f == base]
    for i in root:
        if docs[i][1].casefold() == "main":
            return i
    for i in root:
        if docs[i][1].casefold() == project_title.casefold():
            return i
    paths = set(files) | {tree.doc_path(f, t) for f, t, _ in docs}
    texts = {**{p: t for p, t in files.items() if p.lower().endswith(".typ")}, **{tree.doc_path(f, t): x for f, t, x in docs}}
    reach = [len(resources.reachable(paths, texts, f, x)) for f, _, x in docs]
    order = sorted(range(len(docs)), key=lambda i: (-reach[i], tree.doc_path(docs[i][0], docs[i][1]).casefold()))
    return order[0]


def read_project_zip(data: bytes, git: dict[str, bytes] | None = None) -> list[tuple[str, bytes]]:
    """Every file of the ZIP at its path, validated (paths, count, sizes, UTF-8 texts). A top-level .git/ never
    becomes project files: its entries go to `git` (path below .git/ -> bytes) when given, else they are dropped."""
    if len(data) > UPLOAD_MAX:
        raise HTTPException(413, "ZIP too large (max 10 MB)")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            files, seen = [], set()
            actual_total = 0
            for item in _entries(archive):
                name = item.filename
                if name.startswith("/") or "\\" in name or ".." in PurePosixPath(name).parts or stat.S_ISLNK(item.external_attr >> 16):
                    raise HTTPException(400, "Unsafe ZIP path")
                if _is_git(name):
                    with archive.open(item) as stream:
                        content = stream.read(UPLOAD_MAX + 1)
                    actual_total += len(content)
                    if len(content) > UPLOAD_MAX or actual_total > EXPORT_MAX:
                        raise HTTPException(413, "Uncompressed ZIP data too large")
                    if git is not None:
                        git[name[5:]] = content
                    continue
                if not name or safe_name(name) != name or name.casefold() in seen:
                    raise HTTPException(400, "Invalid or duplicate ZIP path")
                seen.add(name.casefold())
                text = PurePosixPath(name).suffix.lower() in deps.TEXT_SUFFIX
                limit = project_files.max_size(name) if text else UPLOAD_MAX
                if item.file_size > limit:
                    raise HTTPException(413, "File in ZIP too large")
                with archive.open(item) as stream:
                    content = stream.read(limit + 1)
                actual_total += len(content)
                if len(content) > limit or actual_total > EXPORT_MAX:
                    raise HTTPException(413, "Uncompressed ZIP data too large")
                if text:
                    try:
                        content = content.decode("utf-8-sig").encode("utf-8")
                    except UnicodeDecodeError as e:
                        raise HTTPException(400, "Text files in ZIP must be UTF-8") from e
                files.append((name, content))
            return files
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, OSError, EOFError) as e:
        raise HTTPException(400, "Invalid or unsupported ZIP") from e


def import_project_zip(user: str, data: bytes, documents: list[str], *, folder: str = "", project_id: str | None = None, name: str = "") -> dict:
    """Every ZIP entry keeps its path (below `folder` inside an existing project). Listed .typ entries become
    documents titled by their stem in their ZIP folder, the rest project files. Without project_id a new
    project named `name` (the ZIP file name without .zip) is created."""
    from backend.routers.project_folders import folder_path

    folder = folder_path(folder) if folder.strip("/") else ""
    git: dict[str, bytes] = {}
    files = read_project_zip(data, git)
    names = {n for n, _ in files}
    if any(d not in names or not d.lower().endswith(".typ") for d in documents):
        raise HTTPException(400, "A chosen document is not a .typ file of the ZIP")
    docs = [(posixpath.join(folder, posixpath.dirname(n)).strip("/"), tree.clean_title(PurePosixPath(n).stem), content.decode("utf-8"))
            for n, content in files if n in documents]
    dirs = [posixpath.join(folder, d) for d in zip_folders(data)]
    backups: project_files.Backups = {}
    created: list[str] = []
    # A new project's id is unknown yet, but nobody else can write to it either. Undo runs under the lock:
    # after it, another request may write the same paths.
    with project_files.lock(project_id or ""):
        try:
            with db.tx() as con:
                if project_id:
                    projects.require(con, project_id, user, edit=True)
                    pid = project_id
                else:
                    title = (name.strip().removesuffix(".zip").removesuffix(".ZIP").strip() or "Import")[:TITLE_MAX]
                    pid = projects.create(con, user, title)
                owner = project_files.owner_of(con, pid)
                if con.execute("SELECT COUNT(*) FROM docs WHERE owner=?", (owner,)).fetchone()[0] + len(docs) > config.load().MAX_DOCS_PER_USER:
                    raise HTTPException(400, "Too many docs")
                now = db.now_iso()
                for n, content in files:
                    if n in documents:
                        continue
                    path = project_files.clean(posixpath.join(folder, n), new=False)
                    if hit := tree.taken(con, pid, path):
                        raise HTTPException(409, f"Name already exists in this project: {hit}")
                    project_files.put(con, pid, path, content, backups)
                for doc_folder, title, text in docs:
                    tree.check_free(con, pid, doc_folder, title)
                    did = db.new_id("d_")
                    con.execute("INSERT INTO docs(id,owner,title,content,folder,project_id,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
                                (did, owner, title, text, doc_folder, pid, now, now))
                    created.append(did)
                for d in dirs:
                    parts = d.split("/")
                    for i in range(1, len(parts) + 1):
                        con.execute("INSERT OR IGNORE INTO project_folders VALUES (?,?,?)", (pid, "/".join(parts[:i]), now))
                main = pick_main(docs, {posixpath.join(folder, n): c.decode("utf-8", errors="replace") for n, c in files if n not in documents},
                                 folder, con.execute("SELECT title FROM projects WHERE id=?", (pid,)).fetchone()[0])
                if main >= 0:
                    if project_id:
                        tree.adopt_main(con, pid, created[main])
                    else:
                        con.execute("UPDATE projects SET main_doc=? WHERE id=?", (created[main], pid))
                main_doc, main_path = tree.main_path(con, pid)
                quota.check_quota(owner, 0, con)
        except sqlite3.IntegrityError as e:
            project_files.undo(backups)
            raise HTTPException(409, "Document title already exists") from e
        except sqlite3.OperationalError as e:
            project_files.undo(backups)
            raise deps.busy_503("import_project_zip", e) from e
        except Exception:
            project_files.undo(backups)
            raise
    if git and not project_id:  # a whole project with its Git history: keep history, remote and branch
        from backend.services import project_git
        project_git.adopt(pid, git)
    projects.notify(pid)
    notify_sidebar(user)
    chosen = created[main] if main >= 0 else ""
    return {"project_id": pid, "documents": created, "id": chosen, "main": main_doc, "main_path": main_path, "files": len(files) - len(docs)}
