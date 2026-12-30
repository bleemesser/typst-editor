"""Exercise the shared editor and real MCP protocol together."""
import shutil

import httpx
import pytest
from conftest import login, register_user
from test_agent import Agent, doc, make_agent, project
from test_agent_review import members
from test_zotero import mock_zotero as mock_zotero

from backend.services import agents, project_git


@pytest.fixture
def team(c):
    register_user(c, "alice")
    pid = project(c)
    did = doc(c, pid, "Main", "Original\n")
    members(c, pid, "bob")
    return c, pid, did, make_agent(c, mode="direct")


@pytest.mark.skipif(not shutil.which("typst"), reason="typst CLI missing")
def test_virtual_imports_render_repair_move_and_accept(team):
    c, pid, did, a = team
    sent = a("propose", project="/Report", ops=[
        {"op": "write", "path": "/Report/part.typ", "content": "#undefined"},
        {"op": "write", "path": "/Report/Draft", "content": '#include "part.typ"'},
        {"op": "move", "path": "/Report/part.typ", "to": "/Report/src/part.typ"},
    ])
    p = sent["proposal"]
    assert a.fail("render", path="/Report/Draft", package=p)["diagnostics"][0]["file"] == "/Report/src/part.typ"
    assert a("read", path="/Report/Draft", package=p, outline=True)["outline"]["imports"][0]["resolves_to"] == "/Report/src/part.typ"
    assert a.fail("read", path="/Report/src/part.typ")["code"] == "not_found"
    fixed = a("edit", path="/Report/src/part.typ", package=p, edits=[{"old": "#undefined", "new": "= Repaired"}])
    assert a("search", path="/Report", package=p, query="Repaired")["hits"][0]["path"] == "/Report/src/part.typ"
    assert a("render", path="/Report/Draft", package=p, pages="1")["revision"] == fixed["revision"]
    assert a("export", path="/Report/Draft", package=p)["mime"] == "application/pdf"
    assert a.fail("merge", project="/Report", package=p, revision=sent["revision"])["code"] == "conflict"
    assert a("merge", project="/Report", package=p, revision=fixed["revision"], dry_run=True, render_path="/Report/Draft")["ok"]
    assert a.fail("read", path="/Report/Draft")["code"] == "not_found"
    assert not a("merge", project="/Report", package=p, revision=fixed["revision"])["open"]
    assert a("render", path="/Report/Draft")["ok"]


def test_review_human_and_select_hunk(team):
    c, pid, did, a = team
    reviewer = make_agent(c, role="reviewer", name="proof")
    login(c, "bob")
    r = c.post(f"/api/projects/{pid}/proposals", json={"title": "Human", "files": [
        {"kind": "document", "doc_id": did, "action": "modify", "base": "Original\n", "content": "New\n",
         "changes": [{"old_string": "Original", "new_string": "New"}]},
        {"kind": "file", "path": "unrelated.typ", "action": "add", "content": "Separate"}
    ]})
    assert r.status_code == 200, r.text
    p = r.json()["id"]
    info = reviewer("read", path="/Report/.proposals/" + p)
    assert info["owner"] == "bob" and not info["agent"]
    rev = info["revision"]
    assert reviewer.fail("merge", project="/Report", package=p, revision=rev)["code"] == "forbidden"
    reviewer("review", path="/Report/Main", package=p, revision=rev, verdict="approve", text="Looks good")
    assert "Looks good" in a("read", path="/Report/Main", package=p)["comments"][0]["text"]
    assert a("read", path="/Report/Main")["comments"] == []
    target = next(f for f in info["files"] if f["kind"] == "document")
    result = a("merge", project="/Report", package=p, revision=rev, file_id=target["id"], change_id=target["changes"][0]["id"])
    assert result["open"] and result["remaining"] == 1
    assert a("read", path="/Report/Main")["content"] == "New\n"
    assert a.fail("read", path="/Report/unrelated.typ")["code"] == "not_found"


