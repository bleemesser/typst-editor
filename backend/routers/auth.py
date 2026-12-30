"""Account routes: login, registration, sessions, API keys, profile."""
from __future__ import annotations

import base64
import hmac
import logging
import re
import shutil
import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status

from backend import auth, config, db, deps, ratelimit, sync
from backend.constants import KEYS_MAX, MAX_PW, MIN_PW, NAME_RE
from backend.routers import share
from backend.schemas import (
    AvatarSet,
    GitEmail,
    GitToken,
    KeyCreate,
    KeyUpdate,
    Login,
    LoginToken,
    NameChange,
    Preferences,
    PwChange,
    PwOnly,
    Register,
)
from backend.services import agents, project_git
from backend.services import quota as quota_svc
from backend.services.apikeys import KEY_ROLES, mint_api_key
from backend.services.locks import _named_lock
from backend.services.proxy import _proxy_trusted

log = logging.getLogger("typst.main")

router = APIRouter()


def _invite_ok(invite: str, token: str) -> bool:
    """Constant-time invite check; False for empty/non-ASCII (no 500)."""
    try:
        return bool(token) and bool(invite) and hmac.compare_digest(invite.encode(), token.encode())
    except Exception as e:
        log.warning("invite check failed: %s", e)
        return False


@router.post("/api/login")
def login(b: Login, res: Response, req: Request) -> dict:
    name = b.username.strip()
    deps.limited(req, "login")
    if config.load().DISABLE_PASSWORD_LOGIN:
        raise HTTPException(403, "Password login disabled")
    # failures per account and client network: a stranger elsewhere cannot lock the account out
    lim, win = deps.rate("login")
    failures = f"login:fail:{name.lower()}:{deps.client_net(req)}"
    if ratelimit.blocked(failures, lim, win):
        raise HTTPException(429, "Too many requests - try again shortly")
    token = auth.create_session(name, b.password, auth.detect_os(req.headers))
    if not token:
        ratelimit.allow(failures, lim, win)
        log.warning("login failed")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid login")
    set_cookie(res, req, token)
    return {"user": auth.verify_session(token) or name}


@router.post("/api/login/token")
def login_with_token(b: LoginToken, res: Response, req: Request) -> dict:
    """Exchange a persistent URL login token for a session cookie.

    The URL token stays in the address bar: every reload re-validates it,
    and an existing session for the same user is reused (no session churn).
    A session of another user is replaced only with `switch` (409 otherwise), so a
    crafted link cannot sign a visitor into someone else's account silently.
    """
    deps.limited(req, "auth")  # part of every boot: the 10/min login bucket would throttle reloads
    current = auth.verify_session(deps.session_token(req))
    hit = auth.verify_login_token(b.token)
    if not hit:
        log.warning("login-link failed")
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid login")
    user = hit["username"]
    if current and current != user and not b.switch:
        raise HTTPException(409, {"code": "other_session", "current": current, "user": user})
    if current != user:
        set_cookie(res, req, auth.mint(user, auth.detect_os(req.headers)))
    return {"user": user}


def _cookie_secure(req: Request) -> bool:
    cfg = config.load()
    if not cfg.TRUST_PROXY and req.headers.get("x-forwarded-proto"):
        log.warning("X-Forwarded-Proto seen but TRUST_PROXY=false, ignoring proxy headers")
    if cfg.COOKIE_SECURE == "true":
        return True
    if cfg.COOKIE_SECURE == "false":
        return False
    proto = req.url.scheme
    if _proxy_trusted(req):
        proto = ((req.headers.get("x-forwarded-proto", "") or proto).split(",")[-1].strip().lower() or proto)
    return proto == "https"


def set_cookie(res: Response, req: Request, token: str) -> None:
    cfg = config.load()
    name = deps.cookie_name(req)
    res.set_cookie(name, token, max_age=min(max(cfg.SESSION_SECONDS, 3600), 90 * 86400),
                   path="/", httponly=True, samesite="lax", secure=_cookie_secure(req))


