"""Zotero account credentials, library browsing, project .bib syncing (pull, optional push, background), and citation import."""
from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any

from fastapi import HTTPException

from backend import db
from backend.constants import MAX_BIB_TXT
from backend.services import project_files, project_git, projects, quota, zotero_bib, zotero_client
from backend.services.locks import _named_lock

log = logging.getLogger("typst.zotero")

AUTO_SYNC_SECONDS = 300  # background sync of every .bib with auto sync on
LOCAL_CHANGES = "local_changes"  # last_error of a pull-only link whose file was edited since its last sync
_busy: set[tuple[str, str]] = set()  # (project, path) syncing right now: one sync per file at a time
_auto_cursor: tuple[str, str] | None = None  # last (project, path) attempted in auto_sync_loop so 429 never starves later links
_writes_guard = threading.Lock()
_active_writes: list[dict[str, Any]] = []  # in-flight outbound Zotero writes; cancelled immediately on link/cred/perm revocation


def _cred_lock(user: str) -> threading.Lock:
    return _named_lock(f"zotero-cred:{user}")


def abort_writes(*, project_id: str = "", path: str = "", user: str = "") -> None:
    """Cancel any in-flight outbound Zotero write affected by a link, file, credential, or permission change."""
    try:
        cur_loop = asyncio.get_running_loop()
    except RuntimeError:
        cur_loop = None
    with _writes_guard:
        for w in _active_writes:
            if w["done"]:
                continue
            hit_proj = bool(project_id) and w["project_id"] == project_id and (not path or w["path"] == path)
            hit_user = bool(user) and (w["owner"] == user or w["actor"] == user) and (not project_id or w["project_id"] == project_id)
            if hit_proj or hit_user:
                w["aborted"] = True
                if w["loop"] is cur_loop:
                    w["task"].cancel()
                else:
                    try:
                        w["loop"].call_soon_threadsafe(w["task"].cancel)
                    except RuntimeError:
                        pass


async def _run_guarded_write[T](project_id: str, path: str, owner: str, actor: str,
                             coro_fn: Callable[[Callable[[], Awaitable[None]], Callable[[], None]], Coroutine[Any, Any, T]],
                             check: Callable[[], None]) -> T:
    """Run one outbound Zotero write so a concurrent revocation cancels it before bytes leave (bytes already on the wire cannot be recalled)."""
    loop = asyncio.get_running_loop()
    entry: dict[str, Any] = {"project_id": project_id, "path": path, "owner": owner, "actor": actor,
                             "loop": loop, "task": None, "aborted": False, "done": False}

    async def _guard() -> None:
        if entry["aborted"]:
            raise HTTPException(409, "The Zotero link or credentials changed meanwhile - sync again")
        await asyncio.to_thread(check)  # it takes the files lock and the DB: never on the event loop
        if entry["aborted"]:
            raise HTTPException(409, "The Zotero link or credentials changed meanwhile - sync again")

    def _done() -> None:
        with _writes_guard:
            entry["done"] = True

    task: asyncio.Task[T] = asyncio.create_task(coro_fn(_guard, _done))
    entry["task"] = task
    with _writes_guard:
        _active_writes.append(entry)
    try:
        return await task
    except asyncio.CancelledError as exc:
        if entry["aborted"]:
            raise HTTPException(409, "The Zotero link or credentials changed meanwhile - sync again") from exc
        raise
    finally:
        with _writes_guard:
            if entry in _active_writes:
                _active_writes.remove(entry)


def get_status(user: str) -> dict[str, Any]:
    con = db.connect()
    try:
        row = con.execute(
            "SELECT zotero_user_id, zotero_username, connected_at, access, key_error FROM zotero_accounts WHERE username=?",
            (user,),
        ).fetchone()
    finally:
        con.close()
    if not row:
        return {"connected": False, "zotero_user_id": "", "zotero_username": "", "connected_at": "", "access": {}, "key_error": ""}
    return {
        "connected": True,
        "zotero_user_id": row["zotero_user_id"],
        "zotero_username": row["zotero_username"],
        "connected_at": row["connected_at"],
        "access": json.loads(row["access"] or "{}"),
        "key_error": row["key_error"],
    }


def _load_creds(user: str) -> tuple[str, str, str]:
    """Return (zotero_user_id, zotero_username, api_key) or raise 400/401."""
    con = db.connect()
    try:
        row = con.execute(
            "SELECT zotero_user_id, zotero_username, api_key_enc FROM zotero_accounts WHERE username=?",
            (user,),
        ).fetchone()
    finally:
        con.close()
    if not row:
        raise HTTPException(400, "Connect your Zotero API key in Settings first")
    api_key = project_git.unseal(row["api_key_enc"])
    if not api_key:
        raise zotero_client.KeyRejected(401, "Stored Zotero API key could not be read - please reconnect in Settings")
    return row["zotero_user_id"], row["zotero_username"], api_key


def _access(user: str) -> dict[str, Any]:
    con = db.connect()
    try:
        row = con.execute("SELECT access FROM zotero_accounts WHERE username=?", (user,)).fetchone()
    finally:
        con.close()
    return json.loads(row["access"] or "{}") if row else {}


async def connect(user: str, api_key: str) -> dict[str, Any]:
    info = await zotero_client.verify_key(api_key)
    sealed = project_git.seal(api_key.strip())
    now = db.now_iso()

    def _save() -> None:
        with _cred_lock(user):
            with db.tx() as con:
                con.execute(
                    "INSERT INTO zotero_accounts(username,zotero_user_id,zotero_username,api_key_enc,connected_at,access,key_error) "
                    "VALUES (?,?,?,?,?,?,'') ON CONFLICT(username) DO UPDATE SET "
                    "zotero_user_id=excluded.zotero_user_id, zotero_username=excluded.zotero_username, "
                    "api_key_enc=excluded.api_key_enc, connected_at=excluded.connected_at, access=excluded.access, key_error=''",
                    (user, info["user_id"], info["username"], sealed, now, json.dumps(info["access"])),
                )
            abort_writes(user=user)

    await asyncio.to_thread(_save)
    return {
        "connected": True,
        "zotero_user_id": info["user_id"],
        "zotero_username": info["username"],
        "connected_at": now,
        "access": info["access"],
        "key_error": "",
    }


def disconnect(user: str) -> dict[str, bool]:
    with _cred_lock(user):
        with db.tx() as con:
            con.execute("DELETE FROM zotero_accounts WHERE username=?", (user,))
        abort_writes(user=user)
    return {"ok": True}