def test_project_history_and_proposed_recovery(team):
    c, pid, did, a = team
    a("write", path="/Report/old.typ", content="Before")
    sid = a("snapshot", path="/Report", label="Checkpoint")["id"]
    a("delete", path="/Report/old.typ")
    reader = make_agent(c, role="reader", name="reader")
    assert sid in [s["id"] for s in reader("history", path="/Report")["versions"]]
    assert reader("read", path="/Report/old.typ", snapshot=sid)["content"] == "Before"
    assert reader.fail("write", path="/Report/new.typ", content="x")["code"] == "forbidden"
    assert reader("diff", path="/Report/old.typ", before="snapshot:" + sid, after="live")["changes"][0]["status"] == "deleted"
    p = a("restore", path="/Report/old.typ", snapshot=sid)["proposal"]
    assert a("read", path="/Report/old.typ", package=p)["content"] == "Before"
    assert a.fail("read", path="/Report/old.typ")["code"] == "not_found"
    assert a.fail("read", path="/Report/Main", package=p, snapshot=sid)["code"] == "bad_request"


def test_webhook_agents_only_accept_their_owners_mentions(team, monkeypatch):
    c, pid, did, other = team
    called = []
    monkeypatch.setattr(agents, "endpoint", lambda url: "example")
    monkeypatch.setattr(agents._pool, "submit", lambda fn, kid, hook: called.append(kid))
    data = {"name": "internal", "agent_name": "Math helper", "role": "reviewer", "webhook": "https://example.org/event"}
    alice = c.post("/api/keys", json=data).json()
    a = Agent(c, alice["key"])
    login(c, "bob")
    b = Agent(c, c.post("/api/keys", json=data).json()["key"])
    listed = c.get(f"/api/docs/{did}/members").json()
    assert listed["agents"] == [{"name": "Math helper", "owner": "bob"}]
    assert c.get(f"/api/projects/{pid}").json()["agents"] == [{"name": "Math helper", "owner": u} for u in ["alice", "bob"]]
    assert "internal" not in str(listed)
    assert c.post(f"/api/docs/{did}/comments", json={"text": "@[Math helper](alice) Please review"}).is_success
    assert called == [] and not a("inbox")["items"]
    login(c, "alice")
    assert c.post(f"/api/docs/{did}/comments", json={"text": "@[Math helper](alice) Please review"}).is_success
    assert called == [alice["id"]]
    item = a("inbox")["items"][0]
    assert item["by"] == "alice" and not b("inbox")["items"]
    other("inbox", ack=[item["id"]])
    assert a("inbox")["items"] == [item]
    a("comment", path=item["path"], reply_to=item["ref"], text="Done")
    reply, = [r for thread in c.get(f"/api/docs/{did}/comments").json()["comments"] for r in thread["replies"]]
    assert reply["author"] == "Math helper" and reply["username"] == "alice"
    assert not a("inbox", ack=[item["id"]])["items"]


def test_agent_review_then_merge_identifies_both_actors(team):
    c, _, _, editor = team
    author = make_agent(c, role="reviewer", name="writer")
    sent = author("edit", path="/Report/Main", edits=[{"old": "Original", "new": "Draft"}])
    target = {"package": sent["proposal"], "revision": sent["revision"]}
    editor("review", path="/Report/Main", **target, verdict="approve", text="Good")
    editor("merge", project="/Report", **target)
    items = author("inbox")["items"]
    assert [i["type"] for i in items] == ["review", "reviewed"]
    assert all(i["by"] == "claude (Agent @alice)" for i in items)
    assert not editor("inbox")["items"]


def test_module_copy_preview_and_project_archive(team):
    _, _, _, editor = team
    editor("write", path="/Report/sub/part.typ", content="part")
    editor("write", path="/Report/sub/module.typ", content='#include "part.typ"')
    copy = {"source": "/Report/sub/module.typ", "to": "/Report/other/module.typ"}
    plan = editor("library", **copy)
    assert editor.fail("read", path="/Report/other/part.typ")["code"] == "not_found"
    editor("library", **copy, preview=plan["preview"])
    assert editor("read", path="/Report/other/part.typ")["content"] == "part"
    assert editor("export", path="/Report", format="zip")["mime"] == "application/zip"


