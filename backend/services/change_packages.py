"""Project proposals: stored drafts, versioned corrections and atomic partial acceptance."""

from __future__ import annotations

import base64
import csv
import io
import json
import logging
import posixpath
import re
import sqlite3
from contextlib import ExitStack

from fastapi import HTTPException
from pycrdt import Doc, Text

from backend import config, db, deps, sync
from backend.constants import MAX_BIB_TXT, MAX_TXT, TITLE_MAX
from backend.services import project_files, projects, quota, resources, trash, tree
from backend.services.locks import _named_lock
from backend.services.sidebar import emit_doc

log = logging.getLogger("typst.main")


def encode(files: list[dict]) -> str:
    return json.dumps(files, ensure_ascii=False, separators=(",", ":"))


def data_size(value: str | None, binary: bool) -> int:
    return len(base64.b64decode(value)) if binary and value is not None else len((value or "").encode())


def normalize(file: dict) -> dict:
    """A document is addressed by its id alone; older packages stored the file name main.typ."""
    file["path"] = "" if file.get("kind") == "document" else file.get("path", "")
    return file


def key(file: dict) -> tuple[str, str, str]:
    return file["kind"], file.get("doc_id", ""), file["path"]


def snapshot(con, project: str, file: dict, frozen: dict[str, tuple[bytes, str]] | None = None) -> str | None:
    """The current text of a proposal file (base64 for binaries), or None when it does not exist.
    frozen: room snapshots an accept works against, so its diffs and writes see one text per document."""
    kind, document, path = key(file)
    if kind not in ("document", "file"):
        raise HTTPException(400, "Invalid proposal file kind")
    if kind == "document":
        row = con.execute(
            "SELECT content,title FROM docs WHERE id=? AND project_id=? AND trashed=0", (document, project)
        ).fetchone()
        if not row:
            if file["action"] == "add" and not con.execute("SELECT 1 FROM docs WHERE id=?", (document,)).fetchone():
                return None
            raise HTTPException(404, "Document gone")
        if file["action"] == "rename" and row["title"] != file["original_title"]:
            raise HTTPException(409, "Original document title changed")
        if frozen is not None and document in frozen:
            return frozen[document][1]
        live = sync.room_text(document)
        return live if live is not None else row[0]
    project_files.clean(path, new=False)
    if not con.execute("SELECT 1 FROM project_files WHERE project_id=? AND path=?", (project, path)).fetchone():
        return None
    data = project_files.read(project, path)
    try:
        return base64.b64encode(data).decode() if file.get("binary") else data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise HTTPException(400, "Use a binary proposal for this file") from error


def _anchor(base: str, change: dict) -> int:
    """Offset of a change's old text in its file base: the stored at, else its only occurrence."""
    old = change["old_string"]
    at = change.get("at")
    if isinstance(at, int) and 0 <= at <= len(base) and base[at:at + len(old)] == old:
        return at
    count = base.count(old)
    if count != 1:
        raise HTTPException(409, f"Original passage changed or is ambiguous ({count} occurrences found)")
    return base.index(old)


def _moved(spans: list[tuple[int, int, str]], start: int, end: int) -> int | None:
    """Where base[start:end] sits after the edits spans (of base), or None when an edit touched it."""
    shift = 0
    for s, e, new in spans:
        inside = start < s < end if s == e else s < end and e > start
        if inside or start == end and s == e == start:
            return None
        if e <= start:
            shift += len(new) - (e - s)
    return start + shift


def locate(text: str, changes: list[dict], base: str | None = None) -> list[int]:
    """Offset of each change in text. With base, a change must sit where its base passage went, untouched:
    it never applies to another occurrence of the same words."""
    spans = sync.text_spans(base, text) if base is not None and base != text else []
    out: list[int] = []
    for change in changes:
        old = change["old_string"]
        if old == change["new_string"]:
            raise HTTPException(409, "Original passage changed or is ambiguous (0 occurrences found)")
        if base is None:
            count = text.count(old)
            if count != 1:
                raise HTTPException(409, f"Original passage changed or is ambiguous ({count} occurrences found)")
            out.append(text.index(old))
            continue
        start = _anchor(base, change)
        at = _moved(spans, start, start + len(old))
        if at is None or text[at:at + len(old)] != old:
            raise HTTPException(409, "Original passage changed; it was edited since the proposal")
        out.append(at)
    return out


def apply_changes(text: str, changes: list[dict], base: str | None = None) -> str:
    """Apply proposal changes to text. Each change is anchored at its position in base (see locate)."""
    spans: list[tuple[int, int, str]] = []
    for change, at in zip(changes, locate(text, changes, base), strict=True):
        old = change["old_string"]
        if any(at < end and at + len(old) > start or at == start for start, end, _ in spans):
            raise HTTPException(400, "Overlapping proposal changes")
        spans.append((at, at + len(old), change["new_string"]))
    for start, end, new in sorted(spans, reverse=True):
        text = text[:start] + new + text[end:]
    return text


def rebase_changes(text: str, changes: list[dict], base: str) -> list[dict]:
    """The changes with at pointing into text (a new base that took other edits since base)."""
    return [{**c, "at": at} for c, at in zip(changes, locate(text, changes, base), strict=True)]