async def list_libraries(user: str) -> dict[str, Any]:
    uid, uname, api_key = await asyncio.to_thread(_load_creds, user)
    access = await asyncio.to_thread(_access, user)
    groups = await zotero_client.list_groups(uid, api_key)
    libraries: list[dict[str, Any]] = []
    if not access or zotero_client._as_dict(access.get("user")).get("library"):
        libraries.append({
            "type": "user",
            "id": uid,
            "name": uname or "My Library",
            "num_items": 0,
        })
    for g in groups:
        libraries.append({
            "type": "group",
            "id": g["id"],
            "name": g["name"],
            "num_items": g["num_items"],
        })
    return {"libraries": libraries}


async def list_collections(user: str, library_type: str, library_id: str) -> dict[str, Any]:
    uid, _, api_key = await asyncio.to_thread(_load_creds, user)
    if library_type == "user" and library_id != uid:
        raise HTTPException(403, "Cannot access another user's personal Zotero library")
    cols = await zotero_client.list_collections(library_type, library_id, api_key)
    return {"collections": cols}


def _bib_header(library_name: str, collection_name: str, now: str) -> str:
    label = f"{library_name} / {collection_name}" if collection_name else library_name
    safe_label = label.replace("\r", " ").replace("\n", " ").strip()
    return f"% Synced from Zotero ({safe_label}) on {now[:19]}Z\n\n" if safe_label else f"% Synced from Zotero on {now[:19]}Z\n\n"


def _require_bib_path(path: str) -> str:
    cleaned = project_files.clean(path, new=False)
    if not cleaned.lower().endswith(".bib"):
        raise HTTPException(400, "Zotero sync targets must end with .bib")
    return cleaned


def _require_project_edit(project_id: str, user: str) -> None:
    con = db.connect()
    try:
        projects.require(con, project_id, user, edit=True)
    finally:
        con.close()


def _mapping(exported: dict[str, Any]) -> str:
    """citekey -> Zotero item key, item version and digest of the text Zotero exported: the base of the next push."""
    out = {}
    for citekey, item in exported["items"].items():
        entries = zotero_bib.parse(item["biblatex"])
        out[citekey] = {"k": item["key"], "v": item["version"], "h": zotero_bib.digest(entries[0]) if entries else ""}
    return json.dumps(out)


def _commit_bib(project_id: str, path: str, payload: bytes, user: str, expected_ver: str, *,
                check_fn: Callable[[Any], None], save_fn: Callable[[Any, str], None]) -> str:
    """Atomically re-check auth/link state, write the .bib file, and update zotero_links under one lock and tx."""
    backups: project_files.Backups = {}
    with project_files.lock(project_id):
        try:
            with db.tx() as con:
                projects.require(con, project_id, user, edit=True)
                check_fn(con)
                row = con.execute("SELECT version FROM project_files WHERE project_id=? AND path=?", (project_id, path)).fetchone()
                if row and expected_ver != row["version"]:
                    raise HTTPException(409, "File exists or changed meanwhile; reload it or choose another name")
                if not row:
                    if expected_ver:
                        raise HTTPException(409, "File removed meanwhile; keep your draft")
                    project_files.check_depth(path)
                v = project_files.put(con, project_id, path, payload, backups)
                owner = project_files.owner_of(con, project_id)
                quota.check_quota(owner, 0, con)
                save_fn(con, v)
        except Exception:
            project_files.undo(backups)
            raise
    projects.notify(project_id)
    return v


def _target_snapshot(project_id: str, path: str, user: str) -> tuple[str, tuple[Any, ...] | None]:
    """Snapshot file version and existing zotero_links identity together so a concurrent unlink blocks a pending import."""
    cols = "linked_by,library_type,library_id,collection_key,last_synced_at"
    with project_files.lock(project_id):
        con = db.connect()
        try:
            con.execute("BEGIN")
            projects.require(con, project_id, user, edit=True, note=False)
            f = con.execute("SELECT version FROM project_files WHERE project_id=? AND path=?", (project_id, path)).fetchone()
            lnk = con.execute(f"SELECT {cols} FROM zotero_links WHERE project_id=? AND path=?", (project_id, path)).fetchone()
        finally:
            con.close()
    return (f["version"] if f else ""), (tuple(lnk) if lnk else None)


async def link_and_sync(project_id: str, user: str, *, path: str, library_type: str, library_id: str,
                        library_name: str = "", collection_key: str = "", collection_name: str = "",
                        version: str = "") -> dict[str, Any]:
    cleaned_path = _require_bib_path(path)
    if (project_id, cleaned_path) in _busy:
        raise HTTPException(409, "A Zotero sync of this file is already running")
    _busy.add((project_id, cleaned_path))
    try:
        existing, existing_link = await asyncio.to_thread(_target_snapshot, project_id, cleaned_path, user)
        if existing and existing != version:  # replacing needs the version the user saw: a save since then asks again
            raise HTTPException(409, {"code": "file_exists", "version": existing, "message": f"{cleaned_path} already exists"})
        uid, uname, api_key = await asyncio.to_thread(_load_creds, user)
        if library_type == "user" and library_id != uid:
            raise HTTPException(403, "Cannot link another user's personal Zotero library")

        exported = await zotero_client.export_biblatex(
            library_type, library_id, api_key, collection_key=collection_key, since_version=0
        )
        now = db.now_iso()
        lib_label = library_name.strip() or (uname or "My Library" if library_type == "user" else f"Group {library_id}")
        col_label = collection_name.strip()
        payload = (_bib_header(lib_label, col_label, now) + exported["biblatex"]).encode("utf-8")
        if len(payload) > MAX_BIB_TXT:
            raise HTTPException(413, "Zotero BibLaTeX export exceeds the 2 MB .bib file limit")
        items_json = _mapping(exported)

        def _check_cred(con: Any) -> None:
            acc = con.execute("SELECT zotero_user_id, api_key_enc FROM zotero_accounts WHERE username=?", (user,)).fetchone()
            if not acc or project_git.unseal(acc["api_key_enc"]) != api_key:
                raise HTTPException(409, "Your Zotero account was disconnected or changed meanwhile - try again")
            if library_type == "user" and acc["zotero_user_id"] != library_id:
                raise HTTPException(409, "Your Zotero account changed meanwhile - try again")
            cur_lnk = con.execute(
                "SELECT linked_by,library_type,library_id,collection_key,last_synced_at FROM zotero_links WHERE project_id=? AND path=?",
                (project_id, cleaned_path),
            ).fetchone()
            if (tuple(cur_lnk) if cur_lnk else None) != existing_link:
                raise HTTPException(409, "The Zotero link of this file changed meanwhile - try again")

        def _record_link(con: Any, written_ver: str) -> None:
            con.execute(
                "INSERT INTO zotero_links(project_id,path,linked_by,library_type,library_id,library_name,"
                "collection_key,collection_name,last_version,last_synced_at,last_file_version,items) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(project_id,path) DO UPDATE SET "
                "linked_by=excluded.linked_by, library_type=excluded.library_type, library_id=excluded.library_id, "
                "library_name=excluded.library_name, collection_key=excluded.collection_key, "
                "collection_name=excluded.collection_name, last_version=excluded.last_version, "
                "last_synced_at=excluded.last_synced_at, last_file_version=excluded.last_file_version, "
                "items=excluded.items, auto_sync=1, direction='pull', last_error=''",
                (project_id, cleaned_path, user, library_type, library_id, lib_label,
                 collection_key.strip(), col_label, int(exported["version"]), now, written_ver, items_json),
            )
            con.execute("UPDATE zotero_accounts SET key_error='' WHERE username=?", (user,))

        written_ver = await asyncio.to_thread(
            _commit_bib, project_id, cleaned_path, payload, user, existing, check_fn=_check_cred, save_fn=_record_link
        )
        return {
            "path": cleaned_path,
            "version": written_ver,
            "item_count": exported["item_count"],
            "last_version": exported["version"],
            "last_synced_at": now,
        }
    finally:
        _busy.discard((project_id, cleaned_path))


