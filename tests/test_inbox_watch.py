"""Inbox: mentions, watch levels, proposals, change notices and the baseline for the change screen."""
from conftest import login, register_user

from backend import db
from backend.services import project_history
from backend.services.notifications import create_notification


def _project(c, *, clear_share: bool = True):
    register_user(c, 'alice')
    register_user(c, 'bob')
    register_user(c, 'carol')
    login(c, 'alice')
    did = c.post('/api/docs/create', json={'title': 'Doc', 'content': 'one\ntwo'}).json()['id']
    pid = c.get(f'/api/docs/{did}').json()['project_id']
    for name in ('bob', 'carol'):
        assert c.post(f'/api/projects/{pid}/members', json={'username': name, 'role': 'editor'}).status_code == 200
    if clear_share:
        with db.tx() as con:
            con.execute('DELETE FROM notifications')
    return did, pid


def _inbox(c, user):
    login(c, user)
    return c.get('/api/notifications').json()


def test_mentions_reach_members_only_and_editing_notifies_new_names_once(c):
    did, pid = _project(c)
    cid = c.post(f'/api/docs/{did}/comments', json={'anchor': 1, 'text': 'hi @bob and @alice and @nobody'}).json()['id']
    inbox = _inbox(c, 'bob')
    assert inbox['unread'] == 1
    item = inbox['items'][0]
    assert (item['type'], item['actor'], item['project_id'], item['doc_id'], item['ref']) == ('mention', 'alice', pid, did, cid)
    assert _inbox(c, 'alice')['items'] == []  # not yourself
    login(c, 'alice')
    c.post(f'/api/docs/{did}/comments/{cid}/edit', json={'text': 'hi @bob and @carol'})
    assert _inbox(c, 'bob')['unread'] == 1  # bob was already mentioned
    assert _inbox(c, 'carol')['unread'] == 1


def test_inbox_read_one_and_all(c):
    did, _ = _project(c)
    c.post(f'/api/docs/{did}/comments', json={'anchor': 1, 'text': '@bob one'})
    c.post(f'/api/docs/{did}/comments', json={'anchor': 1, 'text': '@bob two'})
    login(c, 'bob')
    items = c.get('/api/notifications').json()['items']
    assert len(items) == 2
    assert c.post(f"/api/notifications/{items[0]['id']}/read").json() == {'ok': True}
    assert c.get('/api/notifications').json()['unread'] == 1
    assert c.post('/api/notifications/read-all').json() == {'marked': 1}
    assert c.get('/api/notifications').json()['unread'] == 0
    login(c, 'carol')
    assert c.post(f"/api/notifications/{items[1]['id']}/read").json() == {'ok': False}  # not carol's


def test_inbox_delete_one_and_clear_all(c):
    did, _ = _project(c)
    c.post(f'/api/docs/{did}/comments', json={'anchor': 1, 'text': '@bob one'})
    c.post(f'/api/docs/{did}/comments', json={'anchor': 1, 'text': '@bob two'})
    login(c, 'bob')
    items = c.get('/api/notifications').json()['items']
    assert len(items) == 2
    assert c.delete(f"/api/notifications/{items[0]['id']}").json() == {'ok': True}
    assert [i['id'] for i in c.get('/api/notifications').json()['items']] == [items[1]['id']]
    login(c, 'carol')
    assert c.delete(f"/api/notifications/{items[1]['id']}").json() == {'ok': False}  # not carol's
    login(c, 'bob')
    assert c.delete('/api/notifications').json() == {'deleted': 1}
    assert c.get('/api/notifications').json() == {'unread': 0, 'items': []}


def test_watch_level_default_set_and_validated(c):
    _, pid = _project(c)
    login(c, 'bob')
    assert c.get(f'/api/projects/{pid}/watch').json()['level'] == 'proposals'
    assert c.put(f'/api/projects/{pid}/watch', json={'level': 'everything'}).status_code == 400
    assert c.put(f'/api/projects/{pid}/watch', json={'level': 'all'}).json()['level'] == 'all'
    assert c.get(f'/api/projects/{pid}/watch').json()['level'] == 'all'


