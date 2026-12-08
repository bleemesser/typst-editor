"""Yjs-compatible sync server in Python (pycrdt).

Write-behind persistence:
  WS updates only mark rooms dirty; a background flusher persists dirty rooms
  every WRITE_BEHIND_FLUSH_SECONDS and on last disconnect. A `kill -9` loses
  at most WRITE_BEHIND_FLUSH_SECONDS of edits (see the constant below).

No synchronous DB access runs on the event loop in the WS hot path:
  initial checks, room load, role/session/trash rechecks and the final save
  all go through `asyncio.to_thread`. Role, trash status and session live in
  room state and are invalidated on share/unshare/delete/logout.
"""
from __future__ import annotations

import asyncio
import difflib
import logging
import re
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import HTTPException, WebSocket
from fastapi.websockets import WebSocketDisconnect
from pycrdt import Doc, Text

from backend import auth, db
from backend.constants import AWARE_MAX, CACHE_TTL, MAX_TXT, ROOMS_MAX, SESSION_RECHECK_TTL
from backend.services.locks import _named_lock

log = logging.getLogger("typst.sync")


MSG_SYNC = 0
MSG_AWARENESS = 1
MSG_SAVE_STATE = 4  # server to client: [4][varUint SAVE_*], sent on change and on connect when not SAVE_OK
STEP1 = 0
STEP2 = 1
UPDATE = 2
SAVE_OK = 0
SAVE_QUOTA = 1  # the owner is over quota: edits that grow storage stay unsaved

# Max loss window on a hard crash (the documented kill -9 loss bound).
WRITE_BEHIND_FLUSH_SECONDS = 2.0
AWARE_BYTES_PER_SEC = 64 * 1024
AWARE_CLIENTS_MAX = 8  # awareness client ids remembered per socket
EDIT_TRIES = 8  # optimistic edit attempts while people type into the same room



@dataclass(eq=False)
class Room:
    """One live document or project file: its CRDT, its sockets and their cached verdicts."""
    doc: Doc
    text_len: int = 0
    max_len: int = MAX_TXT
    base: str | None = None  # file rooms: version of the file text the room last merged or saved
    file_text: str = ""  # file rooms: that file text
    conns: set[WebSocket] = field(default_factory=set)
    users: dict[WebSocket, str | None] = field(default_factory=dict)
    tokens: dict[WebSocket, str] = field(default_factory=dict)
    sess_at: dict[WebSocket, float] = field(default_factory=dict)
    role_cache: dict[str, tuple[str | None, float]] = field(default_factory=dict)
    writers: set[str | None] = field(default_factory=set)
    saved: float = 0.0
    dirty: bool = False
    dirty_since: float = 0.0
    trashed: bool = False
    trashed_at: float = 0.0
    trashing: bool = False
    quota_blocked: bool = False
    quota_blocked_at: float = 0.0
    save_state_sent: int = SAVE_OK
    too_large: bool = False
    retired: bool = False  # file rooms: the file was removed, a new file at that path gets a new room
    aware: dict[WebSocket, dict[int, tuple[int, bytes]]] = field(default_factory=dict)  # per socket: clientID -> (clock, state JSON)
    pins: int = 0
    doc_lock: threading.RLock = field(default_factory=threading.RLock)  # every Doc access; RLock: _size_ok nests in handle
    save_lock: threading.RLock = field(default_factory=threading.RLock)  # orders snapshot + commit (_persist); row writers take it too

    def forget(self, ws: WebSocket) -> None:
        self.conns.discard(ws)
        self.users.pop(ws, None)
        self.tokens.pop(ws, None)
        self.sess_at.pop(ws, None)
        self.aware.pop(ws, None)

    def take_writers(self) -> set[str | None]:
        writers, self.writers = self.writers, set()
        return writers


rooms: dict[str, Room] = {}
_sess_cache: dict[str, tuple[str | None, float]] = {}
_flush_task: asyncio.Task | None = None
# saved rooms waiting for their checkpoint and writer notes: key -> (people present, writers)
_after_save: dict[str, tuple[set[str], set[str]]] = {}
_AFTER_SAVE_LOCK = threading.Lock()
_after_task: asyncio.Task | None = None

# A socket further behind than this many messages is closed (it reconnects and catches up by sync step 1).
SEND_QUEUE_MAX = 64
_outq: dict[WebSocket, asyncio.Queue] = {}
_pending: set[WebSocket] = set()  # registered sockets whose access is still being rechecked

# Guards the rooms dict and pin counts only: never held across DB I/O (a room
# loads under its own named lock, saves under the room's save_lock).
_ROOMS_LOCK = threading.RLock()


FILE_ROOM = "f:"  # room key of a project text file: f:<project_id>/<path> (services/file_rooms.py)


def _is_file(key: str) -> bool:
    return key.startswith(FILE_ROOM)


def _store(key: str) -> Any:
    """Where a room loads, saves and checks access: the docs table or a project file."""
    if _is_file(key):
        from backend.services import file_rooms
        return file_rooms
    return db


def _save(key: str, r: Room, yjs: bytes, text: str, writers: frozenset[str]) -> None:
    if not _is_file(key):
        db.save_room(key, yjs, text, writers=writers)
        return
    from backend.services import file_rooms
    v = file_rooms.save_room(key, yjs, text, r.base)  # RuntimeError: written elsewhere since, the flusher merges first
    if v:
        r.base, r.file_text = v, text


def _mark_quota_blocked(r: Room, blocked: bool) -> None:
    r.quota_blocked = blocked
    r.quota_blocked_at = time.monotonic() if blocked else 0.0


def save_status(doc_id: str) -> dict | None:
    """Save state of a cached room, or None. Over-quota dirt stays dirty and quota_blocked until a save fits."""
    r = rooms.get(doc_id)
    if not r:
        return None
    return {"dirty": r.dirty,
            "quota_blocked": r.quota_blocked,
            "quota_blocked_at": r.quota_blocked_at,
            "saved": r.saved}


def _save_state_msg(state: int) -> bytes:
    return write_var(MSG_SAVE_STATE) + write_var(state)


async def _announce(r: Room) -> None:
    """Tell the room's sockets when its save state changed."""
    state = SAVE_QUOTA if r.quota_blocked else SAVE_OK
    if state != r.save_state_sent:
        r.save_state_sent = state
        await bcast(r.conns, None, _save_state_msg(state))


def read_var(data: bytes, pos: int) -> tuple[int, int]:
    n = s = 0
    while True:
        if pos >= len(data):
            raise ValueError("short")
        b = data[pos]
        pos += 1
        n |= (b & 0x7F) << s
        s += 7
        if not b & 0x80:
            return n, pos


def write_var(n: int) -> bytes:
    out = bytearray()
    while n > 127:
        out.append(0x80 | (n & 0x7F))
        n >>= 7
    out.append(n)
    return bytes(out)


