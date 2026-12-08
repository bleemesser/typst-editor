import asyncio

import pytest
from conftest import docs_in, login, put_file, register_user
from fastapi.websockets import WebSocketDisconnect
from pycrdt import Doc, Text
from ws_helpers import _parse, _step1

from backend import sync
from backend.services import file_rooms, project_files


def _project(c):
    pid = c.post("/api/projects", json={"title": "Thesis"}).json()["id"]
    c.post(f"/api/projects/{pid}/docs", json={"title": "Main"})
    assert put_file(c, pid, "chapters/intro.typ", b"= Intro\nHello\n").status_code == 200
    return pid


def _join(ws):
    """Client side of the handshake: returns a Doc holding the server text."""
    assert _parse(ws.receive_bytes())[:2] == (sync.MSG_SYNC, sync.STEP1)
    ws.send_bytes(_step1())
    t, st, payload = _parse(ws.receive_bytes())
    assert (t, st) == (sync.MSG_SYNC, sync.STEP2)
    doc = Doc()
    doc.apply_update(payload)
    return doc


def _send_insert(ws, doc, pos, s):
    before = doc.get_state()
    text = doc.get("typst", type=Text)
    text.insert(pos, s)
    upd = doc.get_update(before)
    ws.send_bytes(sync.blob(sync.write_var(sync.MSG_SYNC), sync.write_var(sync.UPDATE), sync.write_var(len(upd)), upd))


def _wait_text(key, want):
    for _ in range(100):
        if sync.room_text(key) == want:
            return
        asyncio.run(asyncio.sleep(0.02))
    raise AssertionError(sync.room_text(key))


def test_editor_edits_file_live_and_it_saves(c):
    register_user(c, "alice")
    pid = _project(c)
    key = file_rooms.key(pid, "chapters/intro.typ")
    with c.websocket_connect(f"/ws/file/{pid}/chapters/intro.typ") as ws:
        doc = _join(ws)
        assert str(doc.get("typst", type=Text)) == "= Intro\nHello\n"
        _send_insert(ws, doc, len("= Intro\n"), "Live ")
        _wait_text(key, "= Intro\nLive Hello\n")
        # a reader of the file sees the live text before the write-behind save
        assert c.get(f"/api/projects/{pid}/files/chapters/intro.typ").text == "= Intro\nLive Hello\n"
    sync.flush_all()
    assert project_files.store.get(pid, "chapters/intro.typ") == b"= Intro\nLive Hello\n"
    listed = {f["path"]: f["version"] for f in c.get(f"/api/projects/{pid}/files").json()["files"]}
    assert listed["chapters/intro.typ"] == project_files.version(b"= Intro\nLive Hello\n")


def test_reviewer_reads_but_cannot_write(c):
    register_user(c, "alice")
    pid = _project(c)
    register_user(c, "bob")
    login(c, "alice")
    c.post(f"/api/projects/{pid}/members", json={"username": "bob", "role": "reviewer"})
    login(c, "bob")
    key = file_rooms.key(pid, "chapters/intro.typ")
    with c.websocket_connect(f"/ws/file/{pid}/chapters/intro.typ") as ws:
        doc = _join(ws)
        _send_insert(ws, doc, 0, "nope ")
        ws.send_bytes(_step1())  # round trip: the update above was handled before this answer
        _parse(ws.receive_bytes())
        assert sync.room_text(key) == "= Intro\nHello\n"


@pytest.mark.parametrize("path", ["chapters/intro.typ", "missing.typ", "logo.png"])
def test_outsider_missing_or_binary_4403(c, path):
    register_user(c, "alice")
    pid = _project(c)
    put_file(c, pid, "logo.png", b"\x89PNG")
    if path == "chapters/intro.typ":
        register_user(c, "mallory")
    with c.websocket_connect(f"/ws/file/{pid}/{path}") as ws:
        with pytest.raises(WebSocketDisconnect) as e:
            ws.receive_bytes()
    assert e.value.code == 4403


def test_merge3_keeps_both_sides():
    base = "a\nb\nc\n"
    assert sync.merge3(base, "a\nB\nc\n", "a\nb\nC\n") == "a\nB\nC\n"
    assert sync.merge3(base, "x\na\nb\nc\n", "a\nb\nc\nz\n") == "x\na\nb\nc\nz\n"
    assert sync.merge3(base, "a\nB\nc\n", "a\nX\nc\n") == "a\nB\nc\n"  # same line: live text wins
    assert sync.merge3(base, base, "new\n") == "new\n"


