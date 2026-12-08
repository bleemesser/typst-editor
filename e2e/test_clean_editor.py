"""The compact toolbar keeps insertion and staged uploads reachable."""
import base64
import re

import pytest
from playwright.sync_api import expect

from e2e.helpers import create_doc, file_paths, file_text, open_entry, put_file, register, tree_row


@pytest.mark.parametrize('extension', ['csv', 'bib'])
@pytest.mark.parametrize('action', ['accept', 'discard'])
@pytest.mark.parametrize('change', ['replace', 'delete'])
def test_structured_proposal_actions_without_source_mode(page, extension, action, change):
    register(page, f'field_{extension}_{action[0]}_{change[0]}')
    create_doc(page, 'Structured review')
    expect(page.locator('#wsTxt')).to_have_text('Live')
    document = next(d for d in page.request.get('/api/docs').json()['own'] if d['title'] == 'Structured review')
    project = document['project_id']
    name = 'data.' + extension
    base = 'name,value\nalpha,Old title\n' if extension == 'csv' else '@book{key, title={Old title}, author={Jane}, year={2026}}\n'
    content = base.replace('Old title', 'New title')
    if extension == 'bib' and change == 'replace':
        content = content.replace('Jane', 'Joan')
    if change == 'delete':
        content = base.replace('Old title' if extension == 'csv' else 'title={Old title}, ', '')
    assert put_file(page.request, project, name, base).ok
    response = page.request.post(f'/api/projects/{project}/proposals', data={'title': 'Field review', 'files': [{
        'kind': 'file', 'path': name, 'action': 'modify', 'base': base, 'content': content,
        'changes': [{'old_string': base, 'new_string': content}],
    }]})
    assert response.ok, response.text()
    package = response.json()['id']
    page.reload()
    open_entry(page, 'Structured review')
    expect(page.locator('#title')).to_have_text('Structured review')
    expect(page.locator('#wsTxt')).to_have_text('Live')
    expect(page.locator('#suggestionToggle')).to_be_enabled()
    page.evaluate('entry => window.openTopPackage(entry)', {'project': project, 'id': package})
    page.wait_for_function('id => window.changeSession?.package?.id === id', arg=package)
    open_entry(page, name)
    expect(page.locator('#title')).to_have_text(name)
    expect(page.locator('#cmWrap')).not_to_be_visible()
    if extension == 'csv':
        page.locator('.csv-proposed input').first.click()
    else:
        page.locator('.bib-proposed .proposalFieldAction').filter(has_text='Title').press('Enter')
    expect(page.locator('#pop')).to_be_visible()
    if extension == 'csv':
        row = page.locator('#pop .proposalCells tr').filter(has_text='B2')
        expect(row.locator('.qt')).to_have_text('Old title')
        if change == 'replace':
            expect(row.locator('.tx')).to_have_text('New title')
        else:
            expect(row.locator('.tx')).to_have_count(0)
    elif change == 'replace':
        expect(page.locator('#pop .sugAdd')).to_have_text('New title')
        expect(page.locator('#pop .sugDiff')).to_have_count(1)
        expect(page.locator('#pop')).not_to_contain_text('Joan')
    else:
        expect(page.locator('#pop .sugAdd')).to_have_count(0)
    expect(page.locator('#pop .qt, #pop .sugDel').filter(has_text='Old')).to_contain_text('Old')
    page.locator('#pop .sugAccept' if action == 'accept' else '#pop .sugReject').click()
    expect(page.locator('#pop')).not_to_be_visible()
    if extension == 'bib' and change == 'replace':
        page.wait_for_function('window.changeSession && !window.changeSession.busy')
        expect(page.locator('.bibField[data-field="title"]')).not_to_have_class(re.compile('bib-proposed'))
        expect(page.locator('.bib-proposed .proposalFieldAction').filter(has_text='Author(s)')).to_be_visible()
    elif action == 'accept':
        page.wait_for_function('!window.changeSession')
    else:
        page.wait_for_function("[...window.changeSession.files.values()].every(f => f.content === f.base)")
    expect(page.locator('#cmWrap')).not_to_be_visible()
    expected = base.replace('Old title', 'New title') if extension == 'bib' and change == 'replace' else content
    assert file_text(page.request, project, name) == (expected if action == 'accept' else base)


