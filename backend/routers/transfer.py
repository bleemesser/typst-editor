"""Short-lived upload and download links for agents: big files stay out of the model's context.

A link is a random token held in memory; it carries the identity and rights of the key that asked.
Downloads hold the already rendered bytes, uploads are one-shot writes to a path.
"""
from __future__ import annotations

import asyncio
import secrets
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Request, Response

from backend import db, deps
from backend.constants import UPLOAD_MAX
from backend.mcp_fs import Ctx

router = APIRouter()

TTL = 300.0
MAX_LINKS = 50
MAX_BYTES = 150 * 1024 * 1024


@dataclass
class Link:
    ctx: Ctx
    expires: float
    path: str = ""  # upload target
    package: str = ""
    name: str = ""  # download file name
    mime: str = ""
    data: bytes = b""
    key_id: str = ""  # uploads: the API key that asked, checked again on use


_links: dict[str, Link] = {}


def _sweep() -> None:
    now = time.monotonic()
    for t in [t for t, lk in _links.items() if lk.expires < now]:
        _links.pop(t)


def _add(link: Link) -> str:
    _sweep()
    if len(_links) >= MAX_LINKS or sum(len(lk.data) for lk in _links.values()) + len(link.data) > MAX_BYTES:
        raise HTTPException(429, {"code": "busy", "message": "Too many open transfer links; use them or wait a few minutes"})
    token = secrets.token_urlsafe(24)
    _links[token] = link
    return token


def offer_download(ctx: Ctx, name: str, mime: str, data: bytes) -> str:
    return _add(Link(ctx, time.monotonic() + TTL, name=name, mime=mime, data=data))


def offer_upload(ctx: Ctx, path: str, key_id: str, package: str = "") -> str:
    """Offer a one-shot upload link to `path` with the rights of the API key `key_id`."""
    return _add(Link(ctx, time.monotonic() + TTL, path=path, package=package, key_id=key_id))


def _key_live(key_id: str) -> bool:
    con = db.connect()
    try:
        row = con.execute("SELECT revoked, expires_at FROM api_keys WHERE id=?", (key_id,)).fetchone()
    finally:
        con.close()
    if not row or row["revoked"]:
        return False
    if not row["expires_at"]:
        return True
    try:
        exp = datetime.fromisoformat(row["expires_at"])
    except ValueError:
        return False
    return (exp if exp.tzinfo else exp.replace(tzinfo=UTC)) > datetime.now(UTC)


@router.get("/api/transfer/{token}")
def download(token: str, req: Request) -> Response:
    deps.limited(req, "file_read")
    _sweep()
    link = _links.get(token)
    if not link or not link.name:
        raise HTTPException(404, "Link expired or unknown")
    return Response(link.data, media_type=link.mime or "application/octet-stream",
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(link.name)}", "X-Content-Type-Options": "nosniff",
                             "Cache-Control": "no-store"})


@router.put("/api/transfer/{token}")
async def upload(token: str, req: Request) -> dict:
    from backend import mcp_fs

    deps.limited(req, "files")
    _sweep()
    link = _links.pop(token, None)  # taken before the body arrives: a second PUT with the same token finds nothing
    if not link or not link.path or not await asyncio.to_thread(_key_live, link.key_id):
        raise HTTPException(404, "Link expired or unknown")
    body = await deps.read_capped_body(req, UPLOAD_MAX)
    import base64

    return await mcp_fs.write(link.ctx, link.path, content_base64=base64.b64encode(body).decode(), force=True, package=link.package)
