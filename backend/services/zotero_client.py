"""Async HTTP client for the Zotero Web API v3."""
from __future__ import annotations

import logging
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from fastapi import HTTPException

from backend.constants import MAX_BIB_TXT
from backend.services import zotero_bib

log = logging.getLogger("typst.zotero")

API_BASE = "https://api.zotero.org"
PAGE_LIMIT = 100
MAX_EXPORT_ITEMS = 2000
MAX_GROUPS = 500
MAX_COLLECTIONS = 1000
_KEY_RE = re.compile(r"^[A-Za-z0-9]{4,32}$")
_YEAR_RE = re.compile(r"\b(\d{4})\b")
BIB_KEY_RE = re.compile(r"@(?!comment\b|string\b|preamble\b)[A-Za-z]+\s*[{(]\s*([^,\s})]+)", re.IGNORECASE)
_backoff_until: float = 0.0


def backoff_until() -> float:
    return _backoff_until


def _note_backoff(resp: httpx.Response) -> None:
    global _backoff_until
    for hdr in ("Backoff", "Retry-After"):
        raw = resp.headers.get(hdr, "").strip()
        if raw.isdigit():
            _backoff_until = max(_backoff_until, time.monotonic() + int(raw))


def _check_backoff() -> None:
    wait = _backoff_until - time.monotonic()
    if wait > 0:
        raise HTTPException(429, "Zotero rate limit reached - try again shortly", headers={"Retry-After": str(max(1, int(wait)))})


def _single_bib_key(chunk: str) -> str:
    """Validate that `chunk` is exactly one complete BibLaTeX entry and return its citation key."""
    try:
        entries = zotero_bib.parse(chunk, strict=True)
    except ValueError as exc:
        raise HTTPException(502, "Invalid BibLaTeX entry from Zotero") from exc
    if len(entries) != 1 or not entries[0]["key"]:
        raise HTTPException(502, "Invalid BibLaTeX entry from Zotero")
    return str(entries[0]["key"])


def _http_client(api_key: str) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        base_url=API_BASE,
        headers={
            "Zotero-API-Version": "3",
            "Zotero-API-Key": api_key,
            "User-Agent": "typst-editor",
        },
        timeout=20.0,
        follow_redirects=False,
    )


def _prefix(library_type: str, library_id: str) -> str:
    if library_type not in ("user", "group"):
        raise HTTPException(400, "Invalid Zotero library type")
    if not library_id or not library_id.isdigit() or len(library_id) > 20:
        raise HTTPException(400, "Invalid Zotero library ID")
    return f"/{'users' if library_type == 'user' else 'groups'}/{library_id}"


def _clean_key(key: str, what: str) -> str:
    k = key.strip()
    if not _KEY_RE.fullmatch(k):
        raise HTTPException(400, f"Invalid Zotero {what} key")
    return k


class KeyRejected(HTTPException):
    """Zotero refused the key itself (401/403): revoked, deleted or missing rights; distinct from project permissions."""


def _raise_upstream(resp: httpx.Response, context: str) -> None:
    code = resp.status_code
    if code == 401:
        raise KeyRejected(401, "Zotero API key is invalid or revoked")
    if code == 403:
        raise KeyRejected(403, f"Zotero refused the API key for {context} (revoked or missing permission)")
    if code == 404:
        raise HTTPException(404, f"Zotero {context} not found")
    if code == 429:
        retry = resp.headers.get("Retry-After") or resp.headers.get("Backoff")
        headers = {"Retry-After": retry} if retry and retry.isdigit() else None
        raise HTTPException(429, "Zotero rate limit reached - try again shortly", headers=headers)
    if code >= 500:
        raise HTTPException(502, "Zotero service is temporarily unavailable")
    if code >= 400:
        raise HTTPException(502, f"Zotero API error ({code})")


async def _get(client: httpx.AsyncClient, path: str, *, params: dict[str, Any] | None = None,
               headers: dict[str, str] | None = None, context: str, allow_304: bool = False) -> httpx.Response:
    _check_backoff()
    try:
        resp = await client.get(path, params=params, headers=headers)
    except httpx.TimeoutException as exc:
        log.warning("zotero timeout (%s): %s", context, exc)
        raise HTTPException(504, "Zotero timed out - try again") from exc
    except httpx.HTTPError as exc:
        log.warning("zotero request failed (%s): %s", context, exc)
        raise HTTPException(502, "Could not reach Zotero") from exc
    _note_backoff(resp)
    if allow_304 and resp.status_code == 304:
        return resp
    if resp.status_code >= 400:
        _raise_upstream(resp, context)
    return resp