def test_bib_draft_marks_and_opens_changed_input_immediately(page):
    register(page, 'bib_live_field')
    create_doc(page, 'Live Bib')
    expect(page.locator('#wsTxt')).to_have_text('Live')
    document = next(d for d in page.request.get('/api/docs').json()['own'] if d['title'] == 'Live Bib')
    project = document['project_id']
    base = '@book{key, title={Old title}, author={Jane}, year={2026}}\n'
    assert put_file(page.request, project, 'sources.bib', base).ok
    page.reload()
    open_entry(page, 'Live Bib')
    open_entry(page, 'sources.bib')
    expect(page.locator('#wsTxt')).to_have_text('Live')
    page.locator('#suggestionToggle').click()
    expect(page.locator('#suggestionToggle')).to_have_attribute('aria-pressed', 'true')
    title = page.locator('.bibField[data-field="title"]')
    title.locator('textarea').fill('A longer new title')
    expect(title).to_have_class(re.compile('bib-proposed'))
    expect(title.locator('textarea')).to_be_focused()
    title.locator('textarea').click()
    expect(page.locator('#pop')).to_be_visible()
    assert page.locator('#pop').evaluate('pop => { const p = pop.getBoundingClientRect(), f = document.querySelector(".bib-proposed").getBoundingClientRect(); return p.bottom <= f.top || p.top >= f.bottom }')
    expect(page.locator('#pop .sugAdd')).to_contain_text('longer new')
    expect(page.locator('#pop .bar b')).to_have_text('Title')
    page.locator('#pop .th .hd button').click()
    expect(title.locator('textarea')).to_have_value('Old title')
    expect(title).not_to_have_class(re.compile('bib-proposed'))
    assert file_text(page.request, project, 'sources.bib') == base


def _wait_file(page, project, path, needle):
    """The module tab is live: its text reaches the server through the file's room, not a PUT."""
    for _ in range(75):
        if needle in file_text(page.request, project, path):
            return
        page.wait_for_timeout(200)
    raise AssertionError(f'{needle!r} never reached {path}')


def test_bib_form_adds_custom_field(page):
    register(page, 'bib_add_field')
    create_doc(page, 'Added field')
    document = next(d for d in page.request.get('/api/docs').json()['own'] if d['title'] == 'Added field')
    project = document['project_id']
    base = '@book{key, title={Sample}, author={Doe, Jane}, year={2026}}\n'
    assert put_file(page.request, project, 'sources.bib', base).ok
    page.reload()
    open_entry(page, 'Added field')
    open_entry(page, 'sources.bib')
    page.get_by_role('button', name='Add field', exact=True).click()
    page.fill('.bibInlineAdd input', 'isbn')
    page.keyboard.press('Enter')
    isbn = page.locator('.bibField[data-field="isbn"]')
    expect(isbn.locator('input')).to_be_focused()
    expect(page.locator('#cm .cm-content')).not_to_contain_text('isbn')  # the empty row never reaches the document
    isbn.locator('input').fill('978-3-16-148410-0')
    _wait_file(page, project, 'sources.bib', 'isbn = {978-3-16-148410-0}')
    assert 'isbn = {978-3-16-148410-0}' in file_text(page.request, project, 'sources.bib')


def test_bib_form_pending_field_survives_entry_rename(page):
    register(page, 'bib_pending_rename')
    create_doc(page, 'Pending rename')
    document = next(d for d in page.request.get('/api/docs').json()['own'] if d['title'] == 'Pending rename')
    project = document['project_id']
    base = '@book{first, title={Sample}}\n@misc{second, title={Other}}\n'
    assert put_file(page.request, project, 'sources.bib', base).ok
    page.reload()
    open_entry(page, 'Pending rename')
    open_entry(page, 'sources.bib')
    page.get_by_role('button', name='Add field', exact=True).click()
    page.fill('.bibInlineAdd input', 'isbn')
    page.keyboard.press('Enter')
    page.locator('.bibField[data-field="$entryKey"] input').fill('renamed')
    entries = page.locator('.bibList .bibEntry')
    entries.nth(1).click()
    entries.nth(0).click()
    isbn = page.locator('.bibField[data-field="isbn"]')
    expect(isbn.locator('input')).to_have_value('')
    isbn.locator('input').fill('978-3-16-148410-0')
    _wait_file(page, project, 'sources.bib', 'isbn = {978-3-16-148410-0}')
    content = file_text(page.request, project, 'sources.bib')
    assert content.startswith('@book{renamed,')
    assert 'isbn = {978-3-16-148410-0}' in content


def test_bib_form_add_field_rejects_duplicate_invalid_and_cancel(page):
    register(page, 'bib_add_field_checks')
    create_doc(page, 'Field checks')
    document = next(d for d in page.request.get('/api/docs').json()['own'] if d['title'] == 'Field checks')
    project = document['project_id']
    base = '@book{key, title={Sample}, author={Doe, Jane}, year={2026}}\n'
    assert put_file(page.request, project, 'sources.bib', base).ok
    page.reload()
    open_entry(page, 'Field checks')
    open_entry(page, 'sources.bib')
    add = page.get_by_role('button', name='Add field', exact=True)
    add.click()
    inp = page.locator('.bibInlineAdd input')
    expect(inp).to_have_attribute('placeholder', 'e.g. isbn')
    inp.fill('title')
    inp.press('Enter')
    expect(page.locator('#toast')).to_contain_text('Field already exists')
    title = page.locator('.bibField[data-field="title"]')
    expect(title.locator('textarea')).to_be_focused()
    add.click()
    inp = page.locator('.bibInlineAdd input')
    inp.fill('2isbn')
    inp.press('Enter')
    expect(page.locator('#toast')).to_contain_text('Use letters, digits, - and _ only')
    add.click()
    inp = page.locator('.bibInlineAdd input')
    inp.fill('customfield')
    inp.press('Escape')
    expect(page.locator('.bibField[data-field="customfield"]')).to_have_count(0)
    assert file_text(page.request, project, 'sources.bib') == base


