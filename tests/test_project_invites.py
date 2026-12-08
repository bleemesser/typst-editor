from conftest import login, register_user

from backend import auth, db, ratelimit


def _project(c, title="Team"):
    pid = c.post("/api/projects", json={"title": title}).json()["id"]
    did = c.post(f"/api/projects/{pid}/docs", json={"title": "Report"}).json()["id"]
    return pid, did


def _invite(c, pid, role="editor"):
    r = c.post(f"/api/projects/{pid}/invite", json={"role": role})
    assert r.status_code == 200, r.text
    return r.json()["token"]


def _age(token):
    with db.tx() as con:
        con.execute("UPDATE project_invites SET created_at=? WHERE token=?", ("2000-01-01T00:00:00+00:00", auth.sha(token)))


def test_project_invite_adds_member(c):
    register_user(c, "alice")
    pid, did = _project(c)
    tok = _invite(c, pid, "editor")
    register_user(c, "carol")
    r = c.post("/api/join", json={"token": tok})
    assert r.json() == {"id": did, "project": pid}
    p = c.get(f"/api/projects/{pid}").json()
    assert p["role"] == "editor"
    assert c.put(f"/api/projects/{pid}/files/m.typ", content=b"x").status_code == 200
    # multi-use: a second person joins with the same link
    register_user(c, "dave")
    assert c.post("/api/join", json={"token": tok}).json()["project"] == pid
    login(c, "alice")
    members = {m["username"]: m["role"] for m in c.get(f"/api/projects/{pid}").json()["members"]}
    assert members == {"carol": "editor", "dave": "editor"}
    kinds = [n["type"] for n in c.get("/api/notifications").json()["items"]]
    assert kinds.count("joined") == 2


def test_project_invite_never_upgrades_and_owner_noop(c):
    register_user(c, "alice")
    register_user(c, "bob")
    login(c, "alice")
    pid, _ = _project(c)
    c.post(f"/api/projects/{pid}/members", json={"username": "bob", "role": "reviewer"})
    tok = _invite(c, pid, "editor")
    assert c.post("/api/join", json={"token": tok}).json()["project"] == pid  # owner: nothing to add
    login(c, "bob")
    c.post("/api/join", json={"token": tok})
    assert c.get(f"/api/projects/{pid}").json()["role"] == "reviewer"


def test_project_invite_owner_only_and_list_revoke(c):
    register_user(c, "alice")
    register_user(c, "bob")
    login(c, "alice")
    pid, _ = _project(c)
    c.post(f"/api/projects/{pid}/members", json={"username": "bob", "role": "editor"})
    tok = _invite(c, pid, "reviewer")
    invites = c.get(f"/api/projects/{pid}/invites").json()["invites"]
    assert len(invites) == 1 and invites[0]["role"] == "reviewer" and "token" not in invites[0]
    login(c, "bob")
    assert c.post(f"/api/projects/{pid}/invite", json={"role": "editor"}).status_code == 403
    assert c.get(f"/api/projects/{pid}/invites").status_code == 403
    login(c, "alice")
    assert c.delete(f"/api/projects/{pid}/invites/{invites[0]['hint']}").status_code == 200
    assert c.delete(f"/api/projects/{pid}/invites/{invites[0]['hint']}").status_code == 404
    register_user(c, "carol")
    assert c.post("/api/join", json={"token": tok}).status_code == 404


def test_project_invite_role_and_limit(c):
    register_user(c, "alice")
    pid, _ = _project(c)
    assert c.post(f"/api/projects/{pid}/invite", json={"role": "owner"}).status_code == 400
    for i in range(20):
        if i and i % 9 == 0:
            ratelimit.clear()
        _invite(c, pid, "reviewer")
    ratelimit.clear()
    assert c.post(f"/api/projects/{pid}/invite", json={"role": "reviewer"}).status_code == 400