def _parse_int_header(resp: httpx.Response, name: str, default: int = 0) -> int:
    raw = resp.headers.get(name, "").strip()
    try:
        return int(raw)
    except ValueError:
        return default


def _as_dict(v: Any) -> dict[str, Any]:
    return v if isinstance(v, dict) else {}


def _json(resp: httpx.Response, context: str) -> Any:
    try:
        return resp.json()
    except ValueError as exc:
        raise HTTPException(502, f"Invalid {context} response from Zotero") from exc


def _has_read_access(access: Any) -> bool:
    if not isinstance(access, dict):
        return False
    user_acc = access.get("user")
    if isinstance(user_acc, dict) and user_acc.get("library"):
        return True
    groups = access.get("groups")
    if isinstance(groups, dict):
        for g in groups.values():
            if isinstance(g, dict) and g.get("library"):
                return True
    return False


async def verify_key(api_key: str) -> dict[str, Any]:
    """Validate an API key via GET /keys/current and return user metadata."""
    key = api_key.strip()
    if not key or len(key) > 200 or any(ord(c) < 33 or ord(c) > 126 for c in key):
        raise HTTPException(400, "Invalid Zotero API key format")
    async with _http_client(key) as client:
        resp = await _get(client, "/keys/current", context="API key")
    data = _json(resp, "key")
    if not isinstance(data, dict) or not data.get("userID"):
        raise HTTPException(502, "Unexpected Zotero key response")
    access = data.get("access", {})
    if not _has_read_access(access):
        raise HTTPException(403, "Zotero API key must allow read access to at least one library")
    return {
        "user_id": str(data["userID"]),
        "username": str(data.get("username") or ""),
        "access": access,
    }


async def list_groups(user_id: str, api_key: str) -> list[dict[str, Any]]:
    """List Zotero group libraries accessible to the user."""
    prefix = _prefix("user", user_id)
    out: list[dict[str, Any]] = []
    start = 0
    async with _http_client(api_key) as client:
        while start < MAX_GROUPS:
            resp = await _get(client, f"{prefix}/groups", params={"limit": PAGE_LIMIT, "start": start}, context="groups")
            try:
                rows = resp.json()
            except ValueError as exc:
                raise HTTPException(502, "Invalid groups response from Zotero") from exc
            if not isinstance(rows, list):
                break
            for row in rows:
                if not isinstance(row, dict) or row.get("id") is None:
                    continue
                gid = str(row["id"])
                data = _as_dict(row.get("data"))
                meta = _as_dict(row.get("meta"))
                out.append({
                    "id": gid,
                    "name": str(data.get("name") or f"Group {gid}"),
                    "type": str(data.get("type") or ""),
                    "num_items": int(meta.get("numItems") or 0),
                })
            total = _parse_int_header(resp, "Total-Results", len(rows))
            start += len(rows)
            if not rows or start >= total:
                break
    return out


async def list_collections(library_type: str, library_id: str, api_key: str) -> list[dict[str, Any]]:
    """List collections in a personal or group library."""
    prefix = _prefix(library_type, library_id)
    out: list[dict[str, Any]] = []
    start = 0
    async with _http_client(api_key) as client:
        while start < MAX_COLLECTIONS:
            resp = await _get(client, f"{prefix}/collections", params={"limit": PAGE_LIMIT, "start": start}, context="collections")
            try:
                rows = resp.json()
            except ValueError as exc:
                raise HTTPException(502, "Invalid collections response from Zotero") from exc
            if not isinstance(rows, list):
                break
            for row in rows:
                if not isinstance(row, dict) or not row.get("key"):
                    continue
                data = _as_dict(row.get("data"))
                meta = _as_dict(row.get("meta"))
                parent = data.get("parentCollection")
                out.append({
                    "key": str(row["key"]),
                    "name": str(data.get("name") or row["key"]),
                    "parent_key": str(parent) if isinstance(parent, str) and parent else "",
                    "num_items": int(meta.get("numItems") or 0),
                })
            total = _parse_int_header(resp, "Total-Results", len(rows))
            start += len(rows)
            if not rows or start >= total:
                break
    return out