def test_bib_form_add_field_accepts_ui_label_names(page):
    register(page, 'bib_add_field_labels')
    create_doc(page, 'Field labels')
    document = next(d for d in page.request.get('/api/docs').json()['own'] if d['title'] == 'Field labels')
    project = document['project_id']
    base = '@book{key, title={Sample}, author={Doe, Jane}, year={2026}}\n'
    assert put_file(page.request, project, 'sources.bib', base).ok
    page.reload()
    open_entry(page, 'Field labels')
    open_entry(page, 'sources.bib')
    for name, value in [('Type', 'article'), ('constructor', 'value')]:
        page.get_by_role('button', name='Add field', exact=True).click()
        page.fill('.bibInlineAdd input', name)
        page.keyboard.press('Enter')
        row = page.locator(f'.bibField[data-field="{name}"]')
        expect(row.locator('input')).to_have_count(1)
        expect(row.locator('label').first).to_have_text(name)
        expect(row).to_be_visible()
        row.locator('input').fill(value)
        _wait_file(page, project, 'sources.bib', f'{name} = {{{value}}}')
    content = file_text(page.request, project, 'sources.bib')
    assert 'Type = {article}' in content
    assert 'constructor = {value}' in content


def test_csv_review_accepts_and_discards_only_clicked_cell(page):
    register(page, 'csv_cell_review')
    create_doc(page, 'Cell review')
    expect(page.locator('#wsTxt')).to_have_text('Live')
    document = next(d for d in page.request.get('/api/docs').json()['own'] if d['title'] == 'Cell review')
    project = document['project_id']
    base = 'a,b,c,d\n1,2,,\n3,4,,\n'
    content = 'a,b,c,d\n1,2,first,\n3,4,,second\n'
    assert put_file(page.request, project, 'data.csv', base).ok
    response = page.request.post(f'/api/projects/{project}/proposals', data={'title': 'Two cells', 'files': [{
        'kind': 'file', 'path': 'data.csv', 'action': 'modify', 'base': base, 'content': content,
        'changes': [{'old_string': base, 'new_string': content}],
    }]})
    assert response.ok, response.text()
    package = response.json()['id']
    page.reload()
    open_entry(page, 'Cell review')
    expect(page.locator('#title')).to_have_text('Cell review')
    expect(page.locator('#wsTxt')).to_have_text('Live')
    expect(page.locator('#suggestionToggle')).to_be_enabled()
    page.evaluate('entry => window.openTopPackage(entry)', {'project': project, 'id': package})
    page.wait_for_function('id => window.changeSession?.package?.id === id', arg=package)
    open_entry(page, 'data.csv')
    page.locator('.csvEditor input[aria-label="C2"]').click()
    expect(page.locator('#pop .proposalCells tr')).to_have_count(1)
    expect(page.locator('#pop .proposalCells th')).to_have_text('C2')
    expect(page.locator('#pop .tx')).to_have_text('first')
    expect(page.locator('#pop .qt')).to_have_count(0)
    expect(page.locator('#pop .bar b')).to_have_text('C2')
    page.locator('#pop .sugAccept').click()
    page.wait_for_function('window.changeSession?.package?.accepted === 1 && !window.changeSession.busy')
    expected = 'a,b,c,d\n1,2,first,\n3,4,,\n'
    assert file_text(page.request, project, 'data.csv') == expected
    page.locator('.csvEditor input[aria-label="D3"]').click()
    expect(page.locator('#pop .proposalCells tr')).to_have_count(1)
    expect(page.locator('#pop .proposalCells th')).to_have_text('D3')
    expect(page.locator('#pop .tx')).to_have_text('second')
    page.locator('#pop .sugReject').click()
    page.wait_for_function("[...window.changeSession.files.values()].every(f => f.content === f.base)")
    expect(page.locator('.csv-proposed')).to_have_count(0)


