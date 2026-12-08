"""Regressions from the final review: writer attribution, name-freeing loops, PUT role checks, deferred room
retirement, project restores of old versions, trusted references of accepts, and promotion of live modules."""
import asyncio
import json
import threading
import time

from conftest import login, put_file, register_user
from fastapi import HTTPException
from pycrdt import Text

from backend import db, sync
from backend.services import project_files, project_history, quota


def _guest_setup(c):
    register_user(c, "bob")
    register_user(c, "alice")
    login(c, "alice")
    pid = c.post("/api/projects", json={"title": "P"}).json()["id"]
    did = c.post(f"/api/projects/{pid}/docs", json={"title": "D", "content": "hello\n"}).json()["id"]
    assert put_file(c, pid, "secret.png", b"\x89PNGsecret").status_code == 200
    assert c.post(f"/api/docs/{did}/share", json={"username": "bob", "role": "editor"}).status_code == 200
    return pid, did


def _guest_refs(did):
    con = db.connect()
    try:
        return json.loads(con.execute("SELECT guest_refs FROM docs WHERE id=?", (did,)).fetchone()[0] or "[]")
    finally:
        con.close()


def _append(line):
    return lambda old: old + line


def _run(fn, timeout=5.0):
    out = {}

    def go():
        try:
            out["r"] = fn()
        except Exception as e:
            out["e"] = e
    t = threading.Thread(target=go, daemon=True)
    t.start()
    t.join(timeout)
    assert not t.is_alive(), "request never ended"
    if "e" in out:
        raise out["e"]
    return out["r"]


def test_guest_typing_during_a_save_stays_untrusted(c, monkeypatch):
    pid, did = _guest_setup(c)
    r = sync.room(did, pin=True)
    orig = sync._save
    state = {"n": 0}

    def save(key, room, yjs, text, writers):
        orig(key, room, yjs, text, writers)
        if state["n"] == 0:  # the guest's paste lands while the first save is in flight
            state["n"] = 1
            sync._edit(room, _append('#image("/secret.png")\n'), "bob")
    monkeypatch.setattr(sync, "_save", save)
    sync._edit(r, lambda old: "a" + old, "alice")
    sync._persist(did, r)
    assert r.dirty and "bob" in r.writers
    sync._edit(r, lambda old: "b" + old, "alice")
    sync._persist(did, r)
    assert "secret.png" not in _guest_refs(did)
    login(c, "bob")
    assert c.get(f"/api/projects/{pid}/files/secret.png").status_code == 404


def test_rest_edit_records_its_writer_with_the_edit(c, monkeypatch):
    pid, did = _guest_setup(c)
    r = sync.room(did, pin=True)
    sync._edit(r, lambda old: "a" + old, "alice")
    real = sync._mark_dirty
    racers = []

    def mark(room):  # a flusher snapshot waits for the edit's doc_lock hold
        real(room)
        t = threading.Thread(target=sync._persist, args=(did, room))
        t.start()
        racers.append(t)
        time.sleep(0.1)
    monkeypatch.setattr(sync, "_mark_dirty", mark)
    sync._edit(r, _append('#image("/secret.png")\n'), "bob")
    for t in racers:
        t.join()
    monkeypatch.setattr(sync, "_mark_dirty", real)
    sync._persist(did, r)
    assert "secret.png" not in _guest_refs(did)


def test_a_failed_save_keeps_its_writers(c, monkeypatch):
    pid, did = _guest_setup(c)
    r = sync.room(did, pin=True)
    sync._edit(r, _append('#image("/secret.png")\n'), "bob")

    def boom(*a):
        raise RuntimeError("disk")
    monkeypatch.setattr(sync, "_save", boom)
    assert not sync._persist(did, r)
    assert "bob" in r.writers


