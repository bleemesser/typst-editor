"""Proposal review: hunk decisions persist, pending proposals are visible, changes can be stepped through."""
from playwright.sync_api import expect

from e2e.helpers import open_entry, register

BASE = 'alpha one\nbeta two\ngamma three\n'


def _proposal(page, title):
    did = page.request.post('/api/docs/create', data={'title': title, 'content': BASE}).json()['id']
    project = page.request.get(f'/api/docs/{did}').json()['project_id']
    content = 'ALPHA one\nBETA two\nGAMMA three\n'
    changes = [{'old_string': 'alpha one\n', 'new_string': 'ALPHA one\n'},
               {'old_string': 'beta two\n', 'new_string': 'BETA two\n'},
               {'old_string': 'gamma three\n', 'new_string': 'GAMMA three\n'}]
    package = page.request.post(f'/api/projects/{project}/proposals', data={'title': 'Three changes', 'files': [
        {'kind': 'document', 'doc_id': did, 'action': 'modify', 'base': BASE, 'content': content, 'changes': changes}]}).json()
    return did, project, package


def _open(page, title, project, package):
    page.reload()
    open_entry(page, title)
    page.evaluate('a => window.openTopPackage({ project: a[0], id: a[1] })', [project, package['id']])
    expect(page.locator('#sugBar')).to_contain_text('3')


def _card_for(page, text):
    page.locator('.cm-draft-change').filter(has_text=text).first.click()
    card = page.locator('#pop')
    expect(card.locator('.sugAdd')).to_have_text(text)
    return card


def _pending(page, project):
    return page.request.get(f'/api/projects/{project}/proposals').json()['packages']


def test_a_hunk_rejected_after_another_was_accepted_stays_rejected(page):
    register(page, 'review_reject')
    did, project, package = _proposal(page, 'Reject after accept')
    _open(page, 'Reject after accept', project, package)
    _card_for(page, 'ALPHA').locator('.sugAccept').click()
    expect(page.locator('#sugBar')).to_contain_text('2')
    _card_for(page, 'BETA').locator('.sugReject').click()
    expect(page.locator('#sugBar')).to_contain_text('1')
    for _ in range(50):  # the rejection is stored at once, before the review closes
        if _pending(page, project)[0]['change_count'] == 1:
            break
        page.wait_for_timeout(100)
    assert _pending(page, project)[0]['change_count'] == 1
    page.locator('#sugDiscard').click()  # leave the review
    expect(page.locator('#sugBar')).to_be_hidden()
    pending, = _pending(page, project)
    assert pending['change_count'] == 1
    assert page.request.post(f'/api/projects/{project}/proposals/{package["id"]}/accept', data={'revision': pending['revision']}).ok
    assert page.request.get(f'/api/docs/{did}').json()['content'] == 'ALPHA one\nbeta two\nGAMMA three\n'


def test_pending_proposals_show_on_the_review_button_and_changes_can_be_stepped_through(page):
    register(page, 'review_badge')
    did, project, package = _proposal(page, 'Badge and steps')
    page.reload()
    open_entry(page, 'Badge and steps')
    badge = page.locator('.package-tools .reviewBadge')
    expect(badge).to_have_text('1')
    expect(page.locator('.project-group.proposal-pending')).to_have_count(1)
    page.evaluate('a => window.openTopPackage({ project: a[0], id: a[1] })', [project, package['id']])
    expect(page.locator('#sugBar')).to_contain_text('3')
    page.locator('#sugNext').click()
    card = page.locator('#pop')
    expect(card.locator('.sugAdd')).to_have_text('ALPHA')
    expect(card.locator('.sugReject')).to_have_text('Reject')
    page.locator('#sugNext').click()
    expect(card.locator('.sugAdd')).to_have_text('BETA')
    page.locator('#sugPrev').click()
    expect(card.locator('.sugAdd')).to_have_text('ALPHA')
    page.locator('#sugPrev').click()  # wraps around to the last change
    expect(card.locator('.sugAdd')).to_have_text('GAMMA')
    card.locator('.sugAccept').click()
    page.locator('#sugDiscard').click()
    page.locator('#sugSend').wait_for(state='hidden')
    assert page.request.get(f'/api/docs/{did}').json()['content'] == 'alpha one\nbeta two\nGAMMA three\n'


def test_empty_project_proposal_creating_first_document_can_be_reviewed_and_accepted(page):
    register(page, 'review_empty_proj')
    project = page.request.post('/api/projects', data={'title': 'Empty Target'}).json()['id']
    new_doc_id = 'd_createdbyagent01'
    package = page.request.post(f'/api/projects/{project}/proposals', data={
        'title': 'Add first document',
        'files': [{
            'kind': 'document',
            'doc_id': new_doc_id,
            'action': 'add',
            'target': 'report',
            'content': '= Agent Report\n\nCreated without a scratch document.\n',
        }],
    }).json()
    page.reload()
    page.locator('#welcome .wProj', has_text='Empty Target').click()
    # Empty project landing shows the open proposal directly, and the sidebar badge is clickable
    prop_row = page.locator('#welcome .wRow', has_text='Add first document')
    expect(prop_row).to_be_visible()
    expect(page.locator('#own button.proposal-count')).to_have_text('1')
    # Open via landing page row, then close back to landing page
    prop_row.click()
    expect(page.locator('#sugBar')).to_contain_text('Add first document')
    expect(page.locator('.cm-content')).to_contain_text('Agent Report')
    page.locator('#sugDiscard').click()
    expect(page.locator('#welcome .wRow', has_text='Add first document')).to_be_visible()
    # Open directly via openTopPackage (same entry point as inbox notifications)
    page.evaluate('a => window.openTopPackage({ project: a[0], id: a[1] })', [project, package['id']])
    expect(page.locator('#sugBar')).to_contain_text('Add first document')
    page.locator('#sugDiscard').click()
    expect(page.locator('#welcome .wRow', has_text='Add first document')).to_be_visible()
    # Open via sidebar proposal badge picker, then accept all changes
    page.locator('#own button.proposal-count').click()
    page.locator('#pickPop .pkRow', has_text='Add first document').click()
    expect(page.locator('#sugBar')).to_contain_text('Add first document')
    page.locator('#sugSend').click()
    expect(page.locator('#sugBar')).to_be_hidden()
    expect(page.locator('#title')).to_have_text('report')
    expect(page.locator('.cm-content')).to_contain_text('Created without a scratch document.')
    assert page.request.get(f'/api/docs/{new_doc_id}').json()['content'] == '= Agent Report\n\nCreated without a scratch document.\n'
    assert not _pending(page, project)