@pytest.mark.parametrize('kind', ['document', 'module', 'file'])
def test_project_deletions_stage_undo_and_accept_without_live_delete(page, kind):
    register(page, 'stage_del_' + kind)
    create_doc(page, 'Delete review')
    expect(page.locator('#wsTxt')).to_have_text('Live')
    document = next(d for d in page.request.get('/api/docs').json()['own'] if d['title'] == 'Delete review')
    project, target_doc = document['project_id'], document['id']
    name = {'document': 'Target', 'module': 'layout.typ', 'file': 'picture.png'}[kind]
    if kind == 'document':
        target_doc = page.request.post(f'/api/projects/{project}/docs', data={'title': name, 'content': 'Target source'}).json()['id']
    elif kind == 'module':
        assert put_file(page.request, project, name, 'Module source').ok
    else:
        image = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR4nGNgYGD4DwABBAEAX+XDSwAAAABJRU5ErkJggg==')
        assert put_file(page.request, project, name, image).ok
    page.reload()
    open_entry(page, 'Delete review')
    expect(page.locator('#title')).to_have_text('Delete review')
    expect(page.locator('#wsTxt')).to_have_text('Live')
    page.locator('#suggestionToggle').click()
    expect(page.locator('#suggestionToggle')).to_have_attribute('aria-pressed', 'true')
    row = tree_row(page, name if '.' in name else name + '.typ')
    row.hover()
    row.locator('button[title="Menu"]').click()
    page.locator('#menu button').filter(has_text='Move to trash').click()
    expect(row).to_have_class(re.compile('package-deleted'))
    assert '−' in row.locator('.t').evaluate('n => getComputedStyle(n, "::before").content')
    assert page.request.get(f'/api/docs/{target_doc}').ok
    if kind != 'document':
        assert name in file_paths(page.request, project)
    row.locator('.t').click()
    expect(page.locator('#title')).to_have_text(name)
    expect(page.locator('#tabs .tabw.on')).to_have_class(re.compile('package-deleted'))
    if kind == 'file':
        expect(page.locator('#imageFile img')).to_be_visible()
        page.wait_for_function('document.querySelector("#imageFile img")?.naturalWidth > 0')
        page.locator('#tabs .tabw.on').hover()
        page.locator('#tabs .tabw.on button[title="Discard file changes"]').click()
    else:
        row.hover()
        row.locator('button[title="Menu"]').click()
        page.locator('#menu button').filter(has_text='Discard file changes').click()
    expect(row).not_to_have_class(re.compile('package-deleted'))
    expect(page.locator('#tabs .tabw.on')).not_to_have_class(re.compile('package-deleted'))
    if kind == 'document':
        row.hover()
        row.locator('button[title="Menu"]').click()
        page.locator('#menu button').filter(has_text='Move to Trash').click()
    else:
        page.locator('#menubar [data-menu="file"]').click()
        page.locator('#menu button').filter(has_text='Move to Trash').click()
    expect(row).to_have_class(re.compile('package-deleted'))
    page.locator('#sugSend').click()
    page.click('#mYes')
    page.wait_for_function('!window.changeSession')
    packages = page.request.get(f'/api/projects/{project}/proposals').json()['packages']
    proposal = page.request.get(f'/api/projects/{project}/proposals/{packages[0]["id"]}').json()
    assert proposal['files'][0]['action'] == 'delete'
    assert page.request.get(f'/api/docs/{target_doc}').ok
    expect(page.locator('#suggestionToggle')).to_be_enabled()
    page.evaluate('entry => window.openTopPackage(entry)', {'project': project, 'id': proposal['id']})
    page.wait_for_function('id => window.changeSession?.package?.id === id', arg=proposal['id'])
    page.locator('#sugBar button[aria-label="Proposal actions"]').click()
    page.locator('#pickPop button.pkRow').filter(has_text='Accept file').click()
    page.wait_for_function('!window.changeSession')
    expect(page.locator('#title')).to_have_text('Delete review')
    if kind == 'document':
        assert page.request.get(f'/api/docs/{target_doc}').status == 410
    else:
        assert name not in file_paths(page.request, project)


def test_reviewer_can_stage_project_document_and_module_deletions_immediately(page, browser, base_url):
    register(page, 'delete_owner')
    create_doc(page, 'Shared delete')
    expect(page.locator('#wsTxt')).to_have_text('Live')
    document = next(d for d in page.request.get('/api/docs').json()['own'] if d['title'] == 'Shared delete')
    project = document['project_id']
    target = page.request.post(f'/api/projects/{project}/docs', data={'title': 'Target', 'content': 'Target source'}).json()['id']
    assert put_file(page.request, project, 'layout.typ', 'Module source').ok
    other = browser.new_context(base_url=base_url, locale="en-US")
    try:
        peer = other.new_page()
        register(peer, 'delete_reviewer')
        assert page.request.post(f'/api/projects/{project}/members', data={'username': 'delete_reviewer', 'role': 'reviewer'}).ok
        peer.reload()
        open_entry(peer, 'Shared delete')
        expect(peer.locator('#title')).to_have_text('Shared delete')
        expect(peer.locator('#wsTxt')).to_have_text('Live')
        peer.locator('#suggestionToggle').click()
        expect(peer.locator('#suggestionToggle')).to_have_attribute('aria-pressed', 'true')
        for name in ('Target', 'layout.typ'):
            row = tree_row(peer, name if '.' in name else name + '.typ')
            row.hover()
            row.locator('button[title="Menu"]').click()
            peer.locator('#menu button').filter(has_text='Move to trash').click()
            expect(row).to_have_class(re.compile('package-deleted'))
        assert page.request.get(f'/api/docs/{target}').ok
        assert 'layout.typ' in file_paths(page.request, project)
    finally:
        other.close()