def _link_state(project_id: str, path: str, user: str, *, background: bool = False, force: bool = False) -> tuple[dict[str, Any], str, bytes] | None:
    """The link, the file's current version and, when a push may follow, its raw bytes — read together under one lock and snapshot."""
    with project_files.lock(project_id):
        con = db.connect()
        try:
            con.execute("BEGIN")
            projects.require(con, project_id, user, edit=True, note=False)
            lnk = con.execute("SELECT * FROM zotero_links WHERE project_id=? AND path=?", (project_id, path)).fetchone()
            if not lnk:
                raise HTTPException(404, "This file is not linked to Zotero")
            if background and not lnk["auto_sync"]:
                return None
            f = con.execute("SELECT version FROM project_files WHERE project_id=? AND path=?", (project_id, path)).fetchone()
        finally:
            con.close()
        ver = f["version"] if f else ""
        pushing = not force and lnk["direction"] == "both" and ver and ver != lnk["last_file_version"]
        raw = project_files.read(project_id, path) if pushing else b""
    return dict(lnk), ver, raw


def _check_link_con(con: Any, project_id: str, path: str, link: dict[str, Any], api_key: str, *,
                    actor: str, push: bool = False, background: bool = False, file_ver: str | None = None) -> None:
    """Verify link, key, actor + linker editor rights, archive state, auto_sync, and file version in one snapshot."""
    cols = ("linked_by", "library_type", "library_id", "collection_key", "last_synced_at")
    now = con.execute(f"SELECT {','.join(cols)}, direction, auto_sync FROM zotero_links WHERE project_id=? AND path=?",
                      (project_id, path)).fetchone()
    if not now or tuple(now)[:-2] != tuple(link[c] for c in cols) or (push and now["direction"] != "both") or (background and not now["auto_sync"]):
        raise HTTPException(409, "The Zotero link of this file changed meanwhile - sync again")
    acc = con.execute("SELECT zotero_user_id, api_key_enc FROM zotero_accounts WHERE username=?", (link["linked_by"],)).fetchone()
    if not acc or project_git.unseal(acc["api_key_enc"]) != api_key:
        raise HTTPException(409, f"{link['linked_by']} disconnected or replaced their Zotero key meanwhile - sync again")
    if link["library_type"] == "user" and acc["zotero_user_id"] != link["library_id"]:
        raise HTTPException(403, f"The Zotero account of {link['linked_by']} changed - link the file again")
    projects.require(con, project_id, actor, edit=True, note=False)
    if link["linked_by"] != actor:
        try:
            projects.require(con, project_id, link["linked_by"], edit=True, note=False)
        except HTTPException as exc:
            if exc.status_code in (403, 404):
                raise HTTPException(403, f"{link['linked_by']} can no longer edit this project - link the file again") from exc
            raise
    if file_ver is not None:
        f = con.execute("SELECT version FROM project_files WHERE project_id=? AND path=?", (project_id, path)).fetchone()
        if (f["version"] if f else "") != file_ver:
            raise HTTPException(409, "The file changed meanwhile - sync again")


def _check_link(project_id: str, path: str, link: dict[str, Any], api_key: str, *,
                actor: str, push: bool = False, background: bool = False, file_ver: str | None = None) -> None:
    with project_files.lock(project_id), _cred_lock(link["linked_by"]):
        con = db.connect()
        try:
            con.execute("BEGIN")
            _check_link_con(con, project_id, path, link, api_key, actor=actor, push=push, background=background, file_ver=file_ver)
        finally:
            con.close()


def _save_link(project_id: str, path: str, user: str, link: dict[str, Any] | None = None, **cols: Any) -> None:
    """Update link columns after a successful step; a working sync also clears the error states.

    link: only if the row is still that link (a relink meanwhile keeps its own baseline)."""
    same = ("linked_by", "library_type", "library_id", "collection_key", "last_synced_at") if link else ()
    with db.tx() as con:
        sets = ", ".join(f"{k}=?" for k in cols)
        cond = "".join(f" AND {k}=?" for k in same)
        cur = con.execute(f"UPDATE zotero_links SET {sets}, last_error='' WHERE project_id=? AND path=?{cond}",
                          (*cols.values(), project_id, path, *(link[k] for k in same if link)))
        if cur.rowcount:
            con.execute("UPDATE zotero_accounts SET key_error='' WHERE username=?", (user,))


def _set_error(project_id: str, path: str, user: str, error: str, key_error: bool, link: dict[str, Any] | None, started: str) -> bool:
    """Record a failed sync on the link it ran for (not on one recreated meanwhile); True when members should repaint."""
    with db.tx() as con:
        if key_error:  # a key connected after this sync started is not the one Zotero refused
            con.execute("UPDATE zotero_accounts SET key_error=? WHERE username=? AND connected_at<?", (error, user, started))
        row = con.execute("SELECT last_error, last_synced_at, library_id, collection_key FROM zotero_links WHERE project_id=? AND path=?",
                          (project_id, path)).fetchone()
        if not row or row[0] == error or (link and tuple(row)[1:] != (link["last_synced_at"], link["library_id"], link["collection_key"])):
            return False
        con.execute("UPDATE zotero_links SET last_error=? WHERE project_id=? AND path=?", (error, project_id, path))
    return True