def blob(*parts: bytes) -> bytes:
    return b"".join(parts)


def _load(doc_id: str) -> Room:
    """A room from the DB: the stored CRDT state brought up to the stored text by spans. The text is
    authoritative (a REST save or restore that died before its CRDT write leaves it newer), and spans keep
    the CRDT identities, so a client still holding that state never gets the text twice."""
    # A file's state, text and version come as one snapshot: a write in between would be seeded over.
    yjs, content, *version = _store(doc_id).get_room_state(doc_id)
    doc: Doc = Doc()
    if yjs:
        try:
            doc.apply_update(yjs)
        except Exception as e:
            log.warning("room %s: corrupt yjs, rebuild from content: %s", doc_id, e)
            doc = Doc()  # fresh: never append content onto half-applied state
    text = doc.get("typst", type=Text)
    old = str(text)
    spans = text_spans(old, content)
    if spans:
        with doc.transaction():
            apply_spans(text, old, spans)
    try:
        trashed_now = _store(doc_id).is_trashed(doc_id)
    except Exception as e:
        log.warning("room %s: trashed check failed, assume open: %s", doc_id, e)
        trashed_now = False
    now = time.monotonic()
    r = Room(doc, text_len=len(content.encode("utf-8")), saved=now, dirty=bool(spans), dirty_since=now if spans else 0.0,
             trashed=trashed_now, trashed_at=now)
    if _is_file(doc_id):
        r.base, r.file_text, r.max_len = version[0], content, _store(doc_id).max_len(doc_id)
    return r


def room(doc_id: str, pin: bool = False) -> Room:
    """The live room of a doc, loaded once (room() runs in worker threads: parallel first connects must
    not create two Docs). pin=True keeps it cached until _unpin: a socket registering, an edit running."""
    with _ROOMS_LOCK:
        r = rooms.get(doc_id)
        if r is not None:
            r.pins = r.pins + pin
            return r
    with _named_lock(f"room:{doc_id}"):  # one loader per doc; its I/O never holds _ROOMS_LOCK
        with _ROOMS_LOCK:
            r = rooms.get(doc_id)
            if r is not None:
                r.pins = r.pins + pin
                return r
            if len(rooms) >= ROOMS_MAX:
                # Soft cap: drop the stalest idle clean room; dirty ones go once the flusher saved them.
                idle = [k for k, v in rooms.items() if not v.conns and not v.dirty and not v.pins]
                if idle:
                    rooms.pop(min(idle, key=lambda k: rooms[k].saved))
        r = _load(doc_id)
        with _ROOMS_LOCK:
            r.pins = int(pin)
            rooms[doc_id] = r
        if r.dirty and not r.trashed:
            _persist(doc_id, r)  # the new CRDT identities are saved at once; a dirty room is never evicted before
    return r


async def _pinned_room(doc_id: str) -> Room:
    """room(doc_id, pin=True) from a worker; a caller cancelled meanwhile still releases the pin."""
    task = asyncio.ensure_future(asyncio.to_thread(room, doc_id, True))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        def release(t: asyncio.Future) -> None:
            if not t.cancelled() and t.exception() is None:
                _unpin(t.result())
        task.add_done_callback(release)
        raise


def loading(doc_id: str) -> Any:
    """The loader lock of a doc's room: a REST write that changes the row without a room holds it,
    so a room loading meanwhile cannot save its older read over that write."""
    return _named_lock(f"room:{doc_id}")


def _hold(stack: ExitStack, doc_id: str) -> Room | None:
    """Pin a doc's open room and hold its save_lock until the stack closes: no flush lands in between."""
    with _ROOMS_LOCK:
        r = rooms.get(doc_id)
        if r is None:
            return None
        r.pins = r.pins + 1
    stack.callback(_unpin, r)
    stack.enter_context(r.save_lock)
    return r


def reopen(doc_id: str) -> None:
    """A restored doc's room (if one outlived the trash) takes edits again. Under the loader lock, like
    trash_snapshots, and only while the row is still live: a newer trash keeps its barrier."""
    with loading(doc_id):
        r = rooms.get(doc_id)
        if r and not fresh_trashed(doc_id):
            with r.doc_lock:
                r.trashed = r.trashing = False


@contextmanager
def held(doc_id: str) -> Iterator[Room | None]:
    """The open room of a doc (or None), pinned and its save_lock held: take it before a write transaction."""
    with ExitStack() as stack:
        yield _hold(stack, doc_id)


@contextmanager
def trash_snapshots(doc_ids: list[str]) -> Iterator[dict[str, tuple[bytes, str]]]:
    """For trash: the latest text of each open room, taken before the write transaction (save_locks
    sorted, like the accepts; no room lock inside the transaction). From the snapshot on the room takes
    no edit (it would be lost): until the trash fails, or for good once it committed (reopen on restore). Over-quota dirt was never saved: left out."""
    snaps: dict[str, tuple[bytes, str]] = {}
    closed: list[tuple[str, Room]] = []
    with ExitStack() as stack:
        try:
            for doc_id in sorted(doc_ids):
                stack.enter_context(loading(doc_id))  # no cold room opens past this snapshot
                r = _hold(stack, doc_id)
                if r is None:
                    continue
                with r.doc_lock:
                    r.trashing = True
                    closed.append((doc_id, r))
                    if not r.quota_blocked:
                        snaps[doc_id] = r.doc.get_update(), str(r.doc.get("typst", type=Text))
            yield snaps
        finally:
            for doc_id, r in closed:
                trashed = fresh_trashed(doc_id)  # committed: the barrier stays until a restore reopens the room (reopen)
                with r.doc_lock:
                    r.trashed, r.trashed_at, r.trashing = trashed, time.monotonic(), trashed


def _unpin(r: Room) -> None:
    with _ROOMS_LOCK:
        r.pins = r.pins - 1


def _pop_idle(doc_id: str, r: Room) -> bool:
    """Forget a room nobody uses: no socket, no unsaved edit, no caller between lookup and use (pins)."""
    with _ROOMS_LOCK:
        if rooms.get(doc_id) is not r or r.conns or r.dirty or r.pins:
            return False
        rooms.pop(doc_id)
    return True


async def _role_async(r: Room, user: str, doc_id: str) -> str | None:
    """Cached role without blocking the loop (to_thread on miss)."""
    now = time.monotonic()
    hit = r.role_cache.get(user)
    if hit and now - hit[1] < CACHE_TTL:
        return hit[0]
    try:
        role = await asyncio.to_thread(_store(doc_id).doc_role, user, doc_id)
    except Exception as e:
        log.warning("role_async %s/%s failed: %s", doc_id, user, e)
        return hit[0] if hit else None
    r.role_cache[user] = (role, now)
    return role