def test_proposals_follow_the_watch_level(c):
    did, pid = _project(c)
    login(c, 'carol')
    c.put(f'/api/projects/{pid}/watch', json={'level': 'mentions'})
    login(c, 'bob')
    file = {'kind': 'document', 'doc_id': did, 'path': 'main.typ', 'action': 'modify', 'base': 'one\ntwo',
            'content': 'one\nTWO', 'changes': [{'old_string': 'two', 'new_string': 'TWO'}]}
    r = c.post(f'/api/projects/{pid}/proposals', json={'title': 'Fix two', 'files': [file]})
    assert r.status_code == 200, r.text
    assert _inbox(c, 'bob')['items'] == []  # the author
    assert _inbox(c, 'carol')['items'] == []  # mentions only
    alice = _inbox(c, 'alice')['items']
    assert [(i['type'], i['text'], i['actor'], i['ref']) for i in alice] == [('proposal', 'Fix two', 'bob', r.json()['id'])]


def test_changes_notice_for_level_all_is_coalesced_and_seen_moves_the_baseline(c):
    did, pid = _project(c)
    login(c, 'bob')
    c.put(f'/api/projects/{pid}/watch', json={'level': 'all'})
    login(c, 'carol')
    c.put(f'/api/projects/{pid}/watch', json={'level': 'proposals'})
    with db.tx() as con:
        con.execute('INSERT INTO project_versioning (project_id,auto_minutes) VALUES (?,0)', (pid,))
    login(c, 'alice')
    for text in ('one\ntwo\nthree', 'one\ntwo\nthree\nfour'):
        with db.tx() as con:
            con.execute('UPDATE docs SET content=? WHERE id=?', (text, did))
        project_history.auto(pid)
    bob = _inbox(c, 'bob')['items']
    assert [(i['type'], i['is_read']) for i in bob] == [('changes', False)]  # one item, refreshed
    assert _inbox(c, 'carol')['items'] == []
    login(c, 'bob')
    before = c.get(f'/api/projects/{pid}/watch').json()
    assert before['base']
    assert c.post(f'/api/projects/{pid}/watch/seen').status_code == 200
    after = c.get(f'/api/projects/{pid}/watch').json()
    assert after['seen_at'] > before['seen_at'] and after['base'] != before['base']  # baseline moved to the newest checkpoint
    assert c.get('/api/notifications').json()['unread'] == 0


def test_watch_list_covers_every_member_project(c):
    did, pid = _project(c)
    login(c, 'bob')
    assert [(w['project_id'], w['level']) for w in c.get('/api/watch').json()['projects'] if w['project_id'] == pid] == [(pid, 'proposals')]
    c.put(f'/api/projects/{pid}/watch', json={'level': 'mentions'})
    assert [w['level'] for w in c.get('/api/watch').json()['projects'] if w['project_id'] == pid] == ['mentions']


def test_change_notice_goes_to_the_owner_with_the_editor_as_actor(c):
    did, pid = _project(c)
    login(c, 'alice')
    assert c.put(f'/api/projects/{pid}/watch', json={'level': 'all'}).status_code == 200
    login(c, 'bob')
    assert c.put(f'/api/projects/{pid}/watch', json={'level': 'all'}).status_code == 200
    con = db.connect()
    try:
        con.execute("UPDATE project_snapshots SET created_at='2020-01-01T00:00:00+00:00' WHERE project_id=?", (pid,))
        con.commit()
    finally:
        con.close()
    assert c.put(f'/api/projects/{pid}/files/bob.typ', content=b'x').status_code == 200
    assert _inbox(c, 'bob')['items'] == []  # never notify the actor about their own change
    changes = [n for n in _inbox(c, 'alice')['items'] if n['type'] == 'changes']
    assert len(changes) == 1
    assert changes[0]['actor'] == 'bob'


