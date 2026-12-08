"""Proposal mode keeps discussions at changes and can decide live suggestions."""
from playwright.sync_api import expect

from e2e.helpers import create_doc, open_entry, put_source, register


def _wait_for_content(page, did, content):
    for _ in range(50):
        if page.request.get(f'/api/docs/{did}').json()['content'] == content:
            return
        page.wait_for_timeout(200)
    assert page.request.get(f'/api/docs/{did}').json()['content'] == content


def test_proposal_comments_stay_at_changes_and_live_suggestions_can_be_decided(page):
    register(page, 'proposal_comments')
    create_doc(page, 'Proposal comments')
    put_source(page, 'one old text\nsecond line')
    document = next(d for d in page.request.get('/api/docs').json()['own'] if d['title'] == 'Proposal comments')
    did = document['id']
    _wait_for_content(page, did, 'one old text\nsecond line')
    url = f'/api/docs/{did}/comments'
    assert page.request.post(url, data={'anchor': 1, 'quote': 'old', 'anchor_quote': 'old', 'text': 'Live note'}).ok
    assert page.request.post(f'/api/docs/{did}/suggestions/batch', data={'changes': [{'old_string': 'second line', 'new_string': 'second row'}]}).ok
    page.reload()
    open_entry(page, 'Proposal comments')
    expect(page.locator('#wsTxt')).to_have_text('Live')
    expect(page.locator('[data-comment-id]')).to_have_text('old')
    page.locator('#suggestionToggle').click()
    expect(page.locator('#suggestionToggle')).to_have_attribute('aria-pressed', 'true')
    page.locator('[data-comment-id]').dblclick()
    page.keyboard.type('new')
    expect(page.locator('#sugBar')).to_contain_text('1')
    page.locator('[data-package-change]').first.click()
    card = page.locator('#pop')
    expect(card.locator('.sugAdd')).to_have_text('new')
    expect(card.locator('.popStep')).to_have_text('1 / 2')
    expect(card).not_to_contain_text('Live note')
    card.locator('input[id^="popPackageComment"]').fill('Package note')
    card.locator('input[id^="popPackageComment"]').press('Enter')
    expect(card.locator('.popStep')).to_have_text('1 / 2')  # the note belongs to the change card, not a page of its own
    expect(card.locator('.changeTalk')).to_contain_text('Package note')
    card.locator('.changeTalk input[id^="r_"]').fill('Second thought')
    card.locator('.changeTalk input[id^="r_"]').press('Enter')
    expect(card.locator('.changeTalk')).to_contain_text('Second thought')
    expect(card.locator('.changeTalk')).to_have_count(1)
    card.locator('.changeTalk .hd .acts button.danger').first.click()
    expect(card.locator('.changeTalk')).to_have_count(0)
    expect(card.locator('.sugAdd')).to_have_text('new')  # the change card stays open without its discussion
    expect(page.locator('#cm .cm-line')).to_have_count(2)
    assert [thread['text'] for thread in page.request.get(url).json()['comments'] if not thread['suggestion_status']] == ['Live note']
    page.keyboard.press('Escape')
    page.locator('[data-suggestion-id]').first.click()
    page.locator('#pop .sugAccept').click()
    _wait_for_content(page, did, 'one old text\nsecond row')
    expect(page.locator('#cm .cm-content')).to_contain_text('second row')
    page.wait_for_function("[...window.changeSession.files.values()].some(f => f.kind === 'document' && f.content.startsWith('one new text') && f.content.endsWith('second row'))")


def test_a_proposal_can_only_resolve_a_comment(page):
    register(page, 'proposal_resolve')
    create_doc(page, 'Proposal resolve')
    put_source(page, 'one old text')
    did = next(d for d in page.request.get('/api/docs').json()['own'] if d['title'] == 'Proposal resolve')['id']
    _wait_for_content(page, did, 'one old text')
    assert page.request.post(f'/api/docs/{did}/comments', data={'anchor': 1, 'quote': 'old', 'anchor_quote': 'old', 'text': 'Live note'}).ok
    page.reload()
    open_entry(page, 'Proposal resolve')
    expect(page.locator('[data-comment-id]')).to_have_text('old')
    page.locator('#suggestionToggle').click()
    expect(page.locator('#sugSend')).to_be_hidden()
    page.locator('[data-comment-id]').click()
    page.locator('#pop button[title="Done"]').click()
    expect(page.locator('#sugBar')).to_contain_text('1')
    page.locator('#sugSend').click()
    page.locator('#mYes').click()
    expect(page.locator('#sugBar')).to_be_hidden()
    project = page.request.get(f'/api/docs/{did}').json()['project_id']
    package, = page.request.get(f'/api/projects/{project}/proposals').json()['packages']
    assert (package['file_count'], package['comment_changes']) == (0, 1)
    assert page.request.get(f'/api/docs/{did}/comments').json()['comments'][0]['resolved'] == 0


