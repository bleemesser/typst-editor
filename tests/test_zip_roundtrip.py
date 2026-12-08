"""Project ZIP export and import keep exact names, folders and the main document."""
import io
import json
import zipfile

from conftest import put_file, register_user


def _zip(entries: dict[str, bytes], dirs: tuple[str, ...] = ()) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for d in dirs:
            z.writestr(d.rstrip("/") + "/", b"")
        for name, data in entries.items():
            z.writestr(name, data)
    return buf.getvalue()


def _import(c, data: bytes, documents: list[str], name: str = "Thesis.zip"):
    return c.post("/api/docs/import-zip", data={"name": name, "documents": json.dumps(documents)},
                  files={"f": (name, data, "application/zip")})


def test_export_writes_exact_names_and_empty_folders(c):
    register_user(c, "alice")
    made = c.post("/api/projects", json={"title": "My Thesis: Draft", "main": True}).json()
    pid = made["id"]
    c.post(f"/api/projects/{pid}/docs", json={"title": "Chapter 1", "folder": "ch", "content": "= One"})
    put_file(c, pid, "img/a.png", b"png")
    c.post(f"/api/projects/{pid}/folders", json={"path": "empty/inner"})
    r = c.get(f"/api/projects/{pid}/export-zip")
    assert r.status_code == 200, r.text
    assert 'filename="My Thesis_ Draft.zip"' in r.headers["content-disposition"]
    names = zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert set(names) >= {"main.typ", "ch/Chapter 1.typ", "img/a.png", "empty/inner/"}
    assert "empty/" not in names  # a parent with a child folder needs no entry of its own


def test_import_picks_main_and_keeps_folders(c):
    register_user(c, "alice")
    data = _zip({"main.typ": b'#include "ch/one.typ"', "other.typ": b"= Other", "ch/one.typ": b"= One", "img/a.png": b"png"},
                dirs=("figures",))
    r = _import(c, data, ["main.typ", "other.typ"])
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["main_path"] == "main.typ" and out["id"] == out["main"]
    p = c.get(f"/api/projects/{out['project_id']}").json()
    assert p["main_path"] == "main.typ" and "figures" in p["folders"]
    assert {e["path"] for e in p["entries"]} == {"main.typ", "other.typ", "ch/one.typ", "img/a.png"}


def test_import_main_falls_back_to_the_project_name_then_reach(c):
    register_user(c, "alice")
    named = _import(c, _zip({"a.typ": b"", "Thesis.typ": b""}), ["a.typ", "Thesis.typ"]).json()
    assert named["main_path"] == "Thesis.typ"
    reach = _import(c, _zip({"a.typ": b"", "b.typ": b'#image("x.png")', "x.png": b"png"}), ["a.typ", "b.typ"], "Z.zip").json()
    assert reach["main_path"] == "b.typ"
    plain = _import(c, _zip({"b.typ": b"", "a.typ": b""}), ["a.typ", "b.typ"], "Y.zip").json()
    assert plain["main_path"] == "a.typ"


def test_round_trip_keeps_the_tree(c):
    register_user(c, "alice")
    made = c.post("/api/projects", json={"title": "Round", "main": True}).json()
    pid = made["id"]
    c.post(f"/api/docs/{made['doc_id']}/save", json={"content": '#include "parts/intro.typ"', "force": True})
    put_file(c, pid, "parts/intro.typ", b"= Intro")
    c.post(f"/api/projects/{pid}/folders", json={"path": "figures"})
    exported = c.get(f"/api/projects/{pid}/export-zip").content
    out = _import(c, exported, ["main.typ"], "Round copy.zip").json()
    p = c.get(f"/api/projects/{out['project_id']}").json()
    assert p["main_path"] == "main.typ" and "figures" in p["folders"]
    assert {e["path"] for e in p["entries"]} == {"main.typ", "parts/intro.typ"}
    assert c.get(f"/api/docs/{out['id']}").json()["content"] == '#include "parts/intro.typ"'