def test_mention_in_a_reply_points_at_the_thread_root(c):
    did, _ = _project(c)
    login(c, 'alice')
    root = c.post(f'/api/docs/{did}/comments', json={'anchor': 1, 'text': 'thread root'}).json()['id']
    login(c, 'bob')
    assert c.post(f'/api/docs/{did}/comments', json={'anchor': 1, 'text': '@alice please look', 'parent_id': root}).status_code == 200
    mentions = [n for n in _inbox(c, 'alice')['items'] if n['type'] == 'mention']
    assert len(mentions) == 1
    assert mentions[0]['ref'] == root  # inbox opens the top-level thread, not the reply id


def test_legacy_reply_mention_rows_are_listed_with_the_thread_root(c):
    did, _ = _project(c)
    login(c, 'alice')
    root = c.post(f'/api/docs/{did}/comments', json={'anchor': 1, 'text': 'thread root'}).json()['id']
    login(c, 'bob')
    reply = c.post(f'/api/docs/{did}/comments', json={'anchor': 1, 'text': 'no mention yet', 'parent_id': root}).json()['id']
    login(c, 'alice')
    create_notification('alice', 'mention', did, '@alice old row', ref=reply, actor='bob')
    mentions = [n for n in _inbox(c, 'alice')['items'] if n['type'] == 'mention']
    assert len(mentions) == 1
    assert mentions[0]['ref'] == root  # pre-fix rows stored the reply id


def test_package_mentions_link_to_the_package_and_exclude_document_only_guests(c):
    did, pid = _project(c)
    register_user(c, 'guest')
    login(c, 'alice')
    assert c.post(f'/api/docs/{did}/share', json={'username': 'guest', 'role': 'reviewer'}).status_code == 200
    package = c.post(f'/api/projects/{pid}/proposals', json={'title': 'Review', 'files': [
        {'kind': 'document', 'doc_id': did, 'action': 'modify', 'base': 'one\ntwo', 'content': 'ONE\ntwo',
         'changes': [{'old_string': 'one', 'new_string': 'ONE'}]},
    ]}).json()['id']
    url = f'/api/docs/{did}/comments'
    cid = c.post(url, json={'anchor': 1, 'package_id': package, 'text': '@bob @guest'}).json()['id']
    mention, = [n for n in _inbox(c, 'bob')['items'] if n['type'] == 'mention']
    assert (mention['ref'], mention['package_id']) == (cid, package)
    assert [n for n in _inbox(c, 'guest')['items'] if n['type'] == 'mention'] == []
    assert c.get(url).status_code == 200
    assert c.get(url, params={'package_id': package}).status_code == 404
    assert c.post(url, json={'anchor': 1, 'parent_id': cid, 'text': 'reply'}).status_code == 404


def test_share_notifies_new_member_only(c):
    _, pid = _project(c, clear_share=False)
    bob = _inbox(c, 'bob')['items']
    assert [(i['type'], i['actor'], i['project_id'], i['text']) for i in bob] == [('share', 'alice', pid, 'editor')]
    login(c, 'alice')
    # changing role of an existing member does not re-notify
    assert c.post(f'/api/projects/{pid}/members', json={'username': 'bob', 'role': 'reviewer'}).status_code == 200
    assert len(_inbox(c, 'bob')['items']) == 1