def test_restore_under_a_file_fails_cleanly(c):
    register_user(c, "alice")
    pid = c.post("/api/projects", json={"title": "P"}).json()["id"]
    did = c.post(f"/api/projects/{pid}/docs", json={"title": "a", "folder": "notes", "content": "x"}).json()["id"]
    assert c.post(f"/api/docs/{did}/trash").status_code == 200
    assert put_file(c, pid, "notes", b"plain").status_code == 200
    r = _run(lambda: c.post(f"/api/docs/{did}/restore"))
    assert r.status_code == 409 and "notes" in r.text
    assert put_file(c, pid, "other.txt", b"y").status_code == 200  # the write lock is free


def test_duplicate_into_a_file_fails_cleanly(c):
    register_user(c, "alice")
    pid = c.post("/api/projects", json={"title": "P"}).json()["id"]
    did = c.post(f"/api/projects/{pid}/docs", json={"title": "D", "content": "x"}).json()["id"]
    put_file(c, pid, "refs.bib", b"x")
    r = _run(lambda: c.post(f"/api/projects/{pid}/transfer", json={"target_project_id": pid, "kind": "document", "doc_id": did,
                                                                     "duplicate": True, "target_folder": "refs.bib"}))
    assert r.status_code in (400, 409)


def test_put_rename_under_a_file_fails_cleanly(c):
    register_user(c, "alice")
    pid = c.post("/api/projects", json={"title": "P"}).json()["id"]
    put_file(c, pid, "refs.bib", b"x")
    put_file(c, pid, "refs.bib/x.bib", b"x")  # refused: a file where its folder would be
    r = _run(lambda: c.put(f"/api/projects/{pid}/files/refs.bib/x.bib", content=b"y", params={"conflict": "rename"}))
    assert r.status_code in (400, 409)
    register_user(c, "mallory")
    r = _run(lambda: c.put(f"/api/projects/{pid}/files/refs.bib/x.bib", content=b"y", params={"conflict": "rename"}))
    assert r.status_code == 404


def test_put_hides_metadata_from_non_members_and_guests(c):
    pid, did = _guest_setup(c)
    hidden = c.post(f"/api/projects/{pid}/docs", json={"title": "Secret", "content": "s"}).json()["id"]
    assert hidden
    register_user(c, "mallory")
    for who in ("mallory", "bob"):
        login(c, who)
        for path in ("secret.png", "Secret.typ", "Secret.typ/x", "secret.png/x"):
            r = c.put(f"/api/projects/{pid}/files/{path}", content=b"z")
            assert r.status_code == 404, (who, path, r.text)
            assert "version" not in r.text and "Secret" not in r.text
    login(c, "bob")
    r = c.put(f"/api/projects/{pid}/files/D.typ", content=b"z")
    assert r.status_code == 409 and r.json()["detail"]["doc_id"] == did  # the guest's own document


def test_rolled_back_removal_keeps_the_live_room(c, monkeypatch):
    register_user(c, "alice")
    pid = c.post("/api/projects", json={"title": "P"}).json()["id"]
    assert put_file(c, pid, "ch.typ", b"hello").status_code == 200
    key = f"{sync.FILE_ROOM}{pid}/ch.typ"
    r = sync.room(key)
    with r.doc_lock:
        r.doc.get("typst", type=Text).insert(0, "UNSAVED ")
    sync._mark_dirty(r)

    def boom(user, extra, con=None):
        raise HTTPException(413, "Quota exceeded")
    real = quota.check_quota
    monkeypatch.setattr(quota, "check_quota", boom)
    try:
        asyncio.run(project_files.move(pid, "ch.typ", "ch2.typ", "alice", force=True))
    except HTTPException as e:
        assert e.status_code == 413
    monkeypatch.setattr(quota, "check_quota", real)
    assert not r.retired
    asyncio.run(sync.sync_file_rooms())
    assert sync.rooms.get(key) is r
    sync.flush_all()
    assert c.get(f"/api/projects/{pid}/files/ch.typ").content == b"UNSAVED hello"
    asyncio.run(project_files.move(pid, "ch.typ", "ch2.typ", "alice", force=True))
    assert r.retired