async def export_biblatex(library_type: str, library_id: str, api_key: str, *,
                          collection_key: str = "", since_version: int = 0) -> dict[str, Any]:
    """Export top-level items of a library or collection as BibLaTeX, plus citekey -> item key/version.

    Uses If-Modified-Since-Version when since_version > 0 so unchanged libraries
    return quickly with 304 Not Modified.
    """
    prefix = _prefix(library_type, library_id)
    if collection_key:
        ck = _clean_key(collection_key, "collection")
        endpoint = f"{prefix}/collections/{ck}/items/top"
        ctx = f"collection {ck}"
    else:
        endpoint = f"{prefix}/items/top"
        ctx = "library"

    chunks: list[str] = []
    items: dict[str, dict[str, Any]] = {}
    seen_ids: set[str] = set()
    total_bytes = 0
    total_results = 0
    version = since_version
    start = 0

    async with _http_client(api_key) as client:
        while True:
            req_headers = {"If-Modified-Since-Version": str(since_version)} if start == 0 and since_version > 0 else None
            resp = await _get(
                client,
                endpoint,
                params={"format": "json", "include": "data,biblatex", "limit": PAGE_LIMIT, "start": start},
                headers=req_headers,
                context=ctx,
                allow_304=(start == 0 and since_version > 0),
            )
            if resp.status_code == 304:
                return {"unchanged": True, "biblatex": "", "version": since_version, "item_count": 0, "items": {}}
            raw_ver = resp.headers.get("Last-Modified-Version", "").strip()
            if not raw_ver.isdigit():
                raise HTTPException(502, "Invalid version header from Zotero")
            page_ver = int(raw_ver)
            raw_total = resp.headers.get("Total-Results", "").strip()
            if not raw_total.isdigit():
                raise HTTPException(502, "Missing Total-Results header from Zotero")
            page_total = int(raw_total)
            if start == 0:
                version = page_ver
                total_results = page_total
                if total_results > MAX_EXPORT_ITEMS:  # a partial mirror would look complete and hide the rest for good
                    raise HTTPException(413, f"This Zotero library has more than {MAX_EXPORT_ITEMS} items - link a collection instead")
            elif page_ver != version or page_total != total_results:  # pages from two library states
                raise HTTPException(409, "Zotero changed during the export - sync again")
            rows = _json(resp, "export")
            if not isinstance(rows, list):
                raise HTTPException(502, "Invalid export response from Zotero")
            if not rows and start < total_results:
                raise HTTPException(502, "Incomplete export response from Zotero")
            for row in rows:
                if not isinstance(row, dict) or not row.get("key") or not isinstance(row.get("data"), dict):
                    raise HTTPException(502, "Invalid export item from Zotero")
                item_id = str(row["key"])
                if item_id in seen_ids:
                    raise HTTPException(502, "Duplicate item in Zotero export")
                seen_ids.add(item_id)
                raw_type = row["data"].get("itemType")
                if not isinstance(raw_type, str) or not raw_type.strip():
                    raise HTTPException(502, "Invalid export item from Zotero")
                item_type = raw_type.strip()
                if item_type in ("attachment", "note", "annotation"):
                    continue
                chunk = str(row.get("biblatex") or "").strip()
                if not chunk:
                    raise HTTPException(502, "Missing BibLaTeX entry in Zotero export")
                citekey = _single_bib_key(chunk)
                if citekey in items:
                    raise HTTPException(422, f"Two Zotero entries use the citation key @{citekey} - give one another key in Zotero")
                chunk_bytes = len(chunk.encode("utf-8"))
                if total_bytes + chunk_bytes > MAX_BIB_TXT - 512:
                    raise HTTPException(413, "Zotero BibLaTeX export exceeds the 2 MB .bib file limit - sync a smaller collection instead")
                chunks.append(chunk)
                total_bytes += chunk_bytes + 2
                items[citekey] = {"key": item_id, "version": int(row.get("version") or 0), "biblatex": chunk}
            start += len(rows)
            if start > total_results:
                raise HTTPException(502, "Inconsistent export page count from Zotero")
            if total_results == start:
                break
            if start >= MAX_EXPORT_ITEMS:  # a partial mirror would look complete and hide the rest for good
                raise HTTPException(413, f"This Zotero library has more than {MAX_EXPORT_ITEMS} items - link a collection instead")

    return {
        "unchanged": False,
        "biblatex": ("\n\n".join(chunks) + "\n") if chunks else "",
        "version": version,
        "item_count": len(chunks),
        "items": items,
    }


