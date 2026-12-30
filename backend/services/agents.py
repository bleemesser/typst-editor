"""Public project identities and private, durable delivery per key."""
from __future__ import annotations

import ipaddress
import logging
import re
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

import httpx
from fastapi import HTTPException

from backend import db
from backend.services import project_git

_pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="agent-hook")
INBOX_KEEP = 500  # newest items kept per key

_mention = re.compile(r"@\[([^\]\n]{1,40})\]\(([\w.-]+)\)")


def actor(owner: str, name: str) -> str:
    """Format an actor label distinguishing an agent from its owner."""
    return f"{name} (Agent @{owner})" if name else owner


def endpoint(url: str) -> str:
    """Validate and resolve a public HTTPS webhook URL to its IP address."""
    try:
        address = project_git._address(url)
        if ipaddress.ip_address(address).is_global and urlsplit(url).port in (None, 443):
            return address
    except (ValueError, HTTPException):
        pass
    raise HTTPException(400, "Enter a public HTTPS webhook URL")


def _wake(kid: str, sealed: str) -> None:
    try:
        with db.tx() as con:
            if not con.execute("SELECT 1 FROM api_keys k JOIN agent_profiles a ON a.key_id=k.id WHERE k.id=? AND revoked=0 "
                               "AND a.webhook=? AND (expires_at='' OR expires_at>?)", (kid, sealed, db.now_iso())).fetchone():
                return
        url = project_git.unseal(sealed)
        host = urlsplit(url).hostname
        if not host:
            return
        # pin the validated IP while keeping TLS verification and Host on the original hostname
        target = httpx.URL(url).copy_with(host=endpoint(url))
        with httpx.Client(timeout=5, trust_env=False) as client, client.stream(
            "POST", target, headers={"Host": host}, extensions={"sni_hostname": host}, json={"event": "inbox"}
        ) as response:
            response.raise_for_status()
    except Exception as exc:
        logging.getLogger("typst.agents").warning("Agent wake failed: %s", type(exc).__name__)


def members(con, project_id: str) -> list[dict]:
    """List active named agents visible on a project."""
    rows = con.execute(
        "SELECT k.username, a.display_name FROM api_keys k JOIN agent_profiles a ON a.key_id=k.id "
        "WHERE k.revoked=0 AND (k.expires_at='' OR k.expires_at>?) AND (k.scope_project='' OR k.scope_project=?) "
        "AND k.username IN (SELECT owner FROM projects WHERE id=? UNION SELECT username FROM project_members WHERE project_id=?) "
        "ORDER BY a.display_name,k.username", (db.now_iso(), project_id, project_id, project_id))
    return [{"name": r[1], "owner": r[0]} for r in rows]


def deliver(project: str, recipients: set[str], sender: str, actor: str, kind: str, text: str, ref: str,
            doc: str = "", package: str = "", names: set[str] | None = None, before: str = "",
            agent: str = "", created: str = "", skip: set[str] | frozenset[str] = frozenset()) -> dict[str, str]:
    """Deliver a durable inbox item to matching agent keys and wake configured webhooks.

    A key with a webhook only takes messages from its owner, but review outcomes reach its inbox from anyone.
    """
    addressed = set(_mention.findall(text)) - set(_mention.findall(before))
    sent: dict[str, str] = {}
    hooks = []
    if names is not None:
        recipients = recipients & {sender}
    if not project or not recipients:
        return sent
    with db.tx() as con:
        placeholders = ",".join("?" for _ in recipients)
        targets = con.execute(
            "SELECT k.id,k.username,COALESCE(a.display_name,k.name),a.webhook,k.created_at FROM api_keys k "
            "LEFT JOIN agent_profiles a ON a.key_id=k.id WHERE revoked=0 AND (expires_at='' OR expires_at>?) "
            "AND (scope_project='' OR scope_project=?) AND (? OR COALESCE(a.webhook,'')='' OR k.username=?) "
            f"AND k.username IN ({placeholders})",
            (db.now_iso(), project, kind == "reviewed", sender, *recipients)).fetchall()
        for kid, owner, name, hook, issued in targets:
            if kid in skip:
                continue
            if names is not None:
                if (name, owner) not in addressed and not (name.lower() in names and sum(r[2].lower() == name.lower() for r in targets) == 1):
                    continue
            elif not agent or name != agent or issued > created:
                continue
            con.execute("INSERT INTO agent_inbox VALUES (?,?,?,?,?,?,?,?,?,?)",
                        (db.new_id("ai_"), kid, project, doc, package, ref, kind, actor, text[:2000], db.now_iso()))
            con.execute("DELETE FROM agent_inbox WHERE key_id=? AND rowid NOT IN (SELECT rowid FROM agent_inbox WHERE key_id=? "
                        "ORDER BY created_at DESC,rowid DESC LIMIT ?)", (kid, kid, INBOX_KEEP))
            sent[kid] = owner
            if hook and owner == sender:
                hooks.append((kid, hook))
    for kid, hook in hooks:
        _pool.submit(_wake, kid, hook)
    return sent