def test_outside_write_merges_into_live_room(c):
    register_user(c, "alice")
    pid = _project(c)
    key = file_rooms.key(pid, "chapters/intro.typ")
    sync.edit_text(key, lambda s: s.replace("Hello", "Hello live"))
    put_file(c, pid, "chapters/intro.typ", b"= Intro!\nHello\n", force="true")  # e.g. an accepted proposal
    asyncio.run(sync.sync_file_rooms())
    assert sync.room_text(key) == "= Intro!\nHello live\n"
    assert sync.persist(key)
    assert project_files.store.get(pid, "chapters/intro.typ") == b"= Intro!\nHello live\n"


def test_reload_catches_up_without_doubling(c):
    register_user(c, "alice")
    pid = _project(c)
    key = file_rooms.key(pid, "chapters/intro.typ")
    sync.edit_text(key, lambda s: s + "More\n")
    assert sync.persist(key)
    client = Doc()
    client.apply_update(sync.room_snapshot(key)[0])  # a browser keeps this state across a reconnect
    sync.rooms.clear()
    put_file(c, pid, "chapters/intro.typ", b"= Intro\nHello\nMore\nAgain\n", force="true")
    r = sync.room(key)
    assert sync.room_text(key) == "= Intro\nHello\nMore\nAgain\n"
    r.doc.apply_update(client.get_update())
    assert sync.room_text(key) == "= Intro\nHello\nMore\nAgain\n"


def test_deleted_file_closes_room(c):
    register_user(c, "alice")
    pid = _project(c)
    key = file_rooms.key(pid, "chapters/intro.typ")
    sync.room(key)
    assert c.delete(f"/api/projects/{pid}/files/chapters/intro.typ", params={"version": project_files.version(b"= Intro\nHello\n")}).status_code == 200
    asyncio.run(sync.sync_file_rooms())
    assert key not in sync.rooms


def test_member_removed_loses_room(c):
    register_user(c, "alice")
    pid = _project(c)
    register_user(c, "bob")
    login(c, "alice")
    c.post(f"/api/projects/{pid}/members", json={"username": "bob", "role": "editor"})
    assert file_rooms.doc_role("bob", file_rooms.key(pid, "chapters/intro.typ")) == "editor"
    c.delete(f"/api/projects/{pid}/members/bob")
    assert file_rooms.doc_role("bob", file_rooms.key(pid, "chapters/intro.typ")) is None


def _file_comment(c, did, path="chapters/intro.typ", **kw):
    r = c.post(f"/api/docs/{did}/comments", json={"anchor": 2, "text": "Check this", "quote": "Hello", "anchor_quote": "Hello", "path": path, **kw})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_module_comments_are_shared_across_the_projects_documents(c):
    register_user(c, "alice")
    pid = _project(c)
    main = docs_in(c.get(f"/api/projects/{pid}").json())[0]["id"]
    other = c.post(f"/api/projects/{pid}/docs", json={"title": "Appendix"}).json()["id"]
    cid = _file_comment(c, main)
    q = {"path": "chapters/intro.typ"}
    assert [x["id"] for x in c.get(f"/api/docs/{other}/comments", params=q).json()["comments"]] == [cid]
    assert c.get(f"/api/docs/{main}/comments").json()["comments"] == []  # not on the document text
    # reply, edit and resolve from the other document reach the thread
    assert c.post(f"/api/docs/{other}/comments", json={"text": "Done", "parent_id": cid}).status_code == 200
    assert c.post(f"/api/docs/{other}/comments/{cid}/edit", json={"text": "Check this again"}).status_code == 200
    assert c.post(f"/api/docs/{other}/comments/{cid}/resolve", json={"resolved": True}).status_code == 200
    th = c.get(f"/api/docs/{main}/comments", params=q).json()["comments"][0]
    assert th["resolved"] == 1 and th["text"] == "Check this again" and [r["text"] for r in th["replies"]] == ["Done"]
    assert th["replies"][0]["path"] == "chapters/intro.typ"
    # a renamed file keeps its comments
    v = project_files.version(b"= Intro\nHello\n")
    assert c.post(f"/api/projects/{pid}/files-move", json={"path": "chapters/intro.typ", "target": "chapters/start.typ", "version": v}).status_code == 200
    assert len(c.get(f"/api/docs/{main}/comments", params={"path": "chapters/start.typ"}).json()["comments"]) == 1
    # deleting the document they were written from keeps them in the project
    c.delete(f"/api/docs/{main}")
    c.delete(f"/api/docs/{main}")
    assert len(c.get(f"/api/docs/{other}/comments", params={"path": "chapters/start.typ"}).json()["comments"]) == 1
    assert c.delete(f"/api/docs/{other}/comments/{cid}").status_code == 200