async def _session_async(token: str) -> str | None:
    """Cached session check without blocking the loop.

    Fail-closed: any DB exception -> None (no verified user), never a
    stale cached user. A stale True would admit a revoked/expired session.
    """
    now = time.monotonic()
    hit = _sess_cache.get(token)
    if hit and now - hit[1] < SESSION_RECHECK_TTL:
        return hit[0]
    try:
        current = await asyncio.to_thread(auth.verify_session, token)
    except Exception as e:
        log.warning("session_async verify failed: %s", e)
        return None
    _sess_cache[token] = (current, now)
    if len(_sess_cache) > 5000:
        _sess_cache.clear()
    return current


def fresh_trashed(doc_id: str) -> bool:
    """Trashed, or gone: a deleted doc has nothing to save into either."""
    try:
        return _store(doc_id).is_trashed(doc_id) if _is_file(doc_id) else db.trashed_or_gone(doc_id)
    except Exception as e:
        log.warning("trashed check failed for %s, keep open/dirty: %s", doc_id, e)
        return False


async def _trashed_async(doc_id: str, r: Room | None = None) -> bool:
    """Fresh trash status without blocking the loop; the room keeps the last verdict for flush and drop paths."""
    now = time.monotonic()
    try:
        trashed = await asyncio.to_thread(_store(doc_id).is_trashed, doc_id)
    except Exception as e:
        log.warning("trashed_async failed for %s: %s", doc_id, e)
        if r is not None:
            return r.trashed
        return False
    if r is not None:
        r.trashed = trashed
        r.trashed_at = now
    return trashed


def drop_role_cache(username: str) -> None:
    # Drop cached roles for one user (share/unshare/rename).
    # B1-1: snapshot under _ROOMS_LOCK (room() workers mutate rooms).
    with _ROOMS_LOCK:
        _all = list(rooms.values())
    for r in _all:
        r.role_cache.pop(username, None)


def drop_sess_cache(username: str) -> None:
    # Drop cached session lookups for one user (logout/kick/rename).
    for tok, (u, _ts) in list(_sess_cache.items()):
        if u == username:
            _sess_cache.pop(tok, None)


def drop_sess_token(token: str) -> str | None:
    """Drop one cached session token and every cached session of its user; return that user."""
    hit = _sess_cache.pop(token, None)
    if hit and hit[0]:
        drop_sess_cache(hit[0])
    return hit[0] if hit else None


def _size_ok(r: Room, payload: bytes) -> bool:
    """Whether the room text stays within its limit after payload. Payload bytes over-estimate the added text
    (Yjs metadata), so only an edit near the limit pays for the exact check on a trial copy."""
    if r.text_len + len(payload) <= r.max_len:
        return True
    try:
        with r.doc_lock:  # a flusher snapshot in a worker never races the apply on the loop
            if len(str(r.doc.get("typst", type=Text)).encode("utf-8")) + len(payload) <= r.max_len:
                return True
            src = r.doc.get_update()
        trial: Doc = Doc()
        trial.apply_update(src)
        trial.apply_update(payload)
        return len(str(trial.get("typst", type=Text)).encode("utf-8")) <= r.max_len
    except Exception as e:
        log.warning("size check failed, reject: %s", e)
        return False


def _mark_dirty(r: Room) -> None:
    now = time.monotonic()
    r.dirty = True
    if not r.dirty_since:
        r.dirty_since = now


async def _flush_one(doc_id: str, r: Room) -> bool:
    """Persist one dirty room in a worker and tell its sockets when the save state changed."""
    if not r.dirty:
        return True
    try:
        return await asyncio.to_thread(_persist, doc_id, r)
    finally:
        await _settle(doc_id, r)


async def _settle(key: str, r: Room) -> None:
    """After a save attempt: announce the save state, close sockets of a room over its size limit."""
    await _announce(r)
    if r.too_large and r.conns:
        for c in list(r.conns):
            try:
                await c.close(code=4409)
            except Exception as e:
                log.debug("too large %s: close failed: %s", key, e)


def _queue_after_save(key: str, r: Room, writers: set[str]) -> None:
    """Queue the checkpoint and writer notes of a saved room; they outlive the room."""
    present = {u for u in list(r.users.values()) if u}
    with _AFTER_SAVE_LOCK:
        old = _after_save.get(key)
        if old:
            old[0].update(present)
            old[1].update(writers)
        else:
            _after_save[key] = (present, writers)


def run_after_save() -> None:
    """Run the queued checkpoints and writer notes (a worker, or shutdown after the last flush)."""
    from backend.services.project_history import auto_document
    while True:
        with _AFTER_SAVE_LOCK:
            if not _after_save:
                return
            key = next(iter(_after_save))
            present, writers = _after_save.pop(key)
        try:
            if _is_file(key):
                _store(key).note_writers(key, frozenset(writers))
            else:
                auto_document(key, present=frozenset(present), writers=frozenset(writers))
        except Exception as e:
            log.warning("checkpoint %s failed: %s", key, e)


def _kick_after_save() -> None:
    global _after_task
    if _after_save and (_after_task is None or _after_task.done()):
        _after_task = asyncio.ensure_future(asyncio.to_thread(run_after_save))


async def _flush_dirty() -> None:
    with _ROOMS_LOCK:
        snapshot = list(rooms.items())
    for doc_id, r in snapshot:
        if r.dirty:
            try:
                await _flush_one(doc_id, r)
            except asyncio.CancelledError:
                raise
            except Exception as e:
                log.warning("flusher %s failed: %s", doc_id, e)
        _pop_idle(doc_id, r)


async def _flusher_loop() -> None:
    """Every tick: merge file rooms behind their file, save every dirty room, then start the checkpoints."""
    try:
        while True:
            await asyncio.sleep(WRITE_BEHIND_FLUSH_SECONDS)
            try:
                await sync_file_rooms()
            except Exception as e:
                log.warning("file room sync failed: %s", e)
            await _flush_dirty()
            _kick_after_save()
    except asyncio.CancelledError as e:
        log.debug("flusher loop cancelled: %s", e)
    except Exception as e:
        log.warning("flusher loop died: %s", e)


MERGE_BUDGET = 10_000_000  # token comparisons per merge: past it, changed blocks stay whole (fast, coarser)
_TOKEN = re.compile(r"\w+|\s+|.", re.S)


def _fine_spans(old: str, new: str) -> list[tuple[int, int, str]]:
    """text_spans split into changed words inside each changed block: two edits on one line stay apart,
    while one word changed on both sides stays one span (a clash, never a mix of both)."""
    out = []
    budget = MERGE_BUDGET
    for s, e, n in text_spans(old, new):
        a, b = _TOKEN.findall(old[s:e]), _TOKEN.findall(n)
        budget -= len(a) * len(b)
        if budget < 0:
            out.append((s, e, n))
            continue
        pos = [0]
        for t in a:
            pos.append(pos[-1] + len(t))
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            if tag != "equal":
                out.append((s + pos[i1], s + pos[i2], "".join(b[j1:j2])))
    return out