def clear_cookie(res: Response, req: Request) -> None:
    secure = _cookie_secure(req)
    name = deps.cookie_name(req)
    res.delete_cookie(name, path="/", samesite="lax", secure=secure, httponly=True)
    if name != deps.COOKIE:
        # The legacy cookie is shared by every port: leaving it behind would
        # sign the browser straight back in through the fallback.
        res.delete_cookie(deps.COOKIE, path="/", samesite="lax", secure=secure, httponly=True)


@router.post("/api/register")
def register(b: Register, res: Response, req: Request) -> dict:
    name = b.username.strip()
    deps.limited(req, "register", name.lower())
    cfg = config.load()
    if cfg.DISABLE_PASSWORD_LOGIN or cfg.REGISTRATION not in ("open", "invite-only", "closed"):
        log.warning("register blocked (bad mode)")
        raise HTTPException(403, "Registration disabled")
    if not re.fullmatch(NAME_RE, name):
        raise HTTPException(400, "Name: 2-20 chars, letters/numbers/_-")
    if not MIN_PW <= len(b.password) <= MAX_PW:
        raise HTTPException(400, "Password: 8-200 chars")
    pw_hash = auth.hash_password(b.password)
    # Opt-in: a doc/project invite link admits its holder; the account exists only if the link redeems.
    link = (cfg.REGISTRATION == "invite-only" and cfg.REGISTRATION_INVITE_LINKS and bool(b.invite.strip())
            and not _invite_ok(b.invite, cfg.REGISTRATION_INVITE_TOKEN))
    joined = None
    with _named_lock("register"):
        try:
            with db.tx() as con:
                empty = con.execute("SELECT COUNT(*) AS n FROM users").fetchone()["n"] == 0
                ctx = " (first user)" if empty else ""
                if cfg.REGISTRATION == "closed":
                    log.warning("register blocked (closed)%s", ctx)
                    raise HTTPException(403, "Registration disabled")
                elif cfg.REGISTRATION == "invite-only" and not link and not _invite_ok(b.invite, cfg.REGISTRATION_INVITE_TOKEN):
                    if not cfg.REGISTRATION_INVITE_TOKEN:
                        log.warning("register blocked (invite-only, no token configured)%s", ctx)
                        raise HTTPException(403, "Registration disabled: no invite token configured")
                    log.warning("register blocked (invite)%s", ctx)
                    raise HTTPException(403, "Invalid invite code")
                if con.execute("SELECT 1 FROM users WHERE name=? COLLATE NOCASE", (name,)).fetchone():
                    raise HTTPException(400, "Registration failed")
                auth.provision_user(con, name, pw_hash)
                if link:
                    try:
                        joined = share.redeem(con, b.invite.strip(), name)
                    except HTTPException as e:
                        log.warning("register blocked (invite link)%s", ctx)
                        raise HTTPException(403, "Invalid invite code") from e
                if empty:
                    log.warning("first user created")
        except sqlite3.IntegrityError as e:
            raise HTTPException(400, "Registration failed") from e
        except sqlite3.OperationalError as e:
            raise deps.busy_503("register", e) from e
    token = auth.mint(name, auth.detect_os(req.headers))
    set_cookie(res, req, token)
    return {"user": name, **share.joined(joined, name)} if joined else {"user": name}


@router.post("/api/logout")
async def logout(req: Request, res: Response) -> dict:
    deps.limited(req, "auth")
    tok = deps.session_token(req)
    if tok:
        # drop the cached session first so the token dies at once
        sync.drop_sess_token(tok)
        try:
            auth.delete_session(tok)
        except sqlite3.Error as e:
            raise deps.busy_503("logout", e) from e
        await sync.kick_token_hash(auth.sha(tok))  # only this session: the user's other devices stay signed in
    clear_cookie(res, req)
    return {"ok": True}