def _same_text(entry: dict[str, Any], biblatex: str) -> bool:
    """Same type and the same field values as written: only then is a vanished key plus a new one a pure rename."""
    other = zotero_bib.parse(biblatex)
    return bool(other) and other[0]["type"] == entry["type"] and zotero_bib.raw(other[0]) == zotero_bib.raw(entry)


def _norm_doi(raw: str) -> str:
    return re.sub(r"^https?://(?:dx\.)?doi\.org/", "", raw.strip(), flags=re.IGNORECASE).strip().lower()


def _title_year(entry: dict[str, Any]) -> tuple[str, str]:
    fields = zotero_bib.plain(entry)
    year = re.search(r"\d{4}", fields.get("date") or fields.get("year") or "")
    return re.sub(r"\W+", "", fields.get("title", "")).lower(), year.group(0) if year else ""


def _creator_ids(entry: dict[str, Any]) -> list[tuple[str, str, str, str]]:
    out: list[tuple[str, str, str, str]] = []
    for role in zotero_bib.CREATORS:
        if val := entry["fields"].get(role):
            for c in zotero_bib.names(val, role):
                if "name" in c:
                    n = re.sub(r"\W+", "", c["name"]).lower()
                    if n:
                        out.append((role, "literal", n, ""))
                else:
                    ln, fn = re.sub(r"\W+", "", c.get("lastName", "")).lower(), re.sub(r"\W+", "", c.get("firstName", "")).lower()
                    if ln or fn:
                        out.append((role, "person", ln, fn))
    return out


def _same_title_year(entry: dict[str, Any], biblatex: str) -> bool:
    other = zotero_bib.parse(biblatex)
    if not other:
        return False
    (ta, ya), (tb, yb) = _title_year(entry), _title_year(other[0])
    return bool(ta) and ta == tb and (not ya or not yb or ya == yb)


def _same_work(entry: dict[str, Any], biblatex: str) -> bool:
    """Identity check for citation reuse and swap detection: identical entry or DOI; else title, exact year and full creators."""
    if _same_text(entry, biblatex):
        return True
    other = zotero_bib.parse(biblatex)
    if not other:
        return False
    fa, fb = zotero_bib.plain(entry), zotero_bib.plain(other[0])
    da, db_ = _norm_doi(fa.get("doi", "")), _norm_doi(fb.get("doi", ""))
    if da and db_:
        return da == db_
    (ta, ya), (tb, yb) = _title_year(entry), _title_year(other[0])
    if not ta or ta != tb or not ya or ya != yb:
        return False
    ca, cb = _creator_ids(entry), _creator_ids(other[0])
    return bool(ca) and ca == cb


def _creators(entry: dict[str, Any], keep: list[dict[str, Any]], types: set[str]) -> list[dict[str, Any]]:
    """Creators of the changed types from the entry, the others as Zotero has them."""
    fields = entry["fields"]
    new = [c for t in zotero_bib.CREATORS if t in types and t in fields for c in zotero_bib.names(fields[t], t)]
    return new + [c for c in keep if c.get("creatorType") not in types]


