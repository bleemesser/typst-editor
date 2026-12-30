"""Agent proposals, comments and inbox: packages the server assembles and humans accept hunk by hunk."""
import pytest
from conftest import login, register_user
from test_agent import doc, make_agent, project

from backend import db
from backend.mcp_review import hunks
from backend.services.change_packages import apply_changes


def test_hunks_are_unique_non_overlapping_and_rebuild_the_text():
    base = "a\nb\nsame\nsame\nsame\nz\n"
    new = "A\nb\nsame\nSAME\nsame\nz\nextra\n"
    parts = hunks(base, new)
    assert len(parts) >= 2
    for h in parts:
        assert base.count(h["old_string"]) == 1
    assert apply_changes(base, parts) == new
    assert hunks("", "fresh\n") == [{"old_string": "", "new_string": "fresh\n"}]
    assert hunks("same\n", "same\n") == []


def members(c, pid, name, role="editor"):
    register_user(c, name)
    login(c, "alice")
    assert c.post(f"/api/projects/{pid}/members", json={"username": name, "role": role}).status_code == 200


@pytest.fixture()
def shared(c):
    register_user(c, "alice")
    pid = project(c)
    members(c, pid, "bob")
    login(c, "alice")
    return c, pid


def package(c, pid, pkg_id):
    r = c.get(f"/api/projects/{pid}/proposals/{pkg_id}")
    assert r.status_code == 200, r.text
    return r.json()


def test_shared_project_edits_become_one_package_with_hunks_folders_and_moves(shared):
    c, pid = shared
    a = make_agent(c)
    doc(c, pid, "Intro", "one\ntwo\nthree\nfour\nfive\nsix\nseven\neight\nnine\nten\n")
    doc(c, pid, "Old", "old text\n")
    doc(c, pid, "Gone", "bye\n")
    first = a("edit", path="/Report/Intro", edits=[{"old": "one", "new": "ONE"}])
    pkg_id = first["proposal"]
    second = a("edit", path="/Report/Intro", edits=[{"old": "ten", "new": "TEN"}], package=pkg_id)
    assert second["proposal"] == pkg_id and second["revision"] == first["revision"] + 1
    a("write", path="/Report/Kapitel/New", content="= New", package=pkg_id)
    a("move", path="/Report/Old", to="/Report/Archiv/Old", package=pkg_id)
    a("delete", path="/Report/Gone", package=pkg_id)
    got = a("read", path=f"/Report/.proposals/{pkg_id}")
    by_path = {f["path"]: f for f in got["files"]}
    assert len(by_path["/Report/Intro.typ"]["changes"]) == 2  # ONE and TEN stay separate hunks
    assert by_path["/Report/Kapitel/New.typ"]["action"] == "add" and by_path["/Report/Archiv/Old.typ"]["action"] == "rename"
    assert by_path["/Report/Gone.typ"]["action"] == "delete"
    # nothing changed yet
    assert a("read", path="/Report/Intro")["content"].startswith("one\n")
    listed = a("ls", path="/Report/.proposals")["entries"]
    assert listed[0]["files"] == 4 and listed[0]["changes"] >= 5
    # a human accepts ONE hunk of the file, then the rest of the package
    pk = package(c, pid, pkg_id)
    intro = next(f for f in pk["files"] if f["kind"] == "document" and f["action"] == "modify")
    assert c.post(f"/api/projects/{pid}/proposals/{pkg_id}/accept",
                  json={"revision": pk["revision"], "file_id": intro["id"], "change_id": intro["changes"][0]["id"]}).status_code == 200
    mid = a("read", path="/Report/Intro")["content"]
    assert mid.startswith("ONE\n") and mid.endswith("ten\n")
    pk = package(c, pid, pkg_id)
    assert c.post(f"/api/projects/{pid}/proposals/{pkg_id}/accept", json={"revision": pk["revision"]}).status_code == 200
    assert a("read", path="/Report/Intro")["content"].endswith("TEN\n")
    assert a("read", path="/Report/Kapitel/New")["content"] == "= New"
    assert a("read", path="/Report/Archiv/Old")["content"] == "old text\n"
    assert a.fail("read", path="/Report/Gone")["code"] == "not_found"


