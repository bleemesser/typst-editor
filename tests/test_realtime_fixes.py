"""Regressions of the real-time audit: room locks, over-quota saves, eviction, awareness and proposal anchoring."""
import asyncio
import concurrent.futures
import threading

import pytest
from conftest import login, make_doc, register_user
from fastapi import HTTPException
from pycrdt import Text
from ws_helpers import _parse, _step1

from backend import db, sync
from backend.services import change_packages, quota, suggestions


def _free(lock) -> bool:
    """Whether another thread (the event loop, in production) could take the lock right now."""
    with concurrent.futures.ThreadPoolExecutor(1) as pool:
        return pool.submit(lambda: lock.acquire(blocking=False) and (lock.release() or True)).result()


def _type(r, s):
    with r.doc_lock, r.doc.transaction():
        r.doc.get("typst", type=Text).__iadd__(s)
    sync._mark_dirty(r)


def _content(did):
    con = db.connect()
    try:
        return con.execute("SELECT content FROM docs WHERE id=?", (did,)).fetchone()[0]
    finally:
        con.close()


def _project(c, did):
    return c.get(f"/api/docs/{did}").json()["project_id"]


def test_suggestion_accept_never_holds_the_room_lock_during_its_transaction(c, monkeypatch):
    register_user(c, "alice")
    did = make_doc(c, "Lock", "one two")
    room = sync.room(did, pin=True)
    cid = c.post(f"/api/docs/{did}/suggestions", json={"old_string": "two", "new_string": "2"}).json()["id"]
    seen = []
    check = quota.check_quota

    def probe(*a, **kw):
        seen.append(_free(room.doc_lock))
        return check(*a, **kw)

    monkeypatch.setattr(quota, "check_quota", probe)
    try:
        assert c.post(f"/api/docs/{did}/suggestions/{cid}/accept").status_code == 200
    finally:
        sync._unpin(room)
    assert seen and all(seen)
    assert _content(did) == "one 2"


def test_typing_during_a_suggestion_accept_is_kept_and_saved_later(c, monkeypatch):
    register_user(c, "alice")
    did = make_doc(c, "Typing", "one two")
    room = sync.room(did, pin=True)
    cid = c.post(f"/api/docs/{did}/suggestions", json={"old_string": "two", "new_string": "2"}).json()["id"]
    check = quota.check_quota

    def typing(*a, **kw):
        if not room.dirty:  # a keystroke arrives on the loop while the transaction runs
            with room.doc_lock, room.doc.transaction():
                room.doc.get("typst", type=Text).insert(0, "typed ")
            sync._mark_dirty(room)
        return check(*a, **kw)

    monkeypatch.setattr(quota, "check_quota", typing)
    try:
        suggestions.accept("alice", did, cid)
        assert sync.room_text(did) == "typed one 2"
        assert room.dirty  # the row holds the accept, the typing still needs its save
        assert sync.persist(did)
    finally:
        sync._unpin(room)
    assert _content(did) == "typed one 2"


def test_package_accept_never_holds_the_room_lock_during_its_transaction(c, monkeypatch):
    register_user(c, "alice")
    did = make_doc(c, "Package lock", "alpha beta\n")
    project = _project(c, did)
    room = sync.room(did, pin=True)
    package = c.post(f"/api/projects/{project}/proposals", json={"title": "P", "files": [
        {"kind": "document", "doc_id": did, "action": "modify", "base": "alpha beta\n", "content": "alpha BETA\n",
         "changes": [{"old_string": "alpha beta\n", "new_string": "alpha BETA\n"}]}]}).json()
    seen = []
    check = quota.check_quota

    def probe(*a, **kw):
        seen.append(_free(room.doc_lock))
        return check(*a, **kw)

    monkeypatch.setattr(quota, "check_quota", probe)
    try:
        r = c.post(f"/api/projects/{project}/proposals/{package['id']}/accept", json={"revision": package["revision"]})
        assert r.status_code == 200, r.text
    finally:
        sync._unpin(room)
    assert seen and all(seen)
    assert _content(did) == "alpha BETA\n"


def test_an_edit_function_runs_outside_the_room_lock(c):
    register_user(c, "alice")
    did = make_doc(c, "Edit fn", "a")
    room = sync.room(did, pin=True)
    seen = []

    def fn(text):
        seen.append(_free(room.doc_lock))
        return text + "b"

    try:
        assert asyncio.run(sync.edit_doc(did, fn)) == ("a", "ab")
    finally:
        sync._unpin(room)
    assert seen == [True]