def test_module_comments_need_project_membership(c):
    register_user(c, "alice")
    pid = _project(c)
    did = docs_in(c.get(f"/api/projects/{pid}").json())[0]["id"]
    cid = _file_comment(c, did)
    assert c.post(f"/api/docs/{did}/comments", json={"text": "x", "path": "missing.typ"}).status_code == 404
    assert c.post(f"/api/docs/{did}/comments", json={"text": "x", "path": "chapters/intro.typ", "package_id": "p"}).status_code == 400
    register_user(c, "guest")
    login(c, "alice")
    c.post(f"/api/docs/{did}/share", json={"username": "guest", "role": "reviewer"})
    login(c, "guest")
    assert c.get(f"/api/docs/{did}/comments", params={"path": "chapters/intro.typ"}).status_code == 404
    assert c.post(f"/api/docs/{did}/comments", json={"text": "x", "parent_id": cid}).status_code == 404
    assert c.delete(f"/api/docs/{did}/comments/{cid}").status_code == 404
    # another project's document cannot reach the thread
    pid2 = c.post("/api/projects", json={"title": "Mine"}).json()["id"]
    mine = c.post(f"/api/projects/{pid2}/docs", json={"title": "X"}).json()["id"]
    assert c.post(f"/api/docs/{mine}/comments/{cid}/edit", json={"text": "hijack"}).status_code == 404


def test_module_mentions_reach_members_only(c):
    register_user(c, "alice")
    pid = _project(c)
    did = docs_in(c.get(f"/api/projects/{pid}").json())[0]["id"]
    register_user(c, "bob")
    register_user(c, "guest")
    login(c, "alice")
    c.post(f"/api/projects/{pid}/members", json={"username": "bob", "role": "reviewer"})
    cid = _file_comment(c, did, text="@bob @guest look")
    login(c, "bob")
    items = [i for i in c.get("/api/notifications").json()["items"] if i["type"] == "mention"]
    assert [(i["ref"], i["path"]) for i in items] == [(cid, "chapters/intro.typ")]
    login(c, "guest")
    assert [i for i in c.get("/api/notifications").json()["items"] if i["type"] == "mention"] == []


def test_checkpoint_keeps_unsaved_module_edits_and_restore_replaces_them(c):
    register_user(c, "alice")
    pid = _project(c)
    key = file_rooms.key(pid, "chapters/intro.typ")
    sync.edit_text(key, lambda s: s + "Unsaved\n")  # live, not yet written to the file
    snap = c.post(f"/api/projects/{pid}/snapshots", json={"label": "With live edit"})
    assert snap.status_code == 200, snap.text
    first = snap.json()["id"]
    assert "Unsaved" in c.get(f"/api/projects/{pid}/snapshots/{first}").json()["content"]
    assert sync.persist(key)
    sync.edit_text(key, lambda s: s + "Later\n")
    assert c.post(f"/api/projects/{pid}/snapshots/{first}/restore", json={}).status_code == 409
    restored = c.post(f"/api/projects/{pid}/snapshots/{first}/restore", json={"force": True})
    assert restored.status_code == 200, restored.text
    assert project_files.store.get(pid, "chapters/intro.typ") == b"= Intro\nHello\nUnsaved\n"
    assert sync.room_text(key) in (None, "= Intro\nHello\nUnsaved\n")  # an idle clean room may be evicted meanwhile


def test_merge3_keeps_two_edits_on_one_line():
    assert sync.merge3("left middle right", "left MIDDLE right", "LEFT middle RIGHT") == "LEFT MIDDLE RIGHT"
    assert sync.merge3("123", "423", "526") == "423"  # one word changed on both sides: one side wins, never a mix
    long = " ".join(f"w{i}" for i in range(400))
    assert sync.merge3(long, "A" + long + "Z", long.replace("w200", "MID")) == "A" + long.replace("w200", "MID") + "Z"


def test_stale_room_never_feeds_a_read_modify_write(c):
    register_user(c, "alice")
    pid = _project(c)
    key = file_rooms.key(pid, "chapters/intro.typ")
    sync.room(key)
    put_file(c, pid, "chapters/intro.typ", b"= Intro\nUploaded\n", force="true")  # before the flusher merged it
    assert project_files.read(pid, "chapters/intro.typ") == b"= Intro\nUploaded\n"
    asyncio.run(sync.sync_file_rooms())
    sync.edit_text(key, lambda s: s + "Live\n")
    assert project_files.read(pid, "chapters/intro.typ") == b"= Intro\nUploaded\nLive\n"