def test_compatible_packages_and_independent_alternative(team):
    _, _, _, editor = team
    def proposal(old, new, **options):
        op = {"op": "edit", "path": "/Report/Main", "edits": [{"old": old, "new": new}]}
        return editor("propose", project="/Report", ops=[op], **options)["proposal"]

    editor("write", path="/Report/Main", content="First\nSecond\n", force=True)
    first = proposal("First", "One")
    second = proposal("Second", "Two")
    fork = proposal("One", "Alternative", from_package=first)
    assert editor("read", path="/Report/Main", package=first)["content"] == "One\nSecond\n"
    assert editor("read", path="/Report/Main", package=fork)["content"] == "Alternative\nSecond\n"
    if shutil.which("typst"):
        assert editor("render", path="/Report/Main", package=[first, second])["ok"]
        assert editor.raw("render", path="/Report/Main", package=[first, fork])["isError"]


def test_manager_and_project_role_both_required(team):
    c, pid, did, a = team
    assert a.fail("share", project="/Report")["code"] == "forbidden"
    manager = make_agent(c, role="manager", mode="direct", name="manager")
    assert manager("share", project="/Report")["members"] == [{"username": "bob", "role": "editor"}]
    assert not manager("git", project="/Report")["git"]
    login(c, "bob")
    member = make_agent(c, role="manager", mode="direct", name="manager")
    assert member.fail("share", project="/Report@alice")["code"] == "forbidden"
    assert member.fail("git", project="/Report@alice")["code"] == "forbidden"


def test_review_mention_wakes_once_and_reply_points_at_thread(team, monkeypatch):
    c, _, did, editor = team
    posts = []
    client = httpx.Client

    def receive(request):
        posts.append((request.headers["host"], request.url.path, request.content))
        return httpx.Response(204)

    monkeypatch.setattr(agents, "endpoint", lambda url: "192.0.2.1")
    monkeypatch.setattr(agents._pool, "submit", lambda fn, *args: fn(*args))
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(transport=httpx.MockTransport(receive), **kw))
    created = c.post("/api/keys", json={"name": "writer", "agent_name": "Writer", "role": "reviewer",
                                        "webhook": "https://automation.example/event"}).json()
    writer = Agent(c, created["key"])
    package = writer("edit", path="/Report/Main", edits=[{"old": "Original", "new": "Draft"}])["proposal"]
    root = editor("comment", path="/Report/Main", package=package, text="@[Writer](alice) clarify this")["id"]
    assert posts == [("automation.example", "/event", b'{"event":"inbox"}')]
    item, = writer("inbox")["items"]
    assert item["type"] == "mention"
    login(c, "bob")
    assert c.post(f"/api/docs/{did}/comments", json={"package_id": package, "parent_id": root, "text": "@Writer please"}).is_success
    assert c.post(f"/api/docs/{did}/comments", json={"package_id": package, "text": "Review"}).is_success
    assert writer("inbox")["items"] == [item] and len(posts) == 1
    login(c, "alice")
    assert c.post(f"/api/docs/{did}/comments", json={"package_id": package, "parent_id": root, "text": "@Writer please"}).is_success
    reply, = writer("inbox", ack=[item["id"]])["items"]
    assert reply["ref"] == root
    writer("comment", path=reply["path"], package=package, reply_to=reply["ref"], text="Done")


def test_short_mention_targets_own_agent_without_suppressing_reply(team):
    c, _, did, first = team
    root = first("comment", path="/Report/Main", text="What next?")["id"]
    login(c, "bob")
    other = make_agent(c, name="claude")
    assert c.post(f"/api/docs/{did}/comments", json={"parent_id": root, "text": "@claude continue"}).is_success
    assert [item["type"] for item in other("inbox")["items"]] == ["mention"]
    assert [item["type"] for item in first("inbox")["items"]] == ["reply"]