def test_an_edit_function_is_retried_when_people_typed_meanwhile(c):
    register_user(c, "alice")
    did = make_doc(c, "Retry", "a")
    room = sync.room(did, pin=True)
    calls = []

    def fn(text):
        calls.append(text)
        if len(calls) == 1:
            _type(room, "x")  # typed between the read and the apply
        return text.replace("a", "A")

    try:
        sync.edit_text(did, fn)
    finally:
        sync._unpin(room)
    assert calls == ["a", "ax"]
    assert sync.room_text(did) == "Ax"


def test_over_quota_saves_that_shrink_storage_land(c, monkeypatch):
    register_user(c, "alice")
    did = make_doc(c, "Full", "x" * 5000)
    monkeypatch.setattr(quota, "quota_cap", lambda: 0)
    old, new = asyncio.run(sync.edit_doc(did, lambda t: ""))
    assert (len(old), new) == (5000, "")
    assert _content(did) == ""
    r = sync.rooms.get(did)
    assert r is None or (not r.dirty and not r.quota_blocked)
    with pytest.raises(HTTPException) as e:  # growing is still refused
        asyncio.run(sync.edit_doc(did, lambda t: "y" * 100))
    assert e.value.status_code == 413
    assert sync.rooms[did].quota_blocked and _content(did) == ""


def test_connected_editors_hear_that_saves_are_blocked(c, monkeypatch):
    register_user(c, "alice")
    login(c, "alice")
    did = make_doc(c, "Blocked", "a")
    with c.websocket_connect(f"/ws/{did}") as ws:
        ws.receive_bytes()  # step 1
        monkeypatch.setattr(quota, "quota_cap", lambda: 0)
        r = sync.rooms[did]
        _type(r, "grow")

        async def flush():
            await sync._flush_one(did, r)
            await asyncio.sleep(0.05)

        c.portal.call(flush)
        assert ws.receive_bytes() == sync.write_var(sync.MSG_SAVE_STATE) + sync.write_var(sync.SAVE_QUOTA)
        monkeypatch.setattr(quota, "quota_cap", lambda: 10**12)
        c.portal.call(flush)
        assert ws.receive_bytes() == sync.write_var(sync.MSG_SAVE_STATE) + sync.write_var(sync.SAVE_OK)
    assert _content(did) == "agrow"


def test_rooms_opened_by_rest_or_agent_edits_are_not_kept(c):
    register_user(c, "alice")
    did = make_doc(c, "Evict", "a")
    asyncio.run(sync.edit_doc(did, lambda t: t + "b"))
    assert did not in sync.rooms
    assert _content(did) == "ab"


def test_writers_of_a_save_outside_the_flusher_reach_the_checkpoint(c, monkeypatch):
    from backend.services import project_history

    register_user(c, "alice")
    did = make_doc(c, "Writers", "a")
    r = sync.room(did)
    _type(r, "b")
    r.writers.add("alice")
    calls = []
    monkeypatch.setattr(project_history, "auto_document", lambda doc_id, **kw: calls.append((doc_id, kw["writers"])))
    assert sync.persist(did)  # the last-disconnect save
    sync.rooms.pop(did)  # the room is gone before the flusher runs
    sync.run_after_save()
    assert calls == [(did, frozenset({"alice"}))]


def test_one_failing_room_does_not_stop_the_shutdown_flush(c, monkeypatch):
    register_user(c, "alice")
    first, second = make_doc(c, "First", "a"), make_doc(c, "Second", "a")
    for did in (first, second):
        _type(sync.room(did), "b")
    save = db.save_room

    def flaky(doc_id, yjs, text, writers=None):
        if doc_id == first:
            raise RuntimeError("database is locked")
        return save(doc_id, yjs, text, writers=writers)

    monkeypatch.setattr(db, "save_room", flaky)
    order = list(sync.rooms)
    assert order.index(first) < order.index(second)
    sync.flush_all()
    assert _content(second) == "ab"


def test_a_deleted_and_recreated_file_never_gets_the_old_rooms_edits(c):
    from backend.services import file_rooms

    register_user(c, "alice")
    did = make_doc(c, "Files", "a")
    project = _project(c, did)
    assert c.put(f"/api/projects/{project}/files/part.typ", content=b"old text").status_code == 200
    key = file_rooms.key(project, "part.typ")
    r = sync.room(key)
    _type(r, " unsaved")
    sync.retire_file_room(project, "part.typ")
    asyncio.run(sync.sync_file_rooms())
    assert key not in sync.rooms


