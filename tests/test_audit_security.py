"""Regressions for the backend security audit: body caps, guest file visibility, grants and keys."""
import sqlite3

import pytest
from conftest import login, make_doc, project_of, put_file, register_user

from backend import auth, db, deps, main, ratelimit
from backend.routers import transfer
from backend.services import apikeys, project_files


def _chunks(total, size=65536):
    sent = 0
    while sent < total:
        n = min(size, total - sent)
        sent += n
        yield b"x" * n


def test_chunked_login_body_is_capped_before_it_is_buffered(c):
    r = c.post("/api/login", content=_chunks(main.BODY_MAX_AUTH + 1), headers={"content-type": "application/json"})
    assert r.status_code == 413


def test_declared_and_chunked_bodies_follow_the_route_cap(c):
    register_user(c, "alice")
    did = make_doc(c, "D")
    pid = project_of(c, did)
    big = main.BODY_MAX + 1
    assert c.post("/api/docs/create", content=b"x" * big, headers={"content-type": "application/json"}).status_code == 413
    assert c.post("/api/docs/create", content=_chunks(big), headers={"content-type": "application/json"}).status_code == 413
    # an upload route takes more than the default cap
    r = c.put(f"/api/projects/{pid}/files/big.png", content=_chunks(big))
    assert r.status_code == 200, r.text
    assert c.put(f"/api/projects/{pid}/files/huge.png", content=_chunks(main.BODY_MAX_UPLOAD + 1)).status_code == 413


def test_mcp_body_is_capped(c, monkeypatch):
    register_user(c, "alice")
    key = c.post("/api/keys", json={"name": "agent", "role": "editor"}).json()["key"]
    monkeypatch.setattr(main, "BODY_CAPS", tuple((m, p, 1000 if p.pattern.startswith("/mcp") else cap) for m, p, cap in main.BODY_CAPS))
    r = c.post("/mcp", content=_chunks(5000, 500), headers={"content-type": "application/json", "Authorization": f"Bearer {key}",
                                                          "accept": "application/json, text/event-stream"})
    assert r.status_code == 413


def _guest_setup(c, guest_role="editor"):
    register_user(c, "alice")
    register_user(c, "mallory")
    login(c, "alice")
    did = make_doc(c, "Shared", '#image("fig.png")')
    pid = project_of(c, did)
    put_file(c, pid, "fig.png", b"\x89PNG")
    put_file(c, pid, "private/secret.txt", b"SECRET")
    assert c.post(f"/api/docs/{did}/share", json={"username": "mallory", "role": guest_role}).status_code == 200
    return did, pid


def test_guest_cannot_widen_visibility_by_quoting_a_path(c):
    did, pid = _guest_setup(c)
    login(c, "mallory")
    assert c.get(f"/api/projects/{pid}/files/fig.png").status_code == 200
    assert c.get(f"/api/projects/{pid}/files/private/secret.txt").status_code == 404
    r = c.post(f"/api/docs/{did}/save", json={"content": '#image("fig.png") "/private/secret.txt"', "force": True})
    assert r.status_code == 200, r.text
    assert c.get(f"/api/projects/{pid}/files/private/secret.txt").status_code == 404
    names = [f["path"] for f in c.get(f"/api/projects/{pid}/files").json()["files"]]
    assert names == ["fig.png"]
    assert c.get(f"/api/projects/{pid}/export-zip").status_code == 200
    assert b"SECRET" not in c.get(f"/api/projects/{pid}/export-zip").content
    # a room save holding a guest's text adds nothing either while a guest can edit
    db.save_room(did, b"", '"/private/secret.txt"')
    assert c.get(f"/api/projects/{pid}/files/private/secret.txt").status_code == 404
    # the owner keeps the reference in a later save of their own: still not trusted
    login(c, "alice")
    r = c.post(f"/api/docs/{did}/save", json={"content": '#image("fig.png") "/private/secret.txt" more', "force": True})
    assert r.status_code == 200
    login(c, "mallory")
    assert c.get(f"/api/projects/{pid}/files/private/secret.txt").status_code == 404