def test_comment_and_reply_notifications_without_mention(c):
    did, pid = _project(c)
    login(c, 'bob')
    root = c.post(f'/api/docs/{did}/comments', json={'anchor': 1, 'text': 'Needs a citation'}).json()['id']
    # owner (alice) gets a comment notification; uninvolved carol does not
    alice_items = _inbox(c, 'alice')['items']
    assert [(i['type'], i['actor'], i['ref'], i['text']) for i in alice_items] == [('comment', 'bob', root, 'Needs a citation')]
    assert _inbox(c, 'carol')['items'] == []
    # carol replies without mentioning anyone -> notifies bob (thread author) and alice (owner), not carol
    login(c, 'carol')
    c.post(f'/api/docs/{did}/comments', json={'anchor': 1, 'parent_id': root, 'text': 'I can add one'})
    assert [(i['type'], i['actor'], i['ref']) for i in _inbox(c, 'bob')['items']] == [('comment', 'carol', root)]
    assert [i['actor'] for i in _inbox(c, 'alice')['items']] == ['carol', 'bob']
    # bob replies mentioning @carol -> carol gets one mention (no duplicate comment), alice gets comment
    login(c, 'bob')
    c.post(f'/api/docs/{did}/comments', json={'anchor': 1, 'parent_id': root, 'text': 'Thanks @carol'})
    carol_items = _inbox(c, 'carol')['items']
    assert [(i['type'], i['actor'], i['ref']) for i in carol_items] == [('mention', 'bob', root)]


def test_comment_notifications_respect_watch_levels(c):
    did, pid = _project(c)
    # owner silences to mentions-only; uninvolved carol opts into "all"
    c.put(f'/api/projects/{pid}/watch', json={'level': 'mentions'})
    login(c, 'carol')
    c.put(f'/api/projects/{pid}/watch', json={'level': 'all'})
    login(c, 'bob')
    root = c.post(f'/api/docs/{did}/comments', json={'anchor': 1, 'text': 'General note'}).json()['id']
    # alice (mentions only) gets nothing; carol (all) gets notified even though she's not owner/participant
    assert _inbox(c, 'alice')['items'] == []
    assert [(i['type'], i['actor'], i['ref']) for i in _inbox(c, 'carol')['items']] == [('comment', 'bob', root)]


def test_owner_notified_when_editor_accepts_proposal_at_proposals_level(c):
    from backend.services import notifications
    _, pid = _project(c)
    # editor (carol) accepts bob's proposal -> owner (alice, default proposals level) + author (bob) get reviewed
    notifications._notify_reviewed(pid, 'carol', 'bob', 'pkg_1', 'Fix typo', 'accepted')
    assert [(i['type'], i['actor'], i['text']) for i in _inbox(c, 'alice')['items']] == [('reviewed', 'carol', 'accepted: Fix typo')]
    assert [(i['type'], i['actor'], i['text']) for i in _inbox(c, 'bob')['items']] == [('reviewed', 'carol', 'accepted: Fix typo')]
    # discarded does not notify owner (only author)
    with db.tx() as con:
        con.execute('DELETE FROM notifications')
    notifications._notify_reviewed(pid, 'carol', 'bob', 'pkg_2', 'Draft', 'discarded')
    assert _inbox(c, 'alice')['items'] == []
    assert len(_inbox(c, 'bob')['items']) == 1
    # owner on mentions-only is not notified even on accepted
    login(c, 'alice')
    c.put(f'/api/projects/{pid}/watch', json={'level': 'mentions'})
    notifications._notify_reviewed(pid, 'carol', 'bob', 'pkg_3', 'Another', 'accepted')
    assert _inbox(c, 'alice')['items'] == []


