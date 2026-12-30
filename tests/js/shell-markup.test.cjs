const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')

test('the preview toolbar keeps both toggles and the zoom group', () => {
  const html = fs.readFileSync('web/index.shell.html', 'utf8')
  let at = -1
  for (const id of ['followBtn', 'syncBtn', 'zMinus', 'zoomV', 'zPlus', 'fitBtn']) {
    const i = html.indexOf(`id="${id}"`)
    assert.ok(i > at, `${id} is missing or out of order in the preview toolbar`)
    at = i
  }
})

test('sidebar search and filter inputs are disabled search fields until login', () => {
  const html = fs.readFileSync('web/index.shell.html', 'utf8')
  const searchForm = html.match(/<form\b[^>]*class="sideSearch"[^>]*>([\s\S]*?)<\/form>/)
  assert.ok(searchForm)
  assert.match(searchForm[0], /\brole="search"/)
  assert.match(searchForm[0], /\bautocomplete="off"/)
  const qInput = searchForm[1].match(/<input\b[^>]*id="q"[^>]*>/)?.[0] || ''
  assert.match(qInput, /\btype="search"/)
  assert.match(qInput, /\bautocomplete="off"/)
  assert.match(qInput, /\bdisabled\b/)
  const treeInput = html.match(/<input\b[^>]*id="treeFilter"[^>]*>/)?.[0] || ''
  assert.match(treeInput, /\btype="search"/)
  assert.match(treeInput, /\bautocomplete="off"/)
  assert.match(treeInput, /\bdisabled\b/)
})