async def _push(project_id: str, path: str, owner: str, actor: str, link: dict[str, Any], raw_bytes: bytes, version: str,
                api_key: str, *, background: bool = False) -> int:
    """Write the local edits of a two-way linked file to Zotero; returns how many items changed there.

    Everything is checked before the first write: an edit Zotero cannot hold, or an item changed on both sides,
    stops the sync with a message instead of losing one side."""
    lt, lid, col = link["library_type"], link["library_id"], link["collection_key"]
    if not zotero_client.can_write(await asyncio.to_thread(_access, owner), lt, lid):
        raise HTTPException(403, "Your Zotero API key has no write access to this library")
    def blocked(problems: list[str]) -> HTTPException:
        return HTTPException(409, {"code": "push_blocked", "message": "Not synced to Zotero: " + "; ".join(problems[:5]), "version": version})
    if not link["items"]:
        raise blocked(["sync from Zotero once to build a baseline before pushing local edits"])
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise blocked(["the file is not valid UTF-8 - save it as UTF-8 first"]) from exc
    try:
        entries = [e for e in zotero_bib.parse(text, strict=True) if e["key"]]
    except ValueError as exc:  # read to the end of the file, the rest would look deleted
        raise blocked([f"the file has an unclosed entry near: {exc}"]) from exc
    local = {e["key"]: e for e in entries}
    if len(local) < len(entries):
        raise blocked(["a citation key is used twice in the file"])
    mapping: dict[str, dict[str, Any]] = json.loads(link["items"])
    now = await zotero_client.export_biblatex(lt, lid, api_key, collection_key=col)
    by_item = {v["key"]: v for v in now["items"].values()}
    gone = {ck: m for ck, m in mapping.items() if ck not in local}
    problems: list[str] = []
    edits: list[tuple[str, dict[str, Any], dict[str, Any], set[str], dict[str, Any]]] = []  # citekey, mapping, entry, changed, base
    creates: list[dict[str, Any]] = []
    adopt: list[tuple[str, dict[str, Any], dict[str, Any], bool]] = []  # citekey, zotero item, local entry, was_mapped
    for ck, e in local.items():
        m = mapping.get(ck)
        if m and zotero_bib.digest(e) == m["h"]:
            continue
        if not m:
            if ck in now["items"]:  # in Zotero but not mapped: created/renamed by a sync whose answer got lost, or added there
                z = now["items"][ck]
                if not _same_title_year(e, z["biblatex"]):  # title and year: Zotero rewrites year as date
                    problems.append(f"@{ck} exists in Zotero as a different work")
                    continue
                adopt.append((ck, z, e, False))  # adopted only if it matches field by field: which side changed is unknown
                continue
            matches = [g for g, gm in gone.items() if gm["k"] in by_item and by_item[gm["k"]]["version"] == gm["v"] and _same_text(e, by_item[gm["k"]]["biblatex"])]
            if len(matches) == 1:
                edits.append((ck, gone.pop(matches[0]), e, {"citationKey"}, e))
            else:
                creates.append(e)
            continue
        z = by_item.get(m["k"])
        if not z:
            problems.append(f"@{ck} was changed in Zotero too")
            continue
        if z["version"] != m["v"]:  # may be a PATCH whose response was lost: reconcile only on exact lossless match with same key
            adopt.append((ck, z, e, True))
            continue
        base = zotero_bib.parse(z["biblatex"])[0]
        if base["key"] != ck:
            problems.append(f"@{ck} was changed in Zotero too")
            continue
        swapped_exact = not _same_text(e, z["biblatex"]) and (
            any(_same_text(other, z["biblatex"]) for ock, other in local.items() if ock != ck)
            or any(_same_text(e, oz["biblatex"]) for ok, oz in by_item.items() if ok != m["k"])
        )
        swapped_work = not _same_work(e, z["biblatex"]) and (
            any(_same_work(other, z["biblatex"]) for ock, other in local.items() if ock != ck)
            or any(_same_work(e, oz["biblatex"]) for ok, oz in by_item.items() if ok != m["k"])
        )
        if swapped_exact or swapped_work:
            problems.append(f"@{ck} looks like a swapped or reused citation key - rename it in Zotero")
            continue
        if base["type"] != e["type"]:
            problems.append(f"@{ck}: Zotero cannot change the entry type")
            continue
        a, b = zotero_bib.raw(base), zotero_bib.raw(e)
        if changed := {k for k in a.keys() | b.keys() if a.get(k) != b.get(k)}:
            edits.append((ck, m, e, changed, base))
    for ck, z, e, was_mapped in adopt:
        base = zotero_bib.parse(z["biblatex"])[0]
        template = await zotero_client.item_template(zotero_bib.TYPES.get(base["type"], "document"), api_key)
        # Compare raw values mapped by Zotero target field (allows lossless year/date and alias equivalence without stripping braces/LaTeX).
        (bz, bu), (ez, eu) = zotero_bib.to_zotero(base, template, use_raw=True), zotero_bib.to_zotero(e, template, use_raw=True)
        a, b = zotero_bib.raw(base), zotero_bib.raw(e)
        people = lambda x: _creators(x, [], set(zotero_bib.CREATORS))  # noqa: E731
        has_lossy = any(zotero_bib.lossy(v, creator=(k in zotero_bib.CREATORS)) for k, v in e["fields"].items() if a.get(k) != b.get(k))
        if base["key"] != ck or base["type"] != e["type"] or bz != ez or people(base) != people(e) or has_lossy or any(a.get(n) != b.get(n) for n in {*bu, *eu}):
            problems.append(f"@{ck} was changed in Zotero too" if was_mapped else
                            f"@{ck} differs from the Zotero entry with that key: edit it there or replace this file with Zotero")
        else:
            for old_ck in [g for g, gm in gone.items() if gm["k"] == z["key"]]:  # lost rename answer: drop the old key
                gone.pop(old_ck, None)
                mapping.pop(old_ck, None)
            mapping[ck] = {"k": z["key"], "v": z["version"], "h": zotero_bib.digest(e)}
    removes = []
    for ck, m in gone.items():
        if m["k"] not in by_item:
            continue  # removed in Zotero too
        if by_item[m["k"]]["version"] != m["v"]:
            problems.append(f"@{ck} was deleted here but changed in Zotero")
        elif not col:  # a missing entry may be a slip in the text: Zotero data is only deleted in Zotero
            problems.append(f"@{ck} was deleted here: delete it in Zotero")
        else:
            removes.append((ck, m))
    if removes and creates:  # a renamed key with edited fields in a collection would detach the old item and lose its attachments/notes
        problems.append("entries were both removed and added in one sync - rename keys without other edits, or sync removals and additions separately")
    if not (edits or creates or removes or problems):
        return 0

    current = await zotero_client.get_items(lt, lid, api_key, [m["k"] for _, m, _, _, _ in edits] + [m["k"] for _, m in removes])
    patches: list[tuple[str, dict[str, Any], dict[str, Any], dict[str, Any] | None]] = []  # citekey, mapping, fields, entry
    for ck, m, e, changed, base in edits:
        cur = current.get(m["k"])
        if not cur or cur["version"] != m["v"]:
            problems.append(f"@{ck} was changed in Zotero too")
            continue
        data = cur["data"]
        template = await zotero_client.item_template(str(data.get("itemType") or "document"), api_key)
        (was, was_unknown), (now_z, now_unknown) = zotero_bib.to_zotero(base, template), zotero_bib.to_zotero(e, template)
        fields = {k: now_z.get(k, "") for k in was.keys() | now_z.keys() if was.get(k, "") != now_z.get(k, "")}  # by Zotero field: aliases never clash
        unknown = sorted(({*was_unknown, *now_unknown} & changed) | (set(now_unknown) - set(was_unknown)))
        if unknown:
            problems.append(f"@{ck}: Zotero has no field for {', '.join(unknown)}")
        if lossy_fields := sorted(n for n in changed if n in e["fields"] and zotero_bib.lossy(e["fields"][n], creator=(n in zotero_bib.CREATORS))):
            problems.append(f"@{ck}: Zotero cannot keep LaTeX commands, math or protective braces in {', '.join(lossy_fields)}")
        if types := changed & set(zotero_bib.CREATORS):
            new_creators = _creators(e, data.get("creators") or [], types)
            if new_creators != (data.get("creators") or []):
                fields["creators"] = new_creators
        if "citationKey" in changed:
            if "citationKey" not in template:
                problems.append(f"@{ck}: Zotero cannot store this citation key")
            fields["citationKey"] = ck
        elif fields and not data.get("citationKey"):  # pin unpinned key so Zotero's exporter keeps it after title/author/year edits
            if "citationKey" in template:
                fields["citationKey"] = ck
            elif fields.keys() & {"title", "date", "creators"}:
                problems.append(f"@{ck}: Zotero would regenerate this unpinned citation key - pin it in Zotero first")
        if fields:
            patches.append((ck, m, fields, e))
    for ck, m in removes:
        cur = current.get(m["k"])
        if not cur or cur["version"] != m["v"]:
            problems.append(f"@{ck} was deleted here but changed in Zotero")
            continue
        cols = cur["data"].get("collections") or []
        patches.append((ck, m, {"collections": [c for c in cols if c != col]}, None))
    new_items = []
    for e in creates:
        if e["type"] not in zotero_bib.TYPES:
            problems.append(f"@{e['key']}: Zotero has no type for @{e['type']}")
            continue
        template = await zotero_client.item_template(zotero_bib.TYPES[e["type"]], api_key)
        fields, unknown = zotero_bib.to_zotero(e, template)
        if unknown:
            problems.append(f"@{e['key']}: Zotero has no field for {', '.join(unknown)}")
        if lossy_fields := sorted(n for n, v in e["fields"].items() if zotero_bib.lossy(v, creator=(n in zotero_bib.CREATORS))):
            problems.append(f"@{e['key']}: Zotero cannot keep LaTeX commands, math or protective braces in {', '.join(lossy_fields)}")
        item = {**template, **fields, "creators": _creators(e, [], set(zotero_bib.CREATORS)), "collections": [col] if col else []}
        if "citationKey" in template:
            item["citationKey"] = e["key"]
        new_items.append(item)
    if problems:
        raise blocked(problems)

    done = 0
    # Final locked-snapshot check + revocation cancel fence around each outbound write (bytes already on the wire cannot be recalled).
    check = lambda: _check_link(project_id, path, link, api_key, actor=actor, push=True, background=background, file_ver=version)  # noqa: E731
    for ck, m, fields, entry in patches:
        def _do_patch(guard: Callable[[], Awaitable[None]], done_cb: Callable[[], None],
                      k: str = m["k"], v: int = m["v"], f: dict[str, Any] = fields) -> Coroutine[Any, Any, int]:
            return zotero_client.patch_item(lt, lid, api_key, k, v, f, before_send=guard, after_send=done_cb)

        item_version = await _run_guarded_write(project_id, path, owner, actor, _do_patch, check)
        mapping.pop(next((g for g, gm in mapping.items() if gm["k"] == m["k"]), ck), None)
        if entry is not None:
            mapping[ck] = {"k": m["k"], "v": item_version, "h": zotero_bib.digest(entry)}
        done += 1
        await asyncio.to_thread(_save_link, project_id, path, owner, link, items=json.dumps(mapping))
    for i in range(0, len(creates), 50):
        def _do_create(guard: Callable[[], Awaitable[None]], done_cb: Callable[[], None],
                       batch: list[dict[str, Any]] = new_items[i:i + 50]) -> Coroutine[Any, Any, tuple[list[dict[str, Any] | None], str]]:
            return zotero_client.create_items(lt, lid, api_key, batch, before_send=guard, after_send=done_cb)

        made, refusal = await _run_guarded_write(project_id, path, owner, actor, _do_create, check)
        batch_done = 0
        for e, got in zip(creates[i:i + 50], made, strict=True):
            if got:
                mapping[e["key"]] = {"k": got["key"], "v": got["version"], "h": zotero_bib.digest(e)}
                done += 1
                batch_done += 1
        if batch_done:
            await asyncio.to_thread(_save_link, project_id, path, owner, link, items=json.dumps(mapping))
        if refusal:
            raise HTTPException(422, f"Zotero rejected a new entry: {refusal}")
    return done


