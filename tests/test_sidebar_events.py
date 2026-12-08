"""Sidebar live refresh: /api/events pushes on list mutations."""
import asyncio

import pytest
from conftest import login, make_doc, register_user

import backend.main as main
from backend.services import sidebar


def _watch(user):
    entry = (asyncio.get_running_loop(), asyncio.Queue())
    sidebar._SIDEBAR_Q.setdefault(user, set()).add(entry)
    return entry


@pytest.mark.anyio
async def test_notify_on_create(c):
    register_user(c, "u1")
    entry = _watch("u1")
    try:
        r = c.post("/api/docs/create", json={"title": "N", "content": "x"})
        assert r.status_code == 200, r.text
        assert await asyncio.wait_for(entry[1].get(), timeout=5) == "sidebar"
    finally:
        sidebar._SIDEBAR_Q.get("u1", set()).discard(entry)


@pytest.mark.anyio
async def test_notify_on_delete_restore(c):
    register_user(c, "uD")
    did = make_doc(c, title="Gone")
    entry = _watch("uD")
    try:
        assert c.delete(f"/api/docs/{did}").status_code == 200
        assert await asyncio.wait_for(entry[1].get(), timeout=5) == "sidebar"
        assert c.post(f"/api/docs/{did}/restore").status_code == 200
        assert await asyncio.wait_for(entry[1].get(), timeout=5) == "sidebar"
    finally:
        sidebar._SIDEBAR_Q.get("uD", set()).discard(entry)


@pytest.mark.anyio
async def test_notify_on_mutations(c):
    register_user(c, "uM")
    did = make_doc(c, title="Mut")
    pid = c.get(f"/api/docs/{did}").json()["project_id"]
    entry = _watch("uM")

    async def _one(call):
        r = call()
        assert r.status_code == 200, r.text
        assert await asyncio.wait_for(entry[1].get(), timeout=5) == "sidebar"
        while not entry[1].empty():
            entry[1].get_nowait()

    try:
        await _one(lambda: c.post(f"/api/docs/{did}/rename", json={"title": "Mut2"}))
        await _one(lambda: c.post(f"/api/projects/{pid}/rename", json={"title": "F"}))
        await _one(lambda: c.post(f"/api/docs/{did}/duplicate"))
        await _one(lambda: c.post("/api/projects", json={"title": "G"}))
        await _one(lambda: c.post("/api/templates", json={"name": "t.typ", "content": "x"}))
    finally:
        sidebar._SIDEBAR_Q.get("uM", set()).discard(entry)


@pytest.mark.anyio
async def test_notify_on_more_mutations(c):
    register_user(c, "uN")
    did = make_doc(c, title="More")
    pid = c.get(f"/api/docs/{did}").json()["project_id"]
    c.post("/api/templates", json={"name": "m.typ", "content": "x"})
    entry = _watch("uN")

    async def _one(call):
        r = call()
        assert r.status_code == 200, r.text
        assert await asyncio.wait_for(entry[1].get(), timeout=5) == "sidebar"
        while not entry[1].empty():
            entry[1].get_nowait()

    try:
        await _one(lambda: c.post(f"/api/projects/{pid}/rename", json={"title": "G"}))
        await _one(lambda: c.post("/api/templates/m.typ/folder", json={"folder": "T"}))
        await _one(lambda: c.post("/api/tplfolders", json={"folder": "U"}))
        await _one(lambda: c.delete("/api/tplfolders/U"))
        await _one(lambda: c.delete("/api/templates/m.typ"))
        # Content updates refresh resources in other tabs too.
        c.post("/api/templates", json={"name": "n.typ", "content": "x"})
        await asyncio.wait_for(entry[1].get(), timeout=5)  # creation event
        await _one(lambda: c.post("/api/templates", json={"name": "n.typ", "content": "y"}))
        # hard delete: trash first, then delete again
        c.delete(f"/api/docs/{did}")
        await asyncio.wait_for(entry[1].get(), timeout=5)  # trash event
        await _one(lambda: c.delete(f"/api/docs/{did}"))
    finally:
        sidebar._SIDEBAR_Q.get("uN", set()).discard(entry)