def _text_max(file: dict) -> int:
    name = file.get("target") if file.get("action") == "rename" else file.get("path")
    return MAX_BIB_TXT if file["kind"] == "file" and str(name or "").lower().endswith(".bib") else MAX_TXT


def check_mirror(con, project: str, file: dict) -> None:
    """A pull-only Zotero mirror takes its text from Zotero: a proposed edit would only pause its sync."""
    edits = file["action"] == "modify" or file.get("changes") or file["action"] == "rename" and file.get("content") != file.get("base")
    if file["kind"] == "file" and edits and con.execute(
            "SELECT 1 FROM zotero_links WHERE project_id=? AND path=? AND direction='pull'", (project, file["path"])).fetchone():
        raise HTTPException(409, f"{file['path']} mirrors a Zotero library and cannot be changed by a proposal")


def validate_file(file: dict) -> None:
    if file["kind"] == "document":
        deps.check_doc_id(file.get("doc_id", ""))
    if file.get("folder") is not None:
        if file["kind"] != "document" or file["action"] not in ("add", "rename"):
            raise HTTPException(400, "Only added or renamed documents have a folder")
        from backend.routers.project_folders import folder_path

        file["folder"] = folder_path(file["folder"]) if file["folder"].strip("/") else ""
    if file["kind"] == "file" and file.get("doc_id"):
        raise HTTPException(400, "Project files have no document scope")
    if file["action"] not in ("modify", "add", "delete", "rename"):
        raise HTTPException(400, "Invalid file action")
    if file["kind"] != "document" and not file["path"]:
        raise HTTPException(400, "Missing file path")
    if file["kind"] == "file":  # the canonical spelling: two spellings of one file must not become two proposal files or rows
        file["path"] = project_files.clean(file["path"], new=file["action"] == "add")
    if file["kind"] == "document" and file["action"] in ("add", "rename"):
        title = file.get("target", "")
        if not title.strip() or title != title.strip() or len(title) > TITLE_MAX or "/" in title:
            raise HTTPException(400, "Invalid proposed document title")
        if file["action"] == "rename" and not file.get("original_title"):
            raise HTTPException(400, "Missing original document title")
    if file.get("binary") and file["kind"] != "file":
        raise HTTPException(400, "Only files may be binary")
    if file["action"] == "add" and file.get("base") is not None:
        raise HTTPException(400, "Added file already has a base")
    if file["action"] != "add" and file.get("base") is None:
        raise HTTPException(400, "Missing original file")
    for field in ("base", "content", "initial_content"):
        value = file.get(field)
        if value is not None:
            try:
                size = len(base64.b64decode(value, validate=True)) if file.get("binary") else len(value.encode())
            except ValueError as error:
                raise HTTPException(400, "Invalid binary file") from error
            if size > (10 * 1024 * 1024 if file.get("binary") else _text_max(file)):
                raise HTTPException(413, "Proposal file too large")
    if (file["action"] == "modify" or file["action"] == "rename" and file.get("changes")) and not file.get("binary"):
        if not file.get("changes") or apply_changes(file["base"], file["changes"], file["base"]) != file.get("content"):
            raise HTTPException(400, "Changes do not match proposed content")
    if file["action"] != "delete" and file.get("content") is None:
        raise HTTPException(400, "Missing proposed content")
    if file["action"] == "rename" and file["kind"] != "document":
        file["target"] = project_files.clean(file.get("target", ""))


# Per package row `s`: pending comment changes, and whether anything is left to review
# (files, comment changes, or a discussion that was never accepted).
COMMENT_CHANGES_SQL = "(SELECT COUNT(*) FROM comments WHERE package_id=s.id AND replaces_id IS NOT NULL)"
OPEN_SQL = ("(json_array_length(s.files)>0 OR " + COMMENT_CHANGES_SQL + ">0"
            " OR (s.accepted=0 AND EXISTS(SELECT 1 FROM comments WHERE package_id=s.id)))")


def get(con, project: str, package: str) -> dict:
    row = con.execute(f"SELECT s.*, {COMMENT_CHANGES_SQL} AS comment_changes, {OPEN_SQL} AS open "
                      "FROM suggestion_packages s WHERE id=? AND project_id=?", (package, project)).fetchone()
    if not row:
        raise HTTPException(404, "Proposal package gone")
    result = dict(row)
    result["files"] = [normalize(f) for f in json.loads(row["files"])]
    result["open"] = bool(row["open"])
    return result


def _comment_change_docs(con, package: str) -> set[str]:
    return {r[0] for r in con.execute("SELECT doc_id FROM comments WHERE package_id=? AND replaces_id IS NOT NULL", (package,))}


def meta(con, package: str) -> dict:
    """Bumps the revision: a reviewer must have seen every comment change they accept."""
    con.execute("UPDATE suggestion_packages SET revision=revision+1,updated_at=? WHERE id=?", (db.now_iso(), package))
    row = con.execute(f"SELECT s.revision, {COMMENT_CHANGES_SQL} AS comment_changes, {OPEN_SQL} AS open "
                      "FROM suggestion_packages s WHERE id=?", (package,)).fetchone()
    return {"revision": row["revision"], "comment_changes": row["comment_changes"], "open": bool(row["open"])}