async def _sync_once(project_id: str, path: str, user: str, link: dict[str, Any], cur_ver: str, raw_bytes: bytes, *,
                     force: bool, background: bool, seen: str = "") -> dict[str, Any]:
    owner = link["linked_by"]  # a link always syncs with the key of the member who made it, whoever starts the sync
    uid, _, api_key = await asyncio.to_thread(_load_creds, owner)
    await asyncio.to_thread(_check_link, project_id, path, link, api_key, actor=user, background=background)
    if link["library_type"] == "user" and link["library_id"] != uid:
        raise HTTPException(403, f"The Zotero account of {owner} changed - link the file again")
    if force and cur_ver and seen != cur_ver:  # forced replace requires the exact file version the user confirmed
        raise HTTPException(409, {"code": "version_mismatch", "version": cur_ver,
                                  "message": "The file changed meanwhile - check it before replacing it with Zotero"})
    modified = bool(cur_ver and link["last_file_version"] and cur_ver != link["last_file_version"])
    pushed = 0
    if modified and not force:
        if link["direction"] != "both":
            raise HTTPException(409, {"code": LOCAL_CHANGES, "version": cur_ver,
                                      "message": "This file was edited locally since the last Zotero sync. Overwrite with Zotero?"})
        pushed = await _push(project_id, path, owner, user, link, raw_bytes, cur_ver, api_key, background=background)
    since = 0 if (force or modified or not cur_ver or not link["items"]) else int(link["last_version"])
    exported = await zotero_client.export_biblatex(
        link["library_type"], link["library_id"], api_key, collection_key=link["collection_key"], since_version=since,
    )
    now = db.now_iso()
    if exported["unchanged"]:
        await asyncio.to_thread(_check_link, project_id, path, link, api_key, actor=user, background=background)
        await asyncio.to_thread(_save_link, project_id, path, owner, link, last_synced_at=now)
        if not background or link["last_error"]:
            await asyncio.to_thread(projects.notify, project_id)
        return {"unchanged": True, "path": path, "version": cur_ver, "item_count": 0, "pushed": 0, "last_synced_at": now}

    payload = (_bib_header(link["library_name"], link["collection_name"], now) + exported["biblatex"]).encode("utf-8")
    if len(payload) > MAX_BIB_TXT:
        raise HTTPException(413, "Zotero BibLaTeX export exceeds the 2 MB .bib file limit")
    items_json = _mapping(exported)

    def _check_pull(con: Any) -> None:
        _check_link_con(con, project_id, path, link, api_key, actor=user, background=background)

    def _save_pull(con: Any, written_ver: str) -> None:
        con.execute(
            "UPDATE zotero_links SET last_version=?, last_synced_at=?, last_file_version=?, items=?, last_error='' "
            "WHERE project_id=? AND path=?",
            (int(exported["version"]), now, written_ver, items_json, project_id, path),
        )
        con.execute("UPDATE zotero_accounts SET key_error='' WHERE username=?", (owner,))

    written_ver = await asyncio.to_thread(
        _commit_bib, project_id, path, payload, user, cur_ver, check_fn=_check_pull, save_fn=_save_pull
    )
    return {"unchanged": False, "path": path, "version": written_ver, "item_count": exported["item_count"],
            "pushed": pushed, "last_synced_at": now}


