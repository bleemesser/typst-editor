const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const vm = require('node:vm')
const read = name => fs.readFileSync('web/js/' + name, 'utf8')
const settings = read('89-sync-source.js') + read('90-settings.js')
const editorSync = read('40-editor-sync.js')
const slice = (src, a, b) => {
  const i = src.indexOf(a), j = src.indexOf(b, i)
  assert.ok(i >= 0 && j > i, 'missing slice ' + a)
  return src.slice(i, j)
}
const posOfLine = (t, ln) => { let p = 0; for (let i = 1; i < ln; i++) p = t.indexOf('\n', p) + 1; return p }
const item = (s, x0, y, w, h = 22) => ({ s, x0, y, w, h, vw: 1190, vh: 1684, rot: false })

function edCtx({ text, items, owned, active = '', secAt = {} }) {
  const log = []
  const c = vm.createContext({ posOfLine, text, items, owned, log, secAt, Math })
  vm.runInContext(`
    let followAll = true, docId = 'd', tplName = '', activeFile = ${JSON.stringify(active)}, syncEdOff = 0, syncEdX = -1, syncEdMiss = false, syncEdT = 0
    const window = {}, SYNC_MS = 60, pvTexts = [items], pvTextDone = [true], pvPageSize = { height: 842 }
    const document = { body: { classList: { contains: () => false } } }
    const slot = { getBoundingClientRect: () => ({ top: 0, height: 1684 }) }
    const pv = { clientHeight: 800, getBoundingClientRect: () => ({ top: 0 }), querySelectorAll: () => [slot] }
    function $() { return pv }
    function pvViewPage() { return 0 }
    function getT() { return text }
    const cm = { state: { doc: { lines: text.split('\\n').length, lineAt: p => ({ number: text.slice(0, p).split('\\n').length }) } }, scrollDOM: {} }
    function cmTop(p) { return p }
    function smoothFollow(el, y) { log.push(y) }
    function scrollEdge() { return 0 }
    function pvPageHint() { return 1 }
    function pvSecAtY() { return secAt }
    function pvSecAtLine() { return null }
    function pvSections() { return [] }
    for (const it of items) if (owned[it.s] != null) it.src = { key: activeFile, at: owned[it.s] }
  `, c)
  vm.runInContext(slice(settings, 'function syncEdTab', "try { $('preview').addEventListener('wheel'"), c)
  return c
}

test('reading follow takes the line at the reading point, not a longer line above that spans the middle', () => {
  const text = 'Merged cell content here\nGadget\nOther'
  const items = [item('Merged cell content here', 300, 378, 600), item('Gadget', 141, 400, 70)] // the reading point: viewport middle (y 400), page middle (x 595)
  const c = edCtx({ text, items, owned: { 'Merged cell content here': 0, Gadget: text.indexOf('Gadget') } })
  c.syncToEd()
  assert.deepEqual(c.log, [text.indexOf('Gadget')])
})

test('an open chapter tab follows its own text and leaves main-document text alone', () => {
  const chap = '= Chapter\nChapter words on the page.'
  const items = [item('Chapter words on the page.', 141, 400, 300)]
  const c = edCtx({ text: chap, items, owned: { 'Chapter words on the page.': 10 }, active: 'chap.typ' })
  c.syncToEd()
  assert.deepEqual(c.log, [10])
  const c2 = edCtx({ text: chap, items: [item('Main preface words.', 141, 400, 300)], owned: {}, active: 'chap.typ' })
  c2.syncToEd()
  assert.deepEqual(c2.log, []) // no section of this file at the reading point: no ratio jump inside the chapter
})

test('the 1:1 Yjs path repairs a start text that differed from Y', () => {
  const state = { y: 'abc', wrote: null }
  const c = vm.createContext({
    window: {}, state,
    ydoc: { transact: fn => fn() },
    ytext: { get length() { return state.y.length }, toString: () => state.y, insert: (i, s) => { state.y = state.y.slice(0, i) + s + state.y.slice(i) }, delete: (i, n) => { state.y = state.y.slice(0, i) + state.y.slice(i + n) } },
    shadow: 'abc',
    getT: () => 'xQbc', // the editor showed "xbc" (a session left it there), the reader typed Q at 1
    setYText: v => { state.wrote = v; state.y = v }
  })
  vm.runInContext(slice(editorSync, 'function pushLocal', 'function pullRemote') + ';globalThis.__push = pushLocal', c)
  c.__push({ iterChanges: cb => cb(1, 1, 1, 1, { toString: () => 'Q' }) }, 3)
  assert.equal(state.wrote, 'xQbc')
  assert.equal(state.y, 'xQbc')
  assert.equal(c.shadow, 'xQbc')
})

