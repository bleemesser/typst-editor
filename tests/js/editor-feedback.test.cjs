const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const vm = require('node:vm')
const read = name => fs.readFileSync('web/js/' + name, 'utf8')
const syncSource = read('89-sync-source.js')
const pvCode = read('50-preview.js')
const pvSlice = pvCode.slice(pvCode.indexOf('function srcMask'), pvCode.indexOf('function pvSecAt'))
const ctx = vm.createContext({})
vm.runInContext(syncSource, ctx)
function outlineCtx(extra) { // real source parser + heading matcher, not stubs
  const c = vm.createContext({ posOfLine: (t, ln) => { let p = 0; for (let i = 1; i < ln; i++) p = t.indexOf('\n', p) + 1; return p },
    renderN: 1, shownN: 1, pvOutline: [], ...extra })
  vm.runInContext(syncSource, c)
  vm.runInContext(pvSlice, c)
  return c
}

test('outline detection ignores fenced code and comments', () => {
  const c = outlineCtx({})
  const t = ['```typst', '#outline()', '= Fake heading', '```', '', '/* #outline()', '= Also fake */', '', '= Real heading', '', '#outline()'].join('\n')
  assert.deepEqual(Array.from(c.srcHeadings(t), h => [h.line, h.title]), [[9, 'Real heading']])
})
test('comparisons survive label stripping while real labels disappear', () => {
  assert.equal(ctx.syncPlain('if a < b and c > d then'), 'if a b and c d then')
  assert.equal(ctx.syncPlain('$a < b > c$'), 'a b c')
  assert.equal(ctx.syncPlain('see <fig:chart> and <tab:x>'), 'see and')
})
test('source headings skip raw blocks, comments and inline markup', () => {
  const c = outlineCtx({})
  const t = ['= #link("x")[Quelle]', '', '```typst', '= Fake', '```', '', '/* = Also fake */', '= **Bold** real'].join('\n')
  assert.deepEqual(Array.from(c.srcHeadings(t), h => h.title), ['#link("x")[Quelle]', '**Bold** real'])
  assert.equal(c.syncShow('**Bold** real'), 'Bold real')
})
test('outline matching tolerates template numbering and inline markup', () => {
  const c = outlineCtx({ pvOutline: [{ title: '1.2 Einleitung', page: 0 }, { title: 'A. Anhang', page: 1 }, { title: 'A Brief History', page: 2 }] })
  assert.equal(c.pvOlMatch('Einleitung', 0), 0)
  assert.equal(c.pvOlMatch('Anhang', 1), 1)
  assert.equal(c.pvOlMatch('A Brief History', 2), 2)
  assert.equal(c.pvOlMatch('#link("x")[Quelle]', 0), -1)
})
test('section interpolation reaches the next heading at the last page', () => {
  const c = ctx
  assert.equal(c.pvPageHint(1, 21, 3, { sec: { line: 1, page: 0 }, next: { line: 21, page: 2 } }, 1), 20) // last line before the next heading
  assert.equal(c.pvPageHint(0, 11, 2, { sec: { line: 1, page: 0 }, next: { line: 11, page: 1 } }, 1), 10)
})
test('inline commands with one nested bracket level keep their visible text', () => {
  assert.equal(ctx.syncPlain('#grid(columns: (1fr, 1fr))[hidden]'), 'hidden')
  assert.equal(ctx.syncPlain('#link("a b")[Label]'), 'label')
})
test('prefiltered completion results are recomputed after typing', () => {
  const src = read('20-completions.js')
  const start = src.indexOf('const T_KW')
  const end = src.indexOf('function typstHover')
  const c = vm.createContext({ window: {}, snippetCompletion: (_s, c) => c, typstGlobalCompletions: [], typstMathCompletions: [], tplName: '', activeFile: '', tabName: () => 'main.typ' })
  vm.runInContext(src.slice(start, end), c)
  const complete = text => c.typstComplete({ pos: text.length, state: { doc: { sliceString: () => text } } })
  assert.ok(complete('#').options.some(o => o.label === '#set'))
  assert.equal(complete('#').validFor, undefined)
  assert.equal(complete('#ali'), null)
  assert.deepEqual(Array.from(complete('#sho').options, o => o.label), ['#show'])
})