def test_member_added_reference_becomes_visible_and_removal_hides_it(c):
    did, pid = _guest_setup(c)
    put_file(c, pid, "chart.svg", b"<svg/>")
    r = c.post(f"/api/docs/{did}/save", json={"content": '#image("fig.png") #image("chart.svg")', "force": True})
    assert r.status_code == 200
    login(c, "mallory")
    assert c.get(f"/api/projects/{pid}/files/chart.svg").status_code == 200
    login(c, "alice")
    c.post(f"/api/docs/{did}/save", json={"content": '#image("chart.svg")', "force": True})
    login(c, "mallory")
    assert c.get(f"/api/projects/{pid}/files/fig.png").status_code == 404


def test_room_saves_are_trusted_only_without_guest_editors(c):
    did, pid = _guest_setup(c, guest_role="reviewer")
    put_file(c, pid, "new.png", b"\x89PNG")
    db.save_room(did, b"", '#image("fig.png") #image("new.png")')
    login(c, "mallory")
    assert c.get(f"/api/projects/{pid}/files/new.png").status_code == 200
    login(c, "alice")
    c.post(f"/api/docs/{did}/share", json={"username": "mallory", "role": "editor"})
    put_file(c, pid, "late.png", b"\x89PNG")
    db.save_room(did, b"", '#image("fig.png") #image("new.png") #image("late.png")')
    login(c, "mallory")
    assert c.get(f"/api/projects/{pid}/files/late.png").status_code == 404
    db.save_room(did, b"", '#image("fig.png") #image("new.png") #image("late.png") "/x/new.typ"', frozenset({"alice"}))
    login(c, "alice")
    put_file(c, pid, "x/new.typ", b"hi")
    login(c, "mallory")
    assert c.get(f"/api/projects/{pid}/files/x/new.typ").status_code == 200


def test_trusted_references_follow_a_file_move(c):
    did, pid = _guest_setup(c)
    version = next(f["version"] for f in c.get(f"/api/projects/{pid}/files").json()["files"] if f["path"] == "fig.png")
    r = c.post(f"/api/projects/{pid}/files-move", json={"path": "fig.png", "target": "img/fig.png", "version": version})
    assert r.status_code == 200, r.text
    login(c, "mallory")
    assert c.get(f"/api/projects/{pid}/files/img/fig.png").status_code == 200


def test_guest_bib_usage_ignores_hidden_bibliographies(c):
    did, pid = _guest_setup(c)
    put_file(c, pid, "private/hidden.bib", b"@book{secretkey2024, title={x}}")
    login(c, "mallory")
    c.post(f"/api/docs/{did}/save", json={"content": "@secretkey2024", "force": True})
    assert c.get(f"/api/projects/{pid}/bib-usage").json()["usage"] == {}


def test_doc_resources_lists_only_visible_files_for_a_guest(c):
    did, pid = _guest_setup(c)
    login(c, "mallory")
    c.post(f"/api/docs/{did}/save", json={"content": '#image("fig.png") "/private/secret.txt"', "force": True})
    files = [f["path"] for f in c.get(f"/api/docs/{did}/resources").json()["files"]]
    assert files == ["fig.png"]


def test_move_to_another_owner_ends_old_shares_and_read_links(c):
    register_user(c, "bob")
    register_user(c, "carol")
    register_user(c, "alice")
    login(c, "bob")
    target = c.post("/api/projects", json={"title": "Bob P"}).json()["id"]
    put_file(c, target, "bob-secret.txt", b"BOB ONLY")
    c.post(f"/api/projects/{target}/members", json={"username": "alice", "role": "editor"})
    login(c, "alice")
    did = make_doc(c, "Moving", "text")
    source = project_of(c, did)
    c.post(f"/api/docs/{did}/share", json={"username": "carol", "role": "editor"})
    tok = c.post(f"/api/docs/{did}/read-token", json={}).json()["token"]
    assert c.get(f"/api/r/{tok}").status_code == 200
    r = c.post(f"/api/projects/{source}/transfer", json={"kind": "document", "doc_id": did, "target_project_id": target,
                                                         "target_name": "Moving", "move": True})
    assert r.status_code == 200, r.text
    assert c.get(f"/api/r/{tok}").status_code == 404
    login(c, "carol")
    assert c.get(f"/api/docs/{did}").status_code == 404
    assert c.get(f"/api/projects/{target}/files/bob-secret.txt").status_code == 404