async def _sync(project_id: str, path: str, user: str, *, force: bool = False, background: bool = False, seen: str = "") -> dict[str, Any]:
    if (project_id, path) in _busy:
        if background:
            return {"skipped": True}
        raise HTTPException(409, "A Zotero sync of this file is already running")
    _busy.add((project_id, path))
    owner, link, started = (user if background else ""), None, db.now_iso()  # the background sync runs as the linker
    try:
        state = await asyncio.to_thread(_link_state, project_id, path, user, background=background, force=force)
        if state is None:
            return {"skipped": True}
        link, cur_ver, raw_bytes = state
        owner = link["linked_by"]
        return await _sync_once(project_id, path, user, link, cur_ver, raw_bytes, force=force, background=background, seen=seen)
    except HTTPException as exc:
        detail = exc.detail
        if not owner or (isinstance(detail, dict) and detail.get("code") == "version_mismatch"):
            raise  # non-editor or stale replace confirmation: not the file's sync state
        error = detail.get("code") if isinstance(detail, dict) and detail.get("code") == LOCAL_CHANGES else (
            str(detail.get("message")) if isinstance(detail, dict) else str(detail))
        if await asyncio.to_thread(_set_error, project_id, path, owner, error, isinstance(exc, zotero_client.KeyRejected), link, started):
            await asyncio.to_thread(projects.notify, project_id)
        raise
    finally:
        _busy.discard((project_id, path))


async def sync_link(project_id: str, user: str, *, path: str, force: bool = False, version: str = "") -> dict[str, Any]:
    return await _sync(project_id, _require_bib_path(path), user, force=force, seen=version)


def _auto_links() -> list[tuple[str, str, str]]:
    con = db.connect()
    try:
        return [(r[0], r[1], r[2]) for r in con.execute(
            "SELECT project_id, path, linked_by FROM zotero_links WHERE auto_sync=1 ORDER BY last_synced_at, project_id, path")]
    finally:
        con.close()


async def auto_sync_loop() -> None:
    """Every AUTO_SYNC_SECONDS: sync each auto-synced file with the key of the member who linked it."""
    global _auto_cursor
    while True:
        await asyncio.sleep(AUTO_SYNC_SECONDS)
        try:
            wait = zotero_client.backoff_until() - time.monotonic()
            if wait > 0:
                await asyncio.sleep(min(wait, AUTO_SYNC_SECONDS))
            links = await asyncio.to_thread(_auto_links)
            if _auto_cursor and links:
                keys = [(p, path) for p, path, _ in links]
                if _auto_cursor in keys:
                    idx = (keys.index(_auto_cursor) + 1) % len(links)
                    links = links[idx:] + links[:idx]
            for project_id, path, user in links:
                if time.monotonic() < zotero_client.backoff_until():
                    break  # Zotero asked to back off: resume from the next link on the following round
                _auto_cursor = (project_id, path)
                try:
                    await _sync(project_id, path, user, background=True)
                except HTTPException as exc:
                    if exc.status_code == 429:
                        break
        except Exception:
            log.exception("zotero auto sync round failed")


def update_link(project_id: str, user: str, *, path: str, auto_sync: bool | None, direction: str | None) -> dict[str, bool]:
    cleaned_path = _require_bib_path(path)
    with project_files.lock(project_id):
        with db.tx() as con:
            projects.require(con, project_id, user, edit=True)
            lnk = con.execute("SELECT linked_by, library_type, library_id, items FROM zotero_links WHERE project_id=? AND path=?",
                              (project_id, cleaned_path)).fetchone()
            if not lnk:
                raise HTTPException(404, "This file is not linked to Zotero")
            if lnk["linked_by"] != user:  # the background sync uses the key of whoever linked the file
                raise HTTPException(403, f"Only {lnk['linked_by']} can change how this file syncs")
            acc = con.execute("SELECT access FROM zotero_accounts WHERE username=?", (user,)).fetchone()
            if direction == "both" and not zotero_client.can_write(json.loads(acc["access"] or "{}") if acc else {},
                                                                   lnk["library_type"], lnk["library_id"]):
                raise HTTPException(403, "Your Zotero API key has no write access to this library")
            if direction == "both" and not lnk["items"]:
                raise HTTPException(409, "Sync this file from Zotero once before turning on two-way sync")
            con.execute("UPDATE zotero_links SET auto_sync=COALESCE(?, auto_sync), direction=COALESCE(?, direction) "
                        "WHERE project_id=? AND path=?",
                        (None if auto_sync is None else int(auto_sync), direction, project_id, cleaned_path))
        if auto_sync is False or direction == "pull":
            abort_writes(project_id=project_id, path=cleaned_path)
    projects.notify(project_id)
    return {"ok": True}


def unlink(project_id: str, user: str, *, path: str) -> dict[str, bool]:
    cleaned_path = _require_bib_path(path)
    with project_files.lock(project_id):
        with db.tx() as con:
            projects.require(con, project_id, user, edit=True)
            cur = con.execute("DELETE FROM zotero_links WHERE project_id=? AND path=?", (project_id, cleaned_path))
            if not cur.rowcount:
                raise HTTPException(404, "This file is not linked to Zotero")
        abort_writes(project_id=project_id, path=cleaned_path)
    projects.notify(project_id)
    return {"ok": True}


async def search(user: str, *, query: str, library_type: str = "all", library_id: str = "",
                 collection_key: str = "", limit: int = 25) -> dict[str, Any]:
    q = query.strip()
    if not q:
        return {"items": []}
    uid, uname, api_key = await asyncio.to_thread(_load_creds, user)
    capped = max(1, min(limit, 50))

    if library_type == "all":
        groups = await zotero_client.list_groups(uid, api_key)
        targets: list[tuple[str, str, str]] = [("user", uid, uname or "My Library")]
        for g in groups[:10]:
            targets.append(("group", g["id"], g["name"]))
        sem = asyncio.Semaphore(4)

        async def _one(lt: str, lid: str, lname: str) -> list[dict[str, Any]]:
            async with sem:
                try:
                    rows = await zotero_client.search_items(lt, lid, api_key, q, limit=min(15, capped))
                except HTTPException as exc:
                    if exc.status_code in (403, 404):
                        return []
                    raise
                for r in rows:
                    r["library_name"] = lname
                return rows

        batches = await asyncio.gather(*(_one(lt, lid, lname) for lt, lid, lname in targets))
        merged = [item for batch in batches for item in batch]
        return {"items": merged[:capped]}

    if library_type == "user" and library_id != uid:
        raise HTTPException(403, "Cannot search another user's personal Zotero library")
    rows = await zotero_client.search_items(
        library_type, library_id, api_key, q, collection_key=collection_key, limit=capped
    )
    return {"items": rows}


