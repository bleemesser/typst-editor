"""Per-test isolation: temporary SQLite database and files directory."""
import os
import shutil
import tempfile
import time

import pytest
from fastapi.testclient import TestClient

# main initializes SQLite at import, before pytest can install its fixtures.
_IMPORT_DATA = tempfile.TemporaryDirectory(prefix="typst-tests-")
os.environ.setdefault("DATA_DIR", _IMPORT_DATA.name)

import backend.main as main  # noqa: E402
from backend import db, ratelimit, sync  # noqa: E402
from backend.services import fonts as fonts_svc  # noqa: E402
from backend.services import locks, sidebar  # noqa: E402


def pytest_sessionstart(session):
    if os.environ.get("REQUIRE_TYPST") == "1" and not shutil.which("typst"):
        pytest.exit("Typst CLI is required for integration tests", returncode=1)


@pytest.fixture(autouse=True)
def _clear_ratelimit():
    ratelimit.clear()
    yield
    ratelimit.clear()


@pytest.fixture(autouse=True)
def _clear_sync():
    sync.rooms.clear()
    sync._sess_cache.clear()
    sync._after_save.clear()
    sidebar._SIDEBAR_Q.clear()
    with locks._DOC_LOCKS_GUARD:
        locks._DOC_LOCKS.clear()
        locks._EXPORT_LOCKS.clear()
    yield
    sync.rooms.clear()
    sync._sess_cache.clear()
    sync._after_save.clear()
    sidebar._SIDEBAR_Q.clear()
    with locks._DOC_LOCKS_GUARD:
        locks._DOC_LOCKS.clear()
        locks._EXPORT_LOCKS.clear()


@pytest.fixture()
def c(tmp_path, monkeypatch):
    monkeypatch.setenv("REGISTRATION", "open")  # Tests need open registration (Prod default is invite-only)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))  # app.db and files/ follow DATA_DIR
    fonts_svc.clear_cache()
    db.init_db()
    with TestClient(main.app) as client:
        yield client
    fonts_svc.clear_cache()


def set_cookie(c, name, value):
    c.cookies.delete(name)
    c.cookies.set(name, value)


def register_user(c, name, pw="pass1234"):
    r = c.post("/api/register", json={"username": name, "password": pw})
    assert r.status_code == 200, r.text
    return r.json()


def login(c, name, pw="pass1234"):
    c.post("/api/logout")
    r = c.post("/api/login", json={"username": name, "password": pw})
    assert r.status_code == 200, r.text
    return r.json()


def make_doc(c, title="Doc", content="hi"):
    r = c.post("/api/docs/create", json={"title": title, "content": content})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def wait_for(pred, timeout=5.0, msg="condition not met"):
    deadline = time.monotonic() + timeout
    while True:
        try:
            if pred():
                return
        except Exception:
            pass  # transient error (e.g. httpx): retry until deadline
        if time.monotonic() >= deadline:
            raise AssertionError(msg)
        time.sleep(0.05)


def project_of(c, did):
    return c.get(f"/api/docs/{did}").json()["project_id"]


def put_file(c, pid, path, data=b"abc", **params):
    """PUT a project file (version/force as query params)."""
    return c.put(f"/api/projects/{pid}/files/{path}", content=data, params=params)


def docs_in(payload):
    """List the documents of a project payload as {id, title, folder, role}, sorted by folder and title."""
    import posixpath
    out = []
    for e in payload["entries"]:
        if e.get("doc_id"):
            folder, name = posixpath.split(e["path"])
            out.append({"id": e["doc_id"], "title": name[:-4], "folder": folder, "role": e.get("role")})
    return sorted(out, key=lambda d: (d["folder"].casefold(), d["title"].casefold()))


def files_in(payload):
    """List the plain files of a project payload as {path, size, version[, zotero]}, sorted by path."""
    keys = ("path", "size", "version", "zotero")
    return sorted(({k: e[k] for k in keys if k in e} for e in payload["entries"] if not e.get("doc_id")), key=lambda f: f["path"])