@pytest.mark.anyio
async def test_notify_on_unshare_and_join(c):
    register_user(c, "owner2")
    did = make_doc(c, title="Shared2")
    tok = c.post(f"/api/docs/{did}/invite", json={"role": "reviewer"}).json()["token"]
    register_user(c, "joiner")
    entry = _watch("joiner")
    try:
        assert c.post("/api/join", json={"token": tok}).status_code == 200
        assert await asyncio.wait_for(entry[1].get(), timeout=5) == "sidebar"
    finally:
        sidebar._SIDEBAR_Q.get("joiner", set()).discard(entry)
    login(c, "owner2")
    entry2 = _watch("joiner")
    try:
        assert c.delete(f"/api/docs/{did}/share/joiner").status_code == 200
        assert await asyncio.wait_for(entry2[1].get(), timeout=5) == "sidebar"
    finally:
        sidebar._SIDEBAR_Q.get("joiner", set()).discard(entry2)


@pytest.mark.anyio
async def test_notify_template_folder_change(c):
    register_user(c, "uT")
    c.post("/api/templates", json={"name": "f.typ", "content": "x"})
    entry = _watch("uT")
    try:
        # Same folder, new content: the resource still needs a refresh.
        assert c.post("/api/templates", json={"name": "f.typ", "content": "y"}).status_code == 200
        assert await asyncio.wait_for(entry[1].get(), timeout=5) == "sidebar"
        # folder change: list changes, event
        r = c.post("/api/templates", json={"name": "f.typ", "content": "y", "folder": "TF"})
        assert r.status_code == 200, r.text
        assert await asyncio.wait_for(entry[1].get(), timeout=5) == "sidebar"
    finally:
        sidebar._SIDEBAR_Q.get("uT", set()).discard(entry)


@pytest.mark.anyio
async def test_cross_user_isolation(c):
    register_user(c, "uA")
    register_user(c, "uB")  # now acting as uB
    ea, eb = _watch("uA"), _watch("uB")
    try:
        r = c.post("/api/docs/create", json={"title": "B-doc", "content": "x"})
        assert r.status_code == 200, r.text
        assert await asyncio.wait_for(eb[1].get(), timeout=5) == "sidebar"
        await asyncio.sleep(0.2)  # grace: a late stray event must still fail this
        assert ea[1].empty(), "uA got uB's event"
    finally:
        sidebar._SIDEBAR_Q.get("uA", set()).discard(ea)
        sidebar._SIDEBAR_Q.get("uB", set()).discard(eb)


@pytest.mark.anyio
async def test_notify_sharee(c):
    register_user(c, "owner")
    did = make_doc(c, title="Shared")
    register_user(c, "guest")
    entry = _watch("guest")
    try:
        login(c, "owner")
        r = c.post(f"/api/docs/{did}/share", json={"username": "guest", "role": "reviewer"})
        assert r.status_code == 200, r.text
        assert await asyncio.wait_for(entry[1].get(), timeout=5) == "sidebar"
    finally:
        sidebar._SIDEBAR_Q.get("guest", set()).discard(entry)


def _effective_paths():
    # FastAPI wraps each include_router() in one route object; flatten it back
    # into the ordered list of concrete paths the dispatcher will try.
    out = []
    for r in main.app.routes:
        sub = getattr(r, "original_router", None)
        out.extend(x.path for x in sub.routes) if sub is not None else out.append(getattr(r, "path", None))
    return out


def test_events_route_beats_fallback():
    paths = _effective_paths()
    assert "/api/events" in paths
    assert paths.index("/api/events") < paths.index("/api/{full_path:path}")


def test_events_unauthed(c):
    c.post("/api/logout")
    assert c.get("/api/events").status_code == 401


def test_a_burst_of_producers_never_passes_the_queue_cap():
    import asyncio

    from backend.services import sidebar

    async def burst():
        q: asyncio.Queue = asyncio.Queue()
        sidebar._SIDEBAR_Q["burst"] = {(asyncio.get_running_loop(), q)}
        try:
            for i in range(sidebar._TYPED_CAP * 3):
                sidebar.emit("burst", "comment", f"d_{i}")  # all scheduled before any insert runs
            await asyncio.sleep(0)
            return q.qsize()
        finally:
            sidebar._SIDEBAR_Q.pop("burst", None)

    assert asyncio.run(burst()) == sidebar._TYPED_CAP


@pytest.mark.anyio
async def test_project_event_names_the_project(c):
    register_user(c, "uP")
    pid = c.post("/api/projects", json={"title": "Evented"}).json()["id"]
    entry = _watch("uP")
    try:
        assert c.post(f"/api/projects/{pid}/docs", json={"title": "New"}).status_code == 200
        got = set()
        while f"project:{pid}" not in got:
            got.add(await asyncio.wait_for(entry[1].get(), timeout=5))
        assert "sidebar" in got
    finally:
        sidebar._SIDEBAR_Q.get("uP", set()).discard(entry)