def test_project_invite_expired(c):
    register_user(c, "alice")
    pid, _ = _project(c)
    tok = _invite(c, pid)
    _age(tok)
    assert c.get(f"/api/projects/{pid}/invites").json()["invites"] == []
    register_user(c, "carol")
    assert c.post("/api/join", json={"token": tok}).status_code == 404


def test_member_removal_and_downgrade_revoke_only_their_link(c):
    register_user(c, "alice")
    register_user(c, "bob")
    register_user(c, "carol")
    login(c, "alice")
    pid, _ = _project(c)
    editor, reviewer = _invite(c, pid, "editor"), _invite(c, pid, "reviewer")
    login(c, "bob")
    assert c.post("/api/join", json={"token": editor}).status_code == 200
    login(c, "alice")
    c.post(f"/api/projects/{pid}/members", json={"username": "bob", "role": "reviewer"})
    assert [i["role"] for i in c.get(f"/api/projects/{pid}/invites").json()["invites"]] == ["reviewer"]
    c.post(f"/api/projects/{pid}/members", json={"username": "carol", "role": "editor"})
    c.delete(f"/api/projects/{pid}/members/carol")  # added by name: no link ends
    assert [i["role"] for i in c.get(f"/api/projects/{pid}/invites").json()["invites"]] == ["reviewer"]
    c.delete(f"/api/projects/{pid}/members/bob")
    login(c, "bob")
    assert c.post("/api/join", json={"token": editor}).status_code == 404
    login(c, "carol")
    assert c.post("/api/join", json={"token": reviewer}).status_code == 200


def test_invite_link_admits_registration_only_when_enabled(c, monkeypatch):
    register_user(c, "alice")
    pid, did = _project(c)
    tok = _invite(c, pid, "reviewer")
    c.post("/api/logout")
    monkeypatch.setenv("REGISTRATION", "invite-only")
    monkeypatch.setenv("REGISTRATION_INVITE_TOKEN", "")
    assert c.post("/api/register", json={"username": "carol", "password": "pass1234", "invite": tok}).status_code == 403
    monkeypatch.setenv("REGISTRATION_INVITE_LINKS", "true")
    assert c.post("/api/register", json={"username": "eve", "password": "pass1234", "invite": "nope"}).status_code == 403
    r = c.post("/api/register", json={"username": "carol", "password": "pass1234", "invite": tok})
    assert r.status_code == 200, r.text
    assert r.json() == {"user": "carol", "id": did, "project": pid}  # signed up and joined in one step
    assert c.get(f"/api/projects/{pid}").json()["role"] == "reviewer"
    _age(tok)
    c.post("/api/logout")
    assert c.post("/api/register", json={"username": "dave", "password": "pass1234", "invite": tok}).status_code == 403
    login(c, "alice")
    fresh = _invite(c, pid)
    assert c.delete(f"/api/projects/{pid}").status_code == 200
    c.post("/api/logout")
    assert c.post("/api/register", json={"username": "gina", "password": "pass1234", "invite": fresh}).status_code == 403
    with db.tx() as con:  # a link that fails to redeem creates no account
        assert not con.execute("SELECT 1 FROM users WHERE name IN ('dave','gina','eve')").fetchone()
    monkeypatch.setenv("REGISTRATION", "closed")
    assert c.post("/api/register", json={"username": "frank", "password": "pass1234", "invite": fresh}).status_code == 403


def test_trashed_project_invite_410(c):
    register_user(c, "alice")
    pid, _ = _project(c)
    tok = _invite(c, pid)
    assert c.delete(f"/api/projects/{pid}").status_code == 200
    register_user(c, "carol")
    assert c.post("/api/join", json={"token": tok}).status_code == 410



def test_auth_config_tells_whether_a_join_link_admits_signup(c, monkeypatch):
    monkeypatch.setenv("REGISTRATION", "invite-only")
    assert c.get("/api/auth/config").json()["invite_links"] is False  # the admin invite code field must stay
    monkeypatch.setenv("REGISTRATION_INVITE_LINKS", "true")
    assert c.get("/api/auth/config").json()["invite_links"] is True
