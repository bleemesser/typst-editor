"""Migration v48: document titles become file names in one namespace with project files, and a main document."""
import sqlite3
import threading

import pytest
from conftest import register_user

from backend import db

TRIGGERS = ("trg_files_vs_docs_ins", "trg_files_vs_docs_upd", "trg_docs_vs_files_ins", "trg_docs_vs_files_upd")


def _pre_v48(con):
    for t in TRIGGERS:
        con.execute(f"DROP TRIGGER IF EXISTS {t}")
    con.execute("DROP INDEX IF EXISTS idx_docs_project_path")
    con.execute("UPDATE projects SET main_doc=''")


def _project(con, title="Book"):
    pid = db.new_id("p_")
    con.execute("INSERT INTO projects(id,owner,title,created_at) VALUES (?,?,?,?)", (pid, "alice", title, db.now_iso()))
    return pid


def _doc(con, pid, title, folder="", created="2024-01-01", trashed=0):
    did = db.new_id("d_")
    con.execute("INSERT INTO docs(id,owner,title,content,folder,project_id,trashed,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (did, "alice", title, "x", folder, pid, trashed, created, created))
    return did


def _file(con, pid, path):
    con.execute("INSERT INTO project_files(project_id,path,size,updated_at) VALUES (?,?,0,?)", (pid, path, db.now_iso()))


def _titles(con, pid):
    return {r["id"]: (r["folder"], r["title"]) for r in con.execute("SELECT id,folder,title FROM docs WHERE project_id=?", (pid,))}


def test_titles_become_unique_file_names(c):
    register_user(c, "alice")
    with db.tx() as con:
        _pre_v48(con)
        pid = _project(con)
        a = _doc(con, pid, "Intro.typ", created="2024-01-01")
        b = _doc(con, pid, "intro", created="2024-01-02")
        clash = _doc(con, pid, "part", folder="ch", created="2024-01-03")
        odd = _doc(con, pid, "a/b: c", created="2024-01-04")
        empty = _doc(con, pid, ".typ", created="2024-01-05")
        gone = _doc(con, pid, "Old.TYP", trashed=1)
        _file(con, pid, "ch/part.typ")
        db._migrate_v48(con)
        got = _titles(con, pid)
    assert got[a] == ("", "Intro")
    assert got[b] == ("", "intro (2)")
    assert got[clash] == ("ch", "part (2)")
    assert got[odd] == ("", "a_b_ c")
    assert got[empty] == ("", "Untitled")
    assert got[gone] == ("", "Old")


def test_main_document_choice_and_idempotence(c):
    register_user(c, "alice")
    with db.tx() as con:
        _pre_v48(con)
        p1 = _project(con, "Thesis")
        _doc(con, p1, "Notes", created="2024-01-01")
        m1 = _doc(con, p1, "main", created="2024-01-02")
        p2 = _project(con, "Thesis 2")
        _doc(con, p2, "Other", created="2024-01-01")
        m2 = _doc(con, p2, "thesis 2", created="2024-01-03")
        p3 = _project(con, "Loose")
        m3 = _doc(con, p3, "Older", created="2024-01-01")
        _doc(con, p3, "Newer", created="2024-01-02")
        p4 = _project(con, "Nested")
        m4 = _doc(con, p4, "Deep", folder="ch", created="2024-01-02")
        p5 = _project(con, "Empty")
        db._migrate_v48(con)
        first = {p: con.execute("SELECT main_doc FROM projects WHERE id=?", (p,)).fetchone()[0] for p in (p1, p2, p3, p4, p5)}
        before = _titles(con, p1)
        db._migrate_v48(con)
        assert _titles(con, p1) == before
    assert first == {p1: m1, p2: m2, p3: m3, p4: m4, p5: ""}


def test_triggers_keep_documents_and_files_apart(c):
    register_user(c, "alice")
    with db.tx() as con:
        pid = _project(con)
        _doc(con, pid, "Intro")
        with pytest.raises(sqlite3.IntegrityError):
            _file(con, pid, "intro.typ")
        _file(con, pid, "ch/part.typ")
        with pytest.raises(sqlite3.IntegrityError):
            _doc(con, pid, "PART", folder="ch")
        gone = _doc(con, pid, "part", folder="ch", trashed=1)
        with pytest.raises(sqlite3.IntegrityError):
            con.execute("UPDATE docs SET trashed=0 WHERE id=?", (gone,))


def test_a_file_named_like_a_document_folder_moves_the_folder(c):
    register_user(c, "alice")
    with db.tx() as con:
        _pre_v48(con)
        pid = _project(con)
        a = _doc(con, pid, "intro", folder="notes", created="2024-01-01")
        b = _doc(con, pid, "outro", folder="notes", created="2024-01-02")
        deep = _doc(con, pid, "x", folder="data/sub", created="2024-01-03")
        _file(con, pid, "notes")
        _file(con, pid, "data")
        _file(con, pid, "notes (2)")
        done = threading.Event()
        threading.Thread(target=lambda: (db._migrate_v48(con), done.set()), daemon=True).start()
        assert done.wait(5), "migration never ended"
        got = _titles(con, pid)
    assert got[a] == ("notes (3)", "intro")
    assert got[b] == ("notes (3)", "outro")
    assert got[deep] == ("data (2)/sub", "x")