def test_zotero_review_then_live_citation(team, mock_zotero):
    c, _, _, editor = team
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).is_success
    reviewer = make_agent(c, name="proof", role="reviewer")
    item = {"library_id": "1001", "item_key": "ITEM0001"}
    assert item["item_key"] in {i["item_key"] for i in reviewer("zotero", action="search", query="a")["items"]}
    source = reviewer("zotero", action="item", **item)
    target = {"project": "/Report", "path": "refs.bib"}
    assert reviewer.fail("zotero", action="cite", **target, **item)["code"] == "forbidden"
    package = reviewer("write", path="/Report/refs.bib", content=source["biblatex"])["proposal"]
    assert "knuth1984" in reviewer("read", path="/Report/refs.bib", package=package)["content"]
    assert editor.fail("read", path="/Report/refs.bib")["code"] == "not_found"
    assert editor("zotero", action="cite", **target, **item)["added"]
    assert not editor("zotero", action="cite", **target, **item)["added"]
    manager = make_agent(c, name="librarian", role="manager", mode="direct")
    link = dict(target, action="link", library_id="1001", collection_key="COLROOT1")
    assert manager.fail("zotero", **link)["code"] == "file_exists"
    current = manager("read", path="/Report/refs.bib")
    assert manager("zotero", **link, version=current["version"])["item_count"] == 2


def test_preview_replacing_linked_bibliography_preserves_both_links(team, mock_zotero):
    c, pid, _, editor = team
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).is_success
    manager = make_agent(c, name="librarian", role="manager", mode="direct")
    for path in ("old.bib", "new.bib"):
        manager("zotero", action="link", project="/Report", path=path, library_id="1001", collection_key="COLROOT1")
    old = editor("read", path="/Report/old.bib")["content"]
    text = editor("read", path="/Report/new.bib")["content"]
    response = c.post(f"/api/projects/{pid}/proposals", json={"title": "Replace bibliography", "files": [
        {"kind": "file", "path": "old.bib", "action": "delete", "base": old},
        {"kind": "file", "path": "new.bib", "action": "rename", "target": "old.bib", "base": text, "content": text},
    ]})
    assert response.is_success, response.text
    args = dict(project="/Report", package=response.json()["id"], revision=response.json()["revision"])

    def linked():
        return {f["path"] for f in c.get(f"/api/projects/{pid}").json()["entries"] if f.get("zotero")}

    assert editor("merge", **args, dry_run=True)["selected"] == 2
    assert linked() == {"old.bib", "new.bib"}
    editor("merge", **args)
    assert linked() == {"old.bib"}


@pytest.mark.skipif(not shutil.which("git"), reason="Git missing")
def test_git_link_and_local_snapshot_commit(team, monkeypatch):
    c, _, _, _ = team
    monkeypatch.setattr(project_git, "check_remote", lambda url: url)
    monkeypatch.setattr(project_git, "schedule", lambda project: None)
    manager = make_agent(c, role="manager", mode="direct", name="manager")
    remote = "https://github.com/example/report"
    status = manager("git", project="/Report", action="link", remote=remote, branch="draft")
    assert status["remote"] == remote and status["branch"] == "draft" and not status["push"]
    sid = manager("snapshot", path="/Report", label="For review")["id"]
    assert manager("git", project="/Report", action="commit", snapshot=sid)["ok"]
    saved = next(v for v in manager("history", path="/Report")["versions"] if v["id"] == sid)
    assert saved["commit_hash"] and not saved["pushed"]


def test_proposed_document_alias_preserves_version_checks(team):
    c, _, _, _ = team
    reviewer = make_agent(c, name="proof", role="reviewer")
    package = reviewer("write", path="/Report/Draft", content="First")["proposal"]
    target = {"path": "/Report/draft.typ", "package": package}
    old = reviewer("read", **target)
    reviewer("write", **target, content="Second", base_version=old["version"])
    assert reviewer.fail("write", **target, content="Third", base_version=old["version"])["code"] == "stale_version"
    assert reviewer("read", path="/Report/Draft", package=package)["content"] == "Second"