def merge3(base: str, ours: str, theirs: str) -> str:
    """Their changes (base -> theirs) on top of ours (base -> ours); where both touched the same span, ours wins."""
    if ours == base or theirs == ours:
        return theirs
    if theirs == base:
        return ours
    mine = _fine_spans(base, ours)

    def clash(ts: int, te: int) -> bool:
        return any(max(ts, ms) < min(te, me) or (ts == te and ms <= ts <= me) or (ms == me and ts <= ms <= te)
                   for ms, me, _ in mine)

    out = ours
    for ts, te, new in sorted(_fine_spans(base, theirs), reverse=True):
        if clash(ts, te):
            continue
        d = sum(len(n) - (me - ms) for ms, me, n in mine if me <= ts)
        out = out[:ts + d] + new + out[te + d:]
    return out


def _merge_file(key: str, r: Room, version: str, theirs: str, force: bool) -> bytes | None:
    """Merge the file text written elsewhere into the room; returns the update to broadcast. Where the write
    and live edits touch the same span the write wins: it was acknowledged to its writer (accept, MCP, restore).
    The diffs run outside doc_lock (sockets take it on the event loop). A room typed over on every try stays
    behind its file and merges on the next flusher tick."""
    for _ in range(EDIT_TRIES):
        with r.doc_lock:
            ours = str(r.doc.get("typst", type=Text))
        merged = theirs if force else merge3(r.file_text, theirs, ours)
        spans = text_spans(ours, merged)
        with r.doc_lock:
            text = r.doc.get("typst", type=Text)
            if str(text) == ours:
                return _apply_merge(r, text, ours, merged, spans, version, theirs)
    return None


def _apply_merge(r: Room, text: Text, ours: str, merged: str, spans: list, version: str, theirs: str) -> bytes | None:
    if spans:
        with r.doc.transaction():
            apply_spans(text, ours, spans)
    r.base, r.file_text = version, theirs
    r.text_len = len(merged.encode("utf-8"))
    if spans or merged != theirs:
        _mark_dirty(r)  # new CRDT identities are saved too, even when the file bytes stay
    return r.doc.get_update() if spans else None


def _catch_up(key: str, r: Room, force: bool) -> bytes | None | Literal[False]:
    """Bring a file room up to the file; False when the file is gone. The merge is saved before it is broadcast,
    so a reload after eviction never recreates the same insertion with other CRDT identities."""
    with r.save_lock:
        if r.retired:
            return False
        now = _store(key).current(key)
        if now is None:
            return False
        if now[0] == r.base and not force:
            return None
        update = _merge_file(key, r, now[0], now[1], force)
        if r.dirty:
            _persist(key, r)
        return update


def retire_file_room(project_id: str, path: str) -> None:
    """A removed file's live room never merges into a file created later at the same path: it closes on the next tick."""
    r = rooms.get(f"{FILE_ROOM}{project_id}/{path}")
    if r is not None:
        r.retired = True


async def close_room(key: str, code: int) -> None:
    """Forget a room and close its connections with `code` (4410: the file became a document)."""
    r = rooms.get(key)
    if r is None:
        return
    r.retired = True
    r.dirty = False
    with _ROOMS_LOCK:
        if rooms.get(key) is r and not r.pins:
            rooms.pop(key)
    for c in list(r.conns):
        try:
            await c.close(code=code)
        except Exception as e:
            log.warning("close_room %s: close failed: %s", key, e)


async def sync_file_rooms(prefix: str = FILE_ROOM, force: bool = False) -> None:
    """Live file rooms follow writes from elsewhere (upload, proposal, MCP, restore); a gone file closes its room.
    force: the file text replaces the live text (a project restore)."""
    with _ROOMS_LOCK:
        live = [(k, r) for k, r in rooms.items() if k.startswith(prefix) and _is_file(k)]
    if live and not force:  # one cheap version query; only rooms behind their file read it from disk
        from backend.services import file_rooms
        versions = await asyncio.to_thread(file_rooms.versions, [k for k, _ in live])
        live = [(k, r) for k, r in live if r.retired or versions.get(k) is None or versions[k] != r.base]
    for key, r in live:
        update = await asyncio.to_thread(_catch_up, key, r, force)
        if update is False:
            r.dirty = False  # deleted, moved or no longer text: nothing to save it into
            await drop(key)
        elif update is not None:
            await bcast(r.conns, None, blob(write_var(MSG_SYNC), write_var(UPDATE), write_var(len(update)), update))


async def flush_files(project_id: str) -> bool:
    """Save the project's open file rooms now (archive); False when one still holds unsaved text."""
    prefix = f"{FILE_ROOM}{project_id}/"
    await sync_file_rooms(prefix)  # a room behind its file merges first, else its save is refused
    with _ROOMS_LOCK:
        live = [(k, r) for k, r in rooms.items() if k.startswith(prefix)]
    for key, r in live:
        await asyncio.to_thread(_persist, key, r)
    return not any(r.dirty for _, r in live)


async def kick_project_files(project_id: str, username: str) -> None:
    """Membership changed: the user's file-room connections reconnect with the new role (or not at all)."""
    with _ROOMS_LOCK:
        keys = [k for k in rooms if k.startswith(f"{FILE_ROOM}{project_id}/")]
    for k in keys:
        await kick_user(k, username)


def ensure_flusher() -> None:
    """Start the write-behind flusher task once per loop."""
    global _flush_task
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError as e:
        log.warning("ensure_flusher no running loop: %s", e)
        return
    if _flush_task is not None and not _flush_task.done():
        # Same loop? A task bound to a closed loop is done(); restart then.
        try:
            if _flush_task.get_loop() is loop:
                return
        except Exception as e:
            log.warning("ensure_flusher loop check failed: %s", e)
    try:
        _flush_task = loop.create_task(_flusher_loop(), name="sync-flusher")
    except Exception as e:
        log.warning("ensure_flusher start failed: %s", e)


_tasks: set = set()

async def stop_flusher() -> None:
    """Shutdown: stop the flusher; its in-flight save stays ordered by save_lock, flush_all follows."""
    if _flush_task is not None:
        _flush_task.cancel()
        try:
            await _flush_task
        except asyncio.CancelledError:
            pass


async def _detach(c: WebSocket) -> None:
    """A socket that cannot keep up or failed a send: forget it everywhere and close it (its handler exits)."""
    _outq.pop(c, None)
    with _ROOMS_LOCK:
        _all = list(rooms.values())
    for r in _all:
        r.forget(c)
    try:
        await c.close(code=1011)
    except Exception as e:
        log.debug("detach close failed: %s", e)


