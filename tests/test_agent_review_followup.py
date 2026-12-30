"""Follow-up regression tests for rebased proposals, dependencies, and capabilities."""
import asyncio
import base64
import shutil
import threading

import pytest
from conftest import login
from test_agent import Agent, make_agent
from test_agent_collaboration import team as team

from backend import mcp_review
from backend.services import agents


def test_edit_uses_version_of_rebased_proposal(team):
    c, _, _, live = team
    reviewer = make_agent(c, role="reviewer", name="proof")
    path = "/Report/Main"
    live("write", path=path, content="Original\nMiddle\nEnd\n", force=True)
    package = reviewer("edit", path=path, edits=[{"old": "Original", "new": "Draft"}])["proposal"]
    live("edit", path=path, edits=[{"old": "End", "new": "Human"}])
    draft = reviewer("read", path=path, package=package)
    assert draft["content"] == "Draft\nMiddle\nHuman\n"
    updated = reviewer("edit", path=path, package=package, base_version=draft["version"],
                       edits=[{"old": "Draft", "new": "Final"}])
    live("merge", project="/Report", package=package, revision=updated["revision"])
    assert live("read", path=path)["content"] == "Final\nMiddle\nHuman\n"


@pytest.mark.parametrize("dry_run", [True, False])
@pytest.mark.skipif(not shutil.which("typst"), reason="typst CLI missing")
def test_selected_document_includes_relative_dependency(team, dry_run):
    _, _, _, a = team
    sent = a("propose", project="/Report", ops=[
        {"op": "write", "path": "/Report/src/part.typ", "content": "Chapter"},
        {"op": "write", "path": "/Report/src/Draft", "content": '#include "part.typ"'},
    ])
    package = sent["proposal"]
    files = a("read", path="/Report/.proposals/" + package)["files"]
    selection = dict(project="/Report", package=package, revision=sent["revision"],
                     file_id=next(f["id"] for f in files if f["kind"] == "document"), include_dependencies=True)
    if dry_run:
        assert a("merge", **selection, dry_run=True, render_path="/Report/src/Draft")["ok"]
    else:
        assert not a("merge", **selection)["open"]
        assert a("render", path="/Report/src/Draft")["ok"]


def test_dry_run_reports_occupied_rename_target(team):
    c, _, _, live = team
    reviewer = make_agent(c, role="reviewer", name="proof")
    sent = reviewer("move", path="/Report/Main", to="/Report/Final")
    live("write", path="/Report/Final", content="Another document")
    selection = dict(project="/Report", package=sent["proposal"], revision=sent["revision"])
    assert live.fail("merge", **selection, dry_run=True)["code"] == "conflict"
    assert live.fail("merge", **selection)["code"] == "conflict"


def test_reply_and_mention_reach_different_agents_of_same_owner(team):
    c, _, did, first = team
    second = make_agent(c, name="proof")
    root = first("comment", path="/Report/Main", text="Any thoughts?")["id"]
    r = c.post(f"/api/docs/{did}/comments", json={"parent_id": root, "text": "Yes. @proof please check."})
    assert r.status_code == 200, r.text
    assert [i["type"] for i in second("inbox")["items"]] == ["mention"]
    assert [i["type"] for i in first("inbox")["items"]] == ["reply"]


def test_folder_manager_capabilities_match_project_actions(team):
    c, _, _, live = team
    live("write", path="/Report/src/Draft", content="Draft")
    key = c.post("/api/keys", json={"name": "local", "role": "manager", "mode": "direct", "scope": "/Report/src"})
    assert key.status_code == 200, key.text
    local = Agent(c, key.json()["key"])
    rights = local("capabilities", project="/Report/src/Draft")
    assert rights["direct"] and not rights["merge"]
    assert local.fail("share", project="/Report")["code"] == "forbidden"
    assert not rights["manage"]


def test_folder_delete_joins_an_existing_proposal(team):
    c, _, _, live = team
    live("write", path="/Report/s/a.typ", content="a")
    live("write", path="/Report/s/Doc", content="b")
    live("write", path="/Report/side.typ", content="stays")
    reviewer = make_agent(c, role="reviewer", name="proof")
    package = reviewer("write", path="/Report/s/new.typ", content="n")["proposal"]
    reviewer("edit", path="/Report/Main", package=package, edits=[{"old": "Original", "new": "Draft"}])
    reviewer("delete", path="/Report/s/", package=package)
    files = reviewer("read", path="/Report/.proposals/" + package)["files"]
    assert sorted((f["action"], f["path"]) for f in files) == [
        ("delete", "/Report/s/Doc.typ"), ("delete", "/Report/s/a.typ"), ("modify", "/Report/Main.typ")]
    assert reviewer.fail("delete", path="/Report/s/", package=package)["code"] == "not_found"


def test_copying_a_non_utf8_text_file_into_a_proposal_is_refused(team):
    c, _, _, live = team
    live("write", path="/Report/a.csv", content_base64=base64.b64encode(b"\xff\xfe").decode())
    reviewer = make_agent(c, role="reviewer", name="proof")
    e = reviewer.fail("write", path="/Report/b.csv", copy_from="/Report/a.csv")
    assert e["code"] == "bad_request" and "UTF-8" in e["message"]


def test_review_outcome_reaches_a_webhook_agent_without_waking_it(team, monkeypatch):
    c, pid, _, _ = team
    woken = []
    monkeypatch.setattr(agents, "endpoint", lambda url: "192.0.2.1")
    monkeypatch.setattr(agents._pool, "submit", lambda fn, kid, hook: woken.append(kid))
    key = c.post("/api/keys", json={"name": "hooked", "agent_name": "hooked", "role": "reviewer", "webhook": "https://example.org/event"}).json()["key"]
    writer = Agent(c, key)
    sent = writer("edit", path="/Report/Main", edits=[{"old": "Original", "new": "Draft"}])
    login(c, "bob")
    bob = make_agent(c, mode="direct", name="bobs")
    bob("merge", project="/Report@alice", package=sent["proposal"], revision=sent["revision"])
    item, = writer("inbox")["items"]
    assert item["type"] == "reviewed" and item["text"].startswith("accepted")
    assert woken == []


def test_inbox_keeps_only_the_newest_items(team, monkeypatch):
    c, _, did, first = team
    monkeypatch.setattr(agents, "INBOX_KEEP", 2)
    login(c, "alice")
    for n in range(4):
        assert c.post(f"/api/docs/{did}/comments", json={"text": f"@[claude](alice) {n}"}).is_success
    assert [i["text"][-1] for i in first("inbox")["items"]] == ["2", "3"]


def test_acknowledging_does_not_take_the_write_lock_on_the_event_loop(team, monkeypatch):
    threads = []
    monkeypatch.setattr(mcp_review, "_ack", lambda ctx, ids: threads.append(threading.current_thread()))
    monkeypatch.setattr(mcp_review, "_unread", lambda ctx, since: [])

    async def run():
        await mcp_review.inbox(None, ack=["ai_x"])
        return threading.current_thread()

    loop_thread = asyncio.run(run())
    assert threads and threads[0] is not loop_thread