def test_failed_logins_from_one_network_do_not_lock_out_another(c, monkeypatch):
    register_user(c, "alice")
    c.post("/api/logout")
    where = {"ip": "10.0.0.1"}
    monkeypatch.setattr(deps, "client_ip", lambda req: where["ip"])
    lim, _ = deps.rate("login")
    for _ in range(lim):
        assert c.post("/api/login", json={"username": "alice", "password": "wrongpass"}).status_code in (401, 429)
    assert c.post("/api/login", json={"username": "alice", "password": "pass1234"}).status_code == 429
    ratelimit.clear()
    for _ in range(lim):
        c.post("/api/login", json={"username": "alice", "password": "wrongpass"})
    where["ip"] = "10.0.0.2"
    assert c.post("/api/login", json={"username": "alice", "password": "pass1234"}).status_code == 200


def test_reregistered_name_does_not_inherit_inbox_or_versions(c):
    register_user(c, "alice")
    register_user(c, "bob")
    login(c, "alice")
    pid = c.post("/api/projects", json={"title": "P"}).json()["id"]
    c.post(f"/api/projects/{pid}/members", json={"username": "bob", "role": "editor"})
    con = db.connect()
    con.execute("INSERT INTO project_snapshots (id, project_id, content, label, created_at, kind, author, editors) "
                "VALUES ('ps_1', ?, '{}', '', ?, 'manual', 'bob', 'alice,bob')", (pid, db.now_iso()))
    con.commit()
    con.close()
    login(c, "bob")
    assert c.get("/api/notifications").json()["items"]
    assert c.post("/api/me/delete", json={"password": "pass1234", "confirm": "DELETE"}).status_code == 200
    register_user(c, "bob")
    assert c.get("/api/notifications").json()["items"] == []
    con = db.connect()
    row = con.execute("SELECT author, editors FROM project_snapshots WHERE id='ps_1'").fetchone()
    con.close()
    assert (row["author"], row["editors"]) == ("", "alice")


def test_delete_me_restores_project_files_on_any_db_failure(c):
    register_user(c, "alice")
    did = make_doc(c, "D")
    pid = project_of(c, did)
    put_file(c, pid, "keep.png", b"\x89PNG")
    con = db.connect()
    con.execute("CREATE TRIGGER no_delete BEFORE DELETE ON users BEGIN SELECT RAISE(ABORT, 'nope'); END")
    con.commit()
    con.close()
    with pytest.raises(sqlite3.IntegrityError):
        c.post("/api/me/delete", json={"password": "pass1234", "confirm": "DELETE"})
    assert (deps.get_files_dir() / pid / "keep.png").is_file()


def test_login_link_does_not_replace_another_session_silently(c):
    register_user(c, "mallory")
    _tid, token = auth.mint_login_token("mallory")
    c.post("/api/logout")
    register_user(c, "victim")
    r = c.post("/api/login/token", json={"token": token})
    assert r.status_code == 409
    assert r.json()["detail"] == {"code": "other_session", "current": "victim", "user": "mallory"}
    assert c.get("/api/me").json()["user"] == "victim"
    assert c.post("/api/login/token", json={"token": token, "switch": True}).status_code == 200
    assert c.get("/api/me").json()["user"] == "mallory"


def test_password_change_ends_login_links_and_can_revoke_keys(c):
    register_user(c, "alice")
    _tid, token = auth.mint_login_token("alice")
    assert [x["id"] for x in c.get("/api/login-links").json()["links"]] == [_tid]
    key = c.post("/api/keys", json={"name": "agent", "role": "editor"}).json()["key"]
    r = c.post("/api/me/password", json={"old": "pass1234", "new": "newpass123", "revoke_keys": True})
    assert r.status_code == 200
    assert auth.verify_login_token(token) is None
    assert apikeys.verify_api_key(key) is None
    _tid2, _ = auth.mint_login_token("alice")
    assert c.delete(f"/api/login-links/{_tid2}").status_code == 200
    assert c.get("/api/login-links").json()["links"] == []