async def _drain(c: WebSocket, q: asyncio.Queue) -> None:
    try:
        while not q.empty():
            await asyncio.wait_for(c.send_bytes(q.get_nowait()), 5.0)
    except Exception as e:
        log.warning("bcast send failed, drop conn: %s", e)
        await _detach(c)
    finally:
        if _outq.get(c) is q:
            _outq.pop(c)


def _spawn(coro: Any) -> None:
    t = asyncio.create_task(coro)
    _tasks.add(t)
    t.add_done_callback(_tasks.discard)


async def bcast(conns: set, mine: WebSocket | None, data: bytes) -> None:
    """One bounded, ordered send queue per socket: a slow reader is closed instead of piling up payloads."""
    for c in list(conns):
        if c is mine or c in _pending:
            continue
        q = _outq.get(c)
        if q is None:
            q = _outq[c] = asyncio.Queue(SEND_QUEUE_MAX)
            _spawn(_drain(c, q))
        try:
            q.put_nowait(data)
        except asyncio.QueueFull:
            log.warning("bcast: socket %d messages behind, drop conn", SEND_QUEUE_MAX)
            conns.discard(c)
            _spawn(_detach(c))


async def drop(doc_id: str) -> None:
    r = rooms.get(doc_id)
    if not r:
        return
    r.role_cache.clear()
    r.trashed = False
    r.trashed_at = 0.0
    if r.dirty:
        await asyncio.to_thread(_persist, doc_id, r)  # trashed: skips; over quota or failed: stays dirty
    # Over-quota dirt stays cached for the flusher: pop only when clean (never drop dirt), and never under a pin.
    if not r.dirty:
        with _ROOMS_LOCK:
            if rooms.get(doc_id) is r and not r.pins:
                rooms.pop(doc_id)
    for c in list(r.conns):
        try:
            await c.close(code=4403)
        except Exception as e:
            log.warning("drop %s: close failed: %s", doc_id, e)


async def kick_user(doc_id: str, username: str) -> None:
    r = rooms.get(doc_id)
    if not r:
        return
    for c in list(r.conns):
        if r.users.get(c) == username:
            try:
                await c.close(code=4403)
            except Exception as e:
                log.warning("kick_user %s: close failed: %s", doc_id, e)
            r.forget(c)
    r.role_cache.pop(username, None)
    # Share/unshare invalidation: force trash re-read for remaining
    # conns (role change never implies trash change, but re-read is cheap
    # and keeps drop_role_cache/kick_user/drop coherent; delete path uses
    # drop() which already clears trash).
    r.trashed = False
    r.trashed_at = 0.0
    if not r.conns and r.dirty:
        await asyncio.to_thread(_persist, doc_id, r)
    _pop_idle(doc_id, r)


async def kick_all(username: str) -> None:
    drop_sess_cache(username)
    with _ROOMS_LOCK:
        _ids = list(rooms)
    for doc_id in _ids:
        await kick_user(doc_id, username)


def drop_sess_hash(sid_hash: str) -> None:
    """Drop cached session entries whose token hash matches sid_hash (B5).

    The revoke endpoint only knows the stored token_hash, not the plaintext
    token that keys _sess_cache. Iterating + sha() comparison drops exactly
    the revoked entry; callers that only know the username keep using
    drop_sess_cache().
    """
    wanted = (sid_hash or "").strip().lower()
    for tok in list(_sess_cache):
        if wanted and auth.sha(tok or "") == wanted:
            _sess_cache.pop(tok, None)


async def kick_token_hash(sid_hash: str) -> None:
    """Actively close WS conns of one revoked session (B5).

    Single-revoke must kick idle WS clients immediately, not on their next
    message. Matches conns by sha(token) == sid_hash, closes with 4403 and
    drops their room bindings. Rooms that go idle but stay dirty are kept
    for the flusher retry (never silently dropped); clean idle rooms pop.
    """
    wanted = (sid_hash or "").strip().lower()
    if not wanted:
        return
    drop_sess_hash(wanted)
    with _ROOMS_LOCK:
        _ids = list(rooms)
    for doc_id in _ids:
        r = rooms.get(doc_id)
        if not r:
            continue
        for c, tok in list(r.tokens.items()):
            if auth.sha(tok or "") != wanted:
                continue
            try:
                await c.close(code=4403)
            except Exception as e:
                log.warning("kick_token_hash %s: close failed: %s", doc_id, e)
            r.forget(c)
        _pop_idle(doc_id, r)


def _persist(doc_id: str, r: Room) -> bool:
    """The one save path of a room. save_lock orders snapshot and commit, so an older snapshot never lands
    after a newer one (nor after an accept, which writes the row under the same lock); dirty clears only
    when nothing changed since the snapshot.

    A save the quota refuses keeps the room dirty and quota_blocked, and the result is False so callers retry.
    A save that does not grow storage lands even over quota. A trashed doc clears dirty without saving.
    """
    with r.save_lock:
        if not r.dirty or rooms.get(doc_id) is not r:
            return True  # clean: nothing to save; retired: a newer room of this doc may have saved since, this snapshot must not land
        if fresh_trashed(doc_id):
            r.dirty = False
            _mark_quota_blocked(r, False)
            return False
        with r.doc_lock:  # the writers are taken with the snapshot: edits after it record theirs anew
            yjs, text = r.doc.get_update(), str(r.doc.get("typst", type=Text))
            taken = r.take_writers()
        writers = {u for u in taken if u}
        try:
            _save(doc_id, r, yjs, text, frozenset(writers))
        except Exception as e:
            log.warning("persist %s: save failed, keep dirty: %s", doc_id, e)
            with r.doc_lock:
                r.writers |= taken
            _mark_dirty(r)
            if getattr(e, "status_code", 0) == 413:
                r.too_large = len(text.encode("utf-8")) > r.max_len
                _mark_quota_blocked(r, not r.too_large)
            return False
        with r.doc_lock:
            r.dirty = r.doc.get_update() != yjs
            if not r.dirty:
                r.dirty_since = 0.0
            r.text_len = len(str(r.doc.get("typst", type=Text)).encode("utf-8"))  # typing during the save counts
        r.saved = time.monotonic()
        r.too_large = False
        _mark_quota_blocked(r, False)
        _queue_after_save(doc_id, r, writers)
    return True


def persist(doc_id: str) -> bool:
    """Save a cached room now (disconnect, REST/MCP paths); False when there is none or it could not be saved."""
    r = rooms.get(doc_id)
    return _persist(doc_id, r) if r else False