def test_agent_deletes_its_own_proposal_and_owner_verdicts_reach_the_authors_inbox(shared):
    c, pid = shared
    login(c, "bob")
    b = make_agent(c, name="bobbot")
    doc_id = None
    login(c, "alice")
    doc_id = doc(c, pid, "Plan", "x\ny\n")
    assert doc_id
    login(c, "bob")
    sent = b("edit", path="/Report@alice/Plan", edits=[{"old": "x", "new": "X"}])
    pkg = sent["proposal"]
    assert b("ls", path="/Report@alice/.proposals")["entries"][0]["by"] == "bobbot"
    b("delete", path=f"/Report@alice/.proposals/{pkg}")
    assert b("ls", path="/Report@alice/.proposals")["entries"] == []
    again = b("edit", path="/Report@alice/Plan", edits=[{"old": "y", "new": "Y"}])["proposal"]
    login(c, "alice")
    pk = package(c, pid, again)
    assert c.post(f"/api/projects/{pid}/proposals/{again}/accept", json={"revision": pk["revision"]}).status_code == 200
    login(c, "bob")
    items = b("inbox")["items"]
    assert items and items[0]["type"] == "reviewed" and "accepted" in items[0]["text"]
    b("inbox", ack=[items[0]["id"]])
    assert b("inbox")["items"] == []


def test_key_modes_decide_between_direct_and_proposal(shared):
    c, pid = shared
    doc(c, pid, "Doc", "text\n")
    direct = make_agent(c, mode="direct", name="direct")
    direct("edit", path="/Report/Doc", edits=[{"old": "text", "new": "TEXT"}])  # direct although the project is shared
    assert direct("read", path="/Report/Doc")["content"] == "TEXT\n"
    solo = project(c, "Alone")
    doc(c, solo, "Solo", "text\n")
    propose = make_agent(c, mode="propose", name="careful")
    assert propose("edit", path="/Alone/Solo", edits=[{"old": "text", "new": "T"}])["proposal"]
    assert propose("read", path="/Alone/Solo")["content"] == "text\n"
    auto = make_agent(c, name="auto")
    auto("edit", path="/Alone/Solo", edits=[{"old": "text", "new": "T"}])  # solo project: direct
    assert auto("read", path="/Alone/Solo")["content"] == "T\n"


def test_propose_tool_packs_ops_and_corrects_the_package(shared):
    c, pid = shared
    doc(c, pid, "Main", '#include "part.typ"\n')
    a = make_agent(c)
    a("write", path="/Report/part.typ", content="part", package="")
    pkg = [e for e in a("ls", path="/Report/.proposals")["entries"]][0]["path"].rsplit("/", 1)[-1]
    a("delete", path=f"/Report/.proposals/{pkg}")
    r = a("propose", project="/Report", title="Restructure", ops=[
        {"op": "edit", "path": "/Report/Main", "edits": [{"old": "part", "new": "section"}]},
        {"op": "write", "path": "/Report/section.typ", "content": "sec"}])
    assert r["title"] == "Restructure" and r["files"] == 2
    assert a.fail("propose", project="/Report/Main", ops=[])["code"] == "bad_path"
    same = a.fail("propose", project="/Report", ops=[{"op": "edit", "path": "/Report/Main", "edits": [{"old": "include", "new": "include"}]}])
    assert same["code"] == "bad_request"


def test_comments_quote_anchor_resolve_delete_and_key_mentions(shared):
    c, pid = shared
    did = doc(c, pid, "Notes", "alpha\nbeta\ngamma\n")
    assert did
    a = make_agent(c, name="claude")
    made = a("comment", path="/Report/Notes", text="check this", quote="gamma")
    assert made["line"] == 3
    read = a("read", path="/Report/Notes")
    assert read["comments"][0]["line"] == 3 and read["comments"][0]["text"] == "check this" and read["comments"][0]["quote"] == "gamma"
    a("comment", path="/Report/Notes", text="done?", reply_to=made["id"])
    assert len(a("read", path="/Report/Notes")["comments"][0]["replies"]) == 1
    a("comment", path="/Report/Notes", id=made["id"], resolved=True)
    assert a("read", path="/Report/Notes")["comments"] == []
    other = a("comment", path="/Report/Notes", text="stale idea", line=1)
    a("comment", path="/Report/Notes", id=other["id"], delete=True)
    assert a("read", path="/Report/Notes")["comments"] == []
    # a human calls the agent with @claude: the item shows up for the key owner
    r = c.post(f"/api/docs/{did}/comments", json={"text": "@claude please tighten this", "anchor": 2})
    assert r.status_code == 200
    r = c.post(f"/api/docs/{did}/comments", json={"text": "@someone else", "anchor": 2})
    items = a("inbox")["items"]
    assert [i["text"] for i in items] == ["@claude please tighten this"] and items[0]["path"] == "/Report/Notes.typ"
    assert a("inbox", since=a("inbox")["since"])["items"] == []