def test_a_reply_alone_is_sent_as_a_discussion_and_closed_as_done(page):
    register(page, 'proposal_talk')
    create_doc(page, 'Proposal talk')
    put_source(page, 'one old text')
    did = next(d for d in page.request.get('/api/docs').json()['own'] if d['title'] == 'Proposal talk')['id']
    _wait_for_content(page, did, 'one old text')
    assert page.request.post(f'/api/docs/{did}/comments', data={'anchor': 1, 'quote': 'old', 'anchor_quote': 'old', 'text': 'Live note'}).ok
    page.reload()
    open_entry(page, 'Proposal talk')
    expect(page.locator('[data-comment-id]')).to_have_text('old')
    page.locator('#suggestionToggle').click()
    expect(page.locator('#sugSend')).to_be_hidden()
    page.locator('[data-comment-id]').click()
    page.locator('#pop input[id^="r_"]').fill('Why?')
    page.locator('#pop input[id^="r_"]').press('Enter')
    expect(page.locator('#sugSend')).to_be_visible()
    page.keyboard.press('Escape')
    page.locator('#sugSend').click()
    page.locator('#mYes').click()
    expect(page.locator('#sugBar')).to_be_hidden()
    project = page.request.get(f'/api/docs/{did}').json()['project_id']
    package, = page.request.get(f'/api/projects/{project}/proposals').json()['packages']
    assert (package['file_count'], package['comment_changes'], package['open']) == (0, 0, True)
    page.evaluate('a => window.openTopPackage({ project: a[0], id: a[1] })', [project, package['id']])
    expect(page.locator('#sugSend')).to_have_text('Done')
    page.locator('#sugSend').click()
    expect(page.locator('#sugBar')).to_be_hidden()
    assert page.request.get(f'/api/projects/{project}/proposals').json()['packages'] == []


def test_a_card_stays_put_while_its_thread_changes_in_a_proposal(page):
    register(page, 'proposal_card_stays')
    create_doc(page, 'Card stays')
    put_source(page, 'first line\nsecond line with text')
    did = next(d for d in page.request.get('/api/docs').json()['own'] if d['title'] == 'Card stays')['id']
    _wait_for_content(page, did, 'first line\nsecond line with text')
    note = page.request.post(f'/api/docs/{did}/comments', data={'anchor': 2, 'quote': 'text', 'anchor_quote': 'text', 'text': 'Note'}).json()['id']
    page.reload()
    open_entry(page, 'Card stays')
    page.locator('#suggestionToggle').click()
    page.locator(f'[data-comment-id="{note}"]').click()
    card = page.locator('#pop')
    left = card.bounding_box()['x']
    card.locator('button[title="Edit"]').click()
    page.fill('#mInp', 'Better note')
    page.click('#mYes')
    expect(card.locator('.thTag')).to_have_text('Edited in proposal')
    card.locator('button[title="Done"]').click()  # repaints the mark as resolved
    expect(card.locator('.thTag')).to_have_text('Edited and done in proposal')
    assert card.bounding_box()['x'] == left
    card.locator('button[title="Withdraw change"]').click()
    expect(card.locator('.thTag')).to_have_text('Done in proposal')  # only the edit went back
    expect(card).to_contain_text('Note')
    assert card.bounding_box()['x'] == left


def test_an_open_review_turns_read_only_when_it_is_accepted_elsewhere(browser, base_url):
    ctxs = [browser.new_context(base_url=base_url, locale='en-US') for _ in range(2)]
    try:
        owner, author = (c.new_page() for c in ctxs)
        register(owner, 'review_owner')
        register(author, 'review_author')
        did = owner.request.post('/api/docs/create', data={'title': 'Accepted elsewhere', 'content': 'one line'}).json()['id']
        project = owner.request.get(f'/api/docs/{did}').json()['project_id']
        assert owner.request.post(f'/api/projects/{project}/members', data={'username': 'review_author', 'role': 'editor'}).ok
        url = f'/api/docs/{did}/comments'
        note = author.request.post(url, data={'anchor': 1, 'quote': 'line', 'anchor_quote': 'line', 'text': 'Mine'}).json()['id']
        package = author.request.post(f'/api/projects/{project}/proposals', data={'title': 'Done it', 'files': [], 'comments': [
            {'doc_id': did, 'anchor': 1, 'replaces_id': note, 'text': '', 'resolved': True},
            {'doc_id': did, 'anchor': 1, 'parent_id': note, 'text': 'Why'}]}).json()
        author.reload()
        author.locator('.doc .t').filter(has_text='Accepted elsewhere').first.click()
        author.evaluate('a => window.openTopPackage({ project: a[0], id: a[1] })', [project, package['id']])
        author.locator(f'[data-comment-id="{note}"]').click()
        card = author.locator('#pop')
        expect(card.locator('.thTag')).to_have_text('Done in proposal')
        expect(card.locator('.rr input')).to_have_count(1)
        assert owner.request.post(f'/api/projects/{project}/proposals/{package["id"]}/accept', data={'revision': package['revision']}).ok
        expect(card.locator('.rr input')).to_have_count(0)  # the project event turns the open card into a record
        expect(card.locator('.th > .hd .acts button')).to_have_count(0)
        expect(author.locator('#sugSend')).to_be_hidden()
    finally:
        for c in ctxs:
            c.close()
