"""Private Unix-socket worker. Only project bytes and render options cross the boundary."""

from collections.abc import Callable

import msgpack
from fastapi import Body, FastAPI, HTTPException, Response

from backend import render

app = FastAPI(openapi_url=None)
OPERATIONS: dict[str, Callable[..., object]] = {
    "version": render._typst_tag,
    "pngs": render._compile_pngs,
    "export": render._compile_export_doc,
    "check": render._check_source,
}


@app.get("/healthz")
def health():
    if render._typst_tag() == "unknown":
        raise HTTPException(503, "Typst CLI unavailable")
    return {"ok": True}


@app.post("/{operation}")
def compile_doc(operation: str, body: bytes = Body(media_type="application/octet-stream")):
    if operation not in OPERATIONS:
        raise HTTPException(404)
    result = OPERATIONS[operation](*msgpack.unpackb(body))
    return Response(msgpack.packb(result), media_type="application/octet-stream")