def flush_all() -> None:
    """Save every dirty room now and run the queued checkpoints (shutdown, tests). A failing room is logged and skipped."""
    with _ROOMS_LOCK:
        snapshot = list(rooms.items())
    for doc_id, r in snapshot:
        if not r.dirty or rooms.get(doc_id) is not r:
            continue
        try:
            if _is_file(doc_id) and _catch_up(doc_id, r, False) is not None:
                continue  # merged a write from elsewhere and saved (or the file is gone); the flusher may be stopped already
            _persist(doc_id, r)
        except Exception as e:
            log.warning("flush_all %s failed, its unsaved edits are lost: %s", doc_id, e)
    run_after_save()


def snapshot_of(r: Room) -> tuple[bytes, str]:
    """The room's CRDT state and text, read together."""
    with r.doc_lock:
        return r.doc.get_update(), str(r.doc.get("typst", type=Text))


def room_snapshot(doc_id: str) -> tuple[bytes, str] | None:
    """snapshot_of the cached room of a doc, or None."""
    r = rooms.get(doc_id)
    return snapshot_of(r) if r else None


def trash_row(con: sqlite3.Connection, doc_id: str, snaps: dict[str, tuple[bytes, str]]) -> None:
    """Mark a doc trashed inside the caller's transaction, with its room's latest text (trash_snapshots): unsaved live edits go to the trash with it."""
    snap = snaps.get(doc_id)
    if snap:
        con.execute("UPDATE docs SET yjs=?,content=?,trashed=1,updated_at=? WHERE id=?", (snap[0], snap[1], db.now_iso(), doc_id))
    else:
        con.execute("UPDATE docs SET trashed=1,updated_at=? WHERE id=?", (db.now_iso(), doc_id))


def room_text(doc_id: str) -> str | None:
    r = rooms.get(doc_id)
    if not r:
        return None
    try:
        # Read under the per-room lock (writer may apply_update on the loop).
        with r.doc_lock:
            return str(r.doc.get("typst", type=Text))
    except Exception as e:
        log.warning("room_text %s failed: %s", doc_id, e)
        return None


def text_spans(old: str, new: str) -> list[tuple[int, int, str]]:
    """Minimal (start, end, replacement) character spans turning old into new: line diff, trimmed to the changed characters."""
    if old == new:
        return []
    a, b = old.splitlines(True), new.splitlines(True)
    pos = [0]
    for line in a:
        pos.append(pos[-1] + len(line))
    spans = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        o, n = old[pos[i1]:pos[i2]], "".join(b[j1:j2])
        pre = 0
        while pre < min(len(o), len(n)) and o[pre] == n[pre]:
            pre += 1
        suf = 0
        while suf < min(len(o), len(n)) - pre and o[-1 - suf] == n[-1 - suf]:
            suf += 1
        spans.append((pos[i1] + pre, pos[i2] - suf, n[pre:len(n) - suf]))
    return spans


def apply_spans(text: Text, old: str, spans: list[tuple[int, int, str]]) -> None:
    """Apply spans of `old` to a Yjs text. pycrdt indexes UTF-8 bytes, not characters."""
    for start, end, new in sorted(spans, reverse=True):
        b0 = len(old[:start].encode())
        b1 = b0 + len(old[start:end].encode())
        if b1 > b0:
            del text[b0:b1]
        if new:
            text.insert(b0, new)


def _edit(r: Room, fn: Any, writer: str | None = None) -> tuple[str, str, bytes]:
    """Run fn on the live text outside doc_lock (it may do I/O) and apply its spans only to the text it saw;
    retry when people typed meanwhile. Returns (old, new, state vector before the edit)."""
    for _ in range(EDIT_TRIES):
        with r.doc_lock:
            if r.trashing or r.trashed:
                raise HTTPException(410, "In trash - restore first")
            old = str(r.doc.get("typst", type=Text))
        new = fn(old)
        spans = text_spans(old, new)
        with r.doc_lock:
            if r.trashing or r.trashed:
                raise HTTPException(410, "In trash - restore first")
            text = r.doc.get("typst", type=Text)
            if str(text) != old:
                continue
            sv = r.doc.get_state()
            if spans:
                with r.doc.transaction():
                    apply_spans(text, old, spans)
                r.text_len = len(new.encode("utf-8"))
                _mark_dirty(r)
                if writer:
                    r.writers.add(writer)
            return old, new, sv
    raise HTTPException(409, "The document is being edited right now; try again")


def edit_text(doc_id: str, fn: Any) -> tuple[str, str]:
    """fn(live text) -> new text; only the changed spans enter the CRDT, so concurrent typing and cursors survive."""
    r = room(doc_id, pin=True)
    try:
        old, new, _ = _edit(r, fn)
        return old, new
    finally:
        _unpin(r)


def update_msg(update: bytes) -> bytes:
    """Frame a Yjs update as a sync message for bcast."""
    return blob(write_var(MSG_SYNC), write_var(UPDATE), write_var(len(update)), update)


async def edit_doc(doc_id: str, fn: Any, writer: str | None = None) -> tuple[str, str]:
    """edit_text + persist + broadcast to open editors. The edit is live either way; when it could not be
    saved the caller learns it (413 over quota, else 503) and the flusher keeps retrying. writer: who made it."""
    r = await _pinned_room(doc_id)
    try:
        old, new, sv = await asyncio.to_thread(_edit, r, fn, writer)
        if old == new and not r.dirty:  # a repeated write after a failed save retries that save instead of claiming success
            return old, new
        saved = await _flush_one(doc_id, r)
        with r.doc_lock:
            update = r.doc.get_update(sv)
        await bcast(r.conns, None, update_msg(update))
    finally:
        _unpin(r)
        _pop_idle(doc_id, r)
    if not saved and r.dirty:
        if r.quota_blocked:
            raise HTTPException(413, "Quota exceeded: the edit is live but not saved")
        raise HTTPException(503, "The edit is live but not saved yet; it is retried")
    return old, new


def commit_update(r: Room, update: bytes, text: str, writer: str | None = None) -> bytes:
    """Apply a state that a write transaction stored as the row (accepts). The room stays dirty when people typed
    since that snapshot. Returns the diff to broadcast."""
    with r.doc_lock:
        sv = r.doc.get_state()
        r.doc.apply_update(update)
        if writer:
            r.writers.add(writer)
        live = r.doc.get_update()
        r.text_len = len(str(r.doc.get("typst", type=Text)).encode("utf-8"))
        diff = r.doc.get_update(sv)
    if live != update:
        _mark_dirty(r)
    else:
        r.dirty, r.dirty_since = False, 0.0
    r.saved = time.monotonic()
    _mark_quota_blocked(r, False)
    return diff