def test_icon_toolbar_font_size_and_document_draft_label(page):
    register(page, 'icon_toolbar')
    create_doc(page, 'Bericht')
    expect(page.locator('#wsTxt')).to_have_text('Live')
    assert page.locator('#insertMore').inner_text() == ''
    size = page.locator('#cmWrap').evaluate("node => parseInt(node.style.getPropertyValue('--ed'))")
    page.locator('#fontBtn').click()
    slider = page.locator('#menu .mRange input[type=range]')
    expect(slider).to_be_visible()
    slider.focus()
    page.keyboard.press('ArrowRight')
    page.keyboard.press('Escape')
    assert page.locator('#cmWrap').evaluate("node => parseInt(node.style.getPropertyValue('--ed'))") == size + 1
    page.locator('#suggestionToggle').click()
    expect(page.locator('#cm .cm-content')).to_have_attribute('contenteditable', 'true')
    page.locator('#cm .cm-content').click()
    page.keyboard.press('ControlOrMeta+End')
    page.keyboard.insert_text('\nDraft addition')
    expect(page.locator('.package-modified .t').filter(has_text='Bericht')).to_be_visible()
    expect(page.locator('.package-file .t').filter(has_text='Bericht.typ')).to_have_count(0)
    for width in (1440, 1200, 900):
        page.set_viewport_size({'width': width, 'height': 900})
        assert page.locator('#docHead').evaluate("""head => {
          const bounds = head.getBoundingClientRect(), status = head.querySelector('.l2').getBoundingClientRect()
          return status.left >= bounds.left - 1 && status.right <= bounds.right + 1
        }""")


def test_insert_menu_opens_symbols_and_returns_focus(page):
    register(page, 'clean_insert')
    create_doc(page, 'Writing')
    page.locator('#insertMore').press('Enter')
    page.locator('#menu button').filter(has_text='Insert symbol').click()
    expect(page.locator('#symPop')).to_be_visible()
    expect(page.locator('#symPop input')).to_be_focused()
    page.keyboard.press('Escape')
    expect(page.locator('#symPop')).not_to_be_visible()
    expect(page.locator('#insertMore')).to_be_focused()


def test_staged_delete_and_rename_can_be_discarded_per_file(page):
    register(page, 'undo_staged_file')
    create_doc(page, 'File undo')
    expect(page.locator('#wsTxt')).to_have_text('Live')
    document = next(d for d in page.request.get('/api/docs').json()['own'] if d['title'] == 'File undo')
    project = document['project_id']
    source = 'Original resource text'
    assert put_file(page.request, project, 'notes.typ', source).ok
    page.reload()
    open_entry(page, 'File undo')
    expect(page.locator('#title')).to_have_text('File undo')
    expect(page.locator('#wsTxt')).to_have_text('Live')
    open_entry(page, 'notes.typ')
    expect(page.locator('#title')).to_have_text('notes.typ')
    page.locator('#suggestionToggle').click()
    expect(page.locator('#suggestionToggle')).to_have_attribute('aria-pressed', 'true')
    row = page.locator('#own .doc').filter(has_text='notes.typ')
    for label, action in (('Rename', 'rename'), ('Move to trash', 'delete')):
        row.locator('button[title="Menu"]').click()
        page.locator('#menu button').filter(has_text=label).click()
        if action == 'rename':
            inp = page.locator('#own input.renameInput')
            expect(inp).to_be_visible()
            inp.fill('renamed.typ')
            inp.press('Enter')
        page.wait_for_function('action => [...window.changeSession.files.values()].some(f => f.action === action)', arg=action)
        expect(page.locator('#cm .cm-content')).to_have_text(source)
        expect(page.locator('#sugBar button[aria-label="Proposal actions"]')).to_be_hidden()
        row.locator('.package-discard-action').click()
        page.wait_for_function("[...window.changeSession.files.values()].every(f => f.action === 'modify' && f.content === f.base)")
        expect(page.locator('#cm .cm-content')).to_have_attribute('contenteditable', 'true')
        expect(page.locator('#title')).to_have_text('notes.typ')
    assert file_text(page.request, project, 'notes.typ') == source
    assert 'renamed.typ' not in file_paths(page.request, project)