def _format_authors(data: dict[str, Any], meta: dict[str, Any]) -> str:
    summary = meta.get("creatorSummary")
    if isinstance(summary, str) and summary.strip():
        return summary.strip()
    creators = data.get("creators")
    if not isinstance(creators, list):
        return ""
    names: list[str] = []
    for c in creators[:3]:
        if not isinstance(c, dict):
            continue
        name = str(c.get("name") or c.get("lastName") or "").strip()
        if name:
            names.append(name)
    if len(creators) > 3 and names:
        return f"{names[0]} et al."
    return ", ".join(names)


def _extract_year(data: dict[str, Any], meta: dict[str, Any]) -> str:
    for raw in (meta.get("parsedDate"), data.get("date")):
        if isinstance(raw, str) and raw:
            m = _YEAR_RE.search(raw)
            if m:
                return m.group(1)
    return ""


async def search_items(library_type: str, library_id: str, api_key: str, query: str, *,
                       collection_key: str = "", limit: int = 25) -> list[dict[str, Any]]:
    """Search top-level Zotero items by title, creator, or year."""
    prefix = _prefix(library_type, library_id)
    if collection_key:
        ck = _clean_key(collection_key, "collection")
        endpoint = f"{prefix}/collections/{ck}/items/top"
    else:
        endpoint = f"{prefix}/items/top"
    capped = max(1, min(limit, 50))
    params: dict[str, Any] = {
        "q": query.strip(),
        "qmode": "titleCreatorYear",
        "format": "json",
        "include": "data,biblatex",
        "limit": capped,
    }
    async with _http_client(api_key) as client:
        resp = await _get(client, endpoint, params=params, context="items")
    try:
        rows = resp.json()
    except ValueError as exc:
        raise HTTPException(502, "Invalid search response from Zotero") from exc
    if not isinstance(rows, list):
        return []
    hits: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict) or not row.get("key"):
            continue
        data = _as_dict(row.get("data"))
        item_type = str(data.get("itemType") or "")
        if item_type in ("attachment", "note", "annotation"):
            continue
        meta = _as_dict(row.get("meta"))
        bib = str(row.get("biblatex") or "")
        m = BIB_KEY_RE.search(bib)
        raw_creators = data.get("creators")
        creators_list: list[dict[str, Any]] = [
            {"role": str(c.get("creatorType") or "author"), "literal": bool(c.get("name")),
             "name": str(c.get("name") or "").strip(), "last": str(c.get("lastName") or "").strip(), "first": str(c.get("firstName") or "").strip()}
            for c in (raw_creators if isinstance(raw_creators, list) else [])
            if isinstance(c, dict) and str(c.get("creatorType") or "author") in zotero_bib.CREATORS
        ]
        if not creators_list and bib:
            parsed = zotero_bib.parse(bib)
            if parsed:
                creators_list = [
                    {"role": role, "literal": "name" in c, "name": c.get("name", ""), "last": c.get("lastName", ""), "first": c.get("firstName", "")}
                    for role in zotero_bib.CREATORS if role in parsed[0]["fields"]
                    for c in zotero_bib.names(parsed[0]["fields"][role], role)
                ]
        creators_list.sort(key=lambda c: zotero_bib.CREATORS.index(c["role"]))
        hits.append({
            "item_key": str(row["key"]),
            "citekey": m.group(1) if m else "",
            "title": str(data.get("title") or data.get("shortTitle") or row["key"]),
            "authors": _format_authors(data, meta),
            "creators": creators_list,
            "doi": str(data.get("DOI") or "").strip(),
            "year": _extract_year(data, meta),
            "item_type": item_type,
            "library_type": library_type,
            "library_id": library_id,
        })
    return hits


async def get_item_biblatex(library_type: str, library_id: str, item_key: str, api_key: str) -> dict[str, str]:
    """Fetch a single Zotero item formatted as BibLaTeX."""
    prefix = _prefix(library_type, library_id)
    ik = _clean_key(item_key, "item")
    async with _http_client(api_key) as client:
        resp = await _get(client, f"{prefix}/items/{ik}", params={"format": "biblatex"}, context=f"item {ik}")
    text = resp.text.strip()
    if not text:
        raise HTTPException(422, "Zotero item could not be exported as BibLaTeX")
    citekey = _single_bib_key(text)
    return {"citekey": citekey, "biblatex": text}


def can_write(access: Any, library_type: str, library_id: str) -> bool:
    """Write permission of a key (the access block of /keys/current) for one library."""
    access = _as_dict(access)
    if library_type == "user":
        return bool(_as_dict(access.get("user")).get("write"))
    groups = _as_dict(access.get("groups"))
    return bool(_as_dict(groups.get(library_id)).get("write") or _as_dict(groups.get("all")).get("write"))


