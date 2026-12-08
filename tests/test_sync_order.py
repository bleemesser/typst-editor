"""Room lifecycle: one ordered save path, pins against eviction, text authoritative on load, trash keeps live edits."""
import asyncio
import threading

import pytest
from conftest import make_doc, register_user
from fastapi import HTTPException
from pycrdt import Doc, Text

from backend import db, sync
from backend.services import quota


def _type(r, s):
    with r.doc_lock, r.doc.transaction():
        r.doc.get("typst", type=Text).__iadd__(s)
    sync._mark_dirty(r)


def test_an_older_snapshot_never_lands_after_a_newer_save(c, monkeypatch):
    register_user(c, "alice")
    did = make_doc(c, "D", "a")
    r = sync.room(did)
    _type(r, "b")
    save, started, release = db.save_room, threading.Event(), threading.Event()

    def slow(doc_id, yjs, text, writers=None):
        if text == "ab":  # the first flush stalls after its snapshot
            started.set()
            release.wait(5)
        save(doc_id, yjs, text, writers=writers)

    monkeypatch.setattr(db, "save_room", slow)
    first = threading.Thread(target=sync.persist, args=(did,))
    first.start()
    started.wait(5)
    _type(r, "c")
    second = threading.Thread(target=sync.persist, args=(did,))
    second.start()  # waits for the first: snapshot and commit are one step per room
    release.set()
    first.join(5)
    second.join(5)
    assert db.connect().execute("SELECT content FROM docs WHERE id=?", (did,)).fetchone()[0] == "abc"


def test_a_pinned_room_is_never_evicted(c, monkeypatch):
    register_user(c, "alice")
    did, other = make_doc(c, "D", "a"), make_doc(c, "E", "b")
    r = sync.room(did, pin=True)
    monkeypatch.setattr(sync, "ROOMS_MAX", 1)
    sync.room(other)
    assert sync.rooms.get(did) is r
    sync._unpin(r)
    assert sync._pop_idle(did, r)


def test_stored_text_wins_over_an_older_crdt_state_without_doubling(c):
    register_user(c, "alice")
    did = make_doc(c, "D", "x")
    old = Doc()
    old.get("typst", type=Text).insert(0, "old")
    db.save_room(did, old.get_update(), "old")
    with db.tx() as con:  # a REST save that died before its CRDT write
        con.execute("UPDATE docs SET content='old new' WHERE id=?", (did,))
    sync.rooms.pop(did, None)
    r = sync.room(did)
    assert sync.room_text(did) == "old new" and not r.dirty
    client = Doc()
    client.apply_update(old.get_update())
    client.apply_update(r.doc.get_update())
    assert str(client.get("typst", type=Text)) == "old new"  # a client holding the old state gets the change once


def test_trashing_keeps_unsaved_live_edits(c):
    register_user(c, "alice")
    did = make_doc(c, "D", "a")
    r = sync.room(did)
    _type(r, " live")
    assert c.post(f"/api/docs/{did}/trash").status_code == 200
    row = db.connect().execute("SELECT content, trashed FROM docs WHERE id=?", (did,)).fetchone()
    assert row["trashed"] and row["content"] == "a live"


def test_an_edit_that_cannot_be_saved_is_reported(c, monkeypatch):
    register_user(c, "alice")
    did = make_doc(c, "D", "a")
    monkeypatch.setattr(quota, "quota_cap", lambda: 0)
    with pytest.raises(HTTPException) as e:
        asyncio.run(sync.edit_doc(did, lambda t: t + "b"))
    assert e.value.status_code == 413
    assert sync.room_text(did) == "ab" and sync.rooms[did].dirty


def test_a_retired_room_never_saves_over_its_successor(c):
    register_user(c, "alice")
    did = make_doc(c, "D", "a")
    old = sync.room(did)
    _type(old, " old")
    sync.rooms.pop(did)  # evicted while a flush of it was still queued
    new = sync.room(did)
    _type(new, " new")
    assert sync.persist(did)
    assert sync._persist(did, old)  # the queued flush of the retired room lands nowhere
    assert db.connect().execute("SELECT content FROM docs WHERE id=?", (did,)).fetchone()[0] == "a new"


def test_stopping_the_flusher_during_a_flush_ends_it(c, monkeypatch):
    register_user(c, "alice")
    did = make_doc(c, "D", "a")
    _type(sync.room(did), "b")

    async def stuck(doc_id, r):
        await asyncio.sleep(3600)

    monkeypatch.setattr(sync, "_flush_one", stuck)
    monkeypatch.setattr(sync, "WRITE_BEHIND_FLUSH_SECONDS", 0)

    async def run():
        sync._flush_task = None
        sync.ensure_flusher()
        await asyncio.sleep(0.05)  # the flusher is inside _flush_one now
        await asyncio.wait_for(sync.stop_flusher(), 2)

    asyncio.run(run())


def test_a_socket_still_being_checked_gets_no_broadcast():
    sent = []

    class Sock:
        async def send_bytes(self, data):
            sent.append(data)

    async def run():
        ok, pending = Sock(), Sock()
        sync._pending.add(pending)
        try:
            await sync.bcast({ok, pending}, None, b"x")
            await asyncio.sleep(0)
        finally:
            sync._pending.discard(pending)
            sync._outq.clear()

    asyncio.run(run())
    assert sent == [b"x"]


def test_trashing_a_project_keeps_unsaved_live_edits(c):
    register_user(c, "alice")
    did = make_doc(c, "D", "a")
    pid = c.get(f"/api/docs/{did}").json()["project_id"]
    _type(sync.room(did), " live")
    assert c.delete(f"/api/projects/{pid}").status_code == 200
    row = db.connect().execute("SELECT content, trashed FROM docs WHERE id=?", (did,)).fetchone()
    assert row["trashed"] and row["content"] == "a live"


