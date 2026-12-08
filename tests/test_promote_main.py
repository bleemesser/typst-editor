"""Promotion of a .typ module to a document, and the project's main document."""

from conftest import login, put_file, register_user

from backend import db, sync


def _project(c, main=True):
    register_user(c, "alice")
    return c.post("/api/projects", json={"title": "Book", "main": main}).json()


def _main(c, pid):
    p = c.get(f"/api/projects/{pid}").json()
    return p["main_doc"], p["main_path"]


class _Conn:
    def __init__(self):
        self.codes = []

    async def close(self, code=1000):
        self.codes.append(code)


def test_new_project_with_main_document(c):
    made = _project(c)
    assert made["doc_id"]
    assert _main(c, made["id"]) == (made["doc_id"], "main.typ")
    bare = c.post("/api/projects", json={"title": "Bare"}).json()
    assert bare["doc_id"] == "" and _main(c, bare["id"]) == ("", "")
    first = c.post(f"/api/projects/{bare['id']}/docs", json={"title": "First"}).json()["id"]
    c.post(f"/api/projects/{bare['id']}/docs", json={"title": "Second"})
    assert _main(c, bare["id"]) == (first, "First.typ")


def test_promote_keeps_path_text_comments_and_closes_the_room(c):
    made = _project(c)
    pid = made["id"]
    put_file(c, pid, "ch/part.typ", b"= Part")
    with db.tx() as con:
        con.execute("INSERT INTO comments(id,doc_id,username,anchor,quote,text,created_at,path) VALUES (?,?,?,?,?,?,?,?)",
                    ("c_1", made["doc_id"], "alice", 1, "Part", "note", db.now_iso(), "ch/part.typ"))
    key = f"{sync.FILE_ROOM}{pid}/ch/part.typ"
    room = sync.room(key)
    conn = _Conn()
    room.conns.add(conn)
    r = c.post(f"/api/projects/{pid}/files-promote", json={"path": "ch/part.typ"})
    assert r.status_code == 200, r.text
    did = r.json()["doc_id"]
    assert conn.codes == [4410] and key not in sync.rooms
    d = c.get(f"/api/docs/{did}").json()
    assert (d["path"], d["content"], d["main"]) == ("ch/part.typ", "= Part", False)
    with db.tx() as con:
        assert tuple(con.execute("SELECT doc_id,path FROM comments WHERE id='c_1'").fetchone()) == (did, "")
        assert not con.execute("SELECT 1 FROM project_files WHERE project_id=?", (pid,)).fetchone()
        assert not con.execute("SELECT 1 FROM trash_entries WHERE project_id=?", (pid,)).fetchone()
    assert c.post(f"/api/projects/{pid}/files-promote", json={"path": "ch/part.typ"}).status_code == 404
    put_file(c, pid, "data.csv", b"a,b")
    assert c.post(f"/api/projects/{pid}/files-promote", json={"path": "data.csv"}).status_code == 400


def test_set_main_promotes_a_module_and_clears(c):
    made = _project(c)
    pid = made["id"]
    put_file(c, pid, "thesis.typ", b"= Thesis")
    r = c.put(f"/api/projects/{pid}/main", json={"path": "thesis.typ"})
    assert r.status_code == 200, r.text
    doc_id, path = r.json()["main_doc"], r.json()["main_path"]
    assert path == "thesis.typ" and doc_id and doc_id != made["doc_id"]
    assert _main(c, pid) == (doc_id, "thesis.typ")
    assert c.put(f"/api/projects/{pid}/main", json={"path": "main.typ"}).json()["main_path"] == "main.typ"
    assert c.put(f"/api/projects/{pid}/main", json={"path": ""}).json() == {"main_doc": "", "main_path": ""}
    assert c.put(f"/api/projects/{pid}/main", json={"path": "nope.typ"}).status_code == 404
    put_file(c, pid, "a.png", b"png")
    assert c.put(f"/api/projects/{pid}/main", json={"path": "a.png"}).status_code == 400


def test_set_main_needs_editor_rights(c):
    made = _project(c)
    pid = made["id"]
    register_user(c, "bob")
    login(c, "alice")
    c.post(f"/api/projects/{pid}/members", json={"username": "bob", "role": "reviewer"})
    login(c, "bob")
    assert c.put(f"/api/projects/{pid}/main", json={"path": ""}).status_code == 403
    assert c.post(f"/api/projects/{pid}/files-promote", json={"path": "main.typ"}).status_code in (403, 404)


def test_trashed_main_is_no_main_and_restore_brings_it_back(c):
    made = _project(c)
    pid, did = made["id"], made["doc_id"]
    assert c.delete(f"/api/docs/{did}").status_code == 200
    other = c.post(f"/api/projects/{pid}/docs", json={"title": "Other"}).json()["id"]
    assert _main(c, pid) == (other, "Other.typ")
    assert c.post(f"/api/docs/{did}/restore").status_code == 200
    assert _main(c, pid) == (other, "Other.typ")


def test_demote_keeps_the_path(c):
    made = _project(c)
    pid, did = made["id"], made["doc_id"]
    c.post(f"/api/docs/{did}/save", json={"content": "= Main", "force": True})
    r = c.post(f"/api/projects/{pid}/convert", json={"doc_id": did})
    assert r.status_code == 200 and r.json()["path"] == "main.typ"
    assert c.get(f"/api/projects/{pid}/files/main.typ").content == b"= Main"
    assert _main(c, pid) == ("", "")
    back = c.post(f"/api/projects/{pid}/convert", json={"path": "main.typ"}).json()
    assert back["title"] == "main" and _main(c, pid) == (back["id"], "main.typ")


def test_create_project_with_named_main_and_text_in_one_request(c):
    register_user(c, "alice")
    made = c.post("/api/projects", json={"title": "My Thesis", "main": True, "main_title": "My Thesis", "content": "= Hello"}).json()
    assert made["main_path"] == "My Thesis.typ"
    assert _main(c, made["id"]) == (made["doc_id"], "My Thesis.typ")
    assert c.get(f"/api/docs/{made['doc_id']}").json()["content"] == "= Hello"
    odd = c.post("/api/projects", json={"title": "...", "main": True, "main_title": "..."}).json()
    assert odd["main_path"] == "main.typ"  # no usable file name: the default stem
    big = c.post("/api/projects", json={"title": "Big", "main": True, "content": "x" * 200_001})
    assert big.status_code in (400, 422)
    assert "Big" not in [p["title"] for p in c.get("/api/projects?summary=1").json()["projects"]]