def test_upload_link_dies_with_its_key(c):
    import asyncio

    from backend.mcp_fs import Ctx

    register_user(c, "alice")
    did = make_doc(c, "D")
    pid = project_of(c, did)
    created = c.post("/api/keys", json={"name": "agent", "role": "editor"}).json()
    token = transfer.offer_upload(Ctx(user="alice", cap="editor"), f"/{pid}/x.png", key_id=created["id"])
    assert c.delete(f"/api/keys/{created['id']}").status_code == 200
    assert c.put(f"/api/transfer/{token}", content=b"data").status_code == 404
    assert asyncio.iscoroutinefunction(transfer.upload)


def test_row_caps(c, monkeypatch):
    from backend.routers import projects as project_routes
    from backend.routers import readmode

    register_user(c, "alice")
    monkeypatch.setattr(project_routes, "ROWS_MAX", len(c.get("/api/projects").json()["projects"]) + 1)
    assert c.post("/api/projects", json={"title": "One"}).status_code == 200
    assert c.post("/api/projects", json={"title": "Two"}).status_code == 400
    monkeypatch.setattr(readmode, "READ_LINKS_MAX", 1)
    did = make_doc(c, "D")
    assert c.post(f"/api/docs/{did}/read-token", json={}).status_code == 200
    assert c.post(f"/api/docs/{did}/read-token", json={}).status_code == 400


def test_project_and_bib_reads_are_rate_limited(c, monkeypatch):
    register_user(c, "alice")
    pid = c.post("/api/projects", json={"title": "P"}).json()["id"]
    monkeypatch.setenv("RATE_FILES_LIST_PER_MIN", "2")
    assert c.get(f"/api/projects/{pid}").status_code == 200
    assert c.get(f"/api/projects/{pid}/bib-usage").status_code == 200
    assert c.get(f"/api/projects/{pid}").status_code == 429


def test_migration_v8_tolerates_case_duplicate_titles(tmp_path):
    con = sqlite3.connect(tmp_path / "old.db")
    con.execute("CREATE TABLE docs (id TEXT, owner TEXT, title TEXT, updated_at TEXT)")
    for t in ("shares", "sessions", "invites", "templates"):
        con.execute(f"CREATE TABLE {t} (username TEXT, doc_id TEXT, expires TEXT, owner TEXT)")
    con.execute("INSERT INTO docs VALUES ('a','u','Notes',''), ('b','u','notes','')")
    db._migrate_v8(con)
    con.close()


def test_project_file_visibility_helper_is_cached_per_state(c):
    did, pid = _guest_setup(c)
    con = db.connect()
    try:
        first = project_files.visible(con, pid, "mallory")
        assert first == project_files.visible(con, pid, "mallory") == {"fig.png"}
    finally:
        con.close()


def test_read_link_serves_only_files_the_document_reaches(c):
    register_user(c, "alice")
    did = c.post("/api/docs/create", json={"title": "Read", "content": '#image("fig.png")', "folder": ""}).json()["id"]
    pid = project_of(c, did)
    put_file(c, pid, "fig.png", b"\x89PNG")
    put_file(c, pid, "private/secret.txt", b"SECRET")
    tok = c.post(f"/api/docs/{did}/read-token", json={}).json()["token"]
    c.post("/api/logout")
    data = c.get(f"/api/r/{tok}").json()
    assert data["folder"] == "" and "project_id" not in data
    assert [f["path"] for f in data["files"]] == ["fig.png"] and data["files"][0]["version"]
    assert c.get(f"/api/r/{tok}/files/fig.png").content == b"\x89PNG"
    assert c.get(f"/api/r/{tok}/files/private/secret.txt").status_code == 404
    assert c.get(f"/api/r/{tok}/files/../x").status_code == 404
    assert c.get("/api/r/nope/files/fig.png").status_code == 404


def test_read_link_files_follow_trusted_references_only(c):
    did, pid = _guest_setup(c)
    tok = c.post(f"/api/docs/{did}/read-token", json={}).json()["token"]
    login(c, "mallory")
    c.post(f"/api/docs/{did}/save", json={"content": '#image("fig.png") "/private/secret.txt"', "force": True})
    c.post("/api/logout")
    assert [f["path"] for f in c.get(f"/api/r/{tok}").json()["files"]] == ["fig.png"]
    assert c.get(f"/api/r/{tok}/files/private/secret.txt").status_code == 404