def test_a_deleted_doc_leaves_no_dirty_room_behind(c):
    register_user(c, "alice")
    did = make_doc(c, "D", "a")
    r = sync.room(did)
    _type(r, "b")
    with db.tx() as con:
        con.execute("DELETE FROM docs WHERE id=?", (did,))
    assert not sync.persist(did) and not r.dirty


def test_a_save_over_quota_is_reported_as_quota(c, monkeypatch):
    register_user(c, "alice")
    did = make_doc(c, "D", "a")
    r = sync.room(did)
    _type(r, "b")

    def full(*a, **kw):
        raise HTTPException(413, "Quota exceeded")

    monkeypatch.setattr(db, "save_room", full)
    assert not sync.persist(did) and r.dirty and r.quota_blocked


def test_a_restore_without_a_room_keeps_the_identities_a_client_holds(c):
    register_user(c, "alice")
    did = make_doc(c, "D", "draft")
    sid = c.post(f"/api/docs/{did}/snapshots", json={}).json()["id"]
    r = sync.room(did)
    _type(r, " more")
    assert sync.persist(did)
    client = Doc()
    client.apply_update(r.doc.get_update())  # an offline browser keeps this state
    sync.rooms.pop(did)
    assert c.post(f"/api/docs/{did}/snapshots/{sid}/restore", json={"force": True}).status_code == 200
    client.apply_update(sync.room(did).doc.get_update())  # it reconnects
    assert str(client.get("typst", type=Text)) == "draft"


def test_the_size_cache_follows_typing_during_a_save(c, monkeypatch):
    register_user(c, "alice")
    did = make_doc(c, "D", "a")
    r = sync.room(did)
    _type(r, "b")
    save = db.save_room

    def typing(doc_id, yjs, text, writers=None):
        save(doc_id, yjs, text, writers=writers)
        _type(r, "x" * 100)

    monkeypatch.setattr(db, "save_room", typing)
    sync.persist(did)
    assert r.text_len == len(sync.room_text(did).encode())


def test_a_room_being_trashed_takes_no_more_edits_and_a_failed_trash_reopens_it(c):
    register_user(c, "alice")
    did = make_doc(c, "D", "a")
    r = sync.room(did)
    with pytest.raises(RuntimeError), sync.trash_snapshots([did]) as snaps:
        assert snaps[did][1] == "a"
        with pytest.raises(HTTPException) as e:
            sync.edit_text(did, lambda t: t + " late")  # would land after the snapshot and be lost
        assert e.value.status_code == 410
        raise RuntimeError("trash transaction failed")
    assert not r.trashing and sync.edit_text(did, lambda t: t + "b")[1] == "ab"


def test_drop_leaves_a_pinned_room_to_its_holder(c):
    register_user(c, "alice")
    did = make_doc(c, "D", "a")
    r = sync.room(did, pin=True)
    asyncio.run(sync.drop(did))
    assert sync.rooms.get(did) is r
    sync._unpin(r)
    assert sync._pop_idle(did, r)


def test_a_forced_save_keeps_the_identities_of_unchanged_text(c):
    register_user(c, "alice")
    did = make_doc(c, "D", "one two")
    r = sync.room(did)
    client = Doc()
    client.apply_update(r.doc.get_update())
    assert c.post(f"/api/docs/{did}/save", json={"content": "one three", "force": True}).status_code == 200
    client.apply_update(r.doc.get_update())
    assert str(client.get("typst", type=Text)) == "one three"
    assert db.connect().execute("SELECT content FROM docs WHERE id=?", (did,)).fetchone()[0] == "one three"


def test_a_committed_trash_keeps_refusing_edits_until_the_restore(c):
    register_user(c, "alice")
    did = make_doc(c, "D", "a")
    r = sync.room(did, pin=True)  # a pin keeps the room past drop()
    try:
        assert c.post(f"/api/docs/{did}/trash").status_code == 200
        with pytest.raises(HTTPException) as e:
            sync.edit_text(did, lambda t: t + " lost")
        assert e.value.status_code == 410
        assert c.post(f"/api/docs/{did}/restore").status_code == 200
        assert sync.edit_text(did, lambda t: t + "b")[1] == "ab"
    finally:
        sync._unpin(r)


def test_repeating_an_unsaved_write_retries_the_save(c, monkeypatch):
    register_user(c, "alice")
    did = make_doc(c, "D", "a")
    with monkeypatch.context() as m:
        m.setattr(quota, "quota_cap", lambda: 0)
        with pytest.raises(HTTPException):
            asyncio.run(sync.edit_doc(did, lambda t: "ab"))
        with pytest.raises(HTTPException):  # same write again: still unsaved, never reported as done
            asyncio.run(sync.edit_doc(did, lambda t: "ab"))
    assert asyncio.run(sync.edit_doc(did, lambda t: "ab")) == ("ab", "ab")
    assert db.connect().execute("SELECT content FROM docs WHERE id=?", (did,)).fetchone()[0] == "ab"


def test_the_locked_fallback_of_set_text_replaces_only_the_changed_middle(c, monkeypatch):
    register_user(c, "alice")
    did = make_doc(c, "D", "one two three")
    r = sync.room(did)
    calls = []
    spans = sync.text_spans

    def busy(old, new):
        calls.append(old)
        _type(r, "!")  # someone types during every unlocked diff
        return spans(old, new)

    monkeypatch.setattr(sync, "text_spans", busy)
    sync.set_text(did, r, "one 2 three")
    assert len(calls) == 3  # three unlocked tries, then the linear fallback under the lock
    assert sync.room_text(did) == "one 2 three"