def test_awareness_of_a_closed_socket_is_removed_and_replayed_to_new_ones(c):
    register_user(c, "alice")
    login(c, "alice")
    did = make_doc(c, "Aware", "a")
    state = b'{"user":{"name":"alice"}}'
    body = sync.write_var(1) + sync.write_var(77) + sync.write_var(3) + sync.write_var(len(state)) + state
    msg = sync.write_var(sync.MSG_AWARENESS) + sync.write_var(len(body)) + body
    with c.websocket_connect(f"/ws/{did}") as watcher:
        watcher.receive_bytes()
        with c.websocket_connect(f"/ws/{did}") as peer:
            peer.receive_bytes()
            peer.send_bytes(_step1())
            peer.receive_bytes()
            peer.send_bytes(msg)
            assert watcher.receive_bytes() == msg
            with c.websocket_connect(f"/ws/{did}") as late:
                late.receive_bytes()  # step 1
                assert sync._aware_entries(late.receive_bytes()) == [(77, 3, state)]
        assert sync._aware_entries(watcher.receive_bytes()) == [(77, 4, b"null")]


def test_malformed_awareness_is_not_relayed(c):
    register_user(c, "alice")
    login(c, "alice")
    did = make_doc(c, "Bad aware", "a")
    with c.websocket_connect(f"/ws/{did}") as wa:
        wa.receive_bytes()
        with c.websocket_connect(f"/ws/{did}") as wb:
            wb.receive_bytes()
            wa.send_bytes(sync.write_var(sync.MSG_AWARENESS) + b"\x05junk")
            wb.send_bytes(_step1())
            assert _parse(wb.receive_bytes())[:2] == (sync.MSG_SYNC, sync.STEP2)


def test_a_proposal_hunk_applies_only_where_it_was_proposed():
    base = "x = 1\nn = 5\n"
    change = {"old_string": "x = 1\n", "new_string": "x = 9\n"}
    current = "a\nmax = 1\nb\n"
    with pytest.raises(HTTPException) as e:
        change_packages.apply_changes(current, [change], base)
    assert e.value.status_code == 409
    moved = "intro\nx = 1\nn = 6\n"  # edits elsewhere move the hunk but keep it
    assert change_packages.apply_changes(moved, [change], base) == "intro\nx = 9\nn = 6\n"


def test_a_hunk_keeps_its_place_when_the_same_text_appears_twice_after_a_partial_accept(c):
    register_user(c, "alice")
    base = "keep\nold\nend\n"
    did = make_doc(c, "Twice", base)
    project = _project(c, did)
    content = "old\nold\nnew end\n"
    package = c.post(f"/api/projects/{project}/proposals", json={"title": "P", "files": [
        {"kind": "document", "doc_id": did, "action": "modify", "base": base, "content": content,
         "changes": [{"old_string": "keep\n", "new_string": "old\n"}, {"old_string": "old\nend\n", "new_string": "old\nnew end\n"}]}]}).json()
    f = package["files"][0]
    r = c.post(f"/api/projects/{project}/proposals/{package['id']}/accept",
               json={"revision": package["revision"], "file_id": f["id"], "change_id": f["changes"][0]["id"]})
    assert r.status_code == 200, r.text
    rest = r.json()["files"][0]
    assert rest["base"] == "old\nold\nend\n" and rest["changes"][0]["at"] == 4
    r = c.post(f"/api/projects/{project}/proposals/{package['id']}/accept", json={"revision": r.json()["revision"]})
    assert r.status_code == 200, r.text
    assert _content(did) == content


def test_a_proposal_that_deletes_a_document_closes_its_room_before_the_commit(c, monkeypatch):
    register_user(c, "alice")
    did = make_doc(c, "Gone", "text")
    project = _project(c, did)
    room = sync.room(did, pin=True)
    package = c.post(f"/api/projects/{project}/proposals", json={"title": "P", "files": [
        {"kind": "document", "doc_id": did, "action": "delete", "base": "text"}]}).json()
    seen = []
    check = quota.check_quota

    def probe(*a, **kw):
        seen.append(room.trashing)
        return check(*a, **kw)

    monkeypatch.setattr(quota, "check_quota", probe)
    try:
        r = c.post(f"/api/projects/{project}/proposals/{package['id']}/accept", json={"revision": package["revision"]})
        assert r.status_code == 200, r.text
    finally:
        sync._unpin(room)
    assert seen == [True]