def stage_comment_change(con, user: str, role: str | None, package: str, doc_id: str, replaces: str, text: str,
                         resolved: bool | None, deleted: bool, base: str | None = None) -> str | None:
    """One pending change per live comment: new text and/or done state, or its deletion. None: nothing left to propose."""
    target = con.execute("SELECT username, parent_id, text, resolved FROM comments "
                         "WHERE id=? AND doc_id=? AND package_id='' AND suggestion_status=''", (replaces, doc_id)).fetchone()
    if not target:
        raise HTTPException(404, "Comment gone")
    if resolved is not None and target["parent_id"]:
        raise HTTPException(400, "Only threads can be resolved")
    if target["username"] != user and (text or role != "owner"):
        raise HTTPException(403, "Only author or owner")
    existing = con.execute("SELECT id, text, resolve, suggestion_old FROM comments WHERE package_id=? AND replaces_id=?",
                           (package, replaces)).fetchone()
    old = existing["suggestion_old"] if existing else target["text"] if base is None else base
    resolve = existing["resolve"] if existing else None
    if deleted:
        text, resolve = "", None
    else:
        text = text or (existing["text"] if existing else "")
        if resolved is not None:
            resolve = None if resolved == bool(target["resolved"]) else int(resolved)
        if text == old:
            text = ""
    if not deleted and not text and resolve is None:
        if existing:
            con.execute("DELETE FROM comments WHERE id=?", (existing["id"],))
        return None
    if existing:
        con.execute("UPDATE comments SET text=?, deleted=?, resolve=? WHERE id=?", (text, int(deleted), resolve, existing["id"]))
        return existing["id"]
    cid = db.new_id("c_")
    con.execute("INSERT INTO comments(id,doc_id,username,text,package_id,replaces_id,deleted,resolve,suggestion_old,created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)", (cid, doc_id, user, text, package, replaces, int(deleted), resolve, old, db.now_iso()))
    return cid


def delete_live_comment(con, cid: str) -> int:
    """A live thread or reply goes with its package replies and every pending change to it; returns the changes dropped."""
    dropped = con.execute("DELETE FROM comments WHERE replaces_id IN (SELECT id FROM comments WHERE id=? OR parent_id=?)", (cid, cid)).rowcount
    con.execute("DELETE FROM comments WHERE id=? OR parent_id=?", (cid, cid))
    return dropped


def apply_comment_changes(con, package: str, doc_ids: set[str]) -> None:
    """Proposed edits, deletions and resolves of live comments; edits and deletions lose to a newer live edit."""
    for doc_id in doc_ids:
        for row in con.execute("SELECT id, replaces_id, text, deleted, resolve, suggestion_old FROM comments "
                               "WHERE package_id=? AND doc_id=? AND replaces_id IS NOT NULL", (package, doc_id)).fetchall():
            unchanged = con.execute("SELECT 1 FROM comments WHERE id=? AND package_id='' AND text IS ?",
                                    (row["replaces_id"], row["suggestion_old"])).fetchone()
            if row["deleted"] and unchanged:
                delete_live_comment(con, row["replaces_id"])
            elif not row["deleted"]:
                if row["text"] and unchanged:
                    con.execute("UPDATE comments SET text=? WHERE id=?", (row["text"], row["replaces_id"]))
                if row["resolve"] is not None:
                    con.execute("UPDATE comments SET resolved=? WHERE id=? AND package_id=''", (row["resolve"], row["replaces_id"]))
            con.execute("DELETE FROM comments WHERE id=?", (row["id"],))


def units(files: list[dict]) -> int:
    """Reviewable units of a package: each text change, or the file as a whole."""
    return sum(max(1, len(f.get("changes") or [])) for f in files)


REJECTED = "rejected"
PARTLY_REJECTED = "partly accepted, some rejected"


def rejected(package: str) -> bool:
    """Whether a reviewer took changes out of the package: the author's inbox item says so (see save)."""
    con = db.connect()
    try:
        return con.execute("SELECT 1 FROM notifications WHERE type='reviewed' AND ref=? AND (text LIKE ? OR text LIKE ?)",
                           (package, REJECTED + ":%", PARTLY_REJECTED + ":%")).fetchone() is not None
    finally:
        con.close()