def test_reviewer_key_proposes_but_never_reaches_unshared_projects(c):
    register_user(c, "alice")
    pid = project(c)
    doc(c, pid, "Doc", "text\n")
    register_user(c, "mallory")
    rev = make_agent(c, role="reviewer", name="rev")
    assert rev.fail("read", path="/Report@alice/Doc")["code"] == "not_found"
    login(c, "alice")
    r = make_agent(c, role="reviewer", name="rev2")
    assert r("edit", path="/Report/Doc", edits=[{"old": "text", "new": "T"}])["proposal"]
    assert r("read", path="/Report/Doc")["content"] == "text\n"
    con = db.connect()
    try:
        assert con.execute("SELECT COUNT(*) FROM agent_log WHERE ok=1").fetchone()[0] >= 2
    finally:
        con.close()


def test_a_document_move_by_typ_path_is_a_proposal_in_shared_projects(shared):
    c, pid = shared
    doc(c, pid, "Main", "= Main\n")
    a = make_agent(c, mode="direct", name="setup")
    p = make_agent(c, mode="propose", name="careful")
    sent = p("move", path="/Report/Main.typ", to="/Report/Kapitel/Chapter.typ")
    assert sent["proposal"]
    assert a("read", path="/Report/Main.typ")["content"] == "= Main\n"  # nothing changed yet
    pk = package(c, pid, sent["proposal"])
    r = c.post(f"/api/projects/{pid}/proposals/{sent['proposal']}/accept", json={"revision": pk["revision"]})
    assert r.status_code == 200, r.text
    assert a("read", path="/Report/Kapitel/Chapter.typ")["content"] == "= Main\n"
    assert a.fail("read", path="/Report/Main.typ")["code"] == "not_found"


def test_proposed_file_move_carries_the_reference_rewrite(shared):
    c, pid = shared
    doc(c, pid, "Main", '#include "part.typ"\n')
    a = make_agent(c, mode="direct", name="setup")
    a("write", path="/Report/part.typ", content="= Part\n")
    p = make_agent(c, mode="propose", name="careful")
    sent = p("move", path="/Report/part.typ", to="/Report/Chapters/part.typ")
    got = {f["path"]: f for f in p("read", path=f"/Report/.proposals/{sent['proposal']}")["files"]}
    assert got["/Report/part.typ"]["to"] == "/Report/Chapters/part.typ" and got["/Report/Main.typ"]["action"] == "modify"
    pk = package(c, pid, sent["proposal"])
    assert c.post(f"/api/projects/{pid}/proposals/{sent['proposal']}/accept", json={"revision": pk["revision"]}).status_code == 200
    assert a("read", path="/Report/Chapters/part.typ")["content"] == "= Part\n"
    assert a("read", path="/Report/Main")["content"] == '#include "Chapters/part.typ"\n'


def test_only_typ_files_convert_even_as_proposals(shared):
    c, pid = shared
    doc(c, pid, "Main", "= M\n")
    a = make_agent(c, mode="direct", name="setup")
    a("write", path="/Report/data.csv", content="a,b\n")
    p = make_agent(c, mode="propose", name="careful")
    for src, dst in (("/Report/data.csv", "/Report/Daten"), ("/Report/Main", "/Report/Main.csv")):
        assert p.fail("move", path=src, to=dst)["code"] == "bad_path"
        assert a.fail("move", path=src, to=dst)["code"] == "bad_path"
    assert p.fail("propose", project="/Report", ops=[{"op": "move", "path": "/Report/data.csv", "to": "/Report/Daten"}])["code"] == "bad_path"
    assert c.post(f"/api/projects/{pid}/convert", json={"path": "data.csv"}).status_code == 400