def test_rejecting_hunks_tells_the_author_and_the_verdict(c):
    register_user(c, "bob")
    register_user(c, "alice")
    did = make_doc(c, "Verdict", "a\nb\n")
    project = _project(c, did)
    assert c.post(f"/api/projects/{project}/members", json={"username": "bob", "role": "editor"}).status_code == 200
    login(c, "bob")
    package = c.post(f"/api/projects/{project}/proposals", json={"title": "Two", "files": [
        {"kind": "document", "doc_id": did, "action": "modify", "base": "a\nb\n", "content": "A\nB\n",
         "changes": [{"old_string": "a\n", "new_string": "A\n"}, {"old_string": "b\n", "new_string": "B\n"}]}]}).json()
    login(c, "alice")
    f = package["files"][0]
    corrected = {**f, "content": "A\nb\n", "changes": [{"old_string": "a\n", "new_string": "A\n"}]}
    r = c.patch(f"/api/projects/{project}/proposals/{package['id']}", json={"title": "Two", "revision": package["revision"], "files": [corrected]})
    assert r.status_code == 200, r.text
    assert c.post(f"/api/projects/{project}/proposals/{package['id']}/accept", json={"revision": r.json()["revision"]}).status_code == 200
    login(c, "bob")
    texts = [n["text"] for n in c.get("/api/notifications").json()["items"] if n["type"] == "reviewed"]
    assert texts == ["partly accepted, some rejected: Two"]


def test_the_flusher_saves_every_room_before_a_slow_checkpoint(c, monkeypatch):
    from backend.services import project_history

    register_user(c, "alice")
    first, second = make_doc(c, "One", "a"), make_doc(c, "Two", "a")
    started, release = threading.Event(), threading.Event()

    def slow(doc_id, **kw):
        started.set()
        release.wait(5)

    monkeypatch.setattr(project_history, "auto_document", slow)

    async def tick():
        _type(sync.room(first), "b")
        await sync._flush_dirty()
        sync._kick_after_save()
        await asyncio.to_thread(started.wait, 5)
        _type(sync.room(second), "b")
        await sync._flush_dirty()  # the checkpoint of the first room is still running
        saved = _content(second)
        release.set()
        await sync._after_task
        return saved

    assert asyncio.run(tick()) == "ab"


def test_file_rooms_behind_nothing_are_not_read_from_disk(c, monkeypatch):
    from backend.services import file_rooms

    register_user(c, "alice")
    did = make_doc(c, "Disk", "a")
    project = _project(c, did)
    assert c.put(f"/api/projects/{project}/files/m.typ", content=b"m").status_code == 200
    sync.room(file_rooms.key(project, "m.typ"))
    reads = []
    monkeypatch.setattr(file_rooms, "current", lambda key: reads.append(key))
    asyncio.run(sync.sync_file_rooms())
    assert reads == []



def test_image_exports_are_capped_by_pages_and_size(monkeypatch):
    from backend import render

    text = "a\n#pagebreak()\nb\n#pagebreak()\nc\n"
    assert render._page_count("1-3,5") == 4
    with pytest.raises(HTTPException) as e:
        render.build_export_payload("T", text, [], "png", pages=f"1-{render.EXPORT_RASTER_PAGES + 1}")
    assert e.value.status_code == 400
    monkeypatch.setattr(render, "EXPORT_RASTER_PAGES", 2)
    with pytest.raises(HTTPException) as e:
        render.build_export_payload("T", text, [], "svg")
    assert e.value.status_code == 413
    monkeypatch.setattr(render, "EXPORT_MAX", 10)
    with pytest.raises(HTTPException) as e:
        render.build_export_payload("T", text, [], "svg", pages="1-2")
    assert e.value.status_code == 413


def test_open_proposals_are_counted_per_project_for_members_only(c):
    register_user(c, "bob")
    register_user(c, "alice")
    did = make_doc(c, "Count", "a\n")
    project = _project(c, did)
    assert c.post(f"/api/projects/{project}/proposals", json={"title": "P", "files": [
        {"kind": "document", "doc_id": did, "action": "modify", "base": "a\n", "content": "b\n",
         "changes": [{"old_string": "a\n", "new_string": "b\n"}]}]}).status_code == 200
    assert c.get("/api/proposals/pending").json() == {"projects": {project: 1}}
    login(c, "bob")
    assert c.get("/api/proposals/pending").json() == {"projects": {}}