def set_text(doc_id: str, r: Room, content: str, writer: str | None = None) -> None:
    """The room text becomes `content` by spans: unchanged text keeps its CRDT identities, equal text changes nothing.
    The diff runs outside doc_lock (long repetitive text takes a while, and sockets take that lock on the event loop);
    it is applied only to the text it was computed for."""
    for attempt in range(3):
        with r.doc_lock:
            old = str(r.doc.get("typst", type=Text))
        spans = text_spans(old, content)
        with r.doc_lock:
            text = r.doc.get("typst", type=Text)
            if str(text) != old:
                if attempt < 2:
                    continue  # typed meanwhile: diff again against the new text
                old = str(text)  # still typing: the last try replaces the changed middle under the lock (linear, never a slow diff there)
                a = 0
                while a < min(len(old), len(content)) and old[a] == content[a]:
                    a += 1
                b = 0
                while b < min(len(old), len(content)) - a and old[-1 - b] == content[-1 - b]:
                    b += 1
                spans = [(a, len(old) - b, content[a:len(content) - b])] if old != content else []
            if spans:
                with r.doc.transaction():
                    apply_spans(text, old, spans)
                r.text_len = len(content.encode("utf-8"))
                _mark_dirty(r)
                if writer:
                    r.writers.add(writer)
            return


async def replace_text(doc_id: str, content: str, writer: str | None = None) -> None:
    """The room text becomes `content` (a REST save or restore already wrote the row); text and CRDT are then saved from one snapshot."""
    with _ROOMS_LOCK:
        r = rooms.get(doc_id)
        if not r:
            return  # the next load brings the stored CRDT state up to the new text by spans
        r.pins = r.pins + 1  # the room must stay the one that gets saved, also if its last editor leaves meanwhile
    try:
        with r.doc_lock:
            sv = r.doc.get_state()
        await asyncio.to_thread(set_text, doc_id, r, content, writer)  # the diff can take a while on long repetitive text: never on the event loop
        await publish(doc_id, sv)
    finally:
        _unpin(r)
        _pop_idle(doc_id, r)


async def publish(doc_id: str, since: bytes | None = None) -> None:
    """Save the open room as it is now and send the editors its state, or only what changed after the state vector since."""
    r = rooms.get(doc_id)
    if not r:
        return
    await _flush_one(doc_id, r)
    with r.doc_lock:
        update = r.doc.get_update(since) if since is not None else r.doc.get_update()
    await bcast(r.conns, None, update_msg(update))


def _aware_entries(data: bytes) -> list[tuple[int, int, bytes]] | None:
    """(clientID, clock, state JSON) of each entry of an awareness message; None when it is malformed."""
    try:
        _, p = read_var(data, 0)
        size, p = read_var(data, p)
        if p + size != len(data):
            return None
        n, p = read_var(data, p)
        out = []
        for _ in range(n):
            cid, p = read_var(data, p)
            clock, p = read_var(data, p)
            ln, p = read_var(data, p)
            if p + ln > len(data):
                return None
            out.append((cid, clock, data[p:p + ln]))
            p += ln
        return out
    except ValueError:
        return None


def _aware_msg(entries: list[tuple[int, int, bytes]]) -> bytes:
    body = write_var(len(entries)) + b"".join(write_var(c) + write_var(k) + write_var(len(st)) + st for c, k, st in entries)
    return write_var(MSG_AWARENESS) + write_var(len(body)) + body


async def _close(ws: WebSocket, doc_id: str, code: int, why: str) -> None:
    try:
        await ws.close(code=code)
    except Exception as e:
        log.warning("handle %s: close after %s failed: %s", doc_id, why, e)


