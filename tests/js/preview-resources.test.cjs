const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const vm = require('node:vm')
const baseContext = vm.createContext
vm.createContext = o => { // the shared tab host helper of 80-files-images.js, as the page defines it
  const c = baseContext(o)
  if (!('tabHost' in o)) vm.runInContext("function tabHost() { return (typeof docId !== 'undefined' && docId) || (typeof docProject !== 'undefined' && docProject && !tplName ? '@' + docProject : '') }", c)
  return c
}

function callContext(sent) { // pvCall with a fake worker that records every message
  const source = fs.readFileSync('web/js/50-preview.js', 'utf8')
  const c = vm.createContext({ tplName: '', 
    setTimeout, clearTimeout, renderN: 1, pvMapped: false, pvSentSig: '', pvWorkerFiles: new Map(), pvWorkerFail: false, pvWorkerOk: true,
    pvJobs: new Map(), pvEnsureWorker: () => ({ postMessage: message => sent.push(message) }), t: key => key
  })
  vm.runInContext(source.slice(source.indexOf('let pvTail ='), source.indexOf('function pvJob(')), c)
  return c
}
const tick = () => new Promise(resolve => setImmediate(resolve))
const file = (name, sig) => ({ name, sig, bytes: new Uint8Array([1]) })

test('the worker gets every file after a reset, then only changed files and removed paths', async () => {
  const sent = [], c = callContext(sent)
  const job = (id, files) => ({ id, cmd: 'work', main: 'x', files })
  const p1 = c.pvCall(job(1, [file('a.png', 'a1'), file('b.typ', 'b1')]), 1)
  await tick()
  assert.equal(sent[0].reset, true)
  assert.deepEqual(sent[0].files.map(f => f.name), ['a.png', 'b.typ'])
  c.pvJobs.get(1).ok({})
  await p1
  c.renderN = 2
  const p2 = c.pvCall(job(2, [file('a.png', 'a1'), file('b.typ', 'b2')]), 2)
  await tick()
  assert.equal(sent[1].reset, false)
  assert.deepEqual(sent[1].files.map(f => f.name), ['b.typ']) // a live edit in a file tab sends that file only
  assert.deepEqual([...sent[1].drop], [])
  c.pvJobs.get(2).ok({})
  await p2
  c.renderN = 3
  const p3 = c.pvCall(job(3, [file('b.typ', 'b2')]), 3)
  await tick()
  assert.deepEqual([...sent[2].files], [])
  assert.deepEqual([...sent[2].drop], ['a.png'])
  c.pvJobs.get(3).ok({})
  await p3
})

test('a superseded compile is skipped, a failed mapping resets the worker files', async () => {
  const sent = [], c = callContext(sent)
  const job = (id, files) => ({ id, cmd: 'work', main: 'x', files })
  c.renderN = 2
  assert.equal((await c.pvCall(job(1, [file('a.png', 'a1')]), 1)).skip, true)
  const p2 = c.pvCall(job(2, [file('a.png', 'a1')]), 2)
  await tick()
  c.pvJobs.get(2).bad(Object.assign(new Error('init'), { mapped: false }))
  await assert.rejects(p2, /init/)
  assert.equal(c.pvMapped, false)
  c.renderN = 3
  const p3 = c.pvCall(job(3, [file('a.png', 'a1')]), 3)
  await tick()
  assert.equal(sent[1].reset, true)
  c.pvJobs.get(3).ok({})
  await p3
})

function fileContext(files, cache = new Map()) {
  const source = fs.readFileSync('web/js/50-preview.js', 'utf8')
  const c = vm.createContext({ tplName: '',  docId: 'doc', docProject: 'p', openN: 1, docMain: () => '/__doc__.typ', fileUrl: path => '/api/projects/p/files/' + path,
    filesChanged() {}, queueTabs() {}, updateProjectFontMeta() {}, filesSig: '', docResReadonly: false, tabSig: '', console: { warn() {} },
    filesDirty: false, filesAt: Date.now(), FILES_TTL: 15000, lastFiles: files, fileCache: cache,
    activeFile: '', tabDirty: false, fetch: async () => ({ ok: true, arrayBuffer: async () => new Uint8Array([1]).buffer }),
    api: async () => ({ files }), pvFileSig: n => n, pvBibSig: '', bibKeys: [], TextDecoder, Uint8Array,
    t: (_key, args) => args.name + ': HTTP ' + args.status, setTimeout: fn => fn() })
  vm.runInContext(source.slice(source.indexOf('async function pvFiles()'), source.indexOf('const pvStale =')), c)
  return c
}