def save(user: str, project: str, title: str, files: list[dict], package: str = "", revision: int = 0, author_name: str = "",
         *, comments: list[dict] | None = None, rebased: bool = False) -> dict:
    posted = []
    with _named_lock("packages:" + project):
        # Phase 1 (no write tx): snapshots, validation and serialization run
        # OUTSIDE BEGIN IMMEDIATE so a big draft cannot stall other writers;
        # the tx below holds the writer only for the short DB writes.
        con = db.connect()
        try:
            role = projects.require(con, project, user)
            owner = con.execute("SELECT owner FROM projects WHERE id=?", (project,)).fetchone()[0]
            previous = get(con, project, package) if package else None
            if previous and previous["author"] != user and role not in ("owner", "editor"):
                raise HTTPException(403, "Only the author or an editor may correct a proposal")
            if previous and previous["revision"] != revision:
                raise HTTPException(409, "Proposal changed; reopen the current version")
            if previous and not previous["open"]:
                raise HTTPException(409, "This proposal is completed")
            identities = set()
            file_ids = set()
            for file in files:
                normalize(file)
                if file["action"] == "add" and file.get("initial_content") is None:
                    file["initial_content"] = file.get("content")
                if file["kind"] == "document" and file["action"] == "add" and not file.get("doc_id"):
                    file["doc_id"] = db.new_id("d_")
                validate_file(file)
                if key(file) in identities:
                    raise HTTPException(400, "Duplicate proposal file")
                identities.add(key(file))
                check_mirror(con, project, file)
                original = snapshot(con, project, file)
                if file["action"] == "add" and original is not None:
                    raise HTTPException(409, "Added filename already exists")
                if not previous and original != file.get("base"):
                    if file["action"] == "modify" and not file.get("binary") and original is not None:
                        # Keep independent source edits instead of making the author restart their draft.
                        for change in file["changes"]:
                            old, new = change["old_string"], change["new_string"]
                            if old in new and original.count(new) > file["base"].count(new):
                                raise HTTPException(409, "Original passage changed; insertion already applied")
                        try:
                            file["content"] = apply_changes(original, file["changes"], file["base"])
                            file["changes"] = rebase_changes(original, file["changes"], file["base"])
                        except HTTPException as error:
                            if error.status_code == 400:
                                raise HTTPException(409, "Original passage changed; proposal passages overlap") from error
                            raise
                        file["base"] = original
                    else:
                        raise HTTPException(409, "Original file changed; refresh the draft")
                previous_file = next((old for old in previous["files"] if key(old) == key(file)), None) if previous else None
                expected = previous_file.get("base") if previous_file else original
                if previous and file.get("base") != expected and not (rebased and file.get("base") == original):
                    raise HTTPException(409, "Proposal original cannot be replaced; rebase the draft")
                file.setdefault("id", db.new_id("pf_"))
                if file["id"] in file_ids:
                    raise HTTPException(400, "Duplicate proposal file id")
                file_ids.add(file["id"])
                change_ids = set()
                for change in file.get("changes", []):
                    change.setdefault("id", db.new_id("pc_"))
                    if change["id"] in change_ids:
                        raise HTTPException(400, "Duplicate proposal change id")
                    change_ids.add(change["id"])
            payload = encode(files)
            payload_size = len(payload.encode())
            if payload_size > 30 * 1024 * 1024:
                raise HTTPException(413, "Proposal package too large")
            deny = payload_size - (len(encode(previous["files"]).encode()) if previous else 0)
            quota.check_quota(owner, deny, con)
        finally:
            con.close()
        # Phase 2: short write tx (DB writes only). Re-check access on the tx
        # connection: the read phase can go stale like any pre-tx check (B5).
        with db.tx() as con2:
            role = projects.require(con2, project, user)
            if previous and previous["author"] != user and role not in ("owner", "editor"):
                raise HTTPException(403, "Only the author or an editor may correct a proposal")
            quota.check_quota(owner, deny, con2)
            current = con2.execute("SELECT revision FROM suggestion_packages WHERE id=?", (package,)).fetchone() if previous else None
            if previous and (not current or current[0] != revision):
                raise HTTPException(409, "Proposal changed; reopen the current version")
            now = db.now_iso()
            if previous:
                con2.execute(
                    "UPDATE suggestion_packages SET title=?,files=?,revision=revision+1,updated_at=? WHERE id=?",
                    (title, payload, now, package),
                )
            else:
                package = db.new_id("sp_")
                con2.execute(
                    "INSERT INTO suggestion_packages(id,project_id,author,author_name,title,files,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
                    (package, project, user, author_name.strip()[:40], title, payload, now, now),
                )
                ids: dict[str, str] = {}
                changed: set[str] = set()
                for comment in sorted(comments or [], key=lambda c: bool(c.get("parent_id"))):
                    doc_id, text = comment["doc_id"], comment["text"].strip()
                    parent, replaces, deleted = comment.get("parent_id"), comment.get("replaces_id"), bool(comment.get("deleted"))
                    parent = ids.get(parent or "", parent)
                    doc_role = db.role_on(con2, user, doc_id)
                    valid = doc_role and con2.execute(
                        "SELECT 1 FROM docs WHERE id=? AND project_id=? AND trashed=0", (doc_id, project),
                    ).fetchone()
                    if replaces:
                        if not valid or parent or replaces in changed:
                            raise HTTPException(400, "Invalid proposal comment")
                        changed.add(replaces)
                        try:
                            stage_comment_change(con2, user, doc_role, package, doc_id, replaces, text,
                                                 comment.get("resolved"), deleted, comment.get("base"))
                        except HTTPException as error:
                            if error.status_code != 404:  # deleted meanwhile: the change has nothing left to land on
                                raise
                        continue
                    if parent:
                        row = con2.execute("SELECT parent_id, package_id, replaces_id FROM comments WHERE id=? AND doc_id=?",
                                           (parent, doc_id)).fetchone()
                        valid = valid and row and not row["parent_id"] and not row["replaces_id"] and row["package_id"] in ("", package)
                    if not valid or not text or deleted:
                        raise HTTPException(400, "Invalid proposal comment")
                    cid = db.new_id("c_")
                    con2.execute(
                        "INSERT INTO comments(id,doc_id,username,anchor,quote,anchor_quote,text,parent_id,package_id,created_at) "
                        "VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (cid, doc_id, user, comment["anchor"], comment["quote"], comment["anchor_quote"], text, parent, package, now),
                    )
                    if comment.get("client_id"):
                        ids[comment["client_id"]] = cid
                    posted.append((doc_id, text, cid))
            result = get(con2, project, package)
            if not previous and not result["open"]:
                raise HTTPException(400, "An empty package cannot be submitted")
    projects.notify(project)
    from backend.services import notifications
    if previous and user != previous["author"] and units(files) < units(previous["files"]):
        notifications.notify_reviewed(project, user, previous["author"], package, previous["title"], REJECTED,
                                      previous["author_name"], previous["created_at"])
    notifications.notify_proposal(project, user, result["id"], title, author_name.strip()[:40])
    for doc_id, text, cid in posted:
        notifications.notify_mentions(doc_id, user, text, cid)
    return result