def test_proposal_thread_reply_notifies_participants_and_two_doc_shares_stay_separate(c):
    did, pid = _project(c)
    did2 = c.post('/api/docs/create', json={'title': 'Second', 'content': 'hello'}).json()['id']
    # two separate doc shares to the same guest must both appear (not overwrite each other)
    register_user(c, 'dave')
    login(c, 'alice')
    assert c.post(f'/api/docs/{did}/share', json={'username': 'dave', 'role': 'reviewer'}).status_code == 200
    assert c.post(f'/api/docs/{did2}/share', json={'username': 'dave', 'role': 'editor'}).status_code == 200
    dave_shares = [i for i in _inbox(c, 'dave')['items'] if i['type'] == 'share']
    assert {i['doc_id'] for i in dave_shares} == {did, did2}
    # reply inside a proposal thread notifies the thread starter (bob), not only the owner
    login(c, 'bob')
    pkg = c.post(f'/api/projects/{pid}/proposals', json={'title': 'Rev', 'files': [
        {'kind': 'document', 'doc_id': did, 'action': 'modify', 'base': 'one\ntwo', 'content': 'ONE\ntwo',
         'changes': [{'old_string': 'one', 'new_string': 'ONE'}]},
    ]}).json()['id']
    root = c.post(f'/api/docs/{did}/comments', json={'anchor': 1, 'package_id': pkg, 'text': 'Check this'}).json()['id']
    login(c, 'carol')
    c.post(f'/api/docs/{did}/comments', json={'anchor': 1, 'package_id': pkg, 'parent_id': root, 'text': 'Looks good'})
    bob_comments = [i for i in _inbox(c, 'bob')['items'] if i['type'] == 'comment']
    assert [(i['actor'], i['package_id']) for i in bob_comments] == [('carol', pkg)]


def test_a_proposal_reply_to_a_live_thread_never_reaches_document_only_guests(c):
    did, pid = _project(c)
    register_user(c, 'guest')
    login(c, 'alice')
    assert c.post(f'/api/docs/{did}/share', json={'username': 'guest', 'role': 'reviewer'}).status_code == 200
    package = c.post(f'/api/projects/{pid}/proposals', json={'title': 'Review', 'files': [
        {'kind': 'document', 'doc_id': did, 'action': 'modify', 'base': 'one\ntwo', 'content': 'ONE\ntwo',
         'changes': [{'old_string': 'one', 'new_string': 'ONE'}]},
    ]}).json()['id']
    login(c, 'guest')
    root = c.post(f'/api/docs/{did}/comments', json={'anchor': 1, 'text': 'guest thread'}).json()['id']
    login(c, 'alice')
    r = c.post(f'/api/docs/{did}/comments', json={'anchor': 1, 'parent_id': root, 'package_id': package, 'text': 'secret plan'})
    assert r.status_code == 200, r.text
    assert [n for n in _inbox(c, 'guest')['items'] if 'secret' in (n.get('snippet') or n.get('text') or str(n))] == []


def test_mentioning_own_agent_delivers_to_key_without_self_notification(c):
    did, _ = _project(c)
    k1 = c.post('/api/keys', json={'name': 'claude', 'role': 'reviewer'}).json()['id']
    k2 = c.post('/api/keys', json={'name': 'internal', 'agent_name': 'Math helper', 'role': 'reviewer'}).json()['id']
    assert c.post(f'/api/docs/{did}/comments', json={'anchor': 1, 'text': '@claude @[Math helper](alice) check'}).is_success
    assert _inbox(c, 'alice')['items'] == []
    with db.tx() as con:
        keys = {r[0] for r in con.execute('SELECT key_id FROM agent_inbox')}
    assert keys == {k1, k2}
    login(c, 'bob')
    assert c.post(f'/api/docs/{did}/comments', json={'anchor': 1, 'text': '@[Math helper](alice) @claude please review'}).is_success
    alice_items = [i for i in _inbox(c, 'alice')['items'] if i['type'] == 'mention']
    assert not alice_items
    with db.tx() as con:
        assert con.execute('SELECT COUNT(*) FROM agent_inbox').fetchone()[0] == 2
    long_text = '@alice ' + ('word ' * 25) + '@[Math helper](alice) please check'
    login(c, 'bob')
    c.post(f'/api/docs/{did}/comments', json={'anchor': 1, 'text': long_text})
    latest = [i for i in _inbox(c, 'alice')['items'] if i['type'] == 'mention'][0]['text']
    assert '@[Math helper](alice)' in latest or '@[' not in latest