test('every render retains all 51 image inputs and prunes only deleted inputs', async () => {
  const files = Array.from({ length: 51 }, (_, i) => ({ path: `image-${i}.png`, size: 1, version: 'v1' }))
  const c = fileContext(files)
  for (let i = 0; i < 3; i++) {
    await c.pvFiles()
    assert.equal(c.fileCache.size, 51)
    assert.ok(files.every(f => c.fileCache.has(f.path)))
  }
  c.lastFiles = files.slice(1)
  await c.pvFiles()
  assert.equal(c.fileCache.size, 50)
  assert.equal(c.fileCache.has('image-0.png'), false)
})

test('loading another image cannot evict current inputs larger than 100 MB', async () => {
  const size = 60 * 1024 * 1024
  const files = [{ path: 'a.png', size, version: 'v1' }, { path: 'b.png', size, version: 'v1' }, { path: 'c.png', size: 1, version: 'v1' }]
  const cache = new Map(files.slice(0, 2).map(f => [f.path, { version: 'v1', bytes: { length: size } }]))
  const c = fileContext(files, cache)
  await c.pvFiles()
  assert.equal(cache.size, 3)
})

test('failed image downloads stop resource preparation and can recover on the next render', async () => {
  const c = fileContext([{ path: 'god-test.png', size: 1, version: 'v2' }])
  c.fileCache.set('god-test.png', { version: 'v1', bytes: new Uint8Array([0]) })
  const fetch = c.fetch
  c.fetch = async () => ({ ok: false, status: 403 })
  await assert.rejects(c.pvFiles(), /god-test.png: HTTP 403/)
  assert.equal(c.fileCache.get('god-test.png').version, 'v1')
  c.fetch = fetch
  await c.pvFiles()
  assert.equal(c.fileCache.get('god-test.png').version, 'v2')
})

test('temporary image server and network failures recover once without reloading', async () => {
  for (const network of [false, true]) {
    const c = fileContext([{ path: 'god-test.png', size: 1, version: 'v1' }])
    const success = c.fetch
    let calls = 0
    c.fetch = async (...args) => {
      if (++calls === 1) {
        if (network) throw Error('connection interrupted')
        return { ok: false, status: 503 }
      }
      return success(...args)
    }
    await c.pvFiles()
    assert.equal(calls, 2)
    assert.ok(c.fileCache.has('god-test.png'))
  }
})

test('persistent server failures stop after two attempts and retain readable diagnostics', async () => {
  const c = fileContext([{ path: 'god-test.png', size: 1, version: 'v1' }])
  let calls = 0
  c.fetch = async () => { calls++; return { ok: false, status: 503 } }
  await assert.rejects(c.pvFiles(), error => error.diags[0].message === 'god-test.png: HTTP 503')
  assert.equal(calls, 2)
})

test('a deleted file refreshes the list once instead of blocking the preview', async () => {
  const files = [{ path: 'gone.png', size: 1, version: 'v1' }, { path: 'keep.png', size: 1, version: 'v1' }]
  const c = fileContext(files)
  c.filesAt = 0 // first list still names the deleted file
  c.fetch = async url => String(url).includes('gone.png')
    ? { ok: false, status: 404 }
    : { ok: true, arrayBuffer: async () => new Uint8Array([1]).buffer }
  let lists = 0
  c.api = async (_m, url) => url.endsWith('/resources') ? { files: [] } : { files: lists++ === 0 ? files : [files[1]] }
  await c.pvFiles()
  assert.equal(lists, 2)
  assert.ok(c.fileCache.has('keep.png'))
  assert.equal(c.fileCache.has('gone.png'), false)
  assert.equal(c.filesDirty, false)
})

test('a content error after the worker mapped the files does not resend them', async () => {
  const sent = [], c = callContext(sent)
  const job = id => ({ id, cmd: 'work', main: 'x', files: [file('img.png', 'i1')] })
  const first = c.pvCall(job(1), 1)
  await tick()
  c.pvJobs.get(1).bad(Object.assign(new Error('content'), { mapped: true, diags: [] }))
  await assert.rejects(first, /content/)
  assert.equal(c.pvMapped, true)
  c.renderN = 2
  const second = c.pvCall(job(2), 2)
  await tick()
  assert.equal(sent[1].reset, false)
  assert.deepEqual([...sent[1].files], [])
  c.pvJobs.get(2).ok({})
  await second
})

test('project files load once by path and a moved document remaps the compiler shadow', async () => {
  const c = fileContext([{ path: 'img/logo.png', size: 1, version: 'v1' }])
  const urls = [], fetch = c.fetch
  c.fetch = async url => { urls.push(url); return fetch() }
  let main = '/__doc__.typ'
  c.docMain = () => main
  const before = (await c.pvFiles()).sig
  main = '/Chapters/__doc__.typ' // the document moved into a folder: its relative paths start there now
  assert.notEqual((await c.pvFiles()).sig, before)
  assert.deepEqual(urls, ['/api/projects/p/files/img/logo.png'])
})

