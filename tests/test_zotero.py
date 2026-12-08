"""Tests for Zotero Web API v3 integration: auth, libraries, project .bib sync, lifecycle, and cite import."""
from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest
from conftest import files_in, login, make_doc, project_of, put_file, register_user
from fastapi import HTTPException

from backend import db
from backend.services import project_files, zotero_bib, zotero_client
from backend.services import zotero as zotero_svc


@dataclass
class _MockZotero:
    """In-memory mock of Zotero Web API v3 endpoints."""

    keys: dict[str, dict[str, Any]] = field(default_factory=lambda: {
        "alice-key": {
            "userID": 1001,
            "username": "alice_zot",
            "access": {"user": {"library": True}, "groups": {"all": {"library": True}, "777": {"library": True, "write": True}}},
        },
        "bob-key": {
            "userID": 2002,
            "username": "bob_zot",
            "access": {"user": {"library": True}, "groups": {"all": {"library": True}}},
        },
        "noread-key": {
            "userID": 3003,
            "username": "noread",
            "access": {"user": {"library": False}, "groups": {}},
        },
    })
    groups: dict[str, list[dict[str, Any]]] = field(default_factory=lambda: {
        "1001": [{"id": 500, "data": {"name": "Lab Group", "type": "Private"}, "meta": {"numItems": 2}}],
        "2002": [{"id": 500, "data": {"name": "Lab Group", "type": "Private"}, "meta": {"numItems": 2}}],
    })
    collections: dict[str, list[dict[str, Any]]] = field(default_factory=lambda: {
        "user:1001": [
            {"key": "COLROOT1", "data": {"name": "Thesis", "parentCollection": False}, "meta": {"numItems": 2}},
            {"key": "COLSUB01", "data": {"name": "Chapter 1", "parentCollection": "COLROOT1"}, "meta": {"numItems": 1}},
        ],
        "group:500": [
            {"key": "GRPCOL01", "data": {"name": "Shared Papers", "parentCollection": False}, "meta": {"numItems": 1}},
        ],
    })
    bib_pages: dict[str, list[str]] = field(default_factory=lambda: {
        "user:1001:": [
            "@article{knuth1984,\n  title = {Literate Programming},\n  author = {Knuth, Donald E.},\n  year = {1984}\n}\n",
        ],
        "user:1001:COLROOT1": [
            "@book{lamport1994,\n  title = {LaTeX},\n  author = {Lamport, Leslie},\n  year = {1994}\n}\n",
            "@article{turing1936,\n  title = {On Computable Numbers},\n  author = {Turing, Alan},\n  year = {1936}\n}\n",
        ],
        "group:500:GRPCOL01": [
            "@inproceedings{vaswani2017,\n  title = {Attention Is All You Need},\n  author = {Vaswani, Ashish},\n  year = {2017}\n}\n",
        ],
    })
    versions: dict[str, int] = field(default_factory=lambda: {
        "user:1001:": 10,
        "user:1001:COLROOT1": 12,
        "group:500:GRPCOL01": 42,
    })
    search_rows: dict[str, list[dict[str, Any]]] = field(default_factory=lambda: {
        "user:1001": [
            {
                "key": "ITEM0001",
                "data": {"itemType": "journalArticle", "title": "Literate Programming", "date": "1984-05"},
                "meta": {"creatorSummary": "Knuth", "parsedDate": "1984-05"},
                "biblatex": "@article{knuth1984,\n  title = {Literate Programming},\n  author = {Knuth, Donald E.},\n  year = {1984}\n}",
            },
            {
                "key": "ATT00001",
                "data": {"itemType": "attachment", "title": "PDF attachment"},
                "meta": {},
            },
        ],
        "group:500": [
            {
                "key": "ITEM0002",
                "data": {"itemType": "conferencePaper", "title": "Attention Is All You Need", "date": "2017"},
                "meta": {"creatorSummary": "Vaswani et al.", "parsedDate": "2017"},
                "biblatex": "@inproceedings{vaswani2017,\n  title = {Attention Is All You Need},\n  author = {Vaswani, Ashish},\n  year = {2017}\n}",
            },
        ],
    })
    item_bib: dict[str, str] = field(default_factory=lambda: {
        "user:1001:ITEM0001": "@article{knuth1984,\n  title = {Literate Programming},\n  author = {Knuth, Donald E.},\n  year = {1984}\n}",
        "group:500:ITEM0002": "@inproceedings{vaswani2017,\n  title = {Attention Is All You Need},\n  author = {Vaswani, Ashish},\n  year = {2017}\n}",
    })
    seen_since_headers: list[str] = field(default_factory=list)
    # group 777: a writable library whose BibLaTeX is rendered from its item data (two-way sync)
    live: dict[str, dict[str, Any]] = field(default_factory=lambda: {
        "LIVE0001": {"version": 3, "data": {"itemType": "journalArticle", "citationKey": "knuth1984", "title": "Literate Programming",
                                            "creators": [{"creatorType": "author", "lastName": "Knuth", "firstName": "Donald"}],
                                            "date": "1984", "collections": [], "deleted": 0}},
        "LIVE0002": {"version": 3, "data": {"itemType": "book", "citationKey": "lamport1994", "title": "LaTeX",
                                            "creators": [{"creatorType": "author", "lastName": "Lamport", "firstName": "Leslie"}],
                                            "date": "1994", "collections": [], "deleted": 0}},
    })
    live_version: int = 3

    def render(self, data: dict[str, Any]) -> str:
        kind = {"journalArticle": "article", "book": "book"}.get(data["itemType"], "misc")
        ck = data.get("citationKey") or (
            f"{(data.get('creators') or [{}])[0].get('lastName', 'anon').lower()}_{data['title'].split()[0].lower()}_{data.get('date', '')}"
        )
        lines = [f"  title = {{{data['title']}}}"]
        if data.get("creators"):
            lines.append("  author = {" + " and ".join("{" + x["name"] + "}" if "name" in x else f"{x['lastName']}, {x['firstName']}" for x in data["creators"]) + "}")
        if data.get("publicationTitle"):
            lines.append(f"  journaltitle = {{{data['publicationTitle']}}}")
        if data.get("DOI"):
            lines.append(f"  doi = {{{data['DOI']}}}")
        if data.get("pages"):
            lines.append(f"  pages = {{{data['pages']}}}")
        if data.get("date"):
            lines.append(f"  date = {{{data['date']}}}")
        return f"@{kind}{{{ck},\n" + ",\n".join(lines) + "\n}"

    def live_handler(self, req: httpx.Request, parts: list[str], params: dict[str, str]) -> httpx.Response:
        col = parts[3] if len(parts) == 6 and parts[2] == "collections" and parts[4:] == ["items", "top"] else ""
        if req.method == "GET" and (parts[2:] == ["items", "top"] or col):
            since = req.headers.get("If-Modified-Since-Version", "")
            if since and int(since) >= self.live_version:
                return httpx.Response(304)
            rows = [{"key": k, "version": v["version"], "data": v["data"], "biblatex": self.render(v["data"])} for k, v in self.live.items()
                    if not v["data"]["deleted"] and (not col or col in v["data"].get("collections", []))]
            return httpx.Response(200, json=rows, headers={"Last-Modified-Version": str(self.live_version), "Total-Results": str(len(rows))})
        if req.method == "GET" and parts[2:] == ["items"]:
            rows = [{"key": k, "version": self.live[k]["version"], "data": self.live[k]["data"]} for k in params["itemKey"].split(",")]
            return httpx.Response(200, json=rows)
        if req.method == "PATCH" and parts[2] == "items":
            item = self.live[parts[3]]
            if int(req.headers["If-Unmodified-Since-Version"]) != item["version"]:
                return httpx.Response(412)
            self.live_version += 1
            item["data"].update(json.loads(req.content))
            item["version"] = self.live_version
            return httpx.Response(204, headers={"Last-Modified-Version": str(self.live_version)})
        if req.method == "POST" and parts[2:] == ["items"]:
            self.live_version += 1
            done = {}
            for i, data in enumerate(json.loads(req.content)):
                key = f"LIVE{len(self.live) + 1:04d}"
                self.live[key] = {"version": self.live_version, "data": {"deleted": 0, **data}}
                done[str(i)] = {"key": key, "version": self.live_version}
            return httpx.Response(200, json={"successful": done, "failed": {}})
        return httpx.Response(404)

    def build_transport(self) -> httpx.MockTransport:
        def handler(req: httpx.Request) -> httpx.Response:
            api_key = req.headers.get("Zotero-API-Key", "")
            key_info = self.keys.get(api_key)
            if not key_info:
                return httpx.Response(401, text="Invalid key")

            path = req.url.path
            params = dict(req.url.params)

            if path == "/keys/current":
                return httpx.Response(200, json=key_info)

            parts = [p for p in path.split("/") if p]
            if parts[:2] == ["groups", "777"]:
                return self.live_handler(req, parts, params)
            if path == "/items/new":
                common = {"title": "", "creators": [], "date": "", "DOI": "", "pages": "", "citationKey": "", "collections": [], "tags": [], "relations": {}}
                return httpx.Response(200, json={"itemType": params["itemType"], **common,
                                                 **({"publicationTitle": ""} if params["itemType"] == "journalArticle" else {})})
            if len(parts) == 3 and parts[0] == "users" and parts[2] == "groups":
                rows = self.groups.get(parts[1], [])
                return httpx.Response(200, json=rows, headers={"Total-Results": str(len(rows))})

            if len(parts) == 3 and parts[0] in ("users", "groups") and parts[2] == "collections":
                lt = "user" if parts[0] == "users" else "group"
                rows = self.collections.get(f"{lt}:{parts[1]}", [])
                return httpx.Response(200, json=rows, headers={"Total-Results": str(len(rows))})

            # Single item BibLaTeX: /{users|groups}/{id}/items/{item_key}
            if len(parts) == 4 and parts[0] in ("users", "groups") and parts[2] == "items" and parts[3] != "top":
                lt = "user" if parts[0] == "users" else "group"
                bib = self.item_bib.get(f"{lt}:{parts[1]}:{parts[3]}")
                if bib is None:
                    return httpx.Response(404, text="Not found")
                return httpx.Response(200, text=bib)

            # Items export or search
            if parts and parts[-2:] == ["items", "top"]:
                lt = "user" if parts[0] == "users" else "group"
                lid = parts[1]
                col = parts[3] if len(parts) == 6 and parts[2] == "collections" else ""
                if params.get("format") == "json" and "q" in params:
                    q = params.get("q", "").lower()
                    rows = [
                        r for r in self.search_rows.get(f"{lt}:{lid}", [])
                        if not q or q in str(r.get("data", {}).get("title", "")).lower()
                        or q in str(r.get("meta", {}).get("creatorSummary", "")).lower()
                    ]
                    return httpx.Response(200, json=rows)

                key = f"{lt}:{lid}:{col}"
                if key not in self.bib_pages:
                    return httpx.Response(404, text="Not found")
                ver = self.versions.get(key, 1)
                since = req.headers.get("If-Modified-Since-Version", "")
                if since:
                    self.seen_since_headers.append(since)
                    if int(since) >= ver:
                        return httpx.Response(304, headers={"Last-Modified-Version": str(ver)})
                pages = self.bib_pages[key]
                start = int(params.get("start", "0"))
                chunk = pages[start] if start < len(pages) else ""
                rows = [{"key": f"I{abs(hash(chunk)) % 10**7:07d}", "version": ver, "data": {"itemType": "journalArticle"}, "biblatex": chunk}] if chunk else []
                return httpx.Response(
                    200,
                    json=rows,
                    headers={"Last-Modified-Version": str(ver), "Total-Results": str(len(pages))},
                )

            return httpx.Response(404, text=f"Unhandled path {path}")

        return httpx.MockTransport(handler)


