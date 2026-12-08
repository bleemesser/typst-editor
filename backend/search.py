"""Shared FTS5 + filename/.bib search for /api/search and MCP op_search.

docs_fts(title, content) is keyed by docs.rowid (docs.id is TEXT, so FTS
content-sync is not an option); triggers in schema.sql / db._migrate_v12
keep it in sync. Filenames live in the project_files table;
.bib keys still need the file contents, read per .bib file (no walk).

Matching:
  FTS5 prefix over unicode61 tokens for persisted title/content, plus a
  substring fallback over live room text / title / filenames / .bib keys
  so dirty live rooms and mid-word queries keep working.

Snippet:
  snippet(docs_fts, ...) for FTS hits; a "...window..." around the live
  text when only the live room matches (live is preferred for display).
"""
from __future__ import annotations

import logging
import re
import sqlite3
from collections.abc import Callable
from pathlib import Path

log = logging.getLogger(__name__)

MAX_HITS = 20
MAX_Q = 50
MIN_Q = 2
CONTENT_MIN_Q = 1
SNIPPET_TOKENS = 15
BIB_MAX_BYTES = 1_000_000
CONTENT_MAX_BYTES = 1_000_000
CONTENT_MAX_ENTRIES = 500
CONTENT_EXTENSIONS = {".typ", ".bib", ".csv", ".tsv", ".json", ".yaml", ".yml",
                      ".toml", ".xml", ".txt", ".csl"}

# Visible docs of a user: owner, direct share, or (non-archived) project owner/member. Five user parameters.
_VISIBLE_JOIN = "LEFT JOIN shares s ON s.doc_id=d.id AND s.username=? "
_VISIBLE_WHERE = (
    "WHERE d.trashed=0 AND (d.owner=? OR s.username=? OR EXISTS ("
    "SELECT 1 FROM projects p LEFT JOIN project_members m "
    "ON m.project_id=p.id AND m.username=? "
    "WHERE p.id=d.project_id AND p.archived=0 AND (p.owner=? OR m.username IS NOT NULL))) "
)
_VISIBLE_DOCS = "SELECT d.id, d.title, d.owner, d.content, d.project_id, d.updated_at FROM docs d " + _VISIBLE_JOIN + _VISIBLE_WHERE

_TOKEN_RE = re.compile(r"[^\W_]+", re.UNICODE)
_BIB_KEY_RE = re.compile(r"@\w+\s*\{\s*([^,\s\}]+)")


def normalize_query(raw: str) -> str:
    return (raw or "").strip()[:MAX_Q]


def fts_query(q: str) -> str | None:
    """Build a safe FTS5 MATCH string: quoted prefix terms ANDed.

    Tokens come from [^\\W_] so they hold no FTS operators/quotes;
    quoting still guards reserved words (AND/OR/NOT). None when the
    query has no indexable token (e.g. "__", "%%").
    """
    toks = _TOKEN_RE.findall(q)
    if not toks:
        return None
    return " AND ".join(f'"{t}"*' for t in toks)


def live_snippet(txt: str, q: str) -> tuple[str, int]:
    i = txt.lower().find(q.lower())
    if i < 0:
        return "", -1
    return ("..." + txt[max(0, i - 40):i + 80].replace("\n", " ") + "...", i)


def extract_bib_keys(text: str) -> list[str]:
    return _BIB_KEY_RE.findall(text)


def _like_escape(q: str) -> str:
    return "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


def scan_files(con: sqlite3.Connection, project: str, files_dir: Path, q_lower: str, user: str) -> tuple[list[str], list[str]]:
    """Names + .bib keys containing q (case-insensitive substring) among the project files the user may see.

    Names come from the project_files table, never from a directory walk;
    only .bib *contents* are read from disk (capped at 1 MB).
    """
    from backend.services import project_files

    try:
        rows = con.execute(
            "SELECT path FROM project_files WHERE project_id=? AND LOWER(path) LIKE ? ESCAPE '\\'",
            (project, _like_escape(q_lower))).fetchall()
        bibs = con.execute(
            "SELECT path FROM project_files WHERE project_id=? AND type='.bib'", (project,)).fetchall()
        seen = project_files.visible(con, project, user)
        if seen is not None:
            rows, bibs = [r for r in rows if r["path"] in seen], [r for r in bibs if r["path"] in seen]
    except sqlite3.OperationalError:
        return ([], [])  # half-migrated DB (no files table yet): degrade, never 500
    except Exception as e:
        log.warning("scan_files failed for %s: %s", project, e)
        return ([], [])
    names = [r["path"] for r in rows]
    keys: list[str] = []
    for r in bibs:
        rel = r["path"]
        if rel.startswith("/") or ".." in rel.split("/"):
            continue  # never trust a table row into a filesystem join
        p = files_dir / project / rel
        try:
            if not p.is_file() or p.stat().st_size > BIB_MAX_BYTES:
                continue
            txt = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for k in extract_bib_keys(txt):
            if q_lower in k.lower():
                keys.append(k)
    return (names, keys)


