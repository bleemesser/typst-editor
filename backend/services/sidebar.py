"""Per-user event queues over the existing SSE connection (/api/events).

Queue items are strings: "sidebar" (legacy list refresh) or
"<type>:<doc_id>" / "<type>" for typed events. Types: comment, file,
member, notification, and project (data is the project id).
"""
from __future__ import annotations

import logging

log = logging.getLogger("typst.main")


_SIDEBAR_Q: dict[str, set] = {}  # user -> {(loop, queue)} live /api/events streams (single worker)

EVENT_TYPES = ("sidebar", "comment", "file", "member", "notification", "project")

# Typed events are never coalesced (each one crosses the stream); only the
# idempotent sidebar refresh collapses. Cap guards a stuck consumer.
_TYPED_CAP = 100


def _push(user: str, item: str, coalesce: bool = False) -> None:
    try:
        _targets = list(_SIDEBAR_Q.get(user, ()))
    except RuntimeError:
        log.debug("sidebar race, next mutation retries")
        return  # set mutated concurrently; the next mutation notifies again
    for _loop, _q in _targets:
        try:
            _loop.call_soon_threadsafe(_put, _q, item, coalesce)
        except Exception as e:
            log.debug("sidebar push dropped: %s", e)


def _put(q, item: str, coalesce: bool) -> None:
    """On the stream's loop: check and insert in one step, so a burst of producers cannot pass the cap."""
    if coalesce and not q.empty():
        return
    if q.qsize() >= _TYPED_CAP:
        log.warning("sidebar queue full, dropping %r", item)
        return
    q.put_nowait(item)


def notify_sidebar(user: str) -> None:
    # Own list changed elsewhere (MCP, other tab): wake every open sidebar stream of this user.
    # Def endpoints run in a worker thread: schedule into the loop thread-safely.
    # Coalesce: one pending event is enough, sidebar() refetches everything anyway.
    _push(user, "sidebar", coalesce=True)


def emit(user: str, etype: str, doc_id: str = "") -> None:
    """Typed per-user event. Unknown types are dropped (fail-closed)."""
    if etype not in EVENT_TYPES or etype == "sidebar":
        log.warning("sidebar emit dropped bad type: %r", etype)
        return
    _push(user, f"{etype}:{doc_id}" if doc_id else etype)


def doc_users(doc_id: str, guests: bool = True) -> list[str]:
    """Owner + sharees of a doc (event fan-out, read-only); guests=False: project people only."""
    from backend import db as _db

    con = _db.connect()
    try:
        d = con.execute("SELECT owner, project_id FROM docs WHERE id=?", (doc_id,)).fetchone()
        if not d:
            return []
        rows = con.execute("SELECT username FROM shares WHERE doc_id=?", (doc_id,)).fetchall() if guests else []
        members = con.execute("SELECT username FROM project_members WHERE project_id=?", (d["project_id"],)).fetchall()
        return list({d["owner"], *[r["username"] for r in rows], *[r["username"] for r in members]})
    finally:
        con.close()


def emit_doc(doc_id: str, etype: str, exclude: str = "", guests: bool = True) -> None:
    """Typed per-doc event to everyone with access (owner + sharees)."""
    for user in doc_users(doc_id, guests):
        if user != exclude:
            emit(user, etype, doc_id)
