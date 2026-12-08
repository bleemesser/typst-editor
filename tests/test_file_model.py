"""One namespace: documents are .typ files at folder/Title.typ next to the project files."""
import shutil

import pytest
from conftest import login, put_file, register_user

from backend import render


def _project(c, title="Book"):
    register_user(c, "alice")
    return c.post("/api/projects", json={"title": title, "main": True}).json()


def _doc(c, pid, title, content="", folder=""):
    r = c.post(f"/api/projects/{pid}/docs", json={"title": title, "content": content, "folder": folder})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _entries(c, pid):
    return {e["path"]: e for e in c.get(f"/api/projects/{pid}").json()["entries"]}


def test_payload_lists_one_tree_with_the_main_document(c):
    made = _project(c)
    pid = made["id"]
    ch = _doc(c, pid, "Chapter 1", "= One", folder="ch")
    put_file(c, pid, "img/a.png", b"png")
    p = c.get(f"/api/projects/{pid}").json()
    assert p["main_doc"] == made["doc_id"] and p["main_path"] == "main.typ"
    assert [e["path"] for e in p["entries"]] == ["ch/Chapter 1.typ", "img/a.png", "main.typ"]
    entries = {e["path"]: e for e in p["entries"]}
    assert entries["main.typ"]["main"] is True and entries["main.typ"]["doc_id"] == made["doc_id"]
    assert entries["ch/Chapter 1.typ"]["doc_id"] == ch and entries["ch/Chapter 1.typ"]["role"] == "owner"
    assert "doc_id" not in entries["img/a.png"] and entries["img/a.png"]["size"] == 3
    assert "documents" not in p and "files" not in p
    summary = [s for s in c.get("/api/projects", params={"summary": 1}).json()["projects"] if s["id"] == pid]
    assert summary == [{"id": pid, "title": "Book", "owner": "alice", "role": "owner", "updated_at": summary[0]["updated_at"],
                        "main_doc": made["doc_id"], "main_path": "main.typ", "n_entries": 3}]
    d = c.get(f"/api/docs/{ch}").json()
    assert (d["path"], d["project_title"], d["main"]) == ("ch/Chapter 1.typ", "Book", False)


def test_projects_sort_case_insensitively(c):
    register_user(c, "alice")
    for t in ("beta", "Alpha", "gamma"):
        c.post("/api/projects", json={"title": t})
    mine = ("Alpha", "beta", "gamma")
    assert [p["title"] for p in c.get("/api/projects").json()["projects"] if p["title"] in mine] == list(mine)
    assert [p["title"] for p in c.get("/api/projects?summary=1").json()["projects"] if p["title"] in mine] == list(mine)


def test_titles_are_file_names_in_one_namespace(c):
    pid = _project(c)["id"]
    r = c.post(f"/api/projects/{pid}/docs", json={"title": "Notes.typ"})
    assert r.json()["title"] == "Notes" and r.json()["path"] == "Notes.typ"
    assert c.post(f"/api/projects/{pid}/docs", json={"title": "notes"}).status_code == 409
    put_file(c, pid, "lib.typ", b"x")
    assert c.post(f"/api/projects/{pid}/docs", json={"title": "LIB"}).status_code == 409
    assert put_file(c, pid, "NOTES.typ", b"x").status_code == 409
    assert c.post(f"/api/projects/{pid}/docs", json={"title": "a: b"}).json()["title"] == "a_ b"
    assert c.post(f"/api/projects/{pid}/docs", json={"title": ".typ"}).status_code == 400
    assert c.post(f"/api/projects/{pid}/docs", json={"title": "__doc__"}).status_code == 400
    did = _doc(c, pid, "Draft")
    assert c.post(f"/api/docs/{did}/rename", json={"title": "lib.typ"}).status_code == 409
    assert c.post(f"/api/docs/{did}/rename", json={"title": "Final.typ"}).json()["title"] == "Final"


def test_file_routes_work_on_document_paths(c):
    pid = _project(c)["id"]
    did = _doc(c, pid, "Intro", "= Intro", folder="ch")
    got = c.get(f"/api/projects/{pid}/files/ch/Intro.typ")
    assert got.status_code == 200 and got.content == b"= Intro" and got.headers["X-Doc-Id"] == did
    clash = c.put(f"/api/projects/{pid}/files/ch/Intro.typ", content=b"new")
    assert clash.status_code == 409
    assert clash.json()["detail"] == {"code": "exists", "path": "ch/Intro.typ", "version": got.headers["X-File-Version"],
                                      "size": 7, "doc_id": did}
    ok = c.put(f"/api/projects/{pid}/files/ch/Intro.typ", content=b"= New", params={"version": got.headers["X-File-Version"]})
    assert ok.status_code == 200 and ok.json()["doc_id"] == did
    assert c.get(f"/api/docs/{did}").json()["content"] == "= New"
    assert any(s["label"] == "replace" for s in c.get(f"/api/docs/{did}/snapshots").json()["snapshots"])
    renamed = c.put(f"/api/projects/{pid}/files/ch/Intro.typ", content=b"other", params={"conflict": "rename"})
    assert renamed.json()["path"] == "ch/Intro-2.typ"
    assert c.put(f"/api/projects/{pid}/files/ch/Intro.typ", content=b"= Forced", params={"conflict": "replace"}).status_code == 200
    assert c.get(f"/api/docs/{did}").json()["content"] == "= Forced"
    gone = c.delete(f"/api/projects/{pid}/files/ch/Intro.typ")
    assert gone.status_code == 200 and gone.json()["doc_id"] == did
    assert c.get(f"/api/docs/{did}").status_code == 410