async def handle(ws: WebSocket, doc_id: str) -> None:
    # No synchronous DB on the event loop. Every DB touch below goes
    # through asyncio.to_thread (directly or via the _*_async helpers that
    # serve room-cached role/trash/session first).
    token = auth.cookie_token(ws.cookies, ws.headers.get("host", ""))
    try:
        user = await asyncio.to_thread(auth.verify_session, token)
        role = await asyncio.to_thread(_store(doc_id).doc_role, user or "", doc_id) if user else None
        trashed = await asyncio.to_thread(_store(doc_id).is_trashed, doc_id) if role else True
    except sqlite3.OperationalError as e:
        log.warning("handle %s: initial check busy: %s", doc_id, e)
        await ws.accept()
        await _close(ws, doc_id, 1011, "busy")
        return
    except Exception as e:
        log.warning("handle %s: initial check failed: %s", doc_id, e)
        await ws.accept()
        await _close(ws, doc_id, 1011, "init-fail")
        return
    if not role or trashed:
        await ws.accept()
        await _close(ws, doc_id, 4403, "no-access")
        return
    await ws.accept()
    origin = ws.headers.get("origin", "") or ws.headers.get("referer", "")
    host = ws.headers.get("host", "")
    if origin and urlparse(origin).netloc.lower() != host.split(",")[-1].strip().lower():
        await _close(ws, doc_id, 4403, "origin")
        return
    try:
        r = await _pinned_room(doc_id)
    except sqlite3.OperationalError as e:
        log.warning("handle %s: room load busy: %s", doc_id, e)
        await _close(ws, doc_id, 1011, "room-busy")
        return
    except Exception as e:
        log.warning("handle %s: room load failed: %s", doc_id, e)
        await _close(ws, doc_id, 1011, "room-fail")
        return
    doc: Doc = r.doc
    # Hold role, trash status and session in room state: users/tokens/
    # sess_at bind each WS to its user + token + last check (used for precise
    # cleanup on bcast-fail/kick/disconnect; the session verdict itself comes
    # from the shared _sess_cache in sync.py via _session_async, invalidated
    # on logout/kick/rename so revoked tokens die on next message).
    _pending.add(ws)  # kicks find it, broadcasts skip it until the recheck below passed
    r.conns.add(ws)
    r.users[ws] = user
    r.tokens[ws] = token
    r.sess_at[ws] = time.monotonic()
    _unpin(r)
    ensure_flusher()
    aware_n = aware_bytes = 0
    aware_win = time.monotonic()
    try:
        # A revocation between the handshake and the registration above missed this socket: check again.
        role = await asyncio.to_thread(_store(doc_id).doc_role, user or "", doc_id)
        if not role or await asyncio.to_thread(auth.verify_session, token) != user or await _trashed_async(doc_id, r):
            await _close(ws, doc_id, 4403, "revoked")
            return
        r.role_cache[user or ""] = (role, time.monotonic())
        _pending.discard(ws)
        try:
            # State vector under the per-room lock (flusher snapshots in workers).
            with r.doc_lock:
                sv = doc.get_state()
        except Exception as e:
            log.warning("handle %s: get_state failed: %s", doc_id, e)
            await _close(ws, doc_id, 1011, "state")
            return
        try:
            await ws.send_bytes(blob(write_var(MSG_SYNC), write_var(STEP1),
                                     write_var(len(sv)), sv))
            if r.quota_blocked:
                await ws.send_bytes(_save_state_msg(SAVE_QUOTA))
            peers = [(cid, clock, state) for c, seen in list(r.aware.items()) if c is not ws for cid, (clock, state) in seen.items()]
            if peers:
                await ws.send_bytes(_aware_msg(peers))
        except Exception as e:
            log.warning("handle %s: step1 send failed: %s", doc_id, e)
            return
        while True:
            try:
                data = await ws.receive_bytes()
            except (WebSocketDisconnect, RuntimeError) as e:
                log.debug("handle %s: disconnect during receive: %s", doc_id, e)
                break
            except Exception as e:
                log.warning("handle %s: receive failed: %s", doc_id, e)
                break
            # Parse first (sync, no yield) so UPDATE stays atomic.
            # Fresh trash revalidation happens on STEP1 (no mutate yet, yield
            # safe); UPDATE uses room-cached trash/role/session only (no DB
            # when caches are fresh -> no yield -> no cancellation loss on
            # close races, no loop blocker under load). API mutations
            # (share/unshare/delete/logout) already kick/close + invalidate,
            # so cached verdicts here are safe.
            if len(data) > 2 * 1024 * 1024:
                await _close(ws, doc_id, 4409, "oversize-payload")
                break
            try:
                t, p = read_var(data, 0)
            except (ValueError, IndexError) as e:
                log.debug("handle %s: bad varint, skip: %s", doc_id, e)
                continue
            if t == MSG_SYNC:
                try:
                    st, p = read_var(data, p)
                    ln, p = read_var(data, p)
                except (ValueError, IndexError) as e:
                    log.debug("handle %s: bad sync header, skip: %s", doc_id, e)
                    continue
                if ln < 0 or p + ln > len(data):
                    continue
                payload = data[p:p + ln]
                if st == STEP1:
                    # Fresh trash here (yield safe, no mutate yet). This is
                    # what kicks trashed-doc connections promptly.
                    if await _trashed_async(doc_id, r):
                        await _close(ws, doc_id, 4403, "trash")
                        break
                    sess = await _session_async(token)
                    if sess is None:
                        await _close(ws, doc_id, 4403, "session-expiry")
                        break
                    role_now = await _role_async(r, user or "", doc_id)
                    if not role_now:
                        await _close(ws, doc_id, 4403, "role-loss")
                        break
                    try:
                        # Diff under the per-room lock (no await while holding).
                        with r.doc_lock:
                            diff = doc.get_update(payload)
                    except Exception as e:
                        log.warning("handle %s: step1 diff failed: %s", doc_id, e)
                        continue
                    try:
                        await ws.send_bytes(blob(write_var(MSG_SYNC), write_var(STEP2),
                                                 write_var(len(diff)), diff))
                    except Exception as e:
                        log.warning("handle %s: step2 send failed: %s", doc_id, e)
                        break
                elif st in (STEP2, UPDATE) and payload:
                    # Hot path: cached-only guards (no DB when fresh -> no
                    # yield -> atomic apply, no cancellation loss, no blocker).
                    sess = await _session_async(token)
                    if sess is None:
                        await _close(ws, doc_id, 4403, "session-expiry")
                        break
                    role_now = await _role_async(r, user or "", doc_id)
                    if not role_now or r.trashed:
                        await _close(ws, doc_id, 4403, "role-loss")
                        break
                    if role_now == "reviewer":
                        continue
                    # Cheaper size gate (no full doc copy unless near limit).
                    # Room-locked variant (serializes vs flusher snapshots).
                    if not _size_ok(r, payload):
                        await _close(ws, doc_id, 4409, "MAX_TXT")
                        break
                    try:
                        # Atomic apply under the per-room lock; a room being trashed takes nothing (it would be lost).
                        with r.doc_lock:
                            refused = r.trashing
                            if not refused:
                                doc.apply_update(payload)
                                r.writers.add(user)
                    except Exception as e:
                        log.warning("handle %s: apply_update failed: %s", doc_id, e)
                        continue
                    if refused:
                        await _close(ws, doc_id, 4403, "trash")
                        break
                    try:
                        with r.doc_lock:
                            r.text_len = len(str(doc.get("typst", type=Text)).encode("utf-8"))
                    except Exception as e:
                        log.warning("handle %s: text_len update failed: %s", doc_id, e)
                    # Write-behind: mark dirty only. The flusher persists
                    # every WRITE_BEHIND_FLUSH_SECONDS; the final disconnect
                    # below flushes immediately. No DB here.
                    _mark_dirty(r)
                    await bcast(r.conns, ws, update_msg(payload))
            elif t == MSG_AWARENESS:
                if len(data) > AWARE_MAX:
                    continue
                _now = time.monotonic()
                if _now - aware_win >= 1.0:
                    aware_win, aware_n, aware_bytes = _now, 0, 0
                aware_n += 1
                aware_bytes += len(data)
                if aware_n > 60 or aware_bytes > AWARE_BYTES_PER_SEC:
                    continue  # awareness flood: drop, keep connection
                entries = _aware_entries(data)
                if entries is None:
                    continue
                sess = await _session_async(token)
                if sess is None:
                    await _close(ws, doc_id, 4403, "session-expiry")
                    break
                role_now = await _role_async(r, user or "", doc_id)
                if not role_now or r.trashed:
                    await _close(ws, doc_id, 4403, "role-loss")
                    break
                seen = r.aware.setdefault(ws, {})
                for cid, clock, state in entries:
                    if state == b"null":
                        seen.pop(cid, None)
                    elif cid in seen or len(seen) < AWARE_CLIENTS_MAX:
                        seen[cid] = (clock, state)
                await bcast(r.conns, ws, data)
    except sqlite3.OperationalError as e:
        log.warning("handle %s: loop busy: %s", doc_id, e)
        await _close(ws, doc_id, 1011, "loop-busy")
    except (WebSocketDisconnect, RuntimeError) as e:
        log.debug("handle %s: disconnect: %s", doc_id, e)
    except Exception as e:
        log.warning("handle %s: loop failed: %s", doc_id, e)
    finally:
        gone = r.aware.get(ws) or {}
        r.forget(ws)
        if gone:  # peers drop this socket's cursors now instead of after the 30 s awareness timeout
            await bcast(r.conns, None, _aware_msg([(cid, clock + 1, b"null") for cid, (clock, _) in gone.items()]))
        # Write-behind: flush on last disconnect, in a worker (a busy save never stalls other sockets).
        # Loss window = WRITE_BEHIND_FLUSH_SECONDS.
        if r.dirty and not r.conns:
            try:
                await _flush_one(doc_id, r)
            except Exception as e:
                log.warning("handle %s: final flush failed, the flusher retries: %s", doc_id, e)
        _outq.pop(ws, None)
        _pending.discard(ws)
        _pop_idle(doc_id, r)