test('project completions requery every prefiltered context', () => {
  const src = read('20-completions.js')
  const files = Array.from({ length: 60 }, (_, i) => ({ name: `module-${i}.typ` }))
  const c = vm.createContext({ window: {}, snippetCompletion: (_s, c) => c,
    typstGlobalCompletions: [{ label: 'alpha' }], typstMathCompletions: [],
    typstBuiltinSignatures: { page: [['paper', 2, ['value:"a3"', 'value:"a4"']]] },
    tplName: '', activeFile: '', tabName: () => 'main.typ', t: k => k,
    fileRefs: () => files.map(f => f.name), bibKeys: ['alpha', 'beta'],
    getT: () => '<alpha> <beta>',
    typstParser: { parse: () => ({ resolveInner: () => ({ name: 'Error' }) }) },
  })
  vm.runInContext(src.slice(src.indexOf('const T_KW'), src.indexOf('function typstHover')), c)
  const complete = text => c.typstComplete({ pos: text.length, explicit: true,
    state: { doc: { length: text.length, sliceString: () => text } },
    matchBefore: () => ({ from: 0, text }),
  })
  for (const text of ['#include "', '#ref(<', '#cite(<', '#set page(', '#set page(paper: "', '#', '#alp', 'module']) {
    const result = complete(text)
    assert.ok(result?.options.length, text)
    assert.equal(result.filter, false, text)
    assert.equal(result.validFor, undefined, text)
  }
  assert.equal(complete('#include "').options.length, 50)
  assert.deepEqual(Array.from(complete('#include "module-59').options, o => o.label), ['module-59.typ'])
  assert.deepEqual(Array.from(complete('#ref(<alp').options, o => o.label), ['<alpha>'])
  assert.deepEqual(Array.from(complete('#cite(<bet').options, o => o.label), ['beta'])
  assert.equal(complete('#cite("bet'), null)
})

test('image view renders a typed blob, ignores stale loads and releases its URL', async () => {
  const elements = { editWrap: { appendChild: node => { elements.imageFile = node } }, cmWrap: { hidden: false } }
  const urls = [], revoked = [], requests = []
  const c = vm.createContext({ window: {}, docId: 'd', docProject: 'p', tabHost: () => 'd', lastFiles: [], FONT_EXT: /\.(ttf|otf|ttc|otc)$/i, fileUrl: path => '/api/projects/p/files/' + path, activeFile: 'plot.svg', tplName: '',
    $: id => elements[id], el: tag => ({ tag, dataset: {}, replaceChildren(...nodes) { this.children = nodes } }),
    fetch: url => new Promise(resolve => requests.push({ url, resolve })), Blob,
    URL: { createObjectURL: blob => { urls.push(blob); return 'blob:' + urls.length }, revokeObjectURL: url => revoked.push(url) } })
  vm.runInContext(read('features/image-file.js'), c)
  const pending = c.paintImageFile('plot.svg')
  requests[0].resolve({ ok: true, arrayBuffer: async () => new ArrayBuffer(1) })
  await pending
  assert.equal(urls[0].type, 'image/svg+xml')
  assert.equal(elements.imageFile.children[0].src, 'blob:1')
  const stale = c.paintImageFile('other.png')
  c.activeFile = ''; await c.paintImageFile('main.typ')
  requests[1].resolve({ ok: true, arrayBuffer: async () => new ArrayBuffer(2) })
  await stale
  assert.equal(urls.length, 1)
  assert.deepEqual(revoked, ['blob:1'])
  assert.equal(elements.imageFile.hidden, true)
})

test('confirmation dialog, toast and row menu clicks do not close the history popover', () => {
  const src = read('88-share-offline.js')
  const handler = src.slice(src.indexOf("document.addEventListener('click'"), src.indexOf("document.addEventListener('click'" ) + 160)
  assert.ok(handler.includes("if (e.target.closest('#modal,#toast,#menu,#submenu,[role^=menuitem]')) return"))
})

