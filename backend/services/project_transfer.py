"""Explicit copies and moves of documents and files between projects."""
from __future__ import annotations

import posixpath
from contextlib import ExitStack

from fastapi import HTTPException

from backend import config, db, sync
from backend.services import project_files, projects, quota, resources, tree
from backend.services.docfiles import safe_name


def transfer(source: str, target: str, kind: str, doc_id: str, name: str,
             target_name: str, move: bool, user: str, duplicate: bool = False,
             target_folder: str | None = None, lang: str = "en") -> dict:
    """kind 'document': doc_id (target_name = title, target_folder); the project files it reaches come along
    into another project unless the same bytes are already there. kind 'file': name = project path, target_name
    = path in the target project."""
    new_id = db.new_id('d_') if kind == 'document' and not move else doc_id
    folder: str | None = None
    if target_folder is not None:
        folder = (target_folder or '').strip().strip('/')
        if folder:
            folder = safe_name(folder + '/x', new=True)[:-2]
    backups: project_files.Backups = {}
    source_owner = target_owner = ''
    with ExitStack() as locks:
        for pid in sorted({source, target}):
            locks.enter_context(project_files.lock(pid))
        try:
            with db.tx() as con:
                projects.require(con, source, user, edit=move)
                projects.require(con, target, user, edit=True)
                source_owner = project_files.owner_of(con, source)
                target_owner = project_files.owner_of(con, target)
                if move and source_owner != target_owner and user != source_owner:
                    raise HTTPException(403, 'Only the source owner can move content to another owner')
                copies: dict[str, bytes] = {}
                if kind == 'document':
                    d = con.execute('SELECT * FROM docs WHERE id=? AND project_id=? AND trashed=0', (doc_id, source)).fetchone()
                    if not d:
                        raise HTTPException(404, 'Document not found')
                    dest_folder = d['folder'] if folder is None else folder
                    if duplicate:
                        tree.require_parent_free(con, target, tree.doc_path(dest_folder, d['title']))
                        number = 1
                        target_name = resources.copy_name(d['title'], number, lang=lang)
                        while tree.taken(con, target, tree.doc_path(dest_folder, target_name)):
                            number += 1
                            if number > tree.FREE_NAME_TRIES:
                                raise HTTPException(409, 'No free name left in the target folder')
                            target_name = resources.copy_name(d['title'], number, lang=lang)
                    title = tree.clean_title(target_name or d['title'])
                    if tree.taken(con, target, tree.doc_path(dest_folder, title), doc_id=doc_id if move else ''):
                        raise HTTPException(409, 'Name already exists in target folder')
                    live = sync.room_snapshot(doc_id)
                    yjs, text = live if live is not None else (d['yjs'], d['content'])
                    if source != target:
                        paths = {r[0] for r in con.execute('SELECT path FROM project_files WHERE project_id=?', (source,))}
                        for path in sorted(resources.reachable(paths, project_files.texts(con, source), d['folder'], text)):
                            data = project_files.read(source, path)
                            there = con.execute('SELECT version FROM project_files WHERE project_id=? AND path=? COLLATE NOCASE', (target, path)).fetchone()
                            if there and there[0] != project_files.version(data):
                                raise HTTPException(409, f'File name conflict in the target project: {path}')
                            if not there:
                                copies[path] = data
                    if (not move or source_owner != target_owner) and con.execute('SELECT COUNT(*) FROM docs WHERE owner=?', (target_owner,)).fetchone()[0] >= config.load().MAX_DOCS_PER_USER:
                        raise HTTPException(400, 'Too many docs')
                    now = db.now_iso()
                    if move:
                        if source != target:
                            projects.keep_file_comments(con, doc_id)
                            con.execute("DELETE FROM comments WHERE doc_id=? AND path<>''", (doc_id,))  # no other document took them: they stay with the old project's files, never travel
                        con.execute('UPDATE docs SET project_id=?,owner=?,title=?,folder=?,content=?,yjs=?,updated_at=? WHERE id=?', (target, target_owner, title, dest_folder, text, yjs, now, doc_id))
                        if source_owner != target_owner:  # the new owner never shared it: old grants end here
                            con.execute('DELETE FROM shares WHERE doc_id=?', (doc_id,))
                            con.execute('DELETE FROM read_tokens WHERE doc_id=?', (doc_id,))
                        if source != target:
                            con.execute('DELETE FROM invites WHERE doc_id=?', (doc_id,))
                            con.execute("DELETE FROM comments WHERE doc_id=? AND package_id<>''", (doc_id,))  # the old project's proposals stay there
                    else:
                        con.execute('INSERT INTO docs(id,owner,title,content,folder,project_id,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?)', (new_id, target_owner, title, text, dest_folder, target, now, now))
                    tree.adopt_main(con, target, new_id)
                else:
                    name = project_files.clean(name, new=False)
                    if duplicate:
                        number = 1
                        target_name = resources.copy_name(name, number, lang=lang)
                        while tree.taken(con, target, target_name):
                            number += 1
                            if number > tree.FREE_NAME_TRIES:
                                raise HTTPException(409, 'No free name left in the target folder')
                            target_name = resources.copy_name(name, number, lang=lang)
                    target_name = project_files.clean(target_name or name)
                    if (source, name) == (target, target_name):
                        raise HTTPException(409, 'Choose another target name')
                    if tree.taken(con, target, target_name, file=name if source == target and move else ''):
                        raise HTTPException(409, 'Name already exists in target project')
                    copies[target_name] = project_files.remove(con, source, name, backups) if move else project_files.read(source, name)
                for path, data in copies.items():
                    project_files.put(con, target, path, data, backups)
                quota.check_quota(target_owner, 0, con)
        except Exception:
            project_files.undo(backups)
            raise
    projects.notify(source)
    if target != source:
        projects.notify(target)
    return {'doc_id': new_id if kind == 'document' else '', 'name': title if kind == 'document' else target_name}