async def item_biblatex(user: str, library_type: str, library_id: str, item_key: str) -> dict[str, str]:
    """One item as BibLaTeX for an editor that saves its own text (global .bib modules)."""
    uid, _, api_key = await asyncio.to_thread(_load_creds, user)
    if library_type == "user" and library_id != uid:
        raise HTTPException(403, "Cannot read another user's personal Zotero library")
    fetched = await zotero_client.get_item_biblatex(library_type, library_id, item_key, api_key)
    return {"key": fetched["citekey"], "biblatex": fetched["biblatex"]}


def _yaml_has_bib_key(text: str, citekey: str) -> bool:
    """True when a Hayagriva .yaml/.yml file defines `citekey` as a top-level mapping entry."""
    try:
        import yaml
        data = yaml.load(text, Loader=yaml.BaseLoader)  # BaseLoader keeps all keys as strings (YAML 1.1 `on`/`no`/`1984` stay strings)
        return isinstance(data, dict) and citekey in data and isinstance(data[citekey], dict)
    except Exception:
        pass
    lines = [ln for ln in text.splitlines() if ln.strip() and not ln.lstrip().startswith("#") and ln.strip() != "---"]
    if not lines:
        return False
    first = lines[0].lstrip()
    if first.startswith("{"):  # flow-style root mapping: {smith2024: {type: article, ...}}
        return bool(re.search(rf"""(?:^|[\{{,\s])(['"]?){re.escape(citekey)}\1\s*:\s*\{{""", text))
    base = len(lines[0]) - len(first)
    for i, line in enumerate(lines):
        if len(line) - len(line.lstrip()) != base:
            continue
        m = re.match(r"""^(['"]?)([^:\s#'"]+)\1\s*:(.*)$""", line[base:])
        if not m or m.group(2) != citekey:
            continue
        rest = m.group(3).strip()
        if rest.startswith("{"):
            return True
        if rest and not rest.startswith("#"):
            continue
        if i + 1 < len(lines) and (len(lines[i + 1]) - len(lines[i + 1].lstrip())) > base and ":" in lines[i + 1]:
            return True
    return False


async def cite_into_project(project_id: str, user: str, *, library_type: str, library_id: str,
                            item_key: str, bib_path: str) -> dict[str, Any]:
    cleaned_path = _require_bib_path(bib_path)
    await asyncio.to_thread(_require_project_edit, project_id, user)
    uid, _, api_key = await asyncio.to_thread(_load_creds, user)
    if library_type == "user" and library_id != uid:
        raise HTTPException(403, "Cannot cite from another user's personal Zotero library")

    fetched = await zotero_client.get_item_biblatex(library_type, library_id, item_key, api_key)
    citekey = fetched["citekey"]
    entry_text = fetched["biblatex"]

    def _validate_bib(path: str, raw: bytes) -> str:
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise HTTPException(409, f"{path} is not valid UTF-8 - save it as UTF-8 before adding citations") from exc
        try:
            zotero_bib.parse(text, strict=True, allow_macros=True)
        except ValueError as exc:
            raise HTTPException(409, f"{path} has a BibLaTeX syntax error near: {exc} - fix it before adding citations") from exc
        return text

    def _append() -> tuple[dict[str, Any], str | None]:
        backups: project_files.Backups = {}
        with project_files.lock(project_id):
            try:
                with db.tx() as con:
                    projects.require(con, project_id, user, edit=True)
                    target_raw: bytes | None = None
                    reusable: list[tuple[str, str, bytes]] = []
                    # Inspect EVERY project bibliography file (and every entry in each) before reusing or appending.
                    for pf in con.execute("SELECT path, version FROM project_files WHERE project_id=? ORDER BY path", (project_id,)).fetchall():
                        op, ov = pf["path"], pf["version"]
                        low = op.lower()
                        if op == cleaned_path:
                            target_raw = project_files.read(project_id, op)
                            scan_raw = target_raw
                        elif low.endswith((".bib", ".yaml", ".yml")):
                            scan_raw = project_files.read(project_id, op)
                        else:
                            continue
                        if low.endswith(".bib"):
                            macro_keys: set[str] = set()
                            matches = [e for e in zotero_bib.parse(scan_raw.decode("utf-8", errors="replace"), macro_keys=macro_keys) if e["key"] == citekey]
                            if len(matches) > 1:
                                raise HTTPException(409, f"@{citekey} appears multiple times in {op} - remove the duplicate first")
                            if len(matches) == 1:
                                if citekey in macro_keys or not _same_work(matches[0], entry_text):
                                    raise HTTPException(409, f"@{citekey} in {op} is a different work - rename one of the two citation keys first")
                                reusable.append((op, ov, scan_raw))
                        elif low.endswith((".yaml", ".yml")):
                            if _yaml_has_bib_key(scan_raw.decode("utf-8", errors="replace"), citekey):
                                raise HTTPException(409, f"@{citekey} already exists in {op} - rename one of the two citation keys or cite it from {op}")
                    if len(reusable) > 1:
                        raise HTTPException(409, f"@{citekey} exists in multiple bibliography files ({', '.join(p for p, _, _ in reusable)}) - remove the duplicate first")
                    if len(reusable) == 1:
                        rp, rv, rraw = reusable[0]
                        _validate_bib(rp, rraw)
                        return {"key": citekey, "bib_path": rp, "added": False, "version": rv}, None
                    if target_raw is not None:
                        target_text = _validate_bib(cleaned_path, target_raw)
                        if con.execute("SELECT 1 FROM zotero_links WHERE project_id=? AND path=?", (project_id, cleaned_path)).fetchone():
                            raise HTTPException(409, "This .bib mirrors a Zotero library: add the item there, or cite into another .bib")
                        new_text = (target_text.rstrip() + "\n\n" if target_text.strip() else "") + entry_text + "\n"
                    else:
                        project_files.check_depth(cleaned_path)
                        new_text = entry_text + "\n"
                    data = new_text.encode("utf-8")
                    v = project_files.put(con, project_id, cleaned_path, data, backups)
                    owner = project_files.owner_of(con, project_id)
                    quota.check_quota(owner, 0, con)
            except Exception:
                project_files.undo(backups)
                raise
        return {
            "key": citekey,
            "bib_path": cleaned_path,
            "added": True,
            "version": v,
        }, owner

    result, owner = await asyncio.to_thread(_append)
    if owner is not None:
        await asyncio.to_thread(projects.notify, project_id)
    return result