async def _send(client: httpx.AsyncClient, method: str, path: str, body: Any, *, version: int | None = None,
                context: str, before_send: Callable[[], Awaitable[None]] | None = None,
                after_send: Callable[[], None] | None = None) -> httpx.Response:
    _check_backoff()
    headers = {"If-Unmodified-Since-Version": str(version)} if version is not None else {}
    req = client.build_request(method, path, json=body, headers=headers)
    if before_send is not None:  # the last check right before the bytes leave (they cannot be recalled after)
        await before_send()
    try:
        resp = await client.send(req)
    except httpx.TimeoutException as exc:
        raise HTTPException(504, "Zotero timed out - try again") from exc
    except httpx.HTTPError as exc:
        log.warning("zotero write failed (%s): %s", context, exc)
        raise HTTPException(502, "Could not reach Zotero") from exc
    if after_send is not None:  # response already arrived: never discard an acknowledged Zotero write during client cleanup
        after_send()
    _note_backoff(resp)
    if resp.status_code == 412:
        raise HTTPException(409, f"{context} changed in Zotero meanwhile - sync again")
    if resp.status_code == 403:
        raise KeyRejected(403, "Zotero API key has no write access to this library")
    if resp.status_code >= 400:
        _raise_upstream(resp, context)
    return resp


async def get_items(library_type: str, library_id: str, api_key: str, item_keys: list[str]) -> dict[str, dict[str, Any]]:
    """Current Zotero data of items by key (50 per request)."""
    prefix, out = _prefix(library_type, library_id), {}
    async with _http_client(api_key) as client:
        for i in range(0, len(item_keys), 50):
            keys = ",".join(_clean_key(k, "item") for k in item_keys[i:i + 50])
            resp = await _get(client, f"{prefix}/items", params={"itemKey": keys, "format": "json", "limit": 50}, context="items")
            rows = _json(resp, "items")
            for row in rows if isinstance(rows, list) else []:
                if isinstance(row, dict) and row.get("key"):
                    out[str(row["key"])] = {"version": int(row.get("version") or 0), "data": _as_dict(row.get("data"))}
    return out


_templates: dict[str, dict[str, Any]] = {}


async def item_template(item_type: str, api_key: str) -> dict[str, Any]:
    """Empty Zotero item of a type: its keys are the fields that type allows (cached, the schema rarely changes)."""
    if item_type not in _templates:
        async with _http_client(api_key) as client:
            resp = await _get(client, "/items/new", params={"itemType": item_type}, context=f"item type {item_type}")
        tpl = _as_dict(_json(resp, f"item type {item_type}"))
        if not tpl:
            raise HTTPException(502, f"Unexpected Zotero template for {item_type}")
        _templates[item_type] = tpl
    return _templates[item_type]


async def patch_item(library_type: str, library_id: str, api_key: str, item_key: str, version: int, fields: dict[str, Any],
                     *, before_send: Callable[[], Awaitable[None]] | None = None, after_send: Callable[[], None] | None = None) -> int:
    """Change some fields of an item unless it changed since `version`; returns the new item version."""
    path = f"{_prefix(library_type, library_id)}/items/{_clean_key(item_key, 'item')}"
    async with _http_client(api_key) as client:
        resp = await _send(client, "PATCH", path, fields, version=version, context=f"Item {item_key}",
                           before_send=before_send, after_send=after_send)
    return _parse_int_header(resp, "Last-Modified-Version", version)


async def create_items(library_type: str, library_id: str, api_key: str, items: list[dict[str, Any]],
                       *, before_send: Callable[[], Awaitable[None]] | None = None,
                       after_send: Callable[[], None] | None = None) -> tuple[list[dict[str, Any] | None], str]:
    """Create up to 50 items; returns key and version per item (None where Zotero refused it) and the first refusal."""
    async with _http_client(api_key) as client:
        resp = await _send(client, "POST", f"{_prefix(library_type, library_id)}/items", items, context="New items",
                           before_send=before_send, after_send=after_send)
    body = _as_dict(_json(resp, "create"))
    done, failed = _as_dict(body.get("successful")), _as_dict(body.get("failed"))
    made = []
    for i in range(len(items)):
        got = _as_dict(done.get(str(i)))
        made.append({"key": str(got["key"]), "version": int(got.get("version") or 0)} if got.get("key") else None)
    refusal = str(_as_dict(next(iter(failed.values()))).get("message") or "invalid item") if failed else ""
    if not refusal and any(m is None for m in made):
        refusal = "item was not created"
    return made, refusal
