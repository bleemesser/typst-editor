"""Live rooms for project text files (module files): the same Yjs sync as documents.

Room key: "f:<project_id>/<path>". sync.py calls the functions below instead of the docs-table ones
for such keys. The CRDT state sits in file_rooms next to the file version it belongs to: a write
from elsewhere (upload, proposal, MCP, restore) changes the version, and the flusher merges that
text into a live room (see sync.sync_file_rooms) or the next load catches up from the stored state.
The file itself stays the source of truth for compiling, listings and quota.
"""
from __future__ import annotations

from fastapi import HTTPException

from backend import db
from backend.services import project_files, projects, quota

PREFIX = "f:"


def key(project_id: str, path: str) -> str:
    return f"{PREFIX}{project_id}/{path}"


def split(room: str) -> tuple[str, str]:
    project_id, _, path = room[len(PREFIX):].partition("/")
    return project_id, path


def _text(project_id: str, path: str) -> str | None:
    try:
        return project_files.store.get(project_id, path).decode("utf-8")  # the disk, not the live room
    except (OSError, UnicodeDecodeError):
        return None


def _now(project_id: str, path: str) -> tuple[str, str] | None:
    con = db.connect()
    try:
        row = con.execute("SELECT f.version FROM project_files f JOIN projects p ON p.id=f.project_id "
                          "WHERE f.project_id=? AND f.path=? AND p.archived=0", (project_id, path)).fetchone()
    finally:
        con.close()
    text = _text(project_id, path) if row and project_files.is_text(path) else None
    return None if text is None else (row["version"], text)


def versions(rooms: list[str]) -> dict[str, str | None]:
    """File version per room key from the table alone (no files lock, no disk); None when the file is gone or archived."""
    out: dict[str, str | None] = dict.fromkeys(rooms)
    con = db.connect()
    try:
        for room in rooms:
            project_id, path = split(room)
            row = con.execute("SELECT f.version FROM project_files f JOIN projects p ON p.id=f.project_id "
                              "WHERE f.project_id=? AND f.path=? AND p.archived=0", (project_id, path)).fetchone()
            out[room] = row["version"] if row else None
    finally:
        con.close()
    return out


def current(room: str) -> tuple[str, str] | None:
    """(version, text) of the file on disk, read together under the files lock; None when it is gone or not editable text."""
    project_id, path = split(room)
    with project_files.lock(project_id):
        return _now(project_id, path)


def get_room_state(room: str) -> tuple[bytes | None, str, str | None]:
    """Stored CRDT state, file text and file version as one snapshot (the room seeds against that version).
    sync._load brings an older state up to the file text by spans, so clients that still hold it never get the text twice."""
    project_id, path = split(room)
    with project_files.lock(project_id):
        con = db.connect()
        try:
            r = con.execute("SELECT yjs FROM file_rooms WHERE project_id=? AND path=?", (project_id, path)).fetchone()
        finally:
            con.close()
        now = _now(project_id, path)
    return (bytes(r["yjs"]) if r else None), (now[1] if now else ""), (now[0] if now else None)


def save_room(room: str, yjs: bytes, text: str, base: str | None = None) -> str | None:
    """Write the room text into the file (+ its CRDT state). base: the version the room last saw;
    a different file version means somebody else wrote it, the flusher merges first. Returns the new version."""
    project_id, path = split(room)
    data = text.encode("utf-8")
    backups: project_files.Backups = {}
    with project_files.lock(project_id):
        try:
            with db.tx() as con:
                row = con.execute("SELECT f.version, f.size, LENGTH(r.yjs) AS state FROM project_files f "
                                  "LEFT JOIN file_rooms r ON r.project_id=f.project_id AND r.path=f.path "
                                  "WHERE f.project_id=? AND f.path=?", (project_id, path)).fetchone()
                if not row:
                    return None
                if row["version"] != base:  # None: the room could not read the file (gone, not UTF-8), never write over it
                    raise RuntimeError("file changed meanwhile, merge first")
                v = row["version"]
                if v != project_files.version(data):
                    v = project_files.put(con, project_id, path, data, backups)
                con.execute("INSERT INTO file_rooms(project_id,path,yjs,version) VALUES (?,?,?,?) "
                            "ON CONFLICT(project_id,path) DO UPDATE SET yjs=excluded.yjs,version=excluded.version",
                            (project_id, path, yjs, v))
                if len(data) + len(yjs) > (row["size"] or 0) + (row["state"] or 0):  # a save that does not grow storage always lands
                    quota.check_quota(project_files.owner_of(con, project_id), 0, con)
                changed = v != row["version"]
        except Exception:
            project_files.undo(backups)
            raise
    if changed:
        projects.notify(project_id)
    return v


def max_len(room: str) -> int:
    return project_files.max_size(split(room)[1])


def is_trashed(room: str) -> bool:
    """Checked on every sync step 1: the row only, the flusher notices unreadable bytes (current)."""
    project_id, path = split(room)
    con = db.connect()
    try:
        row = con.execute("SELECT 1 FROM project_files f JOIN projects p ON p.id=f.project_id "
                          "WHERE f.project_id=? AND f.path=? AND p.archived=0", (project_id, path)).fetchone()
    finally:
        con.close()
    return not (row and project_files.is_text(path))


def doc_role(user: str, room: str) -> str | None:
    """Project members only, by their role. A guest of single documents reads the files those reach over HTTP:
    that access follows the documents' text and shares, which a live socket would not."""
    con = db.connect()
    try:
        return projects.role(con, split(room)[0], user)
    except HTTPException:
        return None
    finally:
        con.close()


def owner(room: str, fallback: str = "") -> str:
    con = db.connect()
    try:
        r = con.execute("SELECT owner FROM projects WHERE id=?", (split(room)[0],)).fetchone()
        return r["owner"] if r else fallback
    finally:
        con.close()


def note_writers(room: str, writers: frozenset[str]) -> None:
    from backend.services.notifications import note_editor
    for user in writers:
        note_editor(split(room)[0], user)