@router.get("/api/sessions")
def list_sessions(req: Request, res: Response, user: str = Depends(deps.me)) -> dict:
    """The caller's sessions (Settings > Sessions).

    Returns the caller's sessions as [{id, expires, current}]. id is the
    stored token_hash (hex, not the secret itself); current marks the cookie
    that made this call.
    """
    deps.limited(req, "auth")
    cur_tok = deps.session_token(req)
    cur_hash = auth.sha(cur_tok) if cur_tok else ""
    con = db.connect()
    try:
        try:
            rows = con.execute("SELECT token_hash, expires, os FROM sessions WHERE username=? "
                               "ORDER BY expires DESC, rowid DESC LIMIT 20", (user,)).fetchall()
        except Exception as e:
            log.warning("list_sessions select failed for %s: %s", user, e)
            raise HTTPException(500, "Session list failed") from e
        cur_os = auth.detect_os(req.headers)
        out = []
        for r in rows:
            is_cur = bool(cur_hash) and r["token_hash"] == cur_hash
            os_name = r["os"] or (cur_os if is_cur else "")
            out.append({"id": r["token_hash"], "expires": r["expires"], "os": os_name, "current": is_cur})
        return {"sessions": out}
    finally:
        try:
            con.close()
        except Exception as e:
            log.warning("list_sessions close failed: %s", e)


@router.delete("/api/sessions/{sid}")
async def revoke_session(sid: str, req: Request, res: Response,
                         user: str = Depends(deps.me)) -> dict:
    """Revoke one of the caller's sessions."""
    deps.limited(req, "auth")
    sid = (sid or "").strip().lower()
    if not sid or len(sid) != 64 or any(c not in "0123456789abcdef" for c in sid):
        raise HTTPException(404, "Session gone")
    cur_tok = deps.session_token(req)
    cur_hash = auth.sha(cur_tok) if cur_tok else ""
    con = db.connect()
    try:
        try:
            cur = con.execute("DELETE FROM sessions WHERE token_hash=? AND username=?",
                              (sid, user))
            con.commit()
        except Exception as e:
            log.warning("revoke_session delete failed for %s: %s", user, e)
            raise HTTPException(500, "Revoke failed") from e
        if cur.rowcount == 0:
            raise HTTPException(404, "Session gone")
    finally:
        try:
            con.close()
        except Exception as e:
            log.warning("revoke_session close failed: %s", e)
    # Actively kick the revoked session's WS conns (idle clients die
    # immediately, not on their next message). Self-revoke keeps the
    # existing kick_all (all devices of this user); foreign revoke kicks
    # only the revoked token hash.
    try:
        sync.drop_sess_cache(user)
    except Exception as e:
        log.warning("revoke_session cache drop failed: %s", e)
    if cur_hash and cur_hash == sid:
        # Revoked the calling session: clear cookie + close its WS conns.
        try:
            auth.delete_session(cur_tok)
        except Exception as e:
            log.warning("revoke_session self-delete failed: %s", e)
        clear_cookie(res, req)
        try:
            await sync.kick_all(user)
        except Exception as e:
            log.warning("revoke_session kick failed: %s", e)
    else:
        try:
            await sync.kick_token_hash(sid)
        except Exception as e:
            log.warning("revoke_session kick_token failed: %s", e)
    return {"ok": True}


@router.get("/api/me")
def get_me(req: Request, user: str = Depends(deps.me)) -> dict:
    deps.limited(req, "auth")  # own auth bucket: must not share files_list with preview polling
    pw_enabled = not config.load().DISABLE_PASSWORD_LOGIN
    con = db.connect()
    try:
        r = con.execute("SELECT hash, avatar, spell_language, ui_language, git_email, git_token FROM users WHERE name=?", (user,)).fetchone()
        return {"user": user, "hasAvatar": bool(r and r["avatar"]),
                "has_password": bool(pw_enabled and (auth.has_password(r["hash"]) if r else True)),
                "spell_language": r["spell_language"] if r else "auto",
                "ui_language": r["ui_language"] if r else "auto",
                "git_email": r["git_email"] if r else "",
                "has_git_token": bool(r and r["git_token"]),
                "storage": {"used": quota_svc.user_bytes(user, con), "limit": quota_svc.user_cap(user, con),
                            "migration_allowance": quota_svc.migration_allowance(user, con)}}
    finally:
        con.close()