def dependencies(con, project: str, pending: list[dict], writes: list[tuple[dict, str | None]],
                 include_related: bool = False) -> list[tuple[str, str]]:
    texts: dict[tuple[str, str, str], str] = {}
    available = set()
    deleting = {f['doc_id'] for f, _ in writes if f['kind'] == 'document' and f['action'] == 'delete'}
    folders: dict[str, str] = {}
    for row in con.execute("SELECT id,folder,content FROM docs WHERE project_id=? AND trashed=0", (project,)):
        if row['id'] in deleting:
            continue
        identity = ("document", row["id"], "")
        folders[row["id"]] = row["folder"]
        # room_text() returns "" for an emptied live room (not None) - only
        # a missing room falls back to the DB text, like snapshot().
        live = sync.room_text(row["id"])
        texts[identity] = live if live is not None else row["content"]
        available.add(identity)
    for (path,) in con.execute("SELECT path FROM project_files WHERE project_id=?", (project,)):
        identity = ("file", "", path)
        available.add(identity)
        if resources.kind_of(path):
            try:
                texts[identity] = project_files.read(project, path).decode()
            except UnicodeDecodeError:
                pass
    sensitive = {key(f) for f in pending if f["action"] == "delete" or f["action"] == "rename"}
    sensitive.update((f["kind"], f.get("doc_id", ""), f.get("target", f["path"])) for f in pending if f["action"] in ("add", "rename"))
    for file, content in writes:
        identity = key(file)
        if file["action"] in ("delete", "rename"):
            available.discard(identity)
            texts.pop(identity, None)
        if content is not None:
            if file["kind"] == "document" and file.get("folder") is not None:
                folders[file["doc_id"]] = file["folder"]
            target = (file["kind"], file.get("doc_id", ""), file["path"] if file["kind"] == "document" else file.get("target", file["path"]))
            available.add(target)
            if not file.get("binary"):
                texts[target] = content
    for identity, content in texts.items():
        kind, document, path = identity
        parent = folders.get(document, "") if kind == "document" else posixpath.dirname(path)
        for ref in set(re.findall(r'"([^"\n]+)"', content)):
            resolved = resources.resolve(parent, ref)
            if resolved:
                local = ("file", "", resolved)
                if local in available:
                    continue
                if local in sensitive:
                    if include_related:
                        for file in pending:
                            target = (file["kind"], file.get("doc_id", ""), file.get("target", file["path"]))
                            if file["action"] in ("add", "rename") and target == local:
                                return [(file["id"], "@rename" if file["action"] == "rename" else "")]
                        source = next((f for f in pending if key(f) == identity or
                                       f["action"] == "rename" and (f["kind"], f.get("doc_id", ""), f.get("target")) == identity), None)
                        if source and source["action"] in ("modify", "rename") and not source.get("binary"):
                            quoted = '"' + ref + '"'
                            changes = [(source["id"], c["id"]) for c in source["changes"]
                                       if c["old_string"].count(quoted) > c["new_string"].count(quoted)]
                            if changes:
                                return changes
                    raise HTTPException(409, {"code": "proposal_dependencies", "message": "Accept the referenced file and its text changes together: " + ref})
    return []


def csv_cell_content(base: str, proposed: str, row: int, column: int, delimiter: str) -> str:
    def values(text):
        return list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter))

    old, new = values(base), values(proposed)
    def value(rows):
        return rows[row][column] if row < len(rows) and column < len(rows[row]) else ""

    target = value(new)
    if value(old) == target:
        raise HTTPException(409, "Cell is no longer pending")
    encoded = io.StringIO(newline="")
    csv.writer(encoded, delimiter=delimiter, lineterminator="\r\n").writerow([target])
    replacement = encoded.getvalue()[:-2] if target else ""
    # Locate the raw cell without reserializing unrelated quoting/line endings.
    r = c = start = i = 0
    quoted = False
    bounds = None
    row_end = None
    while i <= len(base):
        ch = base[i] if i < len(base) else ""
        if ch == '"':
            if quoted and i + 1 < len(base) and base[i + 1] == '"':
                i += 2
                continue
            quoted = not quoted
        if i == len(base) or not quoted and ch in (delimiter, "\r", "\n"):
            if (r, c) == (row, column):
                bounds = (start, i)
                break
            if ch != delimiter:
                if r == row:
                    row_end = (i, c)
                    break
                r += 1
                c = 0
                if ch == "\r" and i + 1 < len(base) and base[i + 1] == "\n":
                    i += 1
            else:
                c += 1
            start = i + 1
        i += 1
    if bounds:
        content = base[:bounds[0]] + replacement + base[bounds[1]:]
    elif row_end:
        at, last = row_end
        content = base[:at] + delimiter * (column - last) + replacement + base[at:]
    else:
        content = base + ("" if not base or base.endswith(("\n", "\r")) else "\n")
        content += "\n" * max(0, row - len(old)) + delimiter * column + replacement + "\n"
    def compact(rows):
        for cells in rows:
            while cells and not cells[-1]:
                cells.pop()
        while rows and not rows[-1]:
            rows.pop()
        return rows

    return proposed if compact(values(content)) == compact(new) else content


