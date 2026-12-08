"""API keys: bearer auth, expiry, role and mode containment."""
import re

from conftest import register_user

from backend import db
from backend.services import apikeys

KEY_RE = re.compile(r"^tpe_[0-9a-f]{8}_[0-9a-f]{32}$")


def make_key(c, role="editor", expires=None, name="agent"):
    body = {"name": name, "role": role}
    if expires is not None:
        body["expires_in_days"] = expires
    r = c.post("/api/keys", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def test_keys_list_and_hash_only(c):
    register_user(c, "u1")
    created = make_key(c, role="editor")
    assert KEY_RE.fullmatch(created["key"])
    assert created["prefix"] in created["key"]
    assert apikeys.verify_api_key(created["key"])["id"] == created["id"]
    r = c.get("/api/keys")
    assert r.status_code == 200, r.text
    assert r.json()["keys"][0]["prefix"] == created["prefix"]
    assert all("key" not in k for k in r.json()["keys"])  # secret shown once only
    con = db.connect()
    try:
        row = con.execute("SELECT key_hash, prefix FROM api_keys WHERE id=?",
                          (created["id"],)).fetchone()
        assert row["key_hash"] != created["key"] and len(row["key_hash"]) == 64
        assert row["prefix"] == created["prefix"]
    finally:
        con.close()
    assert apikeys.verify_api_key("tpe_deadbeef_deadbeefdeadbeefdeadbeef") is None
    c.post("/api/logout")
    assert c.get("/api/keys").status_code == 401


def test_keys_revoke_and_expiry(c):
    register_user(c, "u1")
    created = make_key(c)
    assert c.delete(f"/api/keys/{created['id']}").status_code == 200
    assert apikeys.verify_api_key(created["key"]) is None
    assert c.get("/api/keys").json()["keys"] == []
    created2 = make_key(c, name="short")
    con = db.connect()
    try:
        con.execute("UPDATE api_keys SET expires_at=? WHERE id=?", ("2000-01-01T00:00:00", created2["id"]))
        con.commit()
    finally:
        con.close()
    assert apikeys.verify_api_key(created2["key"]) is None


def test_api_key_cannot_manage_keys(c):
    register_user(c, "u1")
    k = make_key(c, role="editor", name="agent")
    other = make_key(c, role="reviewer", name="other")
    hdr = {"Authorization": f"Bearer {k['key']}"}
    c.cookies.clear()  # an agent holds only its key
    assert c.post("/api/keys", json={"name": "child", "role": "editor"}, headers=hdr).status_code == 403
    assert c.get("/api/keys", headers=hdr).status_code == 403
    assert c.patch(f"/api/keys/{other['id']}", json={"mode": "direct"}, headers=hdr).status_code == 403
    assert c.delete(f"/api/keys/{other['id']}", headers=hdr).status_code == 403
    assert c.delete("/api/keys", headers=hdr).status_code == 403
    assert apikeys.verify_api_key(other["key"]) is not None


def test_key_role_update_keeps_secret(c):
    register_user(c, "u1")
    k = make_key(c, role="reviewer")
    r = c.patch(f"/api/keys/{k['id']}", json={"role": "editor"})
    assert r.status_code == 200, r.text
    assert r.json()["role"] == "editor"
    listed = c.get("/api/keys").json()["keys"]
    assert [(x["id"], x["prefix"], x["role"]) for x in listed] == [(k["id"], k["prefix"], "editor")]
    assert apikeys.verify_api_key(k["key"])["role"] == "editor"
    assert c.patch(f"/api/keys/{k['id']}", json={"role": "owner"}).status_code == 400
    assert c.patch("/api/keys/k_missing", json={"role": "editor"}).status_code == 404
    assert c.delete(f"/api/keys/{k['id']}").status_code == 200
    assert c.patch(f"/api/keys/{k['id']}", json={"role": "editor"}).status_code == 404


def test_key_mode_is_stored_listed_and_changeable(c):
    register_user(c, "u1")
    k = make_key(c)
    assert c.get("/api/keys").json()["keys"][0]["mode"] == "auto"
    assert c.post("/api/keys", json={"name": "careful", "role": "editor", "mode": "propose"}).json()["mode"] == "propose"
    assert c.post("/api/keys", json={"name": "bad", "role": "editor", "mode": "yolo"}).status_code == 400
    r = c.patch(f"/api/keys/{k['id']}", json={"mode": "direct"})
    assert r.status_code == 200 and r.json() == {"ok": True, "id": k["id"], "role": "editor", "mode": "direct"}
    assert c.patch(f"/api/keys/{k['id']}", json={}).status_code == 400


def test_revoke_all_keys_and_key_cap(c, monkeypatch):
    from backend.routers import auth as auth_routes

    register_user(c, "u1")
    a, b = make_key(c, name="a"), make_key(c, name="b")
    assert c.delete("/api/keys").json() == {"ok": True, "revoked": 2}
    assert apikeys.verify_api_key(a["key"]) is None and apikeys.verify_api_key(b["key"]) is None
    monkeypatch.setattr(auth_routes, "KEYS_MAX", 2)
    make_key(c, name="x")
    make_key(c, name="y")
    assert c.post("/api/keys", json={"name": "z", "role": "editor"}).status_code == 400