@router.post("/api/me/preferences")
def save_preferences(b: Preferences, req: Request, user: str = Depends(deps.me)) -> dict:
    """Store the given account preferences. Fields left out keep their value."""
    deps.limited(req, "auth")
    changes = {k: v for k, v in (("spell_language", b.spell_language), ("ui_language", b.ui_language)) if v is not None}
    if not changes:
        raise HTTPException(400, "Nothing to change")
    with db.tx() as con:
        for column, value in changes.items():
            con.execute(f"UPDATE users SET {column}=? WHERE name=?", (value, user))
    return changes


@router.post("/api/me/git-email")
def save_git_email(b: GitEmail, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.limited(req, "auth")
    with db.tx() as con:
        con.execute("UPDATE users SET git_email=? WHERE name=?", (b.git_email, user))
    return {"git_email": b.git_email}


@router.post("/api/me/git-token")
def save_git_token(b: GitToken, req: Request, user: str = Depends(deps.me)) -> dict:
    from backend.services import project_git
    deps.limited(req, "auth")
    token = project_git.seal(b.git_token.strip())
    with db.tx() as con:
        con.execute("UPDATE users SET git_token=? WHERE name=?", (token, user))
    return {"has_git_token": bool(token)}


def session_user(req: Request) -> str:
    """Return the signed-in user of a web session. API keys cannot manage keys."""
    if req.headers.get("authorization", "").lower().startswith("bearer "):
        raise HTTPException(403, "Manage API keys in the signed-in web app")
    return deps.me(req)


def _key_role(role: str) -> str:
    role = role.strip().lower()
    if role not in KEY_ROLES:
        raise HTTPException(400, "Unknown agent role")
    return role


def _scope(user: str, path: str) -> tuple[str, str]:
    """Return (project id, folder) a new key is limited to, or ('', '') for all projects."""
    from backend import mcp_fs
    if not path.strip("/ "):
        return "", ""
    try:
        node = mcp_fs.resolve(mcp_fs.Ctx(user=user), path.strip(), folder_only=path.strip().endswith("/"))
    except HTTPException:
        raise HTTPException(400, "Limit the key to an existing project or folder, like /Project/Folder") from None
    if node["kind"] not in ("project", "folder"):
        raise HTTPException(400, "Limit the key to a project or folder, not a single document or file")
    from backend.routers.project_folders import folder_path
    folder = node.get("folder", "")
    if folder and folder_path(folder, new=False) != folder:
        raise HTTPException(400, "This folder has an old-style name; rename it before limiting a key to it")
    return node["project_id"], folder


def _scope_paths(con, user: str, rows) -> dict[str, str]:
    from backend import mcp_fs
    names = {p["id"]: p["name"] for p in mcp_fs.visible_projects(con, mcp_fs.Ctx(user=user))}
    return {r["id"]: "/" + names.get(r["scope_project"], "?") + (f"/{r['scope_folder']}/" if r["scope_folder"] else "")
            for r in rows if r["scope_project"]}


@router.post("/api/keys")
def create_key(b: KeyCreate, req: Request, user: str = Depends(session_user)) -> dict:
    deps.limited(req, "keys", user)
    role = _key_role(b.role)
    mode = b.mode
    scope_project, scope_folder = _scope(user, b.scope)
    nm = b.name.strip()[:40]
    display = b.agent_name.strip()
    if b.webhook:
        if not display:
            raise HTTPException(403, "Set webhooks from the account settings with a public agent name")
        agents.endpoint(b.webhook)
    if not nm:
        raise HTTPException(400, "Enter a key name.")
    expires_at = (datetime.now(UTC) + timedelta(days=b.expires_in_days)).isoformat() if b.expires_in_days else ""
    for _ in range(2):  # hash collision retry (practically impossible, fail-closed)
        kid, full, prefix = mint_api_key()
        with db.tx() as con:
            con.execute("DELETE FROM api_keys WHERE username=? AND revoked=1", (user,))
            if con.execute("SELECT 1 FROM api_keys k LEFT JOIN agent_profiles a ON k.id=a.key_id WHERE k.username=? "
                           "AND (k.name=? COLLATE NOCASE OR COALESCE(a.display_name,k.name)=? COLLATE NOCASE) AND k.revoked=0",
                           (user, nm, display or nm)).fetchone():
                raise HTTPException(400, "Key or agent name already used")
            if con.execute("SELECT COUNT(*) FROM api_keys WHERE username=?", (user,)).fetchone()[0] >= KEYS_MAX:
                raise HTTPException(400, "Too many API keys")
            try:
                con.execute("INSERT INTO api_keys (id, username, name, prefix, key_hash, role, mode, expires_at, created_at, "
                            "scope_project, scope_folder) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                            (kid, user, nm, prefix, auth.sha(full), role, mode, expires_at, db.now_iso(), scope_project, scope_folder))
                if display:
                    con.execute("INSERT INTO agent_profiles VALUES (?,?,?)", (kid, display, project_git.seal(b.webhook)))
            except sqlite3.IntegrityError:
                continue
            scope = _scope_paths(con, user, [{"id": kid, "scope_project": scope_project, "scope_folder": scope_folder}]).get(kid, "")
            return {"id": kid, "name": nm, "prefix": prefix,
                    "key": full, "role": role, "mode": mode, "expires_at": expires_at, "scope": scope,
                    "agent_name": display or None, "has_webhook": bool(b.webhook)}
    raise HTTPException(500, "Key creation failed")


@router.get("/api/keys")
def list_keys(req: Request, user: str = Depends(session_user)) -> dict:
    deps.limited(req, "keys", user)
    con = db.connect()
    try:
        rows = con.execute("SELECT k.id, k.name, k.prefix, k.role, k.mode, k.expires_at, k.last_used, k.created_at, "
                           "k.scope_project, k.scope_folder, a.display_name AS agent_name, COALESCE(a.webhook,'')<>'' AS has_webhook "
                           "FROM api_keys k LEFT JOIN agent_profiles a ON k.id=a.key_id "
                           "WHERE k.username=? AND k.revoked=0 ORDER BY k.created_at", (user,)).fetchall()
        scopes = _scope_paths(con, user, rows)
        return {"keys": [{**{k: r[k] for k in r.keys() if not k.startswith("scope_")}, "scope": scopes.get(r["id"], "")} for r in rows]}
    finally:
        con.close()


@router.patch("/api/keys/{kid}")
def update_key(kid: str, b: KeyUpdate, req: Request, user: str = Depends(session_user)) -> dict:
    """Change a key's role or mode in place: the secret stays valid, no reissue."""
    deps.limited(req, "keys", user)
    if b.role is None and b.mode is None:
        raise HTTPException(400, "Nothing to change")
    con = db.connect()
    try:
        row = con.execute("SELECT role, mode FROM api_keys WHERE id=? AND username=? AND revoked=0", (kid, user)).fetchone()
        if not row:
            raise HTTPException(404, "Key gone")
        role = _key_role(b.role) if b.role is not None else row["role"]
        mode = b.mode or row["mode"]
        con.execute("UPDATE api_keys SET role=?, mode=? WHERE id=?", (role, mode, kid))
        con.commit()
        return {"ok": True, "id": kid, "role": role, "mode": mode}
    finally:
        con.close()


@router.delete("/api/keys/{kid}")
def revoke_key(kid: str, req: Request, user: str = Depends(session_user)) -> dict:
    deps.limited(req, "keys", user)
    con = db.connect()
    try:
        cur = con.execute("UPDATE api_keys SET revoked=1 WHERE id=? AND username=? AND revoked=0", (kid, user))
        con.commit()
        if cur.rowcount == 0:
            raise HTTPException(404, "Key gone")
        return {"ok": True}
    finally:
        con.close()


@router.delete("/api/keys")
def revoke_all_keys(req: Request, user: str = Depends(session_user)) -> dict:
    """Revoke every API key of the user."""
    deps.limited(req, "keys", user)
    with db.tx() as con:
        n = con.execute("UPDATE api_keys SET revoked=1 WHERE username=? AND revoked=0", (user,)).rowcount
    return {"ok": True, "revoked": n}


@router.get("/api/login-links")
def list_login_links(req: Request, user: str = Depends(session_user)) -> dict:
    """List the user's login links (minted by scripts/login_token.py), without secrets."""
    deps.limited(req, "keys", user)
    return {"links": auth.list_login_tokens(user)}


@router.delete("/api/login-links/{tid}")
def revoke_login_link(tid: str, req: Request, user: str = Depends(session_user)) -> dict:
    """Revoke one of the user's login links."""
    deps.limited(req, "keys", user)
    if not auth.revoke_login_token(tid, user):
        raise HTTPException(404, "Login link gone")
    return {"ok": True}


def check_pw(
    user: str,
    password: str,
    allow_passwordless: bool = False,
    require_delete_confirm: bool = False,
    confirm: str = "",
) -> None:
    con = db.connect()
    try:
        row = con.execute("SELECT hash FROM users WHERE name=?", (user,)).fetchone()
        if not row:
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong password")
        if allow_passwordless and (not auth.has_password(row["hash"]) or config.load().DISABLE_PASSWORD_LOGIN):
            if require_delete_confirm and confirm != "DELETE":
                raise HTTPException(400, "Confirmation required")
            return
        if not auth.check_password(password, row["hash"]):
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Wrong password")
    finally:
        con.close()


@router.post("/api/me/password")
async def change_password(b: PwChange, req: Request, res: Response, user: str = Depends(deps.me)) -> dict:
    deps.limited(req, "pw")
    if config.load().DISABLE_PASSWORD_LOGIN:
        raise HTTPException(403, "Password login disabled")
    check_pw(user, b.old)
    if not MIN_PW <= len(b.new) <= MAX_PW:
        raise HTTPException(400, "Password: 8-200 chars")
    new_tok = auth.mint(user, auth.detect_os(req.headers))
    con = db.connect()
    try:
        con.execute("UPDATE users SET hash=? WHERE name=?", (auth.hash_password(b.new), user))
        con.execute("DELETE FROM sessions WHERE username=? AND token_hash!=?", (user, auth.sha(new_tok)))
        con.execute("DELETE FROM login_tokens WHERE username=?", (user,))
        if b.revoke_keys:
            con.execute("UPDATE api_keys SET revoked=1 WHERE username=?", (user,))
        con.commit()
    finally:
        con.close()
    set_cookie(res, req, new_tok)
    await sync.kick_all(user)
    return {"ok": True}


@router.post("/api/me/name")
async def rename_me(b: NameChange, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.limited(req, "pw")
    new = b.name.strip()
    if not re.fullmatch(NAME_RE, new):
        raise HTTPException(400, "Name: 2-20 chars, letters/numbers/_-")
    check_pw(user, b.password, allow_passwordless=True)
    if new == user:
        return {"user": user}
    # No ON UPDATE CASCADE in schema.sql (adding it needs a real migration,
    # FKs are bare REFERENCES): rename stays an explicit move inside
    # one transaction. Pre-check message is generic (no user enumeration).
    try:
        with db.tx() as con:
            row = con.execute(
                "SELECT hash, avatar, oidc_issuer, oidc_sub, migration_bytes, spell_language, ui_language, git_email, git_token FROM users WHERE name=?",
                (user,),
            ).fetchone()
            if not row:
                raise HTTPException(404, "User gone")
            _dup = con.execute("SELECT name FROM users WHERE name=? COLLATE NOCASE", (new,)).fetchone()
            if _dup and _dup["name"].lower() != user.lower():
                raise HTTPException(400, "Rename failed")
            con.execute("UPDATE users SET oidc_issuer='', oidc_sub='' WHERE name=?", (user,))
            con.execute(
                "INSERT INTO users (name, hash, avatar, oidc_issuer, oidc_sub, migration_bytes, spell_language, ui_language, git_email, git_token) "
                "VALUES (?,?,?,?,?,?,?,?,?,?)",
                (new, row["hash"], row["avatar"], row["oidc_issuer"], row["oidc_sub"],
                 row["migration_bytes"], row["spell_language"], row["ui_language"], row["git_email"], row["git_token"]),
            )
            con.execute("UPDATE sessions SET username=? WHERE username=?", (new, user))
            con.execute("UPDATE docs SET owner=? WHERE owner=?", (new, user))
            con.execute("UPDATE shares SET username=? WHERE username=?", (new, user))
            con.execute("UPDATE comments SET username=? WHERE username=?", (new, user))
            con.execute("UPDATE templates SET owner=? WHERE owner=?", (new, user))
            con.execute("UPDATE folders SET owner=? WHERE owner=?", (new, user))
            con.execute("UPDATE api_keys SET username=? WHERE username=?", (new, user))
            con.execute("UPDATE login_tokens SET username=? WHERE username=?", (new, user))
            con.execute("UPDATE projects SET owner=? WHERE owner=?", (new, user))
            con.execute("UPDATE project_members SET username=? WHERE username=?", (new, user))
            con.execute("UPDATE project_watch SET username=? WHERE username=?", (new, user))
            con.execute("UPDATE legacy_project_folders SET owner=? WHERE owner=?", (new, user))
            con.execute("UPDATE notifications SET recipient=? WHERE recipient=?", (new, user))
            con.execute("UPDATE notifications SET actor=? WHERE actor=?", (new, user))
            # suggestion_packages has no ON UPDATE cascade either: without
            # this move the final DELETE FROM users cascades away every
            # package the user authored.
            con.execute("UPDATE suggestion_packages SET author=? WHERE author=?", (new, user))
            con.execute("UPDATE project_snapshots SET author=? WHERE author=?", (new, user))
            con.execute("UPDATE project_snapshots SET editors=TRIM(REPLACE(','||editors||',', ','||?||',', ','||?||','), ',') "
                        "WHERE instr(','||editors||',', ','||?||',')>0", (user, new, user))
            con.execute("UPDATE trash_entries SET owner=? WHERE owner=?", (new, user))
            con.execute("UPDATE zotero_accounts SET username=? WHERE username=?", (new, user))
            con.execute("UPDATE zotero_links SET linked_by=? WHERE linked_by=?", (new, user))
            con.execute("DELETE FROM users WHERE name=?", (user,))
    except sqlite3.OperationalError as e:
        log.warning("rename_me %s -> %s busy: %s", user, new, e)
        raise HTTPException(503, "Database busy, try again") from e
    except sqlite3.IntegrityError as e:
        log.warning("rename_me %s -> %s failed: %s", user, new, e)
        raise HTTPException(400, "Rename failed") from e
    await sync.kick_all(user)
    await sync.kick_all(new)
    sync.drop_role_cache(user)
    sync.drop_role_cache(new)
    sync.drop_sess_cache(user)
    sync.drop_sess_cache(new)
    return {"user": new}


@router.post("/api/me/avatar")
def set_avatar(b: AvatarSet, req: Request, user: str = Depends(deps.me)) -> dict:
    deps.limited(req, "avatar")
    m = re.fullmatch(r"data:image/(png|jpeg|webp);base64,([A-Za-z0-9+/=]+)", b.img)
    if not m or len(b.img) > 200_000:
        raise HTTPException(400, "Only PNG/JPEG/WebP as data URL (max 200 KB)")
    new_val = m.group(1) + ":" + m.group(2)
    try:
        with db.tx() as con:
            con.execute("UPDATE users SET avatar=? WHERE name=?", (new_val, user))
            quota_svc.check_quota(user, 0, con)
    except sqlite3.OperationalError as e:
        raise deps.busy_503("set_avatar", e) from e
    return {"ok": True}


@router.delete("/api/me/avatar")
def del_avatar(req: Request, user: str = Depends(deps.me)) -> dict:
    deps.limited(req, "avatar")
    with db.tx() as con:
        con.execute("UPDATE users SET avatar='' WHERE name=?", (user,))
    return {"ok": True}


_DOC_ACCESS = ("(d.owner=? OR EXISTS (SELECT 1 FROM shares WHERE doc_id=d.id AND username=?) "
               "OR EXISTS (SELECT 1 FROM project_members WHERE project_id=d.project_id AND username=?))")


def _share_a_doc(con: sqlite3.Connection, a: str, b: str) -> bool:
    return bool(con.execute(f"SELECT 1 FROM docs d WHERE d.trashed=0 AND {_DOC_ACCESS} AND {_DOC_ACCESS} LIMIT 1",
                            (a, a, a, b, b, b)).fetchone())


@router.get("/api/avatar/{username}")
def get_avatar(username: str, req: Request, user: str = Depends(deps.me)) -> Response:
    deps.limited(req, "files_list")
    con = db.connect()
    try:
        if username != user and not _share_a_doc(con, user, username):
            raise HTTPException(404, "No image")
        r = con.execute("SELECT avatar FROM users WHERE name=?", (username,)).fetchone()
        if not r or not r["avatar"]:
            raise HTTPException(404, "No image")
        val = r["avatar"]
        if ":" in val:
            kind, b64 = val.split(":", 1)
            mime = {"png": "image/png", "jpeg": "image/jpeg", "webp": "image/webp"}.get(kind, "image/png")
        else:
            b64, mime = val, "image/png"
        try:
            raw = base64.b64decode(b64)
        except Exception:
            raise HTTPException(404, "No image") from None
        return Response(content=raw, media_type=mime,
                        headers={"Cache-Control": "private, max-age=3600", "X-Content-Type-Options": "nosniff"}) # busted via ?v=, no limit needed
    finally:
        con.close()


@router.post("/api/me/delete")
async def delete_me(b: PwOnly, req: Request, res: Response, user: str = Depends(deps.me)) -> dict:
    deps.limited(req, "pw")
    check_pw(user, b.password, allow_passwordless=True, require_delete_confirm=True, confirm=b.confirm)
    con = db.connect()
    try:
        owned = [r["id"] for r in con.execute("SELECT id FROM docs WHERE owner=?", (user,)).fetchall()]
        trees = [r["id"] for r in con.execute("SELECT id FROM projects WHERE owner=?", (user,)).fetchall()]
    finally:
        con.close()
    # Files first: trash-rename aside so a crash between FS and DB never loses
    # data (DB still points at the doc, files restorable from .trash-<id>).
    trashed_dirs: list[tuple[Path, Path]] = []
    for pid in trees:
        src = deps.get_files_dir() / pid
        if src.is_dir():
            dst = deps.get_files_dir() / f".trash-{pid}"
            try:
                if dst.exists():
                    shutil.rmtree(dst, ignore_errors=True)
                src.rename(dst)
                trashed_dirs.append((src, dst))
            except OSError as e:
                log.warning("delete_me %s: trash-rename failed: %s", pid, e)
    try:
        from backend.services import zotero as zotero_svc
        with zotero_svc._cred_lock(user):
            with db.tx() as con:
                con.execute("DELETE FROM comments WHERE username=? AND parent_id IS NOT NULL", (user,))
                con.execute("UPDATE comments SET username='[deleted]', author='' WHERE username=?", (user,))
                # plain-name columns: a later account with this name must not inherit them
                con.execute("DELETE FROM notifications WHERE recipient=?", (user,))
                con.execute("UPDATE project_snapshots SET author='' WHERE author=?", (user,))
                con.execute("UPDATE project_snapshots SET editors=TRIM(REPLACE(','||editors||',', ','||?||',', ','), ',') "
                            "WHERE instr(','||editors||',', ','||?||',')>0", (user, user))
                con.execute("DELETE FROM users WHERE name=?", (user,))
            zotero_svc.abort_writes(user=user)
    except Exception as e:
        # DB delete failed: move files back, account still intact.
        for src, dst in trashed_dirs:
            try:
                dst.rename(src)
            except OSError as re:
                log.warning("delete_me %s: restore-rename failed: %s", dst.name, re)
        if isinstance(e, sqlite3.OperationalError):
            raise deps.busy_503("delete_me", e) from e
        raise
    for did in owned:
        await sync.drop(did)
    for _src, dst in trashed_dirs:
        try:
            shutil.rmtree(dst, ignore_errors=True)
        except OSError:
            log.warning("delete_me %s: rmtree failed", dst.name)
    await sync.kick_all(user)
    tok = deps.session_token(req)
    if tok:
        auth.delete_session(tok)
    clear_cookie(res, req)
    return {"ok": True}