def test_starting_proposal_blocks_source_edits_until_ready(page):
    register(page, 'starting_proposal')
    create_doc(page, 'Slow proposal')
    expect(page.locator('#wsTxt')).to_have_text('Live')
    document = next(d for d in page.request.get('/api/docs').json()['own'] if d['title'] == 'Slow proposal')
    source = page.request.get(f'/api/docs/{document["id"]}').json()['content']
    pending = []
    pattern = '**/api/projects/*/proposals'
    page.route(pattern, lambda route: pending.append(route))
    with page.expect_request(re.compile(r'/api/projects/[^/]+/proposals$')):
        page.locator('#suggestionToggle').click()
    expect(page.locator('#cm .cm-content')).to_have_attribute('contenteditable', 'false')
    expect(page.locator('#suggestionToggle')).to_be_disabled()
    page.locator('#cm .cm-content').click()
    page.keyboard.insert_text('Must not enter the source')
    assert page.request.get(f'/api/docs/{document["id"]}').json()['content'] == source
    for route in pending:
        route.continue_()
    page.unroute(pattern)
    expect(page.locator('#suggestionToggle')).to_have_attribute('aria-pressed', 'true')
    expect(page.locator('#cm .cm-content')).to_have_attribute('contenteditable', 'true')
    page.locator('#cm .cm-content').click()
    page.keyboard.insert_text('Draft only')
    expect(page.locator('.package-modified .t').filter(has_text='Slow proposal')).to_be_visible()
    assert page.request.get(f'/api/docs/{document["id"]}').json()['content'] == source


def test_review_across_empty_document_and_resource_toggle_preserve_view(page):
    errors = []
    page.on('pageerror', lambda error: errors.append(error.stack))
    register(page, 'review_transition')
    base = 'A source document with a forty-one offset.\n'
    document = page.request.post('/api/docs/create', data={'title': 'Report', 'content': base}).json()['id']
    project = page.request.get(f'/api/docs/{document}').json()['project_id']
    assert page.request.post(f'/api/projects/{project}/docs', data={'title': 'Empty', 'content': ''}).ok
    assert put_file(page.request, project, 'sources.bib', '@book{key, title={Writing}, year={2026}}\n').ok
    response = page.request.post(f'/api/projects/{project}/proposals', data={'title': 'Review offsets', 'files': [{
        'kind': 'document', 'doc_id': document, 'path': 'main.typ', 'action': 'modify',
        'base': base, 'content': base.replace('offset', 'position'),
        'changes': [{'old_string': base, 'new_string': base.replace('offset', 'position')}],
    }]})
    assert response.ok, response.text()
    package = response.json()['id']
    page.reload()
    open_entry(page, 'Empty')
    expect(page.locator('#title')).to_have_text('Empty')
    expect(page.locator('#wsTxt')).to_have_text('Live')
    expect(page.locator('#suggestionToggle')).to_be_enabled()
    page.evaluate('entry => window.openTopPackage(entry)', {'project': project, 'id': package})
    page.wait_for_function('id => window.changeSession?.package?.id === id', arg=package)
    page.locator(f'#tabs button[data-k="@doc/{document}"]').click()
    expect(page.locator('#title')).to_have_text('Report')
    expect(page.locator('#cm .cm-content')).to_contain_text('position')
    page.locator('#sugDiscard').click()
    page.wait_for_function('!window.changeSession')
    open_entry(page, 'sources.bib')
    expect(page.locator('#title')).to_have_text('sources.bib')
    expect(page.locator('#tools')).to_be_visible()
    expect(page.locator('#fontBtn')).to_be_hidden()  # graphical bibliography: no editor font to set
    page.locator('#suggestionToggle').click()
    page.wait_for_function('!!window.changeSession')
    expect(page.locator('body')).not_to_have_class(re.compile(r'\bfile-view\b'))  # a file tab keeps the document preview
    expect(page.locator('#viewSeg')).to_be_visible()
    page.locator('#suggestionToggle').click()
    page.wait_for_function('!window.changeSession')
    expect(page.locator('#title')).to_have_text('sources.bib')
    expect(page.locator('#viewSeg')).to_be_visible()
    expect(page.locator('#cm .cm-content')).to_contain_text('@book{key')
    assert errors == []


def test_conflicting_source_keeps_draft_and_explains_problem(page):
    register(page, 'conflict_draft')
    response = page.request.post('/api/docs/create', data={'title': 'Conflict draft', 'content': 'alpha beta gamma\n'})
    document = response.json()['id']
    page.reload()
    open_entry(page, 'Conflict draft')
    expect(page.locator('#wsTxt')).to_have_text('Live')
    page.locator('#suggestionToggle').click()
    expect(page.locator('#cm .cm-content')).to_have_attribute('contenteditable', 'true')
    page.locator('#cm .cm-content').click()
    page.keyboard.press('ControlOrMeta+A')
    page.keyboard.insert_text('alpha BETA gamma\n')
    current = 'alpha replaced gamma\n'
    assert page.request.post(f'/api/docs/{document}/save', data={'content': current, 'force': True}).ok
    page.keyboard.press('ControlOrMeta+S')
    expect(page.locator('#modal')).to_be_visible()
    page.fill('#mInp', 'Conflicting proposal')
    page.click('#mYes')
    expect(page.locator('#toast')).to_contain_text('Your draft has been kept')
    page.wait_for_function('window.changeSession && !window.changeSession.busy')
    assert page.evaluate("[...window.changeSession.files.values()].find(f => f.kind === 'document').content") == 'alpha BETA gamma\n'
    assert page.request.get(f'/api/docs/{document}').json()['content'] == current