def file_snippet(names: list[str], keys: list[str]) -> str:
    bits: list[str] = []
    if names:
        bits.append("file: " + names[0])
    if keys:
        bits.append("bib: " + keys[0])
    if not bits:
        return ""
    return "..." + " | ".join(bits) + "..."


def _fts_hits(con: sqlite3.Connection, user: str, fq: str) -> list[sqlite3.Row]:
    return con.execute(
        "SELECT d.id, d.title, d.owner, d.content, d.updated_at, "
        f"snippet(docs_fts, 1, '', '', '...', {SNIPPET_TOKENS}) AS fts_snip "
        "FROM docs_fts JOIN docs d ON d.rowid=docs_fts.rowid " + _VISIBLE_JOIN + _VISIBLE_WHERE +
        "AND docs_fts MATCH ? ORDER BY d.updated_at DESC LIMIT 20",
        (user, user, user, user, user, fq)).fetchall()


def _like_rows(con: sqlite3.Connection, user: str, q: str) -> list[sqlite3.Row]:
    like = _like_escape(q)
    return con.execute(
        _VISIBLE_DOCS + "AND (d.title LIKE ? ESCAPE '\\' OR d.content LIKE ? ESCAPE '\\') "
        "ORDER BY d.updated_at DESC LIMIT 20", (user, user, user, user, user, like, like)).fetchall()


def _use_fts(q: str) -> bool:
    """FTS only for plain word queries; % _ etc. keep LIKE substring semantics."""
    compact = q.replace(" ", "")
    return bool(compact) and _TOKEN_RE.fullmatch(compact) is not None


def search_visible(user: str, raw_q: str, con: sqlite3.Connection,
                   files_dir: Path, room_text: Callable[[str], str | None]) -> list[dict]:
    """Ordered hit dicts (max 20): id/title/owner/snippet/pos/updated_at.

    Falls back to LIKE when docs_fts is missing or the MATCH errors
    (half-migrated DB), so search never 500s.
    """
    q = normalize_query(raw_q)
    if len(q) < MIN_Q:
        return []
    q_lower = q.lower()
    hits: list[dict] = []
    seen: set[str] = set()
    if _use_fts(q):
        fq = fts_query(q)
        fts_rows: list[sqlite3.Row] = []
        if fq is not None:
            try:
                fts_rows = _fts_hits(con, user, fq)
            except sqlite3.OperationalError:
                fts_rows = []
        for r in fts_rows:
            live = room_text(r["id"])
            base = r["content"] or ""
            txt = live if live is not None else base
            pos = txt.lower().find(q_lower)
            if live is not None and pos >= 0:
                snippet = live_snippet(live, q)[0]
            else:
                snippet = r["fts_snip"] or ""
                if pos < 0:
                    pos = base.lower().find(q_lower)
            hits.append({"id": r["id"], "title": r["title"], "owner": r["owner"],
                         "snippet": snippet, "pos": pos, "updated_at": r["updated_at"]})
            seen.add(r["id"])
            if len(hits) >= MAX_HITS:
                return hits
    else:
        # Special chars (%, _, ...) or missing FTS: literal LIKE substring,
        # same escaping as before (test_search_escapes_wildcards).
        try:
            like_rows = _like_rows(con, user, q)
        except sqlite3.OperationalError:
            like_rows = []
        for r in like_rows:
            live = room_text(r["id"])
            txt = live if live is not None else (r["content"] or "")
            snippet, pos = live_snippet(txt, q)
            hits.append({"id": r["id"], "title": r["title"], "owner": r["owner"],
                         "snippet": snippet, "pos": pos, "updated_at": r["updated_at"]})
            seen.add(r["id"])
            if len(hits) >= MAX_HITS:
                return hits
    # Supplement: live-only edits, title hits FTS tokenization missed,
    # plus filename / .bib-key matches over the files dir.
    try:
        cands = con.execute(_VISIBLE_DOCS + "ORDER BY d.updated_at DESC", (user, user, user, user, user)).fetchall()
    except sqlite3.OperationalError:
        return hits[:MAX_HITS]
    scanned: dict[str, tuple[list[str], list[str]]] = {}  # per project: every doc of it shares the files
    for r in cands:
        if len(hits) >= MAX_HITS:
            break
        if r["id"] in seen:
            continue
        live = room_text(r["id"])
        txt = live if live is not None else (r["content"] or "")
        if q_lower in txt.lower():
            snippet, pos = live_snippet(txt, q)
            hits.append({"id": r["id"], "title": r["title"], "owner": r["owner"],
                         "snippet": snippet, "pos": pos, "updated_at": r["updated_at"]})
            seen.add(r["id"])
        elif q_lower in (r["title"] or "").lower():
            pos = txt.lower().find(q_lower)
            hits.append({"id": r["id"], "title": r["title"], "owner": r["owner"],
                         "snippet": "", "pos": pos, "updated_at": r["updated_at"]})
            seen.add(r["id"])
        else:
            project = r["project_id"] or ""
            if project not in scanned:
                scanned[project] = scan_files(con, project, files_dir, q_lower, user)
            names, keys = scanned[project]
            if names or keys:
                pos = txt.lower().find(q_lower)
                hits.append({"id": r["id"], "title": r["title"], "owner": r["owner"],
                             "snippet": file_snippet(names, keys), "pos": pos,
                             "updated_at": r["updated_at"]})
                seen.add(r["id"])
    return hits[:MAX_HITS]