def test_unreadable_file_is_never_overwritten_by_its_room(c):
    register_user(c, "alice")
    pid = c.post("/api/projects", json={"title": "Thesis"}).json()["id"]
    c.post(f"/api/projects/{pid}/docs", json={"title": "Main"})
    assert put_file(c, pid, "latin1.typ", "Grüße".encode("latin-1")).status_code == 200
    key = file_rooms.key(pid, "latin1.typ")
    sync.edit_text(key, lambda s: s + "typed")
    assert not sync.persist(key)
    assert project_files.store.get(pid, "latin1.typ") == "Grüße".encode("latin-1")


def test_bib_room_takes_the_bib_size_limit(c):
    from backend.constants import MAX_BIB_TXT
    register_user(c, "alice")
    pid = _project(c)
    assert put_file(c, pid, "refs.bib", b"@book{a,}").status_code == 200
    assert sync.room(file_rooms.key(pid, "refs.bib")).max_len == MAX_BIB_TXT
    assert sync.room(file_rooms.key(pid, "chapters/intro.typ")).max_len == sync.MAX_TXT
    assert sync._size_ok(sync.Room(Doc(), text_len=300_000, max_len=MAX_BIB_TXT), b"x")


def test_archive_saves_unsaved_module_edits(c):
    register_user(c, "alice")
    pid = _project(c)
    key = file_rooms.key(pid, "chapters/intro.typ")
    sync.edit_text(key, lambda s: s + "Last words\n")
    assert c.delete(f"/api/projects/{pid}").status_code == 200
    assert project_files.store.get(pid, "chapters/intro.typ") == b"= Intro\nHello\nLast words\n"


def test_moving_the_last_document_leaves_module_comments_behind(c):
    register_user(c, "alice")
    pid = _project(c)
    did = docs_in(c.get(f"/api/projects/{pid}").json())[0]["id"]
    _file_comment(c, did)
    other = c.post("/api/projects", json={"title": "Other"}).json()["id"]
    c.post(f"/api/projects/{other}/docs", json={"title": "Keep"})
    assert put_file(c, other, "chapters/intro.typ", b"= Other\n").status_code == 200
    r = c.post(f"/api/projects/{pid}/transfer", json={"target_project_id": other, "kind": "document", "doc_id": did, "target_name": "Main", "move": True})
    assert r.status_code == 200, r.text
    assert c.get(f"/api/docs/{did}/comments", params={"path": "chapters/intro.typ"}).json()["comments"] == []


def test_room_behind_its_file_reads_as_the_coming_merge_and_blocks_a_plain_restore(c):
    register_user(c, "alice")
    pid = _project(c)
    snap = c.post(f"/api/projects/{pid}/snapshots", json={"label": "Start"}).json()["id"]
    key = file_rooms.key(pid, "chapters/intro.typ")
    sync.edit_text(key, lambda s: s + "Live\n")  # typed, not saved
    put_file(c, pid, "chapters/intro.typ", b"= Upload\nHello\n", force="true")  # before the flusher merged it
    assert project_files.read(pid, "chapters/intro.typ") == b"= Upload\nHello\nLive\n"
    assert c.post(f"/api/projects/{pid}/snapshots/{snap}/restore", json={}).status_code == 409


def test_live_bib_room_takes_text_past_the_module_limit(c):
    register_user(c, "alice")
    pid = _project(c)
    big = b"@misc{a, note={" + b"x" * 250_000 + b"}}\n"
    assert put_file(c, pid, "refs.bib", big).status_code == 200
    key = file_rooms.key(pid, "refs.bib")
    with c.websocket_connect(f"/ws/file/{pid}/refs.bib") as ws:
        doc = _join(ws)
        _send_insert(ws, doc, 0, "% live\n")
        _wait_text(key, "% live\n" + big.decode())
    sync.flush_all()
    assert project_files.store.get(pid, "refs.bib") == b"% live\n" + big


def test_shutdown_flush_merges_a_write_from_elsewhere_instead_of_dropping_live_edits(c):
    register_user(c, "alice")
    pid = _project(c)
    key = file_rooms.key(pid, "chapters/intro.typ")
    sync.edit_text(key, lambda s: s + "Live\n")
    put_file(c, pid, "chapters/intro.typ", b"= Upload\nHello\n", force="true")
    sync.flush_all()  # the flusher loop is already stopped at shutdown
    assert project_files.store.get(pid, "chapters/intro.typ") == b"= Upload\nHello\nLive\n"
