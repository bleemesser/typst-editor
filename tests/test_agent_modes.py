"""Keys that must propose never change folders or projects directly."""
from conftest import login, register_user
from test_agent import doc, make_agent, project

from backend import db


def _docs(pid):
    con = db.connect()
    try:
        return [r[0] for r in con.execute("SELECT title FROM docs WHERE project_id=? AND trashed=0 ORDER BY title", (pid,))]
    finally:
        con.close()


def _setup(c, mode, shared=False):
    register_user(c, "alice")
    if shared:
        register_user(c, "bob")
        login(c, "alice")
    pid = project(c)
    doc(c, pid, "Top", "top")
    doc(c, pid, "Chap", "chap", folder="Part")
    doc(c, pid, "Other", "other", folder="Part")
    if shared:
        assert c.post(f"/api/projects/{pid}/members", json={"username": "bob", "role": "editor"}).status_code == 200
    return pid, make_agent(c, mode=mode)


def test_a_propose_key_deletes_a_folder_only_as_a_proposal(c):
    pid, a = _setup(c, "propose")
    r = a("delete", path="/Report/Part/")
    assert r["proposal"] and r["files"] == 2
    assert _docs(pid) == ["Chap", "Other", "Top"]


def test_an_auto_key_in_a_shared_project_deletes_a_folder_only_as_a_proposal(c):
    pid, a = _setup(c, "auto", shared=True)
    assert a("delete", path="/Report/Part/")["proposal"]
    assert _docs(pid) == ["Chap", "Other", "Top"]


def test_a_propose_key_cannot_move_a_folder_or_rename_the_project(c):
    pid, a = _setup(c, "propose")
    assert a.fail("move", path="/Report/Part/", to="/Report/Book/")["code"] == "propose_only"
    assert a.fail("move", path="/Report", to="/Renamed")["code"] == "propose_only"
    assert a.fail("write", path="/Report/Extra/")["code"] == "propose_only"
    assert {e["path"] for e in a("ls", path="/Report")["entries"]} >= {"/Report/Part", "/Report/Top.typ"}
    con = db.connect()
    try:
        assert con.execute("SELECT title FROM projects WHERE id=?", (pid,)).fetchone()[0] == "Report"
    finally:
        con.close()


def test_a_direct_key_still_changes_folders_and_projects(c):
    pid, a = _setup(c, "direct", shared=True)
    assert a("move", path="/Report/Part/", to="/Report/Book/")["path"] == "/Report/Book"
    assert a("delete", path="/Report/Book/")["deleted"]
    assert _docs(pid) == ["Top"]
    assert a("move", path="/Report", to="/Renamed")["path"] == "/Renamed"


def _on_loop() -> bool:
    import asyncio

    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def test_tool_bodies_run_off_the_event_loop(c, monkeypatch):
    from backend import mcp_fs, search

    _, a = _setup(c, "direct")
    seen = []
    find, check = search.content_visible, mcp_fs.quota.check_quota
    monkeypatch.setattr(search, "content_visible", lambda *x, **k: seen.append(_on_loop()) or find(*x, **k))
    monkeypatch.setattr(mcp_fs.quota, "check_quota", lambda *x, **k: seen.append(_on_loop()) or check(*x, **k))
    assert a("search", query="chap")["hits"]
    a("edit", path="/Report/Top", edits=[{"old": "top", "new": "TOP"}])
    assert seen and True not in seen


def test_an_agent_edit_saves_with_its_user_as_writer(c, monkeypatch):
    from backend import db as dbm

    _, a = _setup(c, "direct")
    seen = []
    save = dbm.save_room
    monkeypatch.setattr(dbm, "save_room", lambda doc_id, yjs, text, writers=None: seen.append(writers) or save(doc_id, yjs, text, writers=writers))
    a("edit", path="/Report/Top", edits=[{"old": "top", "new": "TOP"}])
    assert seen[-1] == frozenset({"alice"})
