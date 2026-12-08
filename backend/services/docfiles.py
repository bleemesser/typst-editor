"""File storage and path rules for project files (services/project_files.py).

Disk layout: <files>/<key>/<path>, the key being the project id and <path>
a relative "a/b/c.png" style path.
"""
from __future__ import annotations

import logging
import os
import secrets
from pathlib import Path
from typing import NamedTuple

from fastapi import HTTPException

from backend import deps
from backend.constants import MAX_FOLDER_DEPTH
from backend.services import resources

log = logging.getLogger("typst.main")


class FileEntry(NamedTuple):
    path: str  # relative posix path inside the tree ("a.png", "sub/b.typ")
    size: int
    mtime: float


class FileStore:
    """Project file bytes on local disk at <root>/<key>/<path>, written atomically."""

    def __init__(self, base: Path | None = None) -> None:
        self._base = base

    def _root(self) -> Path:
        if self._base is not None:
            return self._base
        return deps.get_files_dir()

    def doc_path(self, doc_id: str, path: str) -> Path:
        """Return the on-disk location, refusing paths outside the store."""
        root = (self._root() / doc_id).resolve()
        base = self._root().resolve()
        if root != base and base not in root.parents:
            raise HTTPException(400, "Bad doc")
        p = (root / Path(path)).resolve()
        if p != root and root not in p.parents:
            raise HTTPException(400, "Bad file name")
        return p

    def put(self, doc_id: str, path: str, data: bytes) -> int:
        """Write atomically through a hidden tmp sibling and return the size."""
        final = self.doc_path(doc_id, path)
        tmp = final.parent / f"{final.name}.tmp.{secrets.token_hex(8)}"
        try:
            tmp.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(data)
            os.replace(tmp, final)
        except OSError:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            raise
        return len(data)

    def get(self, doc_id: str, path: str) -> bytes:
        """Read a file. Raise FileNotFoundError when it is gone."""
        p = self.doc_path(doc_id, path)
        if not p.is_file():
            raise FileNotFoundError(path)
        return p.read_bytes()

    def delete(self, doc_id: str, path: str) -> bool:
        """Delete a file and its emptied folders. Return False when nothing was there."""
        p = self.doc_path(doc_id, path)
        try:
            p.unlink()
        except FileNotFoundError:
            return False
        # Folders exist only through their files: an empty one left behind would block a file of that name.
        root = self.doc_path(doc_id, "")
        for parent in p.parents:
            if parent == root:
                break
            try:
                parent.rmdir()
            except OSError:
                break
        return True

    def list(self, doc_id: str) -> list[FileEntry]:
        """List the files below a key, sorted, without hidden, tmp and symlinked entries."""
        d = self._root() / doc_id
        out: list[FileEntry] = []
        if not d.is_dir():
            return out
        try:
            walking = list(d.rglob("*"))
        except OSError:
            return out
        for p in walking:
            try:
                if p.is_symlink() or not p.is_file():
                    continue
                rel = p.relative_to(d).as_posix()
                if any(seg.startswith(".") for seg in rel.split("/")) or ".tmp." in p.name:
                    continue
                st = p.stat()
            except OSError:
                continue
            out.append(FileEntry(rel, st.st_size, st.st_mtime))
        out.sort()
        return out

store = FileStore()


def file_type(path: str) -> str:
    return Path(path).suffix.lower()


def safe_name(name: str, *, new: bool = False) -> str:
    # Relative "a/b/c.png" paths (new) and flat names (old callers, MCP)
    # share this check: segments are sanitized like before, ".." and
    # absolute paths are rejected. Attachments may have any extension.
    raw = (name or "").strip().replace("\\", "/")
    segs = raw.split("/")
    if any(s == ".." for s in segs):
        raise HTTPException(400, "Unsupported file type or path")
    parts = []
    for s in segs:
        if s in ("", "."):
            continue
        n = resources.clean_segment(s)
        if not n:
            raise HTTPException(400, "Unsupported file type or path")
        parts.append(n)
    if not parts:
        raise HTTPException(400, "Unsupported file type or path")
    n = "/".join(parts)
    if ".tmp." in n:
        raise HTTPException(400, "Reserved name")
    if new:
        check_depth(n)
    return n


def check_depth(path: str) -> str:
    """New names may nest at most MAX_FOLDER_DEPTH folders ("a/b/file.typ").
    Older deeper paths (ZIP imports) stay readable; only new writes are held to it."""
    if path.strip("/").count("/") > MAX_FOLDER_DEPTH:
        raise HTTPException(400, f"Folders can be nested at most {MAX_FOLDER_DEPTH} levels deep")
    return path


def safe_rename_target(raw: str, old: str) -> str:
    """Validate a rename target without trapping legacy-deep entries.

    A rename may keep an existing legacy depth, but never add a level beyond
    MAX_FOLDER_DEPTH relative to the source path. New paths still pass the
    normal sanitizer; only the depth check is relaxed for legacy sources.
    """
    target = safe_name(raw)
    depth = target.strip("/").count("/")
    if depth > max(MAX_FOLDER_DEPTH, old.strip("/").count("/")):
        raise HTTPException(400, f"Folders can be nested at most {MAX_FOLDER_DEPTH} levels deep")
    return target