def _links(c, pid) -> list[dict[str, Any]]:
    return [{"path": f["path"], **f["zotero"]} for f in files_in(c.get(f"/api/projects/{pid}").json()) if "zotero" in f]


def _force(c, pid, path):
    ver = c.get(f"/api/projects/{pid}/files/{path}").headers["X-File-Version"]
    return c.post(f"/api/projects/{pid}/zotero/sync", json={"path": path, "force": True, "version": ver})


@pytest.fixture()
def mock_zotero(monkeypatch) -> _MockZotero:
    mz = _MockZotero()
    transport = mz.build_transport()

    def _fake_client(api_key: str) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            base_url=zotero_client.API_BASE,
            headers={
                "Zotero-API-Version": "3",
                "Zotero-API-Key": api_key,
                "User-Agent": "typst-editor",
            },
            transport=transport,
        )

    monkeypatch.setattr(zotero_client, "_http_client", _fake_client)
    return mz


def test_connect_encrypts_key_and_disconnect_keeps_files(c, mock_zotero):
    register_user(c, "alice")
    assert c.get("/api/zotero/status").json()["connected"] is False

    assert c.post("/api/zotero/connect", json={"api_key": "bad-key"}).status_code == 401
    assert c.post("/api/zotero/connect", json={"api_key": "noread-key"}).status_code == 403

    r = c.post("/api/zotero/connect", json={"api_key": "alice-key"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["connected"] is True
    assert body["zotero_user_id"] == "1001"
    assert body["zotero_username"] == "alice_zot"
    assert "api_key" not in body

    # Secret is encrypted in SQLite, never stored in plaintext.
    con = db.connect()
    try:
        row = con.execute("SELECT api_key_enc FROM zotero_accounts WHERE username='alice'").fetchone()
    finally:
        con.close()
    assert row is not None
    assert "alice-key" not in row["api_key_enc"]

    st = c.get("/api/zotero/status").json()
    assert st["connected"] is True
    assert "alice-key" not in str(st)

    did = make_doc(c, "Paper", "= Intro")
    pid = project_of(c, did)
    lr = c.post(f"/api/projects/{pid}/zotero/link", json={
        "path": "refs.bib",
        "library_type": "user",
        "library_id": "1001",
    })
    assert lr.status_code == 200, lr.text

    assert c.delete("/api/zotero/disconnect").status_code == 200
    assert c.get("/api/zotero/status").json()["connected"] is False
    # Project .bib file remains intact after disconnecting Zotero.
    assert c.get(f"/api/projects/{pid}/files/refs.bib").status_code == 200


def test_libraries_and_collections(c, mock_zotero):
    register_user(c, "alice")
    assert c.get("/api/zotero/libraries").status_code == 400
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200

    libs = c.get("/api/zotero/libraries").json()["libraries"]
    assert [(x["type"], x["id"], x["name"]) for x in libs] == [
        ("user", "1001", "alice_zot"),
        ("group", "500", "Lab Group"),
    ]

    cols = c.get("/api/zotero/libraries/user/1001/collections").json()["collections"]
    assert cols[0] == {"key": "COLROOT1", "name": "Thesis", "parent_key": "", "num_items": 2}
    assert cols[1]["parent_key"] == "COLROOT1"

    # Cannot browse another user's personal library ID.
    assert c.get("/api/zotero/libraries/user/2002/collections").status_code == 403


def test_link_sync_304_conflict_and_pagination(c, mock_zotero):
    register_user(c, "alice")
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200
    did = make_doc(c, "Thesis", "= Intro")
    pid = project_of(c, did)

    # Non-.bib target rejected.
    bad = c.post(f"/api/projects/{pid}/zotero/link", json={
        "path": "refs.typ", "library_type": "user", "library_id": "1001",
    })
    assert bad.status_code == 400

    # Paginated collection import (2 pages -> 2 entries).
    res = c.post(f"/api/projects/{pid}/zotero/link", json={
        "path": "bib/thesis.bib",
        "library_type": "user",
        "library_id": "1001",
        "library_name": "My Library",
        "collection_key": "COLROOT1",
        "collection_name": "Thesis",
    })
    assert res.status_code == 200, res.text
    info = res.json()
    assert info["path"] == "bib/thesis.bib"
    assert info["item_count"] == 2
    assert info["last_version"] == 12

    content = c.get(f"/api/projects/{pid}/files/bib/thesis.bib").text
    assert "% Synced from Zotero (My Library / Thesis)" in content
    assert "@book{lamport1994" in content
    assert "@article{turing1936" in content

    # Project payload includes zotero metadata on the file entry.
    proj = c.get(f"/api/projects/{pid}").json()
    bib_meta = next(f for f in files_in(proj) if f["path"] == "bib/thesis.bib")
    assert bib_meta["zotero"]["collection_name"] == "Thesis"
    assert bib_meta["zotero"]["linked_by"] == "alice"
    assert "library_id" not in bib_meta["zotero"]  # members only see labels, not Zotero ids
    assert bib_meta["zotero"]["auto_sync"] == 1 and bib_meta["zotero"]["direction"] == "pull"

    # Re-linking without overwrite returns 409.
    dup = c.post(f"/api/projects/{pid}/zotero/link", json={
        "path": "bib/thesis.bib", "library_type": "user", "library_id": "1001", "collection_key": "COLROOT1",
    })
    assert dup.status_code == 409

    # Immediate sync sends If-Modified-Since-Version and gets 304 unchanged.
    s1 = c.post(f"/api/projects/{pid}/zotero/sync", json={"path": "bib/thesis.bib"})
    assert s1.status_code == 200, s1.text
    assert s1.json()["unchanged"] is True
    assert "12" in mock_zotero.seen_since_headers

    # Upstream update is pulled cleanly.
    mock_zotero.versions["user:1001:COLROOT1"] = 15
    mock_zotero.bib_pages["user:1001:COLROOT1"] = [
        "@book{lamport1994,\n  title = {LaTeX 2e},\n  year = {1994}\n}\n",
    ]
    s2 = c.post(f"/api/projects/{pid}/zotero/sync", json={"path": "bib/thesis.bib"})
    assert s2.status_code == 200, s2.text
    assert s2.json()["unchanged"] is False
    assert s2.json()["item_count"] == 1
    assert "LaTeX 2e" in c.get(f"/api/projects/{pid}/files/bib/thesis.bib").text

    # Local edit triggers 409 local_changes guard unless force=True.
    assert put_file(c, pid, "bib/thesis.bib", b"@misc{local, title={Edited}}\n", force=True).status_code == 200
    s3 = c.post(f"/api/projects/{pid}/zotero/sync", json={"path": "bib/thesis.bib", "force": False})
    assert s3.status_code == 409
    assert s3.json()["detail"]["code"] == "local_changes"
    assert _links(c, pid)[0]["last_error"] == "local_changes"  # the sidebar shows the paused sync

    # force=True without a version is rejected; passing the seen version succeeds.
    assert c.post(f"/api/projects/{pid}/zotero/sync", json={"path": "bib/thesis.bib", "force": True}).status_code == 409
    s4 = _force(c, pid, "bib/thesis.bib")
    assert s4.status_code == 200, s4.text
    assert "LaTeX 2e" in c.get(f"/api/projects/{pid}/files/bib/thesis.bib").text
    assert _links(c, pid)[0]["last_error"] == ""

    # Unlink removes metadata but leaves the .bib file.
    assert c.delete(f"/api/projects/{pid}/zotero/link", params={"path": "bib/thesis.bib"}).status_code == 200
    assert _links(c, pid) == []
    assert c.get(f"/api/projects/{pid}/files/bib/thesis.bib").status_code == 200


def test_sync_never_overwrites_a_save_during_the_export(c, mock_zotero, monkeypatch):
    register_user(c, "alice")
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200
    pid = project_of(c, make_doc(c, "Race", "= Intro"))
    assert c.post(f"/api/projects/{pid}/zotero/link", json={
        "path": "refs.bib", "library_type": "user", "library_id": "1001", "collection_key": "COLROOT1",
    }).status_code == 200
    mock_zotero.versions["user:1001:COLROOT1"] = 15
    export = zotero_client.export_biblatex

    async def save_meanwhile(*args, **kwargs):
        result = await export(*args, **kwargs)
        project_files.write(pid, "refs.bib", b"@misc{mine, title={Typed meanwhile}}\n", "alice", force=True)
        return result

    monkeypatch.setattr(zotero_client, "export_biblatex", save_meanwhile)
    assert c.post(f"/api/projects/{pid}/zotero/sync", json={"path": "refs.bib"}).status_code == 409
    assert "Typed meanwhile" in c.get(f"/api/projects/{pid}/files/refs.bib").text


def test_collaborator_permissions_and_group_sync(c, mock_zotero):
    register_user(c, "alice")
    did = make_doc(c, "Shared Paper", "= Intro")
    pid = project_of(c, did)
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200

    # Alice links both her personal library and a shared group collection.
    assert c.post(f"/api/projects/{pid}/zotero/link", json={
        "path": "personal.bib", "library_type": "user", "library_id": "1001",
    }).status_code == 200
    assert c.post(f"/api/projects/{pid}/zotero/link", json={
        "path": "group.bib", "library_type": "group", "library_id": "500", "collection_key": "GRPCOL01",
    }).status_code == 200

    register_user(c, "bob")
    register_user(c, "carol")
    login(c, "alice")
    assert c.post(f"/api/projects/{pid}/members", json={"username": "bob", "role": "editor"}).status_code == 200
    assert c.post(f"/api/projects/{pid}/members", json={"username": "carol", "role": "reviewer"}).status_code == 200

    # Reviewer cannot sync, link, unlink, or cite.
    login(c, "carol")
    assert c.post(f"/api/projects/{pid}/zotero/sync", json={"path": "group.bib"}).status_code == 403
    assert c.delete(f"/api/projects/{pid}/zotero/link", params={"path": "group.bib"}).status_code == 403
    assert c.post(f"/api/projects/{pid}/zotero/cite", json={
        "library_type": "group", "library_id": "500", "item_key": "ITEM0002", "bib_path": "group.bib",
    }).status_code == 403

    # Editor Bob connects his own Zotero account: CAN sync group library, CANNOT sync Alice's personal library.
    login(c, "bob")
    assert c.post("/api/zotero/connect", json={"api_key": "bob-key"}).status_code == 200
    assert c.post(f"/api/projects/{pid}/zotero/sync", json={"path": "personal.bib"}).status_code == 200  # syncs with Alice's key
    del mock_zotero.keys["bob-key"]
    assert c.post(f"/api/projects/{pid}/zotero/sync", json={"path": "personal.bib"}).status_code == 200  # Bob's own key plays no part
    mock_zotero.keys["bob-key"] = {"userID": 2002, "username": "bob_zot", "access": {"user": {"library": True}}}

    mock_zotero.versions["group:500:GRPCOL01"] = 43
    gs = c.post(f"/api/projects/{pid}/zotero/sync", json={"path": "group.bib"})
    assert gs.status_code == 200, gs.text
    assert gs.json()["unchanged"] is False


def test_file_folder_and_user_rename_lifecycle(c, mock_zotero):
    register_user(c, "alice")
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200
    did = make_doc(c, "Lifecycle", "= Intro")
    pid = project_of(c, did)

    r = c.post(f"/api/projects/{pid}/zotero/link", json={
        "path": "lit/refs.bib", "library_type": "user", "library_id": "1001",
    })
    assert r.status_code == 200
    ver = r.json()["version"]

    # File rename carries zotero_links along.
    mv = c.post(f"/api/projects/{pid}/files-move", json={
        "path": "lit/refs.bib", "target": "lit/main.bib", "version": ver, "fix_refs": True,
    })
    assert mv.status_code == 200, mv.text
    links = _links(c, pid)
    assert [x["path"] for x in links] == ["lit/main.bib"]

    # Folder rename carries zotero_links along.
    fmv = c.post(f"/api/projects/{pid}/folders/rename", json={"path": "lit", "target": "sources", "fix_refs": True})
    assert fmv.status_code == 200, fmv.text
    links = _links(c, pid)
    assert [x["path"] for x in links] == ["sources/main.bib"]

    # User rename preserves zotero_accounts and zotero_links.
    rn = c.post("/api/me/name", json={"name": "alice2", "password": "pass1234"})
    assert rn.status_code == 200, rn.text
    assert c.get("/api/zotero/status").json()["connected"] is True
    links = _links(c, pid)
    assert links[0]["linked_by"] == "alice2"

    # Deleting the .bib file removes its zotero_links row.
    cur_ver = c.get(f"/api/projects/{pid}/files/sources/main.bib").headers["X-File-Version"]
    assert c.delete(f"/api/projects/{pid}/files/sources/main.bib", params={"version": cur_ver}).status_code == 200
    assert _links(c, pid) == []


def test_search_and_cite_deduplication(c, mock_zotero):
    register_user(c, "alice")
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200
    did = make_doc(c, "Draft", "= Intro")
    pid = project_of(c, did)

    # Search across all libraries merges personal + group and excludes attachments.
    sr = c.get("/api/zotero/search", params={"q": "a", "library_type": "all"})
    assert sr.status_code == 200, sr.text
    items = sr.json()["items"]
    keys = {i["item_key"] for i in items}
    assert keys == {"ITEM0001", "ITEM0002"}
    assert "ATT00001" not in keys

    # First cite creates references.bib and adds entry.
    c1 = c.post(f"/api/projects/{pid}/zotero/cite", json={
        "library_type": "user", "library_id": "1001", "item_key": "ITEM0001", "bib_path": "references.bib",
    })
    assert c1.status_code == 200, c1.text
    assert c1.json()["key"] == "knuth1984"
    assert c1.json()["added"] is True

    # Citing the same item again deduplicates without duplicating the entry.
    c2 = c.post(f"/api/projects/{pid}/zotero/cite", json={
        "library_type": "user", "library_id": "1001", "item_key": "ITEM0001", "bib_path": "references.bib",
    })
    assert c2.status_code == 200, c2.text
    assert c2.json()["key"] == "knuth1984"
    assert c2.json()["added"] is False

    # Citing a second item from a group library appends cleanly.
    c3 = c.post(f"/api/projects/{pid}/zotero/cite", json={
        "library_type": "group", "library_id": "500", "item_key": "ITEM0002", "bib_path": "references.bib",
    })
    assert c3.status_code == 200, c3.text
    assert c3.json()["key"] == "vaswani2017"
    assert c3.json()["added"] is True

    bib_text = c.get(f"/api/projects/{pid}/files/references.bib").text
    assert bib_text.count("@article{knuth1984") == 1
    assert bib_text.count("@inproceedings{vaswani2017") == 1


def test_item_biblatex_for_global_modules(c, mock_zotero):
    register_user(c, "alice")
    assert c.get("/api/zotero/items/user/1001/ITEM0001").status_code == 400
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200

    r = c.get("/api/zotero/items/user/1001/ITEM0001")
    assert r.status_code == 200, r.text
    assert r.json()["key"] == "knuth1984"
    assert r.json()["biblatex"].startswith("@article{knuth1984")
    assert c.get("/api/zotero/items/group/500/ITEM0002").json()["key"] == "vaswani2017"
    assert c.get("/api/zotero/items/user/9999/ITEM0001").status_code == 403


def test_large_bib_file_limit_exceeds_default_text_cap(c):
    register_user(c, "alice")
    did = make_doc(c, "BigBib", "= Intro")
    pid = project_of(c, did)

    payload_300kb = b"@misc{k, title={" + (b"a" * 300_000) + b"}}\n"
    assert put_file(c, pid, "large.bib", payload_300kb).status_code == 200
    assert put_file(c, pid, "large.typ", b"a" * 300_000).status_code == 413


def test_bib_parser_reads_what_zotero_and_people_write():
    text = """% comment
@string{jan = {January}}
@article{knuth1984,
  title = {{The} Art of {\\TeX} \\& M{\\"u}ller},
  author = {Knuth, Donald E. and {Lab Group} and Ada Lovelace},
  journaltitle = "Comp. J." # { 2},
  year = 1984,
}
@book(lamport1994, title={LaTeX})"""
    entries = zotero_bib.parse(text)
    assert [(e["type"], e["key"]) for e in entries] == [("article", "knuth1984"), ("book", "lamport1994")]
    plain = zotero_bib.plain(entries[0])
    assert plain["title"] == "The Art of TeX & Müller"
    assert plain["journaltitle"] == "Comp. J. 2" and plain["year"] == "1984"
    assert zotero_bib.names(entries[0]["fields"]["author"], "author") == [
        {"creatorType": "author", "lastName": "Knuth", "firstName": "Donald E."},
        {"creatorType": "author", "name": "Lab Group"},
        {"creatorType": "author", "lastName": "Lovelace", "firstName": "Ada"},
    ]
    reformatted = zotero_bib.parse("@article{knuth1984, year={1984}, journaltitle={Comp. J. 2}, author={Knuth, Donald E. and {Lab Group} and Ada Lovelace},"
                                   " title={The Art of {\\TeX} \\& Müller}}")
    assert zotero_bib.plain(reformatted[0]) == zotero_bib.plain(entries[0])  # same meaning, other spelling
    fields, unknown = zotero_bib.to_zotero(entries[0], {"title": "", "date": "", "publicationTitle": ""})
    assert fields == {"title": "The Art of TeX & Müller", "date": "1984", "publicationTitle": "Comp. J. 2"} and unknown == []


def _set_file(c, pid, path, fn):
    r = c.get(f"/api/projects/{pid}/files/{path}")
    assert put_file(c, pid, path, fn(r.text).encode(), version=r.headers["X-File-Version"]).status_code == 200


def test_background_sync_pulls_pauses_on_local_edits_and_shows_key_errors(c, mock_zotero):
    register_user(c, "alice")
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200
    pid = project_of(c, make_doc(c, "Auto", "= Intro"))
    assert c.post(f"/api/projects/{pid}/zotero/link", json={
        "path": "refs.bib", "library_type": "user", "library_id": "1001", "collection_key": "COLROOT1",
    }).status_code == 200
    run = lambda: asyncio.run(zotero_svc._sync(pid, "refs.bib", "alice", background=True))  # noqa: E731

    mock_zotero.versions["user:1001:COLROOT1"] = 20
    mock_zotero.bib_pages["user:1001:COLROOT1"] = ["@book{lamport1994,\n  title = {LaTeX 3},\n  year = {1994}\n}\n"]
    assert run()["unchanged"] is False
    assert "LaTeX 3" in c.get(f"/api/projects/{pid}/files/refs.bib").text

    _set_file(c, pid, "refs.bib", lambda t: t.replace("LaTeX 3", "Mine"))
    mock_zotero.versions["user:1001:COLROOT1"] = 21
    with pytest.raises(HTTPException):
        run()
    assert "Mine" in c.get(f"/api/projects/{pid}/files/refs.bib").text  # a pull-only link never overwrites edits on its own
    assert _links(c, pid)[0]["last_error"] == zotero_svc.LOCAL_CHANGES

    del mock_zotero.keys["alice-key"]  # key revoked on zotero.org
    assert _force(c, pid, "refs.bib").status_code == 401
    assert "invalid" in c.get("/api/zotero/status").json()["key_error"]
    assert "invalid" in _links(c, pid)[0]["last_error"]


def test_link_settings_belong_to_the_linker_and_two_way_needs_write_access(c, mock_zotero):
    register_user(c, "alice")
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200
    pid = project_of(c, make_doc(c, "Settings", "= Intro"))
    for path, lt, lid in (("mine.bib", "user", "1001"), ("live.bib", "group", "777")):
        assert c.post(f"/api/projects/{pid}/zotero/link", json={"path": path, "library_type": lt, "library_id": lid}).status_code == 200
    assert {x["path"]: x["can_push"] for x in _links(c, pid)} == {"mine.bib": False, "live.bib": True}  # the dialog offers both ways only with write access
    assert c.patch(f"/api/projects/{pid}/zotero/link", json={"path": "mine.bib", "direction": "both"}).status_code == 403
    assert c.patch(f"/api/projects/{pid}/zotero/link", json={"path": "live.bib", "direction": "both", "auto_sync": False}).status_code == 200
    assert {x["path"]: (x["direction"], x["auto_sync"]) for x in _links(c, pid)} == {"mine.bib": ("pull", 1), "live.bib": ("both", 0)}

    register_user(c, "bob")
    login(c, "alice")
    assert c.post(f"/api/projects/{pid}/members", json={"username": "bob", "role": "editor"}).status_code == 200
    login(c, "bob")
    assert c.patch(f"/api/projects/{pid}/zotero/link", json={"path": "live.bib", "auto_sync": True}).status_code == 403


def test_two_way_sync_writes_local_edits_to_zotero(c, mock_zotero):
    register_user(c, "alice")
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200
    pid = project_of(c, make_doc(c, "Two way", "= Intro"))
    assert c.post(f"/api/projects/{pid}/zotero/link", json={"path": "live.bib", "library_type": "group", "library_id": "777"}).status_code == 200
    assert c.patch(f"/api/projects/{pid}/zotero/link", json={"path": "live.bib", "direction": "both"}).status_code == 200
    sync = lambda: c.post(f"/api/projects/{pid}/zotero/sync", json={"path": "live.bib"})  # noqa: E731
    text = lambda: c.get(f"/api/projects/{pid}/files/live.bib").text  # noqa: E731

    # A changed title and a new entry go to Zotero; the file then shows Zotero's version.
    _set_file(c, pid, "live.bib", lambda t: t.replace("Literate Programming", "Literate Programming 2") + "\n@book{new2024,\n  title = {Fresh},\n  author = {Doe, Jane},\n  year = {2024}\n}\n")
    r = sync()
    assert r.status_code == 200, r.text
    assert r.json()["pushed"] == 2
    assert mock_zotero.live["LIVE0001"]["data"]["title"] == "Literate Programming 2"
    new = mock_zotero.live["LIVE0003"]["data"]
    assert (new["itemType"], new["citationKey"], new["date"], new["creators"]) == (
        "book", "new2024", "2024", [{"creatorType": "author", "lastName": "Doe", "firstName": "Jane"}])
    assert "@book{new2024" in text() and "Literate Programming 2" in text()
    assert sync().json()["unchanged"] is True  # nothing left to push or pull

    # A field Zotero has no place for stops the push before anything is written.
    version = mock_zotero.live_version
    _set_file(c, pid, "live.bib", lambda t: t.replace("title = {Fresh}", "title = {Fresh}, note = {only here}"))
    blocked = sync()
    assert blocked.status_code == 409 and "note" in blocked.json()["detail"]["message"]
    assert mock_zotero.live_version == version
    _set_file(c, pid, "live.bib", lambda t: t.replace(", note = {only here}", ""))

    # Edited on both sides: no side is overwritten.
    mock_zotero.live["LIVE0002"]["data"]["title"] = "LaTeX (Zotero)"
    mock_zotero.live_version += 1
    mock_zotero.live["LIVE0002"]["version"] = mock_zotero.live_version
    _set_file(c, pid, "live.bib", lambda t: t.replace("title = {LaTeX}", "title = {LaTeX (local)}"))
    conflict = sync()
    assert conflict.status_code == 409 and "@lamport1994 was changed in Zotero too" in conflict.json()["detail"]["message"]
    assert "LaTeX (local)" in text()

    # Zotero's state wins on request; a deleted entry, an unclosed brace or a same-key other work never deletes or overwrites.
    assert _force(c, pid, "live.bib").status_code == 200
    assert "LaTeX (Zotero)" in text()
    version = mock_zotero.live_version
    for edit, why in ((lambda t: t[:t.index("@book{lamport1994")] + t[t.index("\n}\n", t.index("@book{lamport1994")) + 3:], "delete it in Zotero"),
                      (lambda t: t.replace("title = {LaTeX (Zotero)}", "title = {LaTeX (Zotero)"), "unclosed entry"),
                      (lambda t: t + "\n@misc{lamport1994, title = {Another}}\n", "used twice")):
        _set_file(c, pid, "live.bib", edit)
        r = sync()
        assert r.status_code == 409 and why in r.json()["detail"]["message"], r.text
        assert mock_zotero.live_version == version and not mock_zotero.live["LIVE0002"]["data"]["deleted"]
        assert _force(c, pid, "live.bib").status_code == 200

    # journaltitle -> journal is one Zotero field: the new value wins, nothing is cleared.
    mock_zotero.live["LIVE0001"]["data"]["publicationTitle"] = "Old Journal"
    mock_zotero.live_version += 1
    mock_zotero.live["LIVE0001"]["version"] = mock_zotero.live_version
    assert _force(c, pid, "live.bib").status_code == 200
    _set_file(c, pid, "live.bib", lambda t: t.replace("journaltitle = {Old Journal}", "journal = {New Journal}"))
    assert sync().status_code == 200
    assert mock_zotero.live["LIVE0001"]["data"]["publicationTitle"] == "New Journal"


def test_cite_never_appends_to_a_linked_bib(c, mock_zotero):
    register_user(c, "alice")
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200
    pid = project_of(c, make_doc(c, "Cite", "= Intro"))
    assert c.post(f"/api/projects/{pid}/zotero/link", json={
        "path": "refs.bib", "library_type": "user", "library_id": "1001", "collection_key": "COLROOT1",
    }).status_code == 200
    cite = {"library_type": "group", "library_id": "500", "item_key": "ITEM0002", "bib_path": "refs.bib"}
    assert c.post(f"/api/projects/{pid}/zotero/cite", json=cite).status_code == 409
    assert c.post(f"/api/projects/{pid}/zotero/cite", json={**cite, "bib_path": "extra.bib"}).json()["added"] is True


def test_two_way_save_during_a_push_reaches_zotero_with_the_next_sync(c, mock_zotero, monkeypatch):
    register_user(c, "alice")
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200
    pid = project_of(c, make_doc(c, "Race push", "= Intro"))
    assert c.post(f"/api/projects/{pid}/zotero/link", json={"path": "live.bib", "library_type": "group", "library_id": "777"}).status_code == 200
    assert c.patch(f"/api/projects/{pid}/zotero/link", json={"path": "live.bib", "direction": "both"}).status_code == 200
    _set_file(c, pid, "live.bib", lambda t: t.replace("{LaTeX}", "{LaTeX one}"))
    patch = zotero_client.patch_item

    async def save_meanwhile(*args, **kwargs):
        version = await patch(*args, **kwargs)
        text = project_files.read(pid, "live.bib").decode().replace("LaTeX one", "LaTeX two")
        project_files.write(pid, "live.bib", text.encode(), "alice", force=True)
        return version

    monkeypatch.setattr(zotero_client, "patch_item", save_meanwhile)
    assert c.post(f"/api/projects/{pid}/zotero/sync", json={"path": "live.bib"}).status_code == 409  # the newer save is kept
    assert mock_zotero.live["LIVE0002"]["data"]["title"] == "LaTeX one"
    monkeypatch.setattr(zotero_client, "patch_item", patch)
    assert c.post(f"/api/projects/{pid}/zotero/sync", json={"path": "live.bib"}).status_code == 200
    assert mock_zotero.live["LIVE0002"]["data"]["title"] == "LaTeX two"
    assert "LaTeX two" in c.get(f"/api/projects/{pid}/files/live.bib").text


def test_a_library_too_large_for_one_file_is_refused_not_cut(c, mock_zotero, monkeypatch):
    register_user(c, "alice")
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200
    pid = project_of(c, make_doc(c, "Big", "= Intro"))
    monkeypatch.setattr(zotero_client, "MAX_EXPORT_ITEMS", 1)  # the mock collection has 2 items across 2 pages
    r = c.post(f"/api/projects/{pid}/zotero/link", json={
        "path": "big.bib", "library_type": "user", "library_id": "1001", "collection_key": "COLROOT1",
    })
    assert r.status_code == 413 and "collection" in r.json()["detail"]
    assert c.get(f"/api/projects/{pid}/files/big.bib").status_code == 404


def test_proposals_never_edit_a_pull_only_mirror(c, mock_zotero):
    register_user(c, "alice")
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200
    pid = project_of(c, make_doc(c, "Proposals", "= Intro"))
    for path, lt, lid in (("mirror.bib", "user", "1001"), ("live.bib", "group", "777")):
        assert c.post(f"/api/projects/{pid}/zotero/link", json={"path": path, "library_type": lt, "library_id": lid}).status_code == 200
    assert c.patch(f"/api/projects/{pid}/zotero/link", json={"path": "live.bib", "direction": "both"}).status_code == 200

    def propose(path, old, new):
        base = c.get(f"/api/projects/{pid}/files/{path}").text
        return c.post(f"/api/projects/{pid}/proposals", json={"title": "Fix", "files": [{
            "kind": "file", "path": path, "action": "modify", "base": base, "content": base.replace(old, new),
            "changes": [{"old_string": old, "new_string": new}]}]})

    blocked = propose("mirror.bib", "Literate Programming", "Literate Programming!")
    assert blocked.status_code == 409 and "mirrors a Zotero library" in blocked.json()["detail"]
    assert propose("live.bib", "{LaTeX}", "{LaTeX 2}").status_code == 200  # two-way: an accepted change reaches Zotero


def test_a_removed_linker_lends_no_key_and_a_rename_by_proposal_keeps_the_link(c, mock_zotero):
    register_user(c, "alice")
    pid = project_of(c, make_doc(c, "Members", "= Intro"))
    register_user(c, "bob")
    login(c, "alice")
    assert c.post(f"/api/projects/{pid}/members", json={"username": "bob", "role": "editor"}).status_code == 200
    login(c, "bob")
    mock_zotero.bib_pages["user:2002:"] = ["@book{bob2020,\n  title = {Private},\n  year = {2020}\n}\n"]
    assert c.post("/api/zotero/connect", json={"api_key": "bob-key"}).status_code == 200
    assert c.post(f"/api/projects/{pid}/zotero/link", json={"path": "bob.bib", "library_type": "user", "library_id": "2002"}).status_code == 200
    login(c, "alice")
    assert c.delete(f"/api/projects/{pid}/members/bob").status_code == 200
    r = c.post(f"/api/projects/{pid}/zotero/sync", json={"path": "bob.bib"})
    assert r.status_code == 403 and "bob can no longer edit" in r.json()["detail"]

    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200
    assert c.post(f"/api/projects/{pid}/zotero/link", json={"path": "refs.bib", "library_type": "user", "library_id": "1001"}).status_code == 200
    base = c.get(f"/api/projects/{pid}/files/refs.bib").text
    package = c.post(f"/api/projects/{pid}/proposals", json={"title": "Rename", "files": [
        {"kind": "file", "path": "refs.bib", "action": "rename", "target": "sources.bib", "base": base, "content": base}]}).json()
    assert c.post(f"/api/projects/{pid}/proposals/{package['id']}/accept", json={"revision": package["revision"]}).status_code == 200
    assert [x["path"] for x in _links(c, pid) if x["linked_by"] == "alice"] == ["sources.bib"]


def test_slips_and_a_disconnect_mid_push_write_nothing_more(c, mock_zotero, monkeypatch):
    register_user(c, "alice")
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200
    pid = project_of(c, make_doc(c, "Slips", "= Intro"))
    assert c.post(f"/api/projects/{pid}/zotero/link", json={"path": "live.bib", "library_type": "group", "library_id": "777"}).status_code == 200
    assert c.patch(f"/api/projects/{pid}/zotero/link", json={"path": "live.bib", "direction": "both"}).status_code == 200
    sync = lambda: c.post(f"/api/projects/{pid}/zotero/sync", json={"path": "live.bib"})  # noqa: E731

    _set_file(c, pid, "live.bib", lambda t: t.replace("title = {LaTeX}", "title ="))
    r = sync()
    assert r.status_code == 409 and "title =" in r.json()["detail"]["message"]
    assert mock_zotero.live["LIVE0002"]["data"]["title"] == "LaTeX"
    assert _force(c, pid, "live.bib").status_code == 200

    _set_file(c, pid, "live.bib", lambda t: t.replace("{Literate Programming}", "{Literate Programming 2}").replace("{LaTeX}", "{LaTeX 2}"))
    patch = zotero_client.patch_item

    async def disconnect_after_first(*args, **kwargs):
        version = await patch(*args, **kwargs)
        db.connect().execute("DELETE FROM zotero_accounts WHERE username='alice'").connection.commit()
        return version

    monkeypatch.setattr(zotero_client, "patch_item", disconnect_after_first)
    assert sync().status_code == 409
    titles = [mock_zotero.live[k]["data"]["title"] for k in ("LIVE0001", "LIVE0002")]
    assert titles.count("Literate Programming 2") + titles.count("LaTeX 2") == 1  # the second write never left


def test_replacing_a_file_by_import_or_a_rename_proposal_needs_consent(c, mock_zotero):
    register_user(c, "alice")
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200
    pid = project_of(c, make_doc(c, "Consent", "= Intro"))
    assert put_file(c, pid, "refs.bib", b"@misc{mine, title={Mine}}\n").status_code == 200
    body = {"path": "refs.bib", "library_type": "user", "library_id": "1001"}
    first = c.post(f"/api/projects/{pid}/zotero/link", json=body)
    assert first.status_code == 409 and first.json()["detail"]["code"] == "file_exists"
    seen = first.json()["detail"]["version"]
    assert put_file(c, pid, "refs.bib", b"@misc{mine, title={Typed meanwhile}}\n", version=seen).status_code == 200
    assert c.post(f"/api/projects/{pid}/zotero/link", json={**body, "version": seen}).status_code == 409  # asks again
    again = c.post(f"/api/projects/{pid}/zotero/link", json=body).json()["detail"]["version"]
    assert c.post(f"/api/projects/{pid}/zotero/link", json={**body, "version": again}).status_code == 200

    base = c.get(f"/api/projects/{pid}/files/refs.bib").text
    renamed = c.post(f"/api/projects/{pid}/proposals", json={"title": "Sneaky", "files": [
        {"kind": "file", "path": "refs.bib", "action": "rename", "target": "other.bib", "base": base, "content": base + "% edit\n"}]})
    assert renamed.status_code == 409


def test_more_slips_block_and_a_lost_create_answer_keeps_later_edits(c, mock_zotero, monkeypatch):
    register_user(c, "alice")
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200
    pid = project_of(c, make_doc(c, "Slips 2", "= Intro"))
    assert c.post(f"/api/projects/{pid}/zotero/link", json={"path": "live.bib", "library_type": "group", "library_id": "777"}).status_code == 200
    assert c.patch(f"/api/projects/{pid}/zotero/link", json={"path": "live.bib", "direction": "both"}).status_code == 200
    sync = lambda: c.post(f"/api/projects/{pid}/zotero/sync", json={"path": "live.bib"})  # noqa: E731
    for slip in (lambda t: t.replace("title = {LaTeX},", "title = #,"), lambda t: t.replace("{Lamport, Leslie},", "{Lamport, Leslie}"),
                 lambda t: t.replace("date = {1994}", "date = 1994").replace("title = {LaTeX},", "title = {LaTeX}"),
                 lambda t: t.replace("date = {1994}", "date = {1994} #"), lambda t: t.replace("title = {LaTeX}", "title = paper"),
                 lambda t: t.replace("date = {1994}", "date"), lambda t: "@string{jan = {January}}\n" + t.replace("title = {LaTeX}", "title = jan"),
                 lambda t: t.replace("title = {LaTeX}", "title = {Mine}, title = {LaTeX}"), lambda t: t.replace("date = {1994}", "date = {1994}, year = {2001}"),
                 lambda t: t + "\n@manual{guide, title = {A manual}, year = {2024}}\n",
                 lambda t: t.replace("lamport1994", "lamportNew").replace("{Lamport, Leslie}", "{{Lamport, Leslie}}")):
        _set_file(c, pid, "live.bib", slip)
        assert sync().status_code == 409
        assert mock_zotero.live["LIVE0002"]["data"]["title"] == "LaTeX" and mock_zotero.live["LIVE0002"]["data"]["date"] == "1994"
        assert _force(c, pid, "live.bib").status_code == 200

    create = zotero_client.create_items

    async def answer_lost(*args, **kwargs):
        await create(*args, **kwargs)
        raise HTTPException(504, "Zotero timed out - try again")

    monkeypatch.setattr(zotero_client, "create_items", answer_lost)
    _set_file(c, pid, "live.bib", lambda t: t + "\n@book{new2024,\n  title = {Fresh},\n  author = {Doe, Jane},\n  year = {2024}\n}\n")
    assert sync().status_code == 504
    monkeypatch.setattr(zotero_client, "create_items", create)
    _set_file(c, pid, "live.bib", lambda t: t.replace("{Doe, Jane}", "{Roe, Rick}"))
    r = sync()  # which side changed the author is unknown: neither wins silently
    assert r.status_code == 409 and "differs from the Zotero entry" in r.json()["detail"]["message"]
    made = [v["data"] for v in mock_zotero.live.values() if v["data"]["citationKey"] == "new2024"]
    assert len(made) == 1 and made[0]["creators"][0]["lastName"] == "Doe"  # not created twice
    assert "Roe, Rick" in c.get(f"/api/projects/{pid}/files/live.bib").text
    _set_file(c, pid, "live.bib", lambda t: t.replace("{Roe, Rick}", "{Doe, Jane}"))
    assert sync().status_code == 200  # matching again: adopted without a write


def test_creator_edits_reach_zotero_as_people_or_literal_names(c, mock_zotero):
    register_user(c, "alice")
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200
    pid = project_of(c, make_doc(c, "People", "= Intro"))
    assert c.post(f"/api/projects/{pid}/zotero/link", json={"path": "live.bib", "library_type": "group", "library_id": "777"}).status_code == 200
    assert c.patch(f"/api/projects/{pid}/zotero/link", json={"path": "live.bib", "direction": "both"}).status_code == 200
    sync = lambda: c.post(f"/api/projects/{pid}/zotero/sync", json={"path": "live.bib"})  # noqa: E731

    # "and" between line breaks still separates two people.
    _set_file(c, pid, "live.bib", lambda t: t.replace("{Knuth, Donald}", "{Knuth, Donald\nand\nLovelace, Ada}"))
    assert sync().status_code == 200
    assert [x["lastName"] for x in mock_zotero.live["LIVE0001"]["data"]["creators"]] == ["Knuth", "Lovelace"]
    _set_file(c, pid, "live.bib", lambda t: t.replace("{Knuth, Donald and Lovelace, Ada}", "{Knuth, Donald}"))
    assert sync().status_code == 200

    # {{Knuth, Donald}} is an institution-style literal name, not the person Knuth: that is a change.
    _set_file(c, pid, "live.bib", lambda t: t.replace("{Knuth, Donald}", "{{Knuth, Donald}}"))
    assert sync().status_code == 200
    assert mock_zotero.live["LIVE0001"]["data"]["creators"] == [{"creatorType": "author", "name": "Knuth, Donald"}]


@pytest.mark.parametrize(("name", "first", "last"), [
    ("Ludwig van Beethoven", "Ludwig", "van Beethoven"),
    ("Charles de la Vallee Poussin", "Charles", "de la Vallee Poussin"),
    ("van Beethoven", "", "van Beethoven"),
    ("Ada Lovelace", "Ada", "Lovelace"),
    ("Jean Van Damme", "Jean Van", "Damme"),
    ("Plato", "", "Plato"),
])
def test_bib_names_preserve_family_particles(name, first, last):
    assert zotero_bib.names(name, "author") == [{"creatorType": "author", "firstName": first, "lastName": last}]


def test_two_way_sync_preserves_family_particles(c, mock_zotero):
    register_user(c, "alice")
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200
    pid = project_of(c, make_doc(c, "Name particles", "= Intro"))
    assert c.post(f"/api/projects/{pid}/zotero/link", json={"path": "live.bib", "library_type": "group", "library_id": "777"}).status_code == 200
    assert c.patch(f"/api/projects/{pid}/zotero/link", json={"path": "live.bib", "direction": "both"}).status_code == 200
    _set_file(c, pid, "live.bib", lambda t: t.replace("author = {Knuth, Donald}", "author = {Ludwig van Beethoven}")
              + "\n@book{new2024, title={New work}, author={Ludwig van Beethoven}, year={2024}}\n")
    result = c.post(f"/api/projects/{pid}/zotero/sync", json={"path": "live.bib"})
    assert result.status_code == 200, result.text
    assert result.json()["pushed"] == 2
    for key in ("LIVE0001", "LIVE0003"):
        assert mock_zotero.live[key]["data"]["creators"] == [{"creatorType": "author", "firstName": "Ludwig", "lastName": "van Beethoven"}]
    assert c.get(f"/api/projects/{pid}/files/live.bib").text.count("author = {van Beethoven, Ludwig}") == 2
    assert c.post(f"/api/projects/{pid}/zotero/sync", json={"path": "live.bib"}).json()["unchanged"] is True


def test_parser_strict_guards_aliases_comments_and_key_format(c, mock_zotero):
    register_user(c, "alice")
    # Non-ASCII API key returns 400 instead of 500.
    assert c.post("/api/zotero/connect", json={"api_key": "bad\u200bkey"}).status_code == 400
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200
    pid = project_of(c, make_doc(c, "Guards", "= Intro"))
    # Sync header with '@' in library name is ignored as a comment, not parsed as a fake entry.
    assert c.post(f"/api/projects/{pid}/zotero/link", json={
        "path": "live.bib", "library_type": "group", "library_id": "777", "library_name": "lab@uni (2026)",
    }).status_code == 200
    assert c.patch(f"/api/projects/{pid}/zotero/link", json={"path": "live.bib", "direction": "both"}).status_code == 200
    sync = lambda: c.post(f"/api/projects/{pid}/zotero/sync", json={"path": "live.bib"})  # noqa: E731

    # True lossless alias tweak (date -> year with identical value) sends no PATCH; protective braces block instead of being dropped.
    ver = mock_zotero.live_version
    _set_file(c, pid, "live.bib", lambda t: t.replace("date = {1994}", "year = {1994}"))
    r = sync()
    assert r.status_code == 200 and r.json()["pushed"] == 0 and mock_zotero.live_version == ver

    # Stray '}', missing comma after citekey, empty key, conflicting alias, truncated year, LaTeX commands, and protective braces all block.
    mock_zotero.live["LIVE0001"]["data"]["publicationTitle"] = "J1"
    mock_zotero.live_version += 1
    mock_zotero.live["LIVE0001"]["version"] = mock_zotero.live_version
    assert _force(c, pid, "live.bib").status_code == 200
    clean = c.get(f"/api/projects/{pid}/files/live.bib").text
    ver = mock_zotero.live_version
    for slip in (
        lambda t: t.replace("title = {LaTeX},", "title = {LaTeX}},"),
        lambda t: t.replace("@book{lamport1994,", "@book{lamport1994"),
        lambda t: t.replace("@book{lamport1994,", "@book{,"),
        lambda t: t.replace("journaltitle = {J1}", "journaltitle = {J1}, journal = {J2}"),
        lambda t: t.replace("date = {1994}", "date = {1994}, year = {19}"),
        lambda t: t.replace("title = {LaTeX}", r"title = {Spin of $\alpha$}"),
        lambda t: t.replace("title = {LaTeX}", r"title = {\emph{LaTeX}}"),
        lambda t: t.replace("title = {LaTeX}", "title = {{LaTeX}}"),
        lambda t: t.replace("author = {Lamport, Leslie}", "author = {Lamport, {Leslie}}"),
        lambda t: '@preamble{"custom"}\n' + t,
        lambda t: "@comment{local note}\n" + t,
        lambda t: t + "\n% local comment\n",
        lambda t: t.replace("title = {LaTeX}", "title = jan # { Newsletter}"),
        lambda t: t.replace("author = {Lamport, Leslie}", "author = {Lamport, Leslie and others}"),
    ):
        assert put_file(c, pid, "live.bib", slip(clean).encode(), force=True).status_code == 200
        assert sync().status_code == 409
        assert mock_zotero.live_version == ver
    assert _force(c, pid, "live.bib").status_code == 200

    # Parenthesized entry with ')' inside braced/quoted values parses cleanly, and 3-part names keep their suffix.
    entries = zotero_bib.parse('@book(k, title = "1) First", author = {Smith, Jr., John})', strict=True)
    assert entries == [{"type": "book", "key": "k", "fields": {"title": "1) First", "author": "Smith, Jr., John"}}]
    assert zotero_bib.names(entries[0]["fields"]["author"], "author") == [
        {"creatorType": "author", "lastName": "Smith, Jr.", "firstName": "John"}
    ]

    # Group-only key omits personal library from /api/zotero/libraries.
    mock_zotero.keys["grp-only"] = {"userID": 4004, "username": "grp_user", "access": {"user": {"library": False}, "groups": {"500": {"library": True}}}}
    mock_zotero.groups["4004"] = [{"id": 500, "data": {"name": "Lab Group", "type": "Private"}, "meta": {"numItems": 2}}]
    register_user(c, "grace")
    assert c.post("/api/zotero/connect", json={"api_key": "grp-only"}).status_code == 200
    assert [x["type"] for x in c.get("/api/zotero/libraries").json()["libraries"]] == ["group"]


def test_review_blockers_identity_exports_auth_races_baseline_and_reconcile(c, mock_zotero, monkeypatch):
    register_user(c, "alice")
    register_user(c, "bob")
    login(c, "alice")
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200
    pid = project_of(c, make_doc(c, "Review", "= Intro"))
    assert c.post(f"/api/projects/{pid}/members", json={"username": "bob", "role": "editor"}).status_code == 200

    # 1. Swapping citation keys of two same-type items blocks instead of cross-patching Zotero items.
    mock_zotero.live["LIVE0003"] = {"version": 3, "data": {
        "itemType": "journalArticle", "citationKey": "turing1936", "title": "On Computable Numbers",
        "creators": [{"creatorType": "author", "lastName": "Turing", "firstName": "Alan"}],
        "date": "1936", "collections": ["COL1"], "deleted": 0}}
    mock_zotero.live["LIVE0001"]["data"]["collections"] = ["COL1"]
    assert c.post(f"/api/projects/{pid}/zotero/link", json={
        "path": "col.bib", "library_type": "group", "library_id": "777", "collection_key": "COL1",
    }).status_code == 200
    assert c.patch(f"/api/projects/{pid}/zotero/link", json={"path": "col.bib", "direction": "both"}).status_code == 200
    sync = lambda: c.post(f"/api/projects/{pid}/zotero/sync", json={"path": "col.bib"})  # noqa: E731
    ver = mock_zotero.live_version
    _set_file(c, pid, "col.bib", lambda t: t.replace("knuth1984", "TMPKEY").replace("turing1936", "knuth1984").replace("TMPKEY", "turing1936"))
    assert sync().status_code == 409 and mock_zotero.live_version == ver
    assert _force(c, pid, "col.bib").status_code == 200

    # Rename + title edit in a collection blocks instead of detaching old item and creating a duplicate.
    _set_file(c, pid, "col.bib", lambda t: t.replace("knuth1984", "knuth84").replace("Literate Programming", "Lit Prog"))
    assert sync().status_code == 409 and mock_zotero.live_version == ver and "COL1" in mock_zotero.live["LIVE0001"]["data"]["collections"]
    assert _force(c, pid, "col.bib").status_code == 200

    # 2. Lost PATCH response (field edit AND key rename) reconciles cleanly on next sync when Zotero matches.
    orig_patch = zotero_client.patch_item

    async def lost_patch(*args, **kwargs):
        await orig_patch(*args, **kwargs)
        raise HTTPException(504, "Zotero timed out - try again")

    monkeypatch.setattr(zotero_client, "patch_item", lost_patch)
    _set_file(c, pid, "col.bib", lambda t: t.replace("Literate Programming", "Literate Programming 2"))
    assert sync().status_code == 504
    monkeypatch.setattr(zotero_client, "patch_item", orig_patch)
    r = sync()
    assert r.status_code == 200 and r.json()["pushed"] == 0 and mock_zotero.live["LIVE0001"]["data"]["title"] == "Literate Programming 2"

    monkeypatch.setattr(zotero_client, "patch_item", lost_patch)
    _set_file(c, pid, "col.bib", lambda t: t.replace("knuth1984", "knuth84"))
    assert sync().status_code == 504
    monkeypatch.setattr(zotero_client, "patch_item", orig_patch)
    assert sync().status_code == 200 and mock_zotero.live["LIVE0001"]["data"]["citationKey"] == "knuth84"

    # 3. Revoking initiating editor Bob mid-push stops subsequent writes.
    _set_file(c, pid, "col.bib", lambda t: t.replace("Literate Programming 2", "LP 3").replace("On Computable Numbers", "OCN 2"))

    async def kick_bob(*args, **kwargs):
        res = await orig_patch(*args, **kwargs)
        with db.tx() as con:
            con.execute("DELETE FROM project_members WHERE project_id=? AND username='bob'", (pid,))
        return res

    monkeypatch.setattr(zotero_client, "patch_item", kick_bob)
    login(c, "bob")
    assert sync().status_code in (403, 404)
    monkeypatch.setattr(zotero_client, "patch_item", orig_patch)
    titles = (mock_zotero.live["LIVE0001"]["data"]["title"], mock_zotero.live["LIVE0003"]["data"]["title"])
    assert (titles[0] == "LP 3") + (titles[1] == "OCN 2") == 1
    login(c, "alice")
    assert _force(c, pid, "col.bib").status_code == 200

    # 4. File edited mid-push stops outbound PATCHes before sending stale text.
    _set_file(c, pid, "col.bib", lambda t: t.replace("{1984}", "{1985}").replace("{1936}", "{1937}"))
    writes = 0

    async def edit_file_mid_push(*args, **kwargs):
        nonlocal writes
        res = await orig_patch(*args, **kwargs)
        writes += 1
        project_files.write(pid, "col.bib", b"@article{knuth84, title={Reverted}}\n", "alice", force=True)
        return res

    monkeypatch.setattr(zotero_client, "patch_item", edit_file_mid_push)
    assert sync().status_code == 409 and writes == 1
    assert (mock_zotero.live["LIVE0001"]["data"]["date"] == "1985") + (mock_zotero.live["LIVE0003"]["data"]["date"] == "1937") == 1
    monkeypatch.setattr(zotero_client, "patch_item", orig_patch)
    assert _force(c, pid, "col.bib").status_code == 200

    # 5. Disconnecting during link_and_sync aborts without writing the file or link.
    orig_export = zotero_client.export_biblatex

    async def disconnect_during_export(*args, **kwargs):
        res = await orig_export(*args, **kwargs)
        with db.tx() as con:
            con.execute("DELETE FROM zotero_accounts WHERE username='alice'")
        return res

    monkeypatch.setattr(zotero_client, "export_biblatex", disconnect_during_export)
    assert c.post(f"/api/projects/{pid}/zotero/link", json={"path": "leaked.bib", "library_type": "user", "library_id": "1001"}).status_code == 409
    assert c.get(f"/api/projects/{pid}/files/leaked.bib").status_code == 404
    monkeypatch.setattr(zotero_client, "export_biblatex", orig_export)
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200

    # 6. Malformed export (object instead of array, or missing Total-Results) returns 502 and never wipes the mirror.
    before_text = c.get(f"/api/projects/{pid}/files/col.bib").text
    for bad_resp in (
        httpx.Response(200, json={}, headers={"Last-Modified-Version": "99", "Total-Results": "0"}),
        httpx.Response(200, json=[], headers={"Last-Modified-Version": "99"}),
    ):
        monkeypatch.setattr(zotero_client, "_http_client", lambda key, r=bad_resp: httpx.AsyncClient(
            base_url=zotero_client.API_BASE, transport=httpx.MockTransport(lambda req: r)))
        assert _force(c, pid, "col.bib").status_code == 502
        assert c.get(f"/api/projects/{pid}/files/col.bib").text == before_text

    # Restore mock transport for remaining checks.
    transport = mock_zotero.build_transport()
    monkeypatch.setattr(zotero_client, "_http_client", lambda key: httpx.AsyncClient(
        base_url=zotero_client.API_BASE, headers={"Zotero-API-Version": "3", "Zotero-API-Key": key}, transport=transport))

    # 7. Upgraded v40 link (items='') cannot enable two-way until synced once, and sync refreshes baseline instead of 304.
    with db.tx() as con:
        con.execute("UPDATE zotero_links SET items='', direction='pull' WHERE project_id=? AND path='col.bib'", (pid,))
    assert c.patch(f"/api/projects/{pid}/zotero/link", json={"path": "col.bib", "direction": "both"}).status_code == 409
    refreshed = sync()
    assert refreshed.status_code == 200 and refreshed.json()["unchanged"] is False
    assert c.patch(f"/api/projects/{pid}/zotero/link", json={"path": "col.bib", "direction": "both"}).status_code == 200

    # 8. Turning off auto_sync skips queued background sync without error.
    assert c.patch(f"/api/projects/{pid}/zotero/link", json={"path": "col.bib", "auto_sync": False}).status_code == 200
    assert asyncio.run(zotero_svc._sync(pid, "col.bib", "alice", background=True)) == {"skipped": True}

    # 9. Citation deduplication refuses colliding works with same title+year but different authors/DOIs/first-names/missing year.
    for bib_body in (
        b"@article{knuth1984,\n  title = {Literate Programming},\n  author = {Other, Author},\n  year = {1984}\n}\n",
        b"@article{knuth1984,\n  title = {Literate Programming},\n  author = {Knuth, Bob},\n  year = {1984}\n}\n",
        b"@article{knuth1984,\n  title = {Literate Programming},\n  author = {Knuth, Donald E.}\n}\n",
    ):
        assert put_file(c, pid, "ed.bib", bib_body, force=True).status_code == 200
        assert c.post(f"/api/projects/{pid}/zotero/cite", json={
            "library_type": "user", "library_id": "1001", "item_key": "ITEM0001", "bib_path": "ed.bib",
        }).status_code == 409


def test_round2_blockers_malformed_rows_doi_swap_lossy_adopt_and_backoff(c, mock_zotero, monkeypatch):
    register_user(c, "alice")
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200
    pid = project_of(c, make_doc(c, "Round2", "= Intro"))

    # 1. Two works with identical title+year and different DOIs: swapping keys blocks instead of swapping DOIs.
    mock_zotero.live["ED0001"] = {"version": 3, "data": {
        "itemType": "journalArticle", "citationKey": "ed1", "title": "Editorial", "DOI": "10.1/a",
        "creators": [{"creatorType": "author", "lastName": "Smith", "firstName": "Alice"}],
        "date": "2024", "collections": ["EDCOL"], "deleted": 0}}
    mock_zotero.live["ED0002"] = {"version": 3, "data": {
        "itemType": "journalArticle", "citationKey": "ed2", "title": "Editorial", "DOI": "10.1/b",
        "creators": [{"creatorType": "author", "lastName": "Smith", "firstName": "Bob"}],
        "date": "2024", "collections": ["EDCOL"], "deleted": 0}}
    assert c.post(f"/api/projects/{pid}/zotero/link", json={
        "path": "ed.bib", "library_type": "group", "library_id": "777", "collection_key": "EDCOL",
    }).status_code == 200
    assert c.patch(f"/api/projects/{pid}/zotero/link", json={"path": "ed.bib", "direction": "both"}).status_code == 200
    sync = lambda: c.post(f"/api/projects/{pid}/zotero/sync", json={"path": "ed.bib"})  # noqa: E731
    ver = mock_zotero.live_version
    _set_file(c, pid, "ed.bib", lambda t: t.replace("@article{ed1,", "@article{TMP,").replace("@article{ed2,", "@article{ed1,").replace("@article{TMP,", "@article{ed2,"))
    assert sync().status_code == 409 and mock_zotero.live_version == ver
    assert mock_zotero.live["ED0001"]["data"]["DOI"] == "10.1/a"
    assert _force(c, pid, "ed.bib").status_code == 200

    # 2. Lost-PATCH recovery rejects lossy LaTeX edit AND rejects a key independently renamed in Zotero.
    mock_zotero.live_version += 1
    mock_zotero.live["ED0001"]["version"] = mock_zotero.live_version
    _set_file(c, pid, "ed.bib", lambda t: t.replace("title = {Editorial}", r"title = {\emph{Editorial}}", 1))
    assert sync().status_code == 409
    assert _force(c, pid, "ed.bib").status_code == 200

    mock_zotero.live_version += 1
    mock_zotero.live["ED0001"]["version"] = mock_zotero.live_version
    mock_zotero.live["ED0001"]["data"]["citationKey"] = "ed1_remote"
    mock_zotero.live["ED0001"]["data"]["title"] = "Editorial Revised"
    _set_file(c, pid, "ed.bib", lambda t: t.replace("title = {Editorial}", "title = {Editorial Revised}", 1))
    assert sync().status_code == 409
    assert _force(c, pid, "ed.bib").status_code == 200

    # 3. Malformed export rows (no data/biblatex, truncated BibLaTeX, duplicate item ID) & truncated single item fail with 502.
    before = c.get(f"/api/projects/{pid}/files/ed.bib").text
    for bad_rows in (
        [{"key": "BAD1"}],
        [{"key": "BAD2", "version": 1, "data": {"itemType": "journalArticle"}, "biblatex": "@article{old, title={Abrupt"}],
        [{"key": "DUP1", "version": 1, "data": {"itemType": "journalArticle"}, "biblatex": "@article{a, title={A}}"},
         {"key": "DUP1", "version": 1, "data": {"itemType": "journalArticle"}, "biblatex": "@article{b, title={B}}"}],
    ):
        resp = httpx.Response(200, json=bad_rows, headers={"Last-Modified-Version": "99", "Total-Results": str(len(bad_rows))})
        monkeypatch.setattr(zotero_client, "_http_client", lambda key, r=resp: httpx.AsyncClient(
            base_url=zotero_client.API_BASE, transport=httpx.MockTransport(lambda req: r)))
        assert _force(c, pid, "ed.bib").status_code == 502
        assert c.get(f"/api/projects/{pid}/files/ed.bib").text == before

    trunc_resp = httpx.Response(200, text="@article{old, title={Abrupt")
    monkeypatch.setattr(zotero_client, "_http_client", lambda key: httpx.AsyncClient(
        base_url=zotero_client.API_BASE, transport=httpx.MockTransport(lambda req: trunc_resp)))
    assert c.get("/api/zotero/items/user/1001/ITEM0001").status_code == 502

    # 4. Backoff header on a 200 response blocks subsequent upstream requests with 429.
    backoff_resp = httpx.Response(200, json=[], headers={"Backoff": "30", "Total-Results": "0"})
    monkeypatch.setattr(zotero_client, "_http_client", lambda key: httpx.AsyncClient(
        base_url=zotero_client.API_BASE, transport=httpx.MockTransport(lambda req: backoff_resp)))
    try:
        assert c.get("/api/zotero/libraries").status_code == 200
        assert c.get("/api/zotero/libraries").status_code == 429
    finally:
        zotero_client._backoff_until = 0.0


def test_round3_blockers_exact_swap_braces_literal_creator_strict_commas_and_cancel(c, mock_zotero, monkeypatch):
    register_user(c, "alice")
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200
    pid = project_of(c, make_doc(c, "Round3", "= Intro"))

    # 1. Exact swap of two entries sharing title+year+creators and differing only in pages blocks.
    mock_zotero.live["PG0001"] = {"version": 3, "data": {
        "itemType": "journalArticle", "citationKey": "p1", "title": "Report", "pages": "1-10",
        "creators": [{"creatorType": "author", "lastName": "Doe", "firstName": "Jane"}],
        "date": "2024", "collections": ["PGCOL"], "deleted": 0}}
    mock_zotero.live["PG0002"] = {"version": 3, "data": {
        "itemType": "journalArticle", "citationKey": "p2", "title": "Report", "pages": "11-20",
        "creators": [{"creatorType": "author", "lastName": "Doe", "firstName": "Jane"}],
        "date": "2024", "collections": ["PGCOL"], "deleted": 0}}
    assert c.post(f"/api/projects/{pid}/zotero/link", json={
        "path": "pg.bib", "library_type": "group", "library_id": "777", "collection_key": "PGCOL",
    }).status_code == 200
    assert c.patch(f"/api/projects/{pid}/zotero/link", json={"path": "pg.bib", "direction": "both"}).status_code == 200
    sync = lambda: c.post(f"/api/projects/{pid}/zotero/sync", json={"path": "pg.bib"})  # noqa: E731
    ver = mock_zotero.live_version
    _set_file(c, pid, "pg.bib", lambda t: t.replace("@article{p1,", "@article{TMP,").replace("@article{p2,", "@article{p1,").replace("@article{TMP,", "@article{p2,"))
    assert sync().status_code == 409 and mock_zotero.live_version == ver
    assert mock_zotero.live["PG0001"]["data"]["pages"] == "1-10"
    assert _force(c, pid, "pg.bib").status_code == 200

    # 2. Lost-PATCH recovery rejects capitalization-protection braces on title AND creators.
    mock_zotero.live_version += 1
    mock_zotero.live["PG0001"]["version"] = mock_zotero.live_version
    _set_file(c, pid, "pg.bib", lambda t: t.replace("title = {Report}", "title = {{Report}}", 1))
    assert sync().status_code == 409
    assert _force(c, pid, "pg.bib").status_code == 200

    mock_zotero.live_version += 1
    mock_zotero.live["PG0001"]["version"] = mock_zotero.live_version
    _set_file(c, pid, "pg.bib", lambda t: t.replace("author = {Doe, Jane}", "author = {Doe, {Jane}}", 1))
    assert sync().status_code == 409
    assert _force(c, pid, "pg.bib").status_code == 200

    # 3. Literal organization {Doe} vs personal surname Doe never collide; search groups mixed creator roles by role order.
    lit = zotero_bib.parse("@article{d, title={T}, author={{Doe}}, year={2024}}")[0]
    assert not zotero_svc._same_work(lit, "@article{d, title={T}, author={Doe}, year={2024}}")
    mock_zotero.search_rows["user:1001"].append({
        "key": "MIX00001",
        "data": {
            "itemType": "book", "title": "Mixed", "date": "2024",
            "creators": [
                {"creatorType": "editor", "lastName": "Ed", "firstName": "Eve"},
                {"creatorType": "author", "lastName": "Auth", "firstName": "Al"},
            ],
        },
        "meta": {},
        "biblatex": "@book{mix2024, title={Mixed}, author={Auth, Al}, editor={Ed, Eve}, date={2024}}",
    })
    hits = c.get("/api/zotero/search", params={"q": "Mixed", "library_type": "user", "library_id": "1001"}).json()["items"]
    assert [x["role"] for x in hits[0]["creators"]] == ["author", "editor"]

    # 4. Strict parser rejects extra commas and export rejects non-string itemType.
    with pytest.raises(ValueError):
        zotero_bib.parse("@article{k,, title={Example},, year={2024}}", strict=True)
    bad_type = httpx.Response(200, json=[{"key": "X1", "version": 1, "data": {"itemType": 123}, "biblatex": "@article{a, title={A}}"}],
                              headers={"Last-Modified-Version": "99", "Total-Results": "1"})
    monkeypatch.setattr(zotero_client, "_http_client", lambda key: httpx.AsyncClient(
        base_url=zotero_client.API_BASE, transport=httpx.MockTransport(lambda req: bad_type)))
    assert _force(c, pid, "pg.bib").status_code == 502

    # 5. Revocation during real _send() transport suspension cancels synchronously in BOTH scheduler orderings.
    orig_transport = mock_zotero.build_transport()
    for wakeup_first in (False, True):
        monkeypatch.setattr(zotero_client, "_http_client", lambda key: httpx.AsyncClient(
            base_url=zotero_client.API_BASE, headers={"Zotero-API-Version": "3", "Zotero-API-Key": key}, transport=orig_transport))
        if not _links(c, pid):
            ver_f = c.get(f"/api/projects/{pid}/files/pg.bib").headers["X-File-Version"]
            assert c.post(f"/api/projects/{pid}/zotero/link", json={
                "path": "pg.bib", "library_type": "group", "library_id": "777", "collection_key": "PGCOL", "version": ver_f,
            }).status_code == 200
            assert c.patch(f"/api/projects/{pid}/zotero/link", json={"path": "pg.bib", "direction": "both"}).status_code == 200
        _set_file(c, pid, "pg.bib", lambda t: t.replace("pages = {1-10}", "pages = {1-99}"))
        dispatched = False

        class _SuspendTransport(httpx.AsyncBaseTransport):
            def __init__(self, wf: bool) -> None:
                self.wf = wf

            async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
                nonlocal dispatched
                if request.method == "PATCH":
                    ready = asyncio.Event()

                    async def _revoke() -> None:
                        if self.wf:
                            ready.set()  # queue wakeup BEFORE revocation runs on the same loop
                            zotero_svc.unlink(pid, "alice", path="pg.bib")
                        else:
                            zotero_svc.unlink(pid, "alice", path="pg.bib")
                            ready.set()

                    asyncio.create_task(_revoke())
                    await ready.wait()
                    dispatched = True
                    return httpx.Response(204, headers={"Last-Modified-Version": "999"})
                return await orig_transport.handle_async_request(request)

        monkeypatch.setattr(zotero_client, "_http_client", lambda key, wf=wakeup_first: httpx.AsyncClient(
            base_url=zotero_client.API_BASE, headers={"Zotero-API-Version": "3", "Zotero-API-Key": key}, transport=_SuspendTransport(wf)))
        assert sync().status_code == 409
        assert dispatched is False

    # 6. cite_into_project rejects unclosed/malformed .bib targets (incl. malformed @string) while allowing valid @string macros.
    for bad_bib in (
        b"@article{broken, title = {Unclosed\n",
        b"@article{knuth1984, title = {Literate Programming}, author = {Knuth, Donald E.}, year = {1984}, trailing\n}\n",
        b"@string{j = }\n@article{old, title = {Old}, year = {2020}}\n",
    ):
        assert put_file(c, pid, "bad.bib", bad_bib, force=True).status_code == 200
        assert c.post(f"/api/projects/{pid}/zotero/cite", json={
            "library_type": "user", "library_id": "1001", "item_key": "ITEM0001", "bib_path": "bad.bib",
        }).status_code == 409
    assert put_file(c, pid, "macro.bib", b"@string{j = {Comp. J.}}\n@article{old, title = {Old}, journal = j, year = {2020}}\n", force=True).status_code == 200
    assert c.post(f"/api/projects/{pid}/zotero/cite", json={
        "library_type": "user", "library_id": "1001", "item_key": "ITEM0001", "bib_path": "macro.bib",
    }).status_code == 200

    # 7. Concurrent unlink during a replacement link_and_sync blocks the import instead of recreating the link.
    monkeypatch.setattr(zotero_client, "_http_client", lambda key: httpx.AsyncClient(
        base_url=zotero_client.API_BASE, headers={"Zotero-API-Version": "3", "Zotero-API-Key": key}, transport=orig_transport))
    assert c.post(f"/api/projects/{pid}/zotero/link", json={
        "path": "rep.bib", "library_type": "user", "library_id": "1001",
    }).status_code == 200
    rep_ver = c.get(f"/api/projects/{pid}/files/rep.bib").headers["X-File-Version"]
    orig_export = zotero_client.export_biblatex

    async def unlink_during_import(*args, **kwargs):
        res = await orig_export(*args, **kwargs)
        zotero_svc.unlink(pid, "alice", path="rep.bib")
        return res

    monkeypatch.setattr(zotero_client, "export_biblatex", unlink_during_import)
    assert c.post(f"/api/projects/{pid}/zotero/link", json={
        "path": "rep.bib", "library_type": "user", "library_id": "1001", "version": rep_ver,
    }).status_code == 409
    assert not any(x["path"] == "rep.bib" for x in _links(c, pid))
    monkeypatch.setattr(zotero_client, "export_biblatex", orig_export)

    # 8. Editing title of an unpinned Zotero item pins its existing citationKey instead of letting Zotero regenerate it.
    mock_zotero.live["UNPIN1"] = {"version": 3, "data": {
        "itemType": "journalArticle", "citationKey": "", "title": "Algebra Basics",
        "creators": [{"creatorType": "author", "lastName": "Doe", "firstName": "Jane"}],
        "date": "2020", "collections": ["UNPINCOL"], "deleted": 0}}
    assert c.post(f"/api/projects/{pid}/zotero/link", json={
        "path": "unpin.bib", "library_type": "group", "library_id": "777", "collection_key": "UNPINCOL",
    }).status_code == 200
    assert c.patch(f"/api/projects/{pid}/zotero/link", json={"path": "unpin.bib", "direction": "both"}).status_code == 200
    assert "@article{doe_algebra_2020," in c.get(f"/api/projects/{pid}/files/unpin.bib").text
    _set_file(c, pid, "unpin.bib", lambda t: t.replace("Algebra Basics", "Geometry Basics"))
    assert c.post(f"/api/projects/{pid}/zotero/sync", json={"path": "unpin.bib"}).status_code == 200
    assert mock_zotero.live["UNPIN1"]["data"]["citationKey"] == "doe_algebra_2020"
    assert "@article{doe_algebra_2020," in c.get(f"/api/projects/{pid}/files/unpin.bib").text

    # 9. Non-UTF-8 (Latin-1) .bib target is rejected with 409 instead of being corrupted with U+FFFD.
    latin1_bib = b"@article{cafe, title = {Caf\xe9}, year = {2020}}\n"
    assert put_file(c, pid, "latin1.bib", latin1_bib, force=True).status_code == 200
    assert c.post(f"/api/projects/{pid}/zotero/cite", json={
        "library_type": "group", "library_id": "500", "item_key": "ITEM0002", "bib_path": "latin1.bib",
    }).status_code == 409
    assert c.get(f"/api/projects/{pid}/files/latin1.bib").content == latin1_bib


def test_cite_cross_file_hayagriva_duplicate_and_webpage_reuse(c, mock_zotero):
    register_user(c, "alice")
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200
    pid2 = project_of(c, make_doc(c, "CrossBib", "= Intro"))
    assert put_file(c, pid2, "other.bib", b"@article{knuth1984,\n  title = {Literate Programming},\n  author = {Knuth, Donald E.},\n  year = {1984}\n}\n").status_code == 200
    assert put_file(c, pid2, "refs.bib", b"@article{knuth1984,\n  title = {Different Work},\n  author = {Other, A.},\n  year = {1984}\n}\n").status_code == 200
    # Conflict in refs.bib must block even though other.bib (alphabetically earlier) matches the same work.
    assert c.post(f"/api/projects/{pid2}/zotero/cite", json={
        "library_type": "user", "library_id": "1001", "item_key": "ITEM0001", "bib_path": "refs.bib",
    }).status_code == 409
    assert put_file(c, pid2, "refs.bib", b"", force=True).status_code == 200
    reused = c.post(f"/api/projects/{pid2}/zotero/cite", json={
        "library_type": "user", "library_id": "1001", "item_key": "ITEM0001", "bib_path": "refs.bib",
    })
    assert reused.status_code == 200 and reused.json()["added"] is False and reused.json()["bib_path"] == "other.bib"
    # Type-less, inline, indented-root, and flow-root Hayagriva .yml entries all block with 409.
    for yml_body in (
        b"vaswani2017:\n  title: Other Paper\n  date: 2017\n",
        b"vaswani2017: {type: article, title: Inline Paper}\n",
        b"  vaswani2017:\n    author: Someone\n    date: 2017\n",
        b"{vaswani2017: {type: article, title: Flow Paper}}\n",
    ):
        assert put_file(c, pid2, "typeless.yml", yml_body, force=True).status_code == 200
        assert c.post(f"/api/projects/{pid2}/zotero/cite", json={
            "library_type": "group", "library_id": "500", "item_key": "ITEM0002", "bib_path": "refs.bib",
        }).status_code == 409

    # Duplicate key within a single .bib (same work + different work) blocks with 409; broken target does not block safe reuse of other.bib.
    assert put_file(c, pid2, "refs.bib", b"@article{broken, title = {Unclosed\n", force=True).status_code == 200
    reused2 = c.post(f"/api/projects/{pid2}/zotero/cite", json={
        "library_type": "user", "library_id": "1001", "item_key": "ITEM0001", "bib_path": "refs.bib",
    })
    assert reused2.status_code == 200 and reused2.json()["added"] is False and reused2.json()["bib_path"] == "other.bib"
    dup_in_one = (b"@article{knuth1984,\n  title = {Literate Programming},\n  author = {Knuth, Donald E.},\n  year = {1984}\n}\n\n"
                  b"@article{knuth1984,\n  title = {Different Work},\n  author = {Other, A.},\n  year = {1984}\n}\n")
    assert put_file(c, pid2, "other.bib", dup_in_one, force=True).status_code == 200
    assert c.post(f"/api/projects/{pid2}/zotero/cite", json={
        "library_type": "user", "library_id": "1001", "item_key": "ITEM0001", "bib_path": "refs.bib",
    }).status_code == 409

    # Citing an unchanged webpage (title + URL only, no author/year/DOI) twice succeeds and reuses the existing entry.
    mock_zotero.item_bib["user:1001:WEBPAGE1"] = "@online{typst_docs,\n  title = {Typst Documentation},\n  url = {https://typst.app/docs}\n}"
    first_web = c.post(f"/api/projects/{pid2}/zotero/cite", json={
        "library_type": "user", "library_id": "1001", "item_key": "WEBPAGE1", "bib_path": "web.bib",
    })
    assert first_web.status_code == 200 and first_web.json()["added"] is True
    second_web = c.post(f"/api/projects/{pid2}/zotero/cite", json={
        "library_type": "user", "library_id": "1001", "item_key": "WEBPAGE1", "bib_path": "web.bib",
    })
    assert second_web.status_code == 200 and second_web.json()["added"] is False and second_web.json()["bib_path"] == "web.bib"

    # YAML 1.1 boolean-like Hayagriva keys (e.g. `on`) stay strings and block collisions.
    assert zotero_svc._yaml_has_bib_key("on:\n  type: article\n  title: On Something\n", "on") is True

    # A local .bib entry using a @string macro cannot be reused as the same work when its literal name matches Zotero's title.
    mock_zotero.item_bib["user:1001:NEWS1"] = "@article{news2024,\n  title = {Newsletter},\n  author = {Doe, Jane},\n  year = {2024}\n}"
    macro_conflict = b"@string{newsletter = {Completely Different Work}}\n@article{news2024, title = newsletter, author = {Doe, Jane}, year = {2024}}\n"
    assert put_file(c, pid2, "macro_col.bib", macro_conflict, force=True).status_code == 200
    assert c.post(f"/api/projects/{pid2}/zotero/cite", json={
        "library_type": "user", "library_id": "1001", "item_key": "NEWS1", "bib_path": "macro_col.bib",
    }).status_code == 409


def test_the_write_guard_runs_off_the_event_loop(c, mock_zotero, monkeypatch):
    import asyncio

    from backend.services import zotero

    register_user(c, "alice")
    assert c.post("/api/zotero/connect", json={"api_key": "alice-key"}).status_code == 200
    pid = project_of(c, make_doc(c, "Guard", "= Intro"))
    assert c.post(f"/api/projects/{pid}/zotero/link", json={"path": "live.bib", "library_type": "group", "library_id": "777"}).status_code == 200
    assert c.patch(f"/api/projects/{pid}/zotero/link", json={"path": "live.bib", "direction": "both"}).status_code == 200
    _set_file(c, pid, "live.bib", lambda t: t.replace("{LaTeX}", "{LaTeX one}"))
    check, on_loop = zotero._check_link, []

    def probe(*args, **kwargs):
        try:
            asyncio.get_running_loop()
            on_loop.append(True)
        except RuntimeError:
            on_loop.append(False)
        return check(*args, **kwargs)

    monkeypatch.setattr(zotero, "_check_link", probe)
    assert c.post(f"/api/projects/{pid}/zotero/sync", json={"path": "live.bib"}).status_code == 200
    assert mock_zotero.live["LIVE0002"]["data"]["title"] == "LaTeX one"
    assert on_loop and True not in on_loop