def _reached(con, source: str, folder: str, text: str) -> list[str]:
    paths = {r[0] for r in con.execute('SELECT path FROM project_files WHERE project_id=?', (source,))}
    return sorted(resources.reachable(paths, project_files.texts(con, source), folder, text))


def preview(source: str, target: str, kind: str, doc_id: str, name: str, target_name: str, move: bool, user: str,
            target_folder: str | None = None) -> dict:
    """Return what a transfer would do: {conflicts: [path], brings: [path], broken: [{in, ref}]}.

    `conflicts` are target paths already taken (or files that differ), `brings` the files a document takes along,
    `broken` (moves only) the references in the source project that would stop resolving.
    """
    con = db.connect()
    try:
        projects.require(con, source, user, note=False)
        projects.require(con, target, user, edit=True, note=False)
        dest = (target_folder or '').strip().strip('/') if target_folder is not None else None
        conflicts: list[str] = []
        brings: list[str] = []
        moving: dict[str, str] = {}
        if kind == 'document':
            d = con.execute('SELECT * FROM docs WHERE id=? AND project_id=? AND trashed=0', (doc_id, source)).fetchone()
            if not d:
                raise HTTPException(404, 'Document not found')
            folder = d['folder'] if dest is None else dest
            new = tree.doc_path(folder, tree.strip_typ(target_name) or d['title'])
            if (hit := tree.taken(con, target, new, doc_id=doc_id if move else '')) and (source, tree.doc_path(d['folder'], d['title'])) != (target, new):
                conflicts.append(hit)
            if source != target:
                for path in _reached(con, source, d['folder'], project_files.doc_text(doc_id, d['content'])):
                    there = con.execute('SELECT version FROM project_files WHERE project_id=? AND path=? COLLATE NOCASE', (target, path)).fetchone()
                    if there and there[0] != project_files.version(project_files.read(source, path)):
                        conflicts.append(path)
                    elif not there:
                        brings.append(path)
            moving[tree.doc_path(d['folder'], d['title'])] = new
        else:
            base = name.strip('/')
            if kind == 'folder':
                below = sorted(p for p in project_files.all_paths(con, source) if p.startswith(base + '/'))
                root = (dest if dest is not None else (target_name or posixpath.basename(base))).strip('/')
                if dest is not None:
                    root = posixpath.join(dest, target_name or posixpath.basename(base))
                for p in below:
                    moving[p] = posixpath.join(root, p[len(base) + 1:])
            else:
                moving[base] = (target_name or base).strip('/')
            for old, new in moving.items():
                if (hit := tree.taken(con, target, new)) and not (source == target and hit == old):
                    conflicts.append(hit)
        broken: list[dict] = []
        if move and source != target:
            for items in project_files.quoting(con, source, set(moving)).values():
                broken += [x for x in items if x['in'] not in moving]
        return {'conflicts': sorted(set(conflicts)), 'brings': brings, 'broken': broken}
    finally:
        con.close()