test('JS OpenType parser extracts family names from vendored fonts and rejects corrupt bytes', () => {
  const source = fs.readFileSync('web/js/50-preview.js', 'utf8')
  const c = vm.createContext({ tplName: '',  Uint8Array, DataView, Map, Set, TextDecoder })
  vm.runInContext(source.slice(source.indexOf('const FONT_EXT ='), source.indexOf('let pvTextDone =')), c)
  const libFile = fs.readdirSync('vendor').find(f => f.startsWith('font-LibertinusSerif-Regular'))
  const djFile = fs.readdirSync('vendor').find(f => f.startsWith('font-DejaVuSansMono-b4'))
  assert.deepEqual([...c.parseFontFamiliesJS(new Uint8Array(fs.readFileSync('vendor/' + libFile)))], ['Libertinus Serif'])
  assert.deepEqual([...c.parseFontFamiliesJS(new Uint8Array(fs.readFileSync('vendor/' + djFile)))], ['DejaVu Sans Mono'])
  assert.deepEqual([...c.parseFontFamiliesJS(new Uint8Array([1, 2, 3, 4]))], [])
})

test('server font selection is eager for small sets and limited to quoted families for large sets', async () => {
  const source = fs.readFileSync('web/js/50-preview.js', 'utf8')
  let nextResp = { fonts: [], families: [] }
  const c = vm.createContext({ tplName: '',  Uint8Array, DataView, Map, Set, TextDecoder, fileCache: new Map(), api: async () => nextResp, docId: '', queueRender() {} })
  vm.runInContext(source.slice(source.indexOf('const FONT_EXT ='), source.indexOf('let pvTextDone =')), c)
  // Small set (<=25 files, <=25MB): eager
  nextResp = { fonts: [{ id: 'a', families: ['Inter'], size: 1000, url: '/api/fonts/a' }, { id: 'b', families: ['Fira Sans'], size: 1000, url: '/api/fonts/b' }], families: ['Fira Sans', 'Inter'] }
  await c.loadServerFonts()
  assert.equal(c.selectServerFontCatalog('Hello world').picked.length, 2)
  assert.deepEqual(c.selectServerFontCatalog('#set text(font: "Inter")').wait.map(f => f.id), ['a', 'b']) // a small set loads whole before the first compile: the font set never changes later
  // Large set (>25 files): on-demand by quoted strings + demand set
  nextResp = { fonts: Array.from({ length: 30 }, (_, i) => ({ id: 'f' + i, families: ['Font ' + i], size: 1000, url: '/api/fonts/f' + i })), families: [] }
  await c.loadServerFonts()
  assert.deepEqual([...c.selectServerFontCatalog('#set text(font: "Font 7")').picked.map(f => f.id)], ['f7'])
  assert.deepEqual([...c.selectServerFontCatalog('plain').picked.map(f => f.id)], [])
})

test('pvCall omits font payloads once the worker applied that font signature', async () => {
  const sent = [], c = callContext(sent)
  const job = (id, fontSig) => ({ id, cmd: 'work', main: 'hi', files: [], fontSig, serverFonts: [{ id: 'a' }], projectFonts: [{ name: 'f.ttf' }] })
  const p1 = c.pvCall(job(1, 'a|f.ttf:v1'), 1)
  await tick()
  assert.equal(sent[0].serverFonts.length, 1)
  c.pvJobs.get(1).ok({ fontsApplied: true })
  await p1
  c.renderN = 2
  const p2 = c.pvCall(job(2, 'a|f.ttf:v1'), 2)
  await tick()
  assert.equal(sent[1].serverFonts, undefined)
  assert.equal(sent[1].projectFonts, undefined)
  c.pvJobs.get(2).ok({ fontsApplied: true })
  await p2
})

test('mediaInsert emits #set text(font: ...) for font files instead of #image(...)', () => {
  const source = fs.readFileSync('web/js/80-files-images.js', 'utf8')
  const fn = source.slice(source.indexOf('function mediaInsert('), source.indexOf('function filesChanged('))
  const c = vm.createContext({ tplName: '',  FONT_EXT: /\.(ttf|otf|ttc|otc)$/i, projectFontByPath: new Map([['fonts/Acme.ttf', ['Acme Sans']], ['fonts/Odd.ttf', ['Say "Hi" \\o/']]]), refTo: p => p })
  const preview = fs.readFileSync('web/js/50-preview.js', 'utf8')
  vm.runInContext(preview.slice(preview.indexOf('const typstStr ='), preview.indexOf('const BUILTIN_FONTS =')), c)
  vm.runInContext(fn, c)
  assert.equal(c.mediaInsert('fonts/Odd.ttf'), '#set text(font: "Say \\"Hi\\" \\\\o/")')
  assert.equal(c.mediaInsert('fonts/Acme.ttf'), '#set text(font: "Acme Sans")')
  assert.equal(c.mediaInsert('fonts/Fallback.otf'), '#set text(font: "Fallback")')
  assert.equal(c.mediaInsert('img/a.png'), '#image("img/a.png", width: 80%)')
})