def test_reviewer_key_cannot_reach_owner_actions(c):
    register_user(c, "alice")
    project(c)
    ed = make_agent(c, name="ed")
    ed("write", path="/.templates/memo.typ", content="memo")
    did = doc(c, project(c, "Old"), "Gone", "x")
    assert c.delete(f"/api/docs/{did}").status_code == 200
    rev = make_agent(c, role="reviewer", name="rev")
    for call, args in (("write", {"path": "/New", "content": ""}), ("move", {"path": "/Report", "to": "/Renamed"}),
                       ("move", {"path": "/.templates/memo.typ", "to": "/.templates/x.typ"}), ("delete", {"path": "/.templates/memo.typ"}),
                       ("move", {"path": f"/.trash/{did}", "to": "/"})):
        assert rev.fail(call, **args)["code"] == "forbidden", (call, args)


def test_agent_deletes_only_its_own_proposals_and_comments(shared):
    c, pid = shared
    did = doc(c, pid, "Plan", "x\ny\n")
    login(c, "bob")
    b = make_agent(c, name="bobbot")
    pkg = b("edit", path="/Report@alice/Plan", edits=[{"old": "x", "new": "X"}])["proposal"]
    cid = c.post(f"/api/docs/{did}/comments", json={"text": "bob says", "line": 1}).json()["id"]
    login(c, "alice")
    a = make_agent(c, name="alicebot")
    assert a.fail("delete", path=f"/Report/.proposals/{pkg}")["code"] == "forbidden"
    assert a.fail("comment", path="/Report/Plan", id=cid, delete=True)["code"] == "forbidden"



def test_doc_guests_see_only_the_files_their_document_reaches(c):
    register_user(c, "alice")
    pid = project(c)
    did = doc(c, pid, "Shared", '#include "part.typ"\n', folder="Ch")
    assert c.put(f"/api/projects/{pid}/files/Ch/part.typ", content=b"= Part secretword\n").status_code == 200
    assert c.put(f"/api/projects/{pid}/files/secretplan.typ", content=b"secretword\n").status_code == 200
    register_user(c, "bob")
    login(c, "alice")
    assert c.post(f"/api/docs/{did}/share", json={"username": "bob", "role": "editor"}).status_code == 200
    login(c, "bob")
    b = make_agent(c, name="bobbot")
    assert b("search", query="secretplan")["hits"] == []
    assert not [h for h in b("search", query="secretword")["hits"] if "secretplan" in h["path"]]
    listed = {e["path"] for e in b("ls", path="/Report@alice", depth=0)["entries"]}
    assert listed == {"/Report@alice/Ch/Shared.typ", "/Report@alice/Ch/part.typ"}
    assert b("read", path="/Report@alice/Ch/part.typ")["content"].startswith("= Part")
    assert b.fail("read", path="/Report@alice/secretplan.typ")["code"] == "not_found"
    assert "/Report@alice/Ch/part.typ" in {h["path"] for h in b("search", query="part.typ")["hits"]}


def test_handled_proposals_leave_no_unread_notification(shared):
    c, pid = shared
    doc(c, pid, "Plan", "x\n")
    login(c, "bob")
    pkg = make_agent(c, name="bobbot")("edit", path="/Report@alice/Plan", edits=[{"old": "x", "new": "X"}])["proposal"]
    login(c, "alice")
    assert [n for n in c.get("/api/notifications").json()["items"] if n["type"] == "proposal" and not n["is_read"]]
    rev = package(c, pid, pkg)["revision"]
    assert c.post(f"/api/projects/{pid}/proposals/{pkg}/accept", json={"revision": rev}).status_code == 200
    assert not [n for n in c.get("/api/notifications").json()["items"] if n["type"] == "proposal" and not n["is_read"]]


def test_agent_reply_to_a_module_thread_stays_in_that_thread(shared):
    c, pid = shared
    did = doc(c, pid, "Notes", "alpha\n")
    assert c.put(f"/api/projects/{pid}/files/ch.typ", content=b"= Chapter\n").status_code == 200
    thread = c.post(f"/api/docs/{did}/comments", json={"text": "@claude look", "anchor": 1, "path": "ch.typ"}).json()["id"]
    a = make_agent(c, name="claude")
    a("comment", path="/Report/Notes", text="on it", reply_to=thread)
    th = c.get(f"/api/docs/{did}/comments", params={"path": "ch.typ"}).json()["comments"][0]
    assert [r["text"] for r in th["replies"]] == ["on it"]
    assert c.get(f"/api/docs/{did}/comments").json()["comments"] == []  # nothing leaks into the document's own list
