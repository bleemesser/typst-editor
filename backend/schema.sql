-- users/sessions replace accounts.json + sessions.jsonl. Rest: docs, shares, comments.

CREATE TABLE IF NOT EXISTS users (
    name TEXT PRIMARY KEY,
    hash TEXT NOT NULL,
    avatar TEXT NOT NULL DEFAULT '', -- base64 PNG (64px, scaled by frontend)
    migration_bytes INTEGER NOT NULL DEFAULT 0,
    spell_language TEXT NOT NULL DEFAULT 'auto',
    oidc_issuer TEXT NOT NULL DEFAULT '',
    oidc_sub TEXT NOT NULL DEFAULT '',
    git_email TEXT NOT NULL DEFAULT '', -- commit trailer address for projects with Git
    git_token TEXT NOT NULL DEFAULT '' -- encrypted default push token, see project_git.seal
);

CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    username TEXT NOT NULL REFERENCES users(name) ON DELETE CASCADE,
    expires TEXT NOT NULL,
    os TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS docs (
    id TEXT PRIMARY KEY,
    owner TEXT NOT NULL REFERENCES users(name) ON DELETE CASCADE,
    title TEXT NOT NULL DEFAULT 'New Document',
    content TEXT NOT NULL DEFAULT '',
    yjs BLOB, -- CRDT update bytes (identities!): never rebuild from text, else duplicated text
    folder TEXT NOT NULL DEFAULT '', -- folder in the sidebar ('' = top level)
    trashed INTEGER NOT NULL DEFAULT 0, -- trash: 1 = trashed, 2nd delete = permanent
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_docs_owner ON docs(owner);

CREATE INDEX IF NOT EXISTS idx_docs_updated ON docs(updated_at);

CREATE TABLE IF NOT EXISTS shares (
    doc_id TEXT NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
    username TEXT NOT NULL REFERENCES users(name) ON DELETE CASCADE,
    role TEXT NOT NULL DEFAULT 'reviewer',
    PRIMARY KEY (doc_id, username)
);
CREATE INDEX IF NOT EXISTS idx_shares_doc ON shares(doc_id);

-- parent_id NULL = top-level comment, else reply (mini chat). anchor = 1-based line number.
CREATE TABLE IF NOT EXISTS comments (
    id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
    username TEXT NOT NULL,
    anchor INTEGER NOT NULL DEFAULT 1,
    quote TEXT NOT NULL DEFAULT '', -- marked span: moves along, gone = thread gone
    text TEXT NOT NULL DEFAULT '',
    parent_id TEXT NULL REFERENCES comments(id) ON DELETE CASCADE,
    resolved INTEGER NOT NULL DEFAULT 0, -- done flag (db.py migrates legacy rows)
    author TEXT NOT NULL DEFAULT '', -- display name override (MCP: API key name, else '')
    suggestion_old TEXT,
    replacement TEXT,
    suggestion_status TEXT NOT NULL DEFAULT '',
    package_id TEXT NOT NULL DEFAULT '', -- non-empty: comment scoped to a change package, hidden in live doc
    anchor_quote TEXT,
    anchor_range TEXT,
    replaces_id TEXT,
    deleted INTEGER NOT NULL DEFAULT 0,
    resolve INTEGER, -- proposed comment change: done state to set, NULL = unchanged
    created_at TEXT NOT NULL,
    path TEXT NOT NULL DEFAULT '' -- non-empty: comment on this project file (module), doc_id = where it was written
);
CREATE INDEX IF NOT EXISTS idx_comments_doc ON comments(doc_id);

-- folders: created explicitly (even empty), kind 'doc' or 'tpl'. Docs/templates carry the name as attribute.
CREATE TABLE IF NOT EXISTS folders (
    owner TEXT NOT NULL REFERENCES users(name) ON DELETE CASCADE,
    kind TEXT NOT NULL DEFAULT 'doc',
    name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (owner, kind, name)
);
CREATE TABLE IF NOT EXISTS invites (
    -- link invites: token -> doc + role.
    token TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
    role TEXT NOT NULL DEFAULT 'reviewer',
    created_at TEXT NOT NULL
);

-- history: snapshots per doc (restore + diff).
CREATE TABLE IF NOT EXISTS snapshots (
    id TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
    content TEXT NOT NULL DEFAULT '',
    label TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_snapshots_doc ON snapshots(doc_id, created_at);

-- templates: global per account, not per document.
CREATE TABLE IF NOT EXISTS templates (
    owner TEXT NOT NULL REFERENCES users(name) ON DELETE CASCADE,
    name TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    line TEXT NOT NULL DEFAULT '',
    folder TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (owner, name)
);

-- api_keys: MCP/agent access. Only the sha256 hash is stored, the secret is
-- shown once at creation. role caps doc_role() (min), never owner/admin.
CREATE TABLE IF NOT EXISTS api_keys (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL REFERENCES users(name) ON DELETE CASCADE,
    name TEXT NOT NULL DEFAULT '',
    prefix TEXT NOT NULL DEFAULT '',
    key_hash TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL DEFAULT 'editor',
    mode TEXT NOT NULL DEFAULT 'auto', -- auto: propose in shared projects, else direct
    scope_project TEXT NOT NULL DEFAULT '', -- '' = all projects; else the only project the key sees
    scope_folder TEXT NOT NULL DEFAULT '', -- '' = whole project; else changes only inside this folder
    expires_at TEXT NOT NULL DEFAULT '',
    last_used TEXT NOT NULL DEFAULT '',
    revoked INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);

-- agent_log: what a key did (newest 500 per key), shown next to the key in Settings.
CREATE TABLE IF NOT EXISTS agent_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    key_id TEXT NOT NULL,
    tool TEXT NOT NULL,
    path TEXT NOT NULL DEFAULT '',
    ok INTEGER NOT NULL DEFAULT 1,
    at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_log_key ON agent_log(key_id, id);
CREATE INDEX IF NOT EXISTS idx_api_keys_hash ON api_keys(key_hash);
CREATE INDEX IF NOT EXISTS idx_api_keys_user ON api_keys(username);

CREATE TABLE IF NOT EXISTS agent_profiles (
    key_id TEXT PRIMARY KEY REFERENCES api_keys(id) ON DELETE CASCADE,
    display_name TEXT NOT NULL,
    webhook TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS agent_inbox (
    id TEXT PRIMARY KEY,
    key_id TEXT NOT NULL REFERENCES api_keys(id) ON DELETE CASCADE,
    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    doc_id TEXT NOT NULL, package_id TEXT NOT NULL, ref TEXT NOT NULL,
    type TEXT NOT NULL, actor TEXT NOT NULL, text TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_inbox ON agent_inbox(key_id, created_at);

-- login_tokens: reusable, long-lived ?token= links. Only the sha256 hash is
-- stored; the URL secret is shown once at creation and stays revocable.
CREATE TABLE IF NOT EXISTS login_tokens (
    id TEXT PRIMARY KEY,
    username TEXT NOT NULL REFERENCES users(name) ON DELETE CASCADE,
    token_hash TEXT NOT NULL UNIQUE,
    last_used TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_login_tokens_hash ON login_tokens(token_hash);
CREATE INDEX IF NOT EXISTS idx_login_tokens_user ON login_tokens(username);

-- FTS5 index over docs(title, content) for /api/search + MCP search.
-- External-content table keyed by docs.rowid (docs.id is TEXT, so FTS
-- content-sync is not an option); triggers keep it in sync. Fresh DBs get
-- it from here, existing DBs via db.py _migrate_v12 (same DDL + rebuild).
CREATE VIRTUAL TABLE IF NOT EXISTS docs_fts USING fts5(title, content, tokenize='unicode61');
CREATE TRIGGER IF NOT EXISTS docs_fts_ai AFTER INSERT ON docs BEGIN
  INSERT INTO docs_fts(rowid, title, content) VALUES (new.rowid, new.title, new.content);
END;
CREATE TRIGGER IF NOT EXISTS docs_fts_ad AFTER DELETE ON docs BEGIN
  DELETE FROM docs_fts WHERE rowid=old.rowid;
END;
CREATE TRIGGER IF NOT EXISTS docs_fts_au AFTER UPDATE ON docs
  WHEN old.title IS NOT new.title OR old.content IS NOT new.content BEGIN
  DELETE FROM docs_fts WHERE rowid=old.rowid;
  INSERT INTO docs_fts(rowid, title, content) VALUES (new.rowid, new.title, new.content);
END;

-- notifications: written by services/notifications.py, read by routers/notifications.py. No FK to
-- docs on purpose: the inbox keeps its text snapshot after doc delete.
CREATE TABLE IF NOT EXISTS notifications (
    id TEXT PRIMARY KEY,
    recipient TEXT NOT NULL,
    type TEXT NOT NULL DEFAULT '',
    doc_id TEXT NOT NULL DEFAULT '',
    text TEXT NOT NULL DEFAULT '',
    is_read INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    project_id TEXT NOT NULL DEFAULT '',  -- inbox: where the item belongs
    ref TEXT NOT NULL DEFAULT '',         -- comment id / proposal id to jump to
    actor TEXT NOT NULL DEFAULT ''        -- who caused it
);
CREATE INDEX IF NOT EXISTS idx_notifications_recipient ON notifications(recipient, created_at);

-- read_tokens: token-hash -> doc for account-less reading
-- (routers/readmode.py, API only). Revoke = DELETE the row.
CREATE TABLE IF NOT EXISTS read_tokens (
    token_hash TEXT PRIMARY KEY,
    doc_id TEXT NOT NULL REFERENCES docs(id) ON DELETE CASCADE,
    hint TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_read_tokens_doc ON read_tokens(doc_id);

CREATE TABLE IF NOT EXISTS projects (
 id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES users(name) ON DELETE CASCADE,
 title TEXT NOT NULL, created_at TEXT NOT NULL, archived INTEGER NOT NULL DEFAULT 0,
 main_doc TEXT NOT NULL DEFAULT '', -- the main document (docs.id), '' none
 UNIQUE(owner, title) -- legacy constraint; migration v19 adds idx_projects_owner_title_nocase
);
-- project_invites: link invites into a whole project (token hash -> project + role), multi-use until expiry/revoke.
CREATE TABLE IF NOT EXISTS project_invites (
 token TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
 role TEXT NOT NULL DEFAULT 'reviewer', hint TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
);
-- file_rooms: live Yjs state of a project text file, valid for the file version it was saved with.
CREATE TABLE IF NOT EXISTS file_rooms (
 project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE, path TEXT NOT NULL,
 yjs BLOB NOT NULL, version TEXT NOT NULL DEFAULT '', PRIMARY KEY(project_id, path)
);
CREATE TABLE IF NOT EXISTS project_members (
 project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
 username TEXT NOT NULL REFERENCES users(name) ON DELETE CASCADE,
 role TEXT NOT NULL CHECK(role IN ('editor','reviewer')),
 PRIMARY KEY(project_id, username)
);
-- project_files: one file tree per project, bytes on disk at <files>/<project_id>/<path>.
-- Quota and listings read this table, never the filesystem. version = sha256(bytes)[:16].
CREATE TABLE IF NOT EXISTS project_files (
 project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
 path TEXT NOT NULL, size INTEGER NOT NULL DEFAULT 0, mtime REAL NOT NULL DEFAULT 0,
 type TEXT NOT NULL DEFAULT '', version TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL,
 PRIMARY KEY(project_id, path)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_project_files_nocase ON project_files(project_id, path COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS project_folders (
 project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
 path TEXT NOT NULL, created_at TEXT NOT NULL,
 PRIMARY KEY(project_id, path)
);

CREATE TABLE IF NOT EXISTS project_snapshots (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
 content TEXT NOT NULL, label TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
 kind TEXT NOT NULL DEFAULT 'manual', -- 'auto' (system, pruned by retention) vs 'manual' (never auto-pruned)
 author TEXT NOT NULL DEFAULT '', -- who saved it ('' = system/older)
 summary TEXT NOT NULL DEFAULT '', -- changed entries since the previous version
 editors TEXT NOT NULL DEFAULT '', -- comma-separated users who wrote since the previous version
 commit_hash TEXT NOT NULL DEFAULT '' -- Git commit holding this version ('' = not committed)
);

-- project_versioning: automatic version rules and the optional Git mirror. A missing row = defaults.
CREATE TABLE IF NOT EXISTS project_versioning (
 project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
 auto_minutes INTEGER NOT NULL DEFAULT 30, auto_keep INTEGER NOT NULL DEFAULT 15,
 auto INTEGER NOT NULL DEFAULT 1, -- 0: only versions saved by hand
 git INTEGER NOT NULL DEFAULT 0, git_head TEXT NOT NULL DEFAULT '', -- created_at of the last committed version
 remote TEXT NOT NULL DEFAULT '', branch TEXT NOT NULL DEFAULT 'main', token TEXT NOT NULL DEFAULT '', -- Fernet-encrypted with DATA_DIR/.secret_key
 push INTEGER NOT NULL DEFAULT 0, push_status TEXT NOT NULL DEFAULT '', pushed_at TEXT NOT NULL DEFAULT '',
 pushed_hash TEXT NOT NULL DEFAULT '' -- last commit the remote branch is known to have
);

CREATE TABLE IF NOT EXISTS trash_entries (
 id TEXT PRIMARY KEY, owner TEXT NOT NULL REFERENCES users(name) ON DELETE CASCADE,
 kind TEXT NOT NULL, project_id TEXT NOT NULL DEFAULT '', doc_id TEXT NOT NULL DEFAULT '',
 name TEXT NOT NULL, content BLOB NOT NULL, line TEXT NOT NULL DEFAULT '',
 folder TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_trash_owner ON trash_entries(owner, created_at);

CREATE TABLE IF NOT EXISTS suggestion_packages (
 id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
 author TEXT NOT NULL REFERENCES users(name) ON DELETE CASCADE, author_name TEXT NOT NULL DEFAULT '', title TEXT NOT NULL,
 files TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 1, accepted INTEGER NOT NULL DEFAULT 0,
 created_at TEXT NOT NULL, updated_at TEXT NOT NULL
);

-- project_watch: per user and project, how much reaches the inbox
-- (mentions < proposals (default) < all). seen_at = when the user last looked at the changes.
CREATE TABLE IF NOT EXISTS project_watch (
 project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
 username TEXT NOT NULL REFERENCES users(name) ON DELETE CASCADE,
 level TEXT NOT NULL CHECK(level IN ('mentions','proposals','all')),
 seen_at TEXT NOT NULL DEFAULT '',
 PRIMARY KEY(project_id, username)
);

-- zotero_accounts: per-user Zotero API key (Fernet-encrypted with DATA_DIR/.secret_key).
CREATE TABLE IF NOT EXISTS zotero_accounts (
 username TEXT PRIMARY KEY REFERENCES users(name) ON DELETE CASCADE,
 zotero_user_id TEXT NOT NULL,
 zotero_username TEXT NOT NULL DEFAULT '',
 api_key_enc TEXT NOT NULL,
 connected_at TEXT NOT NULL,
 access TEXT NOT NULL DEFAULT '{}',   -- permission block of the key (/keys/current)
 key_error TEXT NOT NULL DEFAULT ''   -- set when Zotero rejected the key, cleared by a working sync
);

-- zotero_links: project .bib files linked to a Zotero personal/group library or collection.
CREATE TABLE IF NOT EXISTS zotero_links (
 project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
 path TEXT NOT NULL,
 linked_by TEXT NOT NULL REFERENCES users(name) ON DELETE CASCADE,
 library_type TEXT NOT NULL CHECK(library_type IN ('user', 'group')),
 library_id TEXT NOT NULL,
 library_name TEXT NOT NULL DEFAULT '',
 collection_key TEXT NOT NULL DEFAULT '',
 collection_name TEXT NOT NULL DEFAULT '',
 last_version INTEGER NOT NULL DEFAULT 0,
 last_synced_at TEXT NOT NULL DEFAULT '',
 last_file_version TEXT NOT NULL DEFAULT '',
 auto_sync INTEGER NOT NULL DEFAULT 1,      -- background sync every few minutes
 direction TEXT NOT NULL DEFAULT 'pull',    -- 'pull' (Zotero -> file) or 'both' (local edits go to Zotero too)
 last_error TEXT NOT NULL DEFAULT '',
 items TEXT NOT NULL DEFAULT '',            -- JSON citekey -> {k: item key, v: item version, h: digest} of the last sync ('' = no baseline yet)
 PRIMARY KEY(project_id, path)
);
CREATE INDEX IF NOT EXISTS idx_zotero_links_project ON zotero_links(project_id);