def test_restore_of_an_old_version_with_clashing_names(c):
    register_user(c, "alice")
    pid = c.post("/api/projects", json={"title": "P"}).json()["id"]
    c.post(f"/api/projects/{pid}/docs", json={"title": "Keep", "content": "k"})
    assert put_file(c, pid, "ch/part.typ", b"module").status_code == 200
    sid = c.post(f"/api/projects/{pid}/snapshots", json={"label": "v"}).json()["id"]
    with db.tx() as con:
        state = project_history.load(con.execute("SELECT content FROM project_snapshots WHERE id=?", (sid,)).fetchone()[0])
        state["documents"] += [{"id": db.new_id("d_"), "title": t, "folder": f, "content": t} for t, f in
                               (("Intro", ""), ("intro", ""), ("part", "ch"))]
        con.execute("UPDATE project_snapshots SET content=? WHERE id=?", (json.dumps(state, sort_keys=True), sid))
    r = c.post(f"/api/projects/{pid}/snapshots/{sid}/restore", json={"force": True})
    assert r.status_code == 200, r.text
    paths = {e["path"] for e in c.get(f"/api/projects/{pid}").json()["entries"]}
    assert {"Keep.typ", "Intro.typ", "intro (2).typ", "ch/part (2).typ", "ch/part.typ"} <= paths


def test_accepted_suggestion_reference_is_trusted(c):
    pid, did = _guest_setup(c)
    login(c, "bob")
    cid = c.post(f"/api/docs/{did}/suggestions", json={"old_string": "hello", "new_string": '#image("/secret.png")'}).json()["id"]
    assert c.get(f"/api/projects/{pid}/files/secret.png").status_code == 404
    login(c, "alice")
    assert c.post(f"/api/docs/{did}/suggestions/{cid}/accept").status_code == 200
    sync.flush_all()
    assert "secret.png" in _guest_refs(did)
    login(c, "bob")
    assert c.get(f"/api/projects/{pid}/files/secret.png").status_code == 200


def test_accepted_proposal_reference_is_trusted(c):
    pid, did = _guest_setup(c)
    files = [{"kind": "document", "doc_id": did, "path": "D.typ", "action": "modify", "base": "hello\n",
              "content": 'hello\n#image("/secret.png")\n', "changes": [{"old_string": "hello\n", "new_string": 'hello\n#image("/secret.png")\n'}]}]
    package = c.post(f"/api/projects/{pid}/proposals", json={"title": "img", "files": files}).json()
    r = c.post(f"/api/projects/{pid}/proposals/{package['id']}/accept", json={"revision": package["revision"]})
    assert r.status_code == 200, r.text
    assert "secret.png" in _guest_refs(did)


def test_promote_keeps_typing_after_the_flush(c, monkeypatch):
    register_user(c, "alice")
    pid = c.post("/api/projects", json={"title": "P"}).json()["id"]
    assert put_file(c, pid, "part.typ", b"= Part").status_code == 200
    key = f"{sync.FILE_ROOM}{pid}/part.typ"
    r = sync.room(key)
    real = sync.flush_files

    async def flush(project_id):
        ok = await real(project_id)
        with r.doc_lock:  # a keystroke between the flush and the copy
            t = r.doc.get("typst", type=Text)
            t.insert(len(str(t).encode()), " late")
        sync._mark_dirty(r)
        return ok
    monkeypatch.setattr(sync, "flush_files", flush)
    res = c.post(f"/api/projects/{pid}/files-promote", json={"path": "part.typ"})
    assert res.status_code == 200, res.text
    did = res.json()["doc_id"]
    assert c.get(f"/api/docs/{did}").json()["content"] == "= Part late"
    with db.tx() as con:
        yjs = con.execute("SELECT yjs FROM docs WHERE id=?", (did,)).fetchone()[0]
    assert yjs == r.doc.get_update()  # same CRDT history: a client merging its old copy adds nothing twice
