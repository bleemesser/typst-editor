"""Word count status follows document and file tab switches.

The topbar status must not keep the previous buffer's count when another
text attachment (.bib, .typ, .csv, .json, ...), a template or a binary
attachment opens, when an empty document is opened, or when the last
document is closed.
"""
from helpers import create_doc, doc_project, open_entry, open_private_copy, put_file, register, tree_row, type_source
from playwright.sync_api import expect


def _doc_id(page, title):
    return next(d['id'] for d in page.request.get('/api/docs').json()['own'] if d['title'] == title)


def test_word_count_follows_tab_and_document_switches(page):
    register(page, 'e2e_word_count')
    create_doc(page, 'Word count doc')
    doc_id = _doc_id(page, 'Word count doc')
    type_source(page, 'one two three four five')
    expect(page.locator('#pos')).to_contain_text('5 words')

    response = put_file(page.request, doc_project(page.request, doc_id), 'sources.bib', '@book{key, title={Some bibliography words here}, year={2026}}')
    assert response.ok, response.text()
    open_entry(page, 'sources.bib')
    bib = page.locator('#tabs button.tab').filter(has_text='sources.bib')
    expect(bib).to_be_visible()
    expect(page.locator('#pos')).to_contain_text('6 words')  # active .bib text, not main.typ
    expect(page.locator('#save')).not_to_contain_text('words')  # save state stays clean

    response = put_file(page.request, doc_project(page.request, doc_id), 'chapter.typ', 'alpha beta gamma')
    assert response.ok, response.text()
    open_entry(page, 'chapter.typ')
    expect(page.locator('#tabs button.tab').filter(has_text='chapter.typ')).to_be_visible()
    expect(page.locator('#pos')).to_contain_text('3 words')

    response = put_file(page.request, doc_project(page.request, doc_id), 'data.csv', 'alpha,beta,gamma\none,two,three\n')
    assert response.ok, response.text()
    open_entry(page, 'data.csv')
    expect(page.locator('#tabs button.tab').filter(has_text='data.csv')).to_be_visible()
    expect(page.locator('#pos')).to_contain_text('2 words')  # table editor counts its source text

    response = put_file(page.request, doc_project(page.request, doc_id), 'config.json', '{"words": "one two three"}')
    assert response.ok, response.text()
    open_entry(page, 'config.json')
    expect(page.locator('#tabs button.tab').filter(has_text='config.json')).to_be_visible()
    expect(page.locator('#pos')).to_contain_text('4 words')

    response = put_file(page.request, doc_project(page.request, doc_id), 'pixel.png', b'\x89PNG\r\n\x1a\n')
    assert response.ok, response.text()
    open_entry(page, 'pixel.png')
    expect(page.locator('#tabs button.tab').filter(has_text='pixel.png')).to_be_visible()
    expect(page.locator('#pos')).not_to_contain_text('words')  # binary placeholder has no word count

    page.locator('#tabs button.tab').first.click()
    expect(page.locator('#pos')).to_contain_text('5 words')

    open_private_copy(page, 'Word count template.typ')
    expect(page.locator('#pos')).to_contain_text('5 words')  # template text is a normal buffer too
    open_entry(page, 'Word count doc')
    expect(page.locator('#title')).to_have_text('Word count doc')
    expect(page.locator('#pos')).to_contain_text('5 words')

    create_doc(page, 'Empty word count doc')
    expect(page.locator('#pos')).not_to_contain_text('words')  # empty document: no stale count
    type_source(page, 'alpha beta gamma delta')
    expect(page.locator('#pos')).to_contain_text('4 words')

    open_entry(page, 'Word count doc')
    expect(page.locator('#title')).to_have_text('Word count doc')
    expect(page.locator('#pos')).to_contain_text('5 words')

    row = tree_row(page, 'Word count doc.typ')  # no doc open: welcome must drop the last count
    row.hover()
    row.locator('button.mini[data-side-menu]').click()
    page.get_by_role('menuitem', name='Move to trash').click()
    expect(page.locator('#title')).to_have_text('Welcome')
    expect(page.locator('#pos')).not_to_contain_text('words')