def test_own_repetitive_csv_proposal_can_be_viewed_and_withdrawn(page):
    register(page, 'repeat_csv')
    create_doc(page, 'CSV review')
    expect(page.locator('#wsTxt')).to_have_text('Live')
    document = next(d for d in page.request.get('/api/docs').json()['own'] if d['title'] == 'CSV review')
    project = document['project_id']
    base = 'a,b,c,d\n' + ',,,\n' * 7
    old = ',,,\n' * 5
    new = ',,,\n,,,\n,,changed,\n,,,\n,,,\n'
    content = base.replace(old, new, 1)
    assert put_file(page.request, project, 'data.csv', base).ok
    response = page.request.post(f'/api/projects/{project}/proposals', data={'title': 'My CSV suggestion', 'files': [{
        'kind': 'file', 'path': 'data.csv', 'action': 'modify', 'base': base, 'content': content,
        'changes': [{'old_string': old, 'new_string': new}],
    }]})
    assert response.ok, response.text()
    package = response.json()['id']
    page.reload()
    open_entry(page, 'CSV review')
    expect(page.locator('#title')).to_have_text('CSV review')
    expect(page.locator('#wsTxt')).to_have_text('Live')
    expect(page.locator('#suggestionToggle')).to_be_enabled()
    page.evaluate('entry => window.openTopPackage(entry)', {'project': project, 'id': package})
    page.wait_for_function('id => window.changeSession?.package?.id === id', arg=package)
    open_entry(page, 'data.csv')
    expect(page.locator('#title')).to_have_text('data.csv')
    assert page.evaluate("[...window.changeSession.files.values()].find(f => f.path === 'data.csv').content") == content
    expect(page.locator('.package-modified .t').filter(has_text='data.csv')).to_be_visible()
    page.locator('#sugBar button[aria-label="Proposal actions"]').click()
    page.locator('#pickPop button.pkRow').filter(has_text='Delete proposal').click()
    page.click('#mYes')
    page.wait_for_function('!window.changeSession')
    assert page.request.get(f'/api/projects/{project}/proposals').json()['packages'] == []
    assert file_text(page.request, project, 'data.csv') == base


def test_upload_in_proposal_is_submitted_without_writing_source(page):
    register(page, 'clean_proposal')
    create_doc(page, 'Proposal')
    expect(page.locator('#wsTxt')).to_have_text('Live')
    page.locator('#suggestionToggle').click()
    expect(page.locator('#suggestionToggle')).to_have_attribute('aria-pressed', 'true')
    expect(page.locator('#sugBar')).to_contain_text('Suggestion mode')
    page.locator('#imgPick').set_input_files({'name': 'draft.csv', 'mimeType': 'text/csv', 'buffer': b'a,b\n1,2\n'})
    expect(page.locator('.package-file .t').filter(has_text='draft.csv')).to_be_visible()
    page.locator('#sugSend').click()
    page.fill('#mInp', 'Review upload')
    page.click('#mYes')
    expect(page.locator('#suggestionToggle')).to_have_attribute('aria-pressed', 'false')
    docs = page.request.get('/api/docs').json()['own']
    document = next(d for d in docs if d['title'] == 'Proposal')
    assert 'draft.csv' not in file_paths(page.request, document['project_id'])
    url = f'/api/projects/{document["project_id"]}/proposals'
    packages = page.request.get(url).json()['packages']
    assert len(packages) == 1
    proposal = page.request.get(url + '/' + packages[0]['id']).json()
    assert proposal['files'][0]['path'] == 'draft.csv'
    assert proposal['files'][0]['content'] == 'a,b\n1,2\n'