def count_hits(text: str, q_lower: str) -> int:
    """Non-overlapping case-insensitive occurrences (same count as find)."""
    if not text or not q_lower:
        return 0
    hay = text.lower()
    n, pos = 0, 0
    while True:
        i = hay.find(q_lower, pos)
        if i < 0:
            return n
        n += 1
        pos = i + len(q_lower)


def _file_text(files_dir: Path, project_id: str, rel: str) -> str | None:
    """Read a text project file for content search; never trust table paths."""
    if rel.startswith("/") or ".." in rel.split("/"):
        return None
    if Path(rel).suffix.lower() not in CONTENT_EXTENSIONS:
        return None
    p = files_dir / project_id / rel
    try:
        if not p.is_file() or p.stat().st_size > CONTENT_MAX_BYTES:
            return None
        return p.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def content_visible(user: str, raw_q: str, con: sqlite3.Connection,
                    files_dir: Path, room_text: Callable[[str], str | None]) -> list[dict]:
    """Hit counts per sidebar entry for the optional in-file content search.

    Entries are keyed for the sidebar:
      doc          d:<doc_id>            (own/shared/project document)
      trash_doc    td:<doc_id>           (document in the owner's trash)
      file         f:<project_id>/<path> (project file)
      template     t:<name>              (personal module)
      trash        tr:<entry_id>         (template/file in the trash)
    """
    q = normalize_query(raw_q)
    if len(q) < CONTENT_MIN_Q:
        return []
    q_lower = q.lower()
    out: list[dict] = []

    def add(kind: str, count: int, **fields) -> None:
        if count > 0 and len(out) < CONTENT_MAX_ENTRIES:
            out.append({"kind": kind, "count": count, **fields})

    try:
        docs = con.execute(_VISIBLE_DOCS + " ORDER BY d.updated_at DESC",
                           (user, user, user, user, user)).fetchall()
    except sqlite3.OperationalError:
        docs = []
    for r in docs:
        live = room_text(r["id"])
        text = live if live is not None else (r["content"] or "")
        add("doc", count_hits(text, q_lower), doc_id=r["id"],
            project_id=r["project_id"] or "")
    # Project files: owners and members only (guests see just reachable
    # files in the sidebar, so a missing count there is harmless).
    try:
        rows = con.execute(
            "SELECT f.project_id, f.path FROM project_files f JOIN projects p ON p.id=f.project_id "
            "LEFT JOIN project_members m ON m.project_id=p.id AND m.username=? "
            "WHERE p.archived=0 AND (p.owner=? OR m.username IS NOT NULL) ORDER BY f.project_id, f.path",
            (user, user)).fetchall()
    except sqlite3.OperationalError:
        rows = []
    for r in rows:
        if len(out) >= CONTENT_MAX_ENTRIES:
            break
        text = _file_text(files_dir, r["project_id"], r["path"])
        if text is not None:
            add("file", count_hits(text, q_lower), project_id=r["project_id"], name=r["path"])
    try:
        rows = con.execute("SELECT name, content FROM templates WHERE owner=?",
                           (user,)).fetchall()
    except sqlite3.OperationalError:
        rows = []
    for r in rows:
        add("template", count_hits(r["content"] or "", q_lower), name=r["name"])
    try:
        rows = con.execute("SELECT id, content FROM docs WHERE owner=? AND trashed=1",
                           (user,)).fetchall()
    except sqlite3.OperationalError:
        rows = []
    for r in rows:
        add("trash_doc", count_hits(r["content"] or "", q_lower), doc_id=r["id"])
    try:
        rows = con.execute(
            "SELECT id, kind, name, content FROM trash_entries WHERE owner=?",
            (user,)).fetchall()
    except sqlite3.OperationalError:
        rows = []
    for r in rows:
        kind, content = r["kind"], r["content"]
        if isinstance(content, bytes):
            if kind == "file" and Path(r["name"]).suffix.lower() not in CONTENT_EXTENSIONS:
                continue
            content = content.decode("utf-8", errors="replace")
        add("trash", count_hits(content or "", q_lower), id=r["id"], name=r["name"])
    return out