def _pending_modify(file: dict, content: str, changes: list[dict]) -> dict:
    pending = {**file, "action": "modify", "base": content, "changes": changes}
    if file["kind"] == "file" and file["action"] == "rename":
        pending["path"] = file["target"]
    for field in ("target", "folder", "original_title", "initial_content"):
        pending.pop(field, None)
    if not changes and not file.get("binary"):
        pending["changes"] = [{"id": db.new_id("pc_"), "old_string": content, "new_string": file["content"]}]
    return pending


def accept(
    user: str, project: str, package: str, revision: int, file_id: str = "", change_id: str = "", cell: dict | None = None,
    field_edit: dict | None = None, include_dependencies: bool = False, *, dry_run: bool = False, reviewer_name: str = ""
) -> tuple[dict, list, list[str]]:
    updates = []
    deleted_documents: list[str] = []
    backups: project_files.Backups = {}
    with ExitStack() as locks:
        locks.enter_context(_named_lock("packages:" + project))
        con = db.connect()
        try:
            projects.require(con, project, user, edit=True, note=not dry_run)
            preliminary = get(con, project, package)
        finally:
            con.close()
        documents = sorted({f["doc_id"] for f in preliminary["files"] if f.get("doc_id")})
        locks.enter_context(project_files.lock(project))
        pinned: dict[str, sync.Room] = {}  # the rooms the transaction below reads and writes: pinned, never looked up again inside it
        for document in documents:
            if any(f["kind"] == "document" and f.get("doc_id") == document and f["action"] != "add" for f in preliminary["files"]):
                live = pinned[document] = sync.room(document, pin=True)
                locks.callback(sync._pop_idle, document, live)
                locks.callback(sync._unpin, live)
                locks.enter_context(live.save_lock)  # a flush snapshot taken before this commit must not land after it
        # doc_lock is taken on the event loop, so it never spans the transaction: the accept works on these
        # snapshots, and typing that arrives meanwhile merges into the committed state (commit_update)
        frozen = {document: sync.snapshot_of(room) for document, room in pinned.items()}
        closing: list[sync.Room] = []
        try:
            with db.tx() as con:
                projects.require(con, project, user, edit=True, note=not dry_run)
                owner = con.execute("SELECT owner FROM projects WHERE id=?", (project,)).fetchone()[0]
                proposal = get(con, project, package)
                if proposal["revision"] != revision:
                    raise HTTPException(409, "Proposal changed; reopen the current version")
                selection: dict[str, set[str] | None] = {
                    f["id"]: ({change_id} if change_id else None)
                    for f in proposal["files"] if not file_id or f["id"] == file_id
                }
                doc_before: dict[str, str] = {}
                while True:
                    writes: list[tuple[dict, str | None]] = []
                    content: str | None
                    remaining = []
                    accepted = 0
                    stale_marked = False
                    for file in proposal["files"]:
                        if file["id"] not in selection:
                            remaining.append(file)
                            continue
                        selected_ids = selection[file["id"]]
                        structural_only = file["action"] in ("rename", "add", "delete") and selected_ids == {"@action"}
                        rename_ids = selected_ids if file["action"] == "rename" else None
                        if rename_ids is not None and file.get("binary") and not rename_ids <= {"@action", "@rename"}:
                            raise HTTPException(400, "Single-change acceptance requires a text modification")
                        if selected_ids and rename_ids is None and not structural_only and (file["action"] != "modify" or file.get("binary")):
                            raise HTTPException(400, "Single-change acceptance requires a text modification")
                        current = snapshot(con, project, file, frozen)
                        if rename_ids is not None:
                            if current != file.get("base"):
                                raise HTTPException(409, "Original file changed")
                            selected = [c for c in file.get("changes", []) if c["id"] in rename_ids]
                            if rename_ids - {"@action", "@rename"} - {c["id"] for c in selected}:
                                raise HTTPException(409, "Change is no longer pending")
                            content = apply_changes(current or "", selected, file.get("base")) if selected else current
                            if content != file["content"]:
                                rest = [c for c in file.get("changes", []) if c not in selected]
                                remaining.append(_pending_modify(file, content or "", rebase_changes(content or "", rest, file["base"]) if rest else []))
                            accepted += 1
                        elif structural_only and file["action"] == "add":
                            if current is not None:
                                raise HTTPException(409, "Added filename already exists")
                            content = file.get("initial_content", file["content"])
                            if content != file["content"]:
                                remaining.append(_pending_modify(file, content or "", []))
                            accepted += 1
                        elif file["id"] == file_id and (cell is not None or field_edit is not None):
                            extensions = (".bib",) if field_edit else (".csv", ".tsv")
                            if file["action"] not in ("modify", "add") or file.get("binary") or not file["path"].lower().endswith(extensions):
                                raise HTTPException(400, "Selection requires a supported structured text modification")
                            if current != file.get("base"):
                                raise HTTPException(409, "Original file changed")
                            if field_edit is not None:
                                content = apply_changes(current or "", [field_edit], current or "")
                            else:
                                assert cell is not None
                                content = csv_cell_content(current or "", file["content"], cell["row"], cell["column"], "\t" if file["path"].lower().endswith(".tsv") else ",")
                            if content != file["content"]:
                                remaining.append(_pending_modify(file, content, []))
                            accepted += 1
                        elif file["action"] == "modify" and not file.get("binary"):
                            selected = [c for c in file["changes"] if selected_ids is None or c["id"] in selected_ids]
                            if not selected:
                                raise HTTPException(409, "Change is no longer pending")
                            if current != file.get("base") and any(c["old_string"] in c["new_string"] and (current or "").count(c["new_string"]) > file["base"].count(c["new_string"]) for c in selected):
                                raise HTTPException(409, "Original passage changed; insertion already applied")  # made by hand meanwhile: accepting would insert it twice
                            if current == file.get("base") or not file_id:
                                # a whole-package accept stays all-or-nothing: a drifted passage fails instead of skipping text
                                content = apply_changes(current or "", selected, file["base"])
                            else:
                                try:
                                    content = apply_changes(current or "", selected, file["base"])
                                except HTTPException:
                                    # Selected change drifted out of the live text.
                                    # Same graceful path as an unrebasable sibling:
                                    # skip the file, mark it stale for the UI; the
                                    # rest of the selection still applies.
                                    remaining.append({**file, "stale": True})
                                    stale_marked = True
                                    continue
                            rest = [c for c in file["changes"] if c not in selected]
                            if rest:
                                try:
                                    moved = rebase_changes(content, rest, file["base"])
                                    proposed = apply_changes(content, moved, content)
                                except HTTPException:
                                    # an unselected sibling no longer fits the accepted text: it stays against its base for correction
                                    remaining.append({**file, "changes": rest,
                                                      "content": apply_changes(file["base"], rest, file["base"]), "stale": True})
                                else:
                                    remaining.append({**file, "base": content, "content": proposed, "changes": moved})
                            accepted += len(selected)
                        else:
                            if current != file.get("base"):
                                raise HTTPException(409, "Original file changed")
                            content = None if file["action"] == "delete" else file["content"]
                            accepted += 1
                        if dry_run:
                            file["preview_base"] = current
                        writes.append((file, content))
                    if not writes and not stale_marked and not proposal["files"] and not file_id:
                        if not proposal["open"]:
                            return proposal, [], []
                        accepted = 1  # nothing but comments: accepting closes the package
                        break
                    if not writes and not stale_marked:
                        raise HTTPException(409, "No pending changes selected")
                    required = dependencies(con, project, proposal["files"], writes, include_dependencies) if writes else []
                    if not required:
                        break
                    extended = False
                    for related_file, related_change in required:
                        if related_file not in selection:
                            selection[related_file] = {related_change} if related_change else None
                            extended = True
                        elif not related_change and selection[related_file] is not None:
                            selection[related_file] = None
                            extended = True
                        elif related_change:
                            ids = selection[related_file]
                            if ids is not None and related_change not in ids:
                                ids.add(related_change)
                                extended = True
                    if not extended:
                        raise HTTPException(409, "Dependent proposal changed; refresh the package")
                if dry_run:
                    # exercise SQLite constraints and quota accounting without publishing bytes or room updates
                    con.execute("SAVEPOINT preview")
                for file, content in writes:
                    check_mirror(con, project, file)
                    original = snapshot(con, project, file, frozen)
                    binary = file.get("binary")
                    if data_size(content, bool(binary)) > (10 * 1024 * 1024 if binary else _text_max(file)):
                        raise HTTPException(413, "Accepted file too large")
                    if file["action"] == "delete" and file["kind"] != "document" and not dry_run:
                        payload = base64.b64decode(original or "") if binary else (original or "").encode()
                        trash.archive(con, owner, "file", file["path"], payload, project_id=project)
                    name = file["target"] if file["action"] == "rename" or file["kind"] == "document" and file["action"] == "add" else file["path"]
                    if file["action"] == "rename" and file["kind"] != "document" and snapshot(con, project, {**file, "path": name}) is not None:
                        raise HTTPException(409, "Rename target exists")
                    if file["kind"] == "document":
                        if file["action"] in ("add", "rename"):
                            current = None if file["action"] == "add" else con.execute(
                                "SELECT folder, title FROM docs WHERE id=?", (file["doc_id"],)).fetchone()
                            if file["action"] == "rename" and not current:
                                raise HTTPException(409, "Document gone; refresh the package")
                            folder = file["folder"] if file.get("folder") is not None else (current["folder"] or "") if current else ""
                            name = tree.clean_title(name)
                            tree.check_free(con, project, folder, name, doc_id=file["doc_id"])
                            if file["action"] == "add":
                                if con.execute("SELECT COUNT(*) FROM docs WHERE owner=?", (owner,)).fetchone()[0] >= config.load().MAX_DOCS_PER_USER:
                                    raise HTTPException(400, "Too many docs")
                                now = db.now_iso()
                                con.execute("INSERT INTO docs(id,owner,title,content,folder,project_id,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)",
                                            (file["doc_id"], owner, name, content, folder, project, now, now))
                                project_files.note_doc_save(con, file["doc_id"], "", content or "", frozenset({user}))
                                tree.adopt_main(con, project, file["doc_id"])
                                continue
                            con.execute("UPDATE docs SET title=?,folder=? WHERE id=?", (name, folder, file["doc_id"]))
                        if file["action"] == "delete":
                            if dry_run:
                                con.execute("UPDATE docs SET trashed=1,updated_at=? WHERE id=?", (db.now_iso(), file["doc_id"]))
                                continue
                            room = pinned[file["doc_id"]]
                            with room.doc_lock:  # from here the room takes no edit: it would be lost with the trashed row
                                room.trashing = True
                            closing.append(room)
                            state, text_now = sync.snapshot_of(room)
                            con.execute("UPDATE docs SET content=?,yjs=?,trashed=1,updated_at=? WHERE id=?",
                                        (text_now, state, db.now_iso(), file["doc_id"]))
                            deleted_documents.append(file["doc_id"])
                            continue
                        if len((content or "").encode()) > MAX_TXT:
                            raise HTTPException(413, "Document too large")
                        if dry_run:
                            con.execute("UPDATE docs SET content=?,updated_at=? WHERE id=?", (content, db.now_iso(), file["doc_id"]))
                            continue
                        if file["doc_id"] not in doc_before:
                            doc_before[file["doc_id"]] = original or ""
                        room = pinned[file["doc_id"]]
                        trial: Doc = Doc()
                        trial.apply_update(frozen[file["doc_id"]][0])
                        text = trial.get("typst", type=Text)
                        before = str(text)
                        with trial.transaction():
                            sync.apply_spans(text, before, sync.text_spans(before, content or ""))
                        update = trial.get_update()
                        project_files.note_doc_save(con, file["doc_id"], before, content or "", frozenset({user}))
                        con.execute(
                            "UPDATE docs SET content=?,yjs=?,updated_at=? WHERE id=?",
                            (content, update, db.now_iso(), file["doc_id"]),
                        )
                        updates.append((room, update, content))
                    else:
                        if file["action"] == "rename" and name.lower().endswith(".bib"):  # a renamed Zotero link moves along
                            con.execute("UPDATE zotero_links SET path=? WHERE project_id=? AND path=?", (name, project, file["path"]))
                        if file["action"] in ("delete", "rename"):
                            if dry_run:
                                project_files.remove_metadata(con, project, file["path"])
                            else:
                                project_files.remove(con, project, file["path"], backups)
                        if file["action"] == "rename":
                            project_files.remap_guest_refs(con, project, {file["path"]: name})
                        if content is not None:
                            data = base64.b64decode(content) if binary else content.encode()
                            if dry_run:
                                project_files.put_metadata(con, project, name, data)
                            else:
                                project_files.put(con, project, name, data, backups)
                con.execute(
                    "UPDATE suggestion_packages SET files=?,revision=revision+1,accepted=accepted+?,updated_at=? WHERE id=?",
                    (encode(remaining), accepted, db.now_iso(), package),
                )
                # Comment changes land with their document's text, or with the whole package; the package's own discussion stays.
                open_docs = {f.get("doc_id") for f in remaining if f["kind"] == "document"}
                accepted_docs = {f.get("doc_id") for f in proposal["files"] if f["id"] in selection}
                comment_docs = {d for d in _comment_change_docs(con, package) if d not in open_docs and (not file_id or d in accepted_docs)}
                apply_comment_changes(con, package, comment_docs)
                quota.check_quota(owner, 0, con)
                if dry_run:
                    con.execute("ROLLBACK TO preview")
                    return {"revision": revision, "stale": stale_marked, "selected": accepted,
                            "files": [{**f, "content": content} for f, content in writes]}, [], []
                result = get(con, project, package)
        except Exception:
            project_files.undo(backups)
            for room in closing:
                with room.doc_lock:
                    room.trashing = False
            raise
        updates = [(room, sync.commit_update(room, update, content or "", user), content) for room, update, content in updates]
    # Snapshot only after commit and lock release: project checkpoints acquire upload locks themselves.
    from backend.services import notifications
    from backend.services import snapshots as snapsvc

    notifications.note_writer(project, proposal["author"])  # the proposal's author wrote the accepted change
    for doc_id, before in doc_before.items():
        try:
            snapsvc.auto_snap(doc_id, before, label="proposal-accept")
        except (HTTPException, sqlite3.Error, OSError) as e:
            log.warning("proposal accept snap %s: %s", doc_id, e)
    projects.notify(project)
    for doc_id in comment_docs:
        emit_doc(doc_id, "comment", exclude=user)
    verdict = PARTLY_REJECTED if rejected(package) else "partly accepted" if result["open"] else "accepted"
    notifications.notify_reviewed(project, user, proposal["author"], package, proposal["title"], verdict,
                                  proposal["author_name"], proposal["created_at"], reviewer_name)
    return result, updates, deleted_documents