def test_document_only_guest_can_still_propose_text(page, browser, base_url):
    register(page, 'proposal_owner')
    response = page.request.post('/api/docs/create', data={'title': 'Shared proposal', 'content': 'Original shared'})
    document = response.json()['id']
    other = browser.new_context(base_url=base_url, locale='en-US')
    peer = other.new_page()
    try:
        register(peer, 'proposal_guest')
        assert page.request.post(f'/api/docs/{document}/share', data={'username': 'proposal_guest', 'role': 'reviewer'}).ok
        peer.reload()
        open_entry(peer, 'Shared proposal')
        expect(peer.locator('#cm .cm-content')).to_have_text('Original shared')
        expect(peer.locator('#wsTxt')).to_have_text('Live')
        peer.locator('#suggestionToggle').click()
        peer.wait_for_function('!!window.suggestionDraft')
        expect(peer.locator('.package-tools')).not_to_be_visible()
        peer.locator('#cm .cm-content').click()
        peer.keyboard.press('ControlOrMeta+A')
        peer.keyboard.insert_text('Suggested shared')
        peer.keyboard.press('ControlOrMeta+S')
        peer.wait_for_function('!window.suggestionDraft')
        assert page.request.get(f'/api/docs/{document}').json()['content'] == 'Original shared'
        comments = page.request.get(f'/api/docs/{document}/comments').json()['comments']
        assert comments[0]['suggestion_status'] == 'pending'
        assert comments[0]['replacement'] == 'Suggested shared'
    finally:
        other.close()


def test_hover_preview_never_stacks_with_an_open_comment_card(page):
    register(page, 'hover_cards')
    response = page.request.post('/api/docs/create', data={'title': 'Hover cards', 'content': 'Hover card line\n'})
    document = response.json()['id']
    page.reload()
    page.wait_for_function("window.__booted === true")
    open_entry(page, 'Hover cards')
    expect(page.locator('#cm .cm-content')).to_contain_text('Hover card line')
    posted = page.request.post(f'/api/docs/{document}/comments', data={'anchor': 1, 'text': 'Hover card note', 'quote': 'Hover card line'})
    assert posted.ok, posted.text()
    mark = page.locator('.cm-hl[data-comment-id]')
    expect(mark).to_have_count(1)
    page.hover('.cm-hl[data-comment-id]')
    expect(page.locator('.cm-tooltip-hover:visible')).to_have_count(1)  # no card open: the hover preview shows
    mark.click(position={'x': 5, 'y': 7})
    expect(page.locator('#pop')).to_be_visible()
    expect(page.locator('.cm-tooltip-hover:visible')).to_have_count(0)  # the open card suppresses the floating preview
    expect(page.locator('#cmWrap')).to_have_class(re.compile('cardOpen'))
    page.mouse.move(10, 10)
    mark.hover(position={'x': 5, 'y': 7})
    page.wait_for_timeout(700)  # longer than the hover delay: a preview would be visible by now
    expect(page.locator('.cm-tooltip-hover:visible')).to_have_count(0)
    expect(page.locator('#pop')).to_be_visible()  # hovering the mark does not close the card
    page.locator('#preview').click(position={'x': 10, 'y': 400})  # outside click closes the card
    expect(page.locator('#pop')).not_to_be_visible()
    mark.hover(position={'x': 5, 'y': 7})
    expect(page.locator('.cm-tooltip-hover:visible')).to_have_count(1)  # class cleared: the preview is back


def test_large_binary_draft_survives_reload(page):
    register(page, 'large_proposal')
    create_doc(page, 'Large proposal')
    page.locator('#suggestionToggle').click()
    expect(page.locator('#suggestionToggle')).to_have_attribute('aria-pressed', 'true')
    page.locator('#imgPick').set_input_files({'name': 'large.png', 'mimeType': 'image/png', 'buffer': b'\0' * (4 * 1024 * 1024)})
    expect(page.locator('.package-file .t').filter(has_text='large.png')).to_be_visible()
    page.wait_for_function('window.changeSession?.stashFailed === false')
    assert page.evaluate("""async () => {
      const s = window.changeSession
      const request = indexedDB.open('typst-proposal-drafts', 1)
      const db = await new Promise((resolve, reject) => { request.onsuccess = () => resolve(request.result); request.onerror = () => reject(request.error) })
      const read = db.transaction('drafts').objectStore('drafts').get('typst-package-large_proposal-' + s.project)
      const saved = await new Promise(resolve => { read.onsuccess = () => resolve(read.result) })
      db.close()
      return window.changeSession === s && saved?.files.some(f => f.path === 'large.png' && f.content.length > 5 * 1024 * 1024)
    }""")
    page.once('dialog', lambda dialog: dialog.accept())
    page.reload()
    restored = page.evaluate("""async () => {
      const request = indexedDB.open('typst-proposal-drafts', 1)
      const db = await new Promise(resolve => { request.onsuccess = () => resolve(request.result) })
      const read = db.transaction('drafts').objectStore('drafts').getAll()
      const rows = await new Promise(resolve => { read.onsuccess = () => resolve(read.result) })
      db.close()
      return rows.map(row => ({ package: row.package, files: row.files.map(file => file.path) }))
    }""")
    assert any('large.png' in row['files'] for row in restored), restored
    expect(page.locator('#title')).to_have_text('Large proposal')  # the reload reopens the document and offers its draft
    expect(page.locator('#modal')).to_be_visible()
    page.click('#mYes')
    expect(page.locator('.package-file .t').filter(has_text='large.png')).to_be_visible()