def test_upload_conflict_modes_on_files(c):
    pid = _project(c)["id"]
    v = put_file(c, pid, "img/a.png", b"one").json()["version"]
    clash = put_file(c, pid, "img/a.png", b"two")
    assert clash.status_code == 409 and clash.json()["detail"] == {"code": "exists", "path": "img/a.png", "version": v, "size": 3}
    assert put_file(c, pid, "img/a.png", b"two", conflict="rename").json()["path"] == "img/a-2.png"
    assert put_file(c, pid, "img/a.png", b"three", conflict="rename").json()["path"] == "img/a-3.png"
    assert put_file(c, pid, "img/a.png", b"four", conflict="replace").status_code == 200
    assert c.get(f"/api/projects/{pid}/files/img/a.png").content == b"four"


def test_document_move_rewrites_references_both_ways(c):
    made = _project(c)
    pid = made["id"]
    c.post(f"/api/docs/{made['doc_id']}/save", json={"content": '#include "ch/Part.typ"', "force": True})
    part = _doc(c, pid, "Part", '#image("../img/a.png")', folder="ch")
    put_file(c, pid, "img/a.png", b"png")
    put_file(c, pid, "lib.typ", b'#include "ch/Part.typ"')
    pre = c.post(f"/api/projects/{pid}/files-move-preview", json={"path": "ch/Part.typ", "target": "book/Chapter.typ"}).json()
    assert pre["path"] == "book/Chapter.typ" and pre["doc_id"] == part
    assert pre["references"] == ["lib.typ: ch/Part.typ", "main.typ: ch/Part.typ"]
    r = c.post(f"/api/projects/{pid}/files-move", json={"path": "ch/Part.typ", "target": "book/Chapter"})
    assert r.status_code == 200, r.text
    assert r.json() == {"path": "book/Chapter.typ", "doc_id": part, "updated_references": 1}  # documents rewritten
    assert c.get(f"/api/docs/{made['doc_id']}").json()["content"] == '#include "book/Chapter.typ"'
    assert c.get(f"/api/docs/{part}").json()["content"] == '#image("../img/a.png")'
    assert c.get(f"/api/projects/{pid}/files/lib.typ").content == b'#include "book/Chapter.typ"'
    assert c.post(f"/api/projects/{pid}/files-move", json={"path": "book/Chapter.typ", "target": "lib.typ"}).status_code == 409


def test_refs_lists_who_quotes_a_path_or_folder(c):
    made = _project(c)
    pid = made["id"]
    c.post(f"/api/docs/{made['doc_id']}/save", json={"content": '#include "ch/Part.typ"\n#image("img/a.png")', "force": True})
    _doc(c, pid, "Part", "", folder="ch")
    put_file(c, pid, "img/a.png", b"png")
    put_file(c, pid, "img/b.png", b"png")
    refs = c.post(f"/api/projects/{pid}/refs", json={"paths": ["ch/Part.typ", "img"]}).json()["refs"]
    assert refs == {"ch/Part.typ": [{"in": "main.typ", "ref": "ch/Part.typ"}], "img/a.png": [{"in": "main.typ", "ref": "img/a.png"}]}


def test_documents_join_the_compile_root(c):
    made = _project(c)
    pid = made["id"]
    _doc(c, pid, "Chapter 1", "= One", folder="ch")
    c.post(f"/api/docs/{made['doc_id']}/save", json={"content": '#include "ch/Chapter 1.typ"', "force": True})
    main, files, _ = render._collect_export_source(made["doc_id"], "alice")
    assert files[0][0] == "main.typ" and dict(files)["ch/Chapter 1.typ"] == b"= One"
    res = c.get(f"/api/docs/{made['doc_id']}/resources").json()
    assert res["entry"] == "main.typ"
    assert [(f["path"], bool(f.get("doc_id"))) for f in res["files"]] == [("ch/Chapter 1.typ", True)]


@pytest.mark.skipif(not shutil.which("typst"), reason="typst CLI missing")
def test_a_document_includes_another_document(c):
    made = _project(c)
    pid = made["id"]
    _doc(c, pid, "Chapter 1", "= One", folder="ch")
    c.post(f"/api/docs/{made['doc_id']}/save", json={"content": '#include "ch/Chapter 1.typ"', "force": True})
    r = c.post(f"/api/docs/{made['doc_id']}/export", params={"format": "pdf"})
    assert r.status_code == 200, r.text


def test_guests_see_only_their_documents_in_entries(c):
    made = _project(c)
    pid = made["id"]
    shared = _doc(c, pid, "Shared", '#image("img/a.png")')
    put_file(c, pid, "img/a.png", b"png")
    put_file(c, pid, "img/secret.png", b"png")
    register_user(c, "bob")
    login(c, "alice")
    assert c.post(f"/api/docs/{shared}/share", json={"username": "bob", "role": "reviewer"}).status_code == 200
    login(c, "bob")
    p = c.get(f"/api/projects/{pid}").json()
    assert [e["path"] for e in p["entries"]] == ["img/a.png", "Shared.typ"]
    assert p["main_doc"] == "" and p["main_path"] == ""
    assert c.get(f"/api/projects/{pid}/files/main.typ").status_code == 404
    assert c.get("/api/projects?summary=1").json()["projects"][0]["n_entries"] == 2


def test_transfer_preview_reports_conflicts_brings_and_broken(c):
    made = _project(c)
    pid = made["id"]
    other = c.post("/api/projects", json={"title": "Other"}).json()["id"]
    part = _doc(c, pid, "Part", '#image("img/a.png")')
    c.post(f"/api/docs/{made['doc_id']}/save", json={"content": '#include "Part.typ"', "force": True})
    put_file(c, pid, "img/a.png", b"png")
    put_file(c, other, "Part.typ", b"clash")
    body = {"target_project_id": other, "kind": "document", "doc_id": part, "target_name": "Part", "move": True}
    out = c.post(f"/api/projects/{pid}/transfer-preview", json=body).json()
    assert out == {"conflicts": ["Part.typ"], "brings": ["img/a.png"], "broken": [{"in": "main.typ", "ref": "Part.typ"}]}
    folder = c.post(f"/api/projects/{pid}/transfer-preview", json={"target_project_id": other, "kind": "folder", "name": "img", "move": False}).json()
    assert folder == {"conflicts": [], "brings": [], "broken": []}


def test_trash_and_search_name_projects_and_paths(c):
    made = _project(c)
    pid = made["id"]
    did = _doc(c, pid, "Needle", "haystack needle", folder="ch")
    v = put_file(c, pid, "img/a.png", b"png").json()["version"]
    hits = c.get("/api/search", params={"q": "needle"}).json()["hits"]
    assert hits[0]["project_id"] == pid and hits[0]["path"] == "ch/Needle.typ"
    c.delete(f"/api/docs/{did}")
    assert c.delete(f"/api/projects/{pid}/files/img/a.png", params={"version": v}).status_code == 200
    trash = {t["title"]: t for t in c.get("/api/docs").json()["trash"]}
    assert (trash["Needle"]["kind"], trash["Needle"]["path"], trash["Needle"]["project_title"]) == ("doc", "ch/Needle.typ", "Book")
    assert (trash["img/a.png"]["kind"], trash["img/a.png"]["path"], trash["img/a.png"]["project_title"]) == ("file", "img/a.png", "Book")


def test_restore_adds_a_suffix_on_a_clash(c):
    pid = _project(c)["id"]
    old = _doc(c, pid, "Draft")
    c.delete(f"/api/docs/{old}")
    put_file(c, pid, "Draft.typ", b"module")
    r = c.post(f"/api/docs/{old}/restore")
    assert r.status_code == 200 and r.json()["title"] == "Draft (2)"


def test_owner_can_peek_at_a_trashed_document(c):
    pid = _project(c)["id"]
    did = _doc(c, pid, "Old", "= Old text", folder="ch")
    assert c.get(f"/api/docs/{did}/trashed").status_code == 404  # not in the trash yet
    c.delete(f"/api/docs/{did}")
    assert c.get(f"/api/docs/{did}").status_code == 410
    peek = c.get(f"/api/docs/{did}/trashed").json()
    assert (peek["content"], peek["path"], peek["project_title"], peek["readonly"]) == ("= Old text", "ch/Old.typ", "Book", True)
    register_user(c, "bob")
    login(c, "alice")
    c.post(f"/api/projects/{pid}/members", json={"username": "bob", "role": "editor"})
    login(c, "bob")
    assert c.get(f"/api/docs/{did}/trashed").status_code == 404
    assert c.get(f"/api/docs/{did}").status_code in (404, 410)
