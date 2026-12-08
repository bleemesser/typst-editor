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

const read = f => fs.readFileSync(f, 'utf8')
const between = (src, a, b) => { const i = src.indexOf(a), j = src.indexOf(b, i); return src.slice(i, j < 0 ? src.length : j) }
const login = read('web/js/96-login-actions.js')
const docs = read('web/js/60-docs.js')
const files = read('web/js/80-files-images.js')
const fn = (src, head) => { const i = src.indexOf(head); assert.ok(i >= 0, head); return src.slice(i, src.indexOf('\n}', i) + 2) } // a top-level function up to its closing brace

test('closing a live tab never force-saves its Yjs snapshot over the room', () => {
  const calls = [], handlers = {}
  const c = vm.createContext({ tplName: '',  handlers, fetch: (url, o) => calls.push([url, o]), addEventListener: (ev, fn) => { handlers[ev] = fn },
    prov: { wsconnected: true }, synced: true, ydoc: {}, ytext: { toString: () => 'live text' }, docId: 'd1', docRole: 'owner', openedTrashed: false,
    tplName: '', tplDirty: false, tabDirty: false, activeFile: '', fileLive: null, localStorage: { removeItem() {} }, lsSet() {},
    $: () => ({ textContent: 'Saving…' }), t: k => k })
  vm.runInContext(between(login, "addEventListener('pagehide'", 'function oidcErrMsg'), c)
  handlers.pagehide()
  assert.deepEqual(calls, [])
})

test('an explicit save never escalates a 409 to force on its own; the retry stays bound to its document', async () => {
  const posts = [], toasts = []
  const c = vm.createContext({ tplName: '',  window: {}, docId: 'd1', tplName: '', activeFile: '', synced: true, docRole: 'owner', ytext: { toString: () => 'x' },
    prov: { wsconnected: true }, navigator: { onLine: true }, saveT: 0, tplT: 0, clearTimeout() {}, wsLive: () => true, t: k => k,
    $: () => ({}), toast: (msg, fn) => toasts.push(fn),
    api: async (m, u, body) => { posts.push(body); const e = new Error('conflict'); e.status = 409; throw e } })
  vm.runInContext(fn(docs, 'async function saveNow('), c)
  await c.saveNow(false, false)
  assert.equal(posts.length, 1)
  assert.equal(posts[0].force, undefined)
  vm.runInContext("docId = 'd2'", c)
  toasts[0]()
  assert.equal(posts.length, 1) // another document is open now: the stale retry does nothing
})

const preview = read('web/js/50-preview.js')
const pvCtx = (files, fetch) => {
  const c = vm.createContext({ tplName: '',  docId: 'doc', docProject: 'p', openN: 1, docMain: () => '/__doc__.typ', fileUrl: p => p, filesChanged() {}, queueTabs() {},
    updateProjectFontMeta() {}, filesSig: '', docResReadonly: false, tabSig: '', console: { warn() {} }, filesDirty: false, filesAt: Date.now(), FILES_TTL: 15000,
    lastFiles: files, fileCache: new Map(), activeFile: '', tabDirty: false, fetch, api: async () => ({ files }), pvFileSig: n => n, pvBibSig: '', bibKeys: [],
    TextDecoder, Uint8Array, liveTab: () => false, t: (_k, a) => a.name, setTimeout: f => f() })
  vm.runInContext(between(preview, 'async function pvFiles()', 'const pvStale ='), c)
  return c
}

test('a preview fetch never overwrites bytes written while it was in flight', async () => {
  let answer
  const c = pvCtx([{ path: 'm.typ', version: 'v1' }], () => new Promise(r => { answer = r }))
  const run = c.pvFiles()
  await new Promise(r => setImmediate(r))
  const live = { version: 'v1', bytes: new Uint8Array([9]) }
  c.fileCache.set('m.typ', live) // the live module text arrived meanwhile
  answer({ ok: true, arrayBuffer: async () => new Uint8Array([1]).buffer })
  await run
  assert.equal(c.fileCache.get('m.typ'), live)
})

test('a late 404 from a reopened document does not evict a file from the current list', async () => {
  let answer
  const files = [{ path: 'x.typ', version: 'v1' }]
  const c = pvCtx(files, () => answer ? Promise.resolve({ ok: true, arrayBuffer: async () => new ArrayBuffer(1) }) : new Promise(r => { answer = r }))
  const run = c.pvFiles()
  await new Promise(r => setImmediate(r))
  c.openN = 2 // navigation while the request ran
  c.api = async () => { throw new Error('offline') } // the list refresh cannot heal it
  answer({ ok: false, status: 404 })
  await run
  assert.deepEqual(c.lastFiles.map(f => f.path), ['x.typ'])
})

test('a finished upload only inserts where it was started', () => {
  const c = vm.createContext({ tplName: '',  docId: 'A', openN: 1, activeFile: '', window: {} })
  const same = vm.runInContext(files.split('\n').find(l => l.startsWith('const uploadHere')) + '\nuploadHere', c)()
  assert.equal(same(), true)
  c.activeFile = 'm.typ'; assert.equal(same(), false)
  c.activeFile = ''; c.docId = 'B'; c.openN = 2; assert.equal(same(), false)
  c.docId = 'A'; c.window.changeSession = {}; assert.equal(same(), false)
})

const inbox = read('web/js/features/inbox.js')
const inboxCtx = extra => {
  const posts = []
  const c = vm.createContext({ tplName: '',  posts, window: {}, docId: 'cur', docProject: 'p0', activeFile: '', hidePops() {}, loadInbox() {}, toast() {}, t: k => k,
    lastOwn: [{ id: 'd1', project_id: 'p1' }], lastShared: [], api: async (m, u) => { if (m === 'POST') posts.push(u); return { base: 's', snapshots: [] } },
    openChanges: async () => {}, ...extra })
  vm.runInContext(fn(inbox, 'async function inboxLeaveSession(') + fn(inbox, 'async function goInbox(') + fn(inbox, 'async function openProjectChanges('), c)
  return c
}

test('an inbox click marks the notification read only when its destination opened', async () => {
  const stay = inboxCtx({ openDoc: async () => {} }) // a draft prompt answered with Stay: nothing opens
  await stay.goInbox({ id: 'n1', type: 'mention', doc_id: 'd1', project_id: 'p1', ref: 'c1' })
  assert.deepEqual(stay.posts, [])
  const session = inboxCtx({ window: { changeSession: {} }, endChangeSession: async () => false, openDoc: async () => { throw new Error('must not open') } })
  await session.goInbox({ id: 'n2', type: 'changes', project_id: 'p1' })
  assert.deepEqual(session.posts, []) // declined leaving the session: no dialog, no read, no seen
  const ok = inboxCtx({ openDoc: async id => { ok.docId = id; ok.docProject = 'p1' } })
  await ok.goInbox({ id: 'n3', type: 'share', doc_id: 'd1', project_id: 'p1' })
  assert.deepEqual(ok.posts, ['/api/notifications/n3/read'])
})

const zz = read('web/js/features/zz-change-packages.js')

test('a proposal fetched for project A never starts a session in project B', async () => {
  const calls = []
  const c = vm.createContext({ tplName: '',  docProject: 'B', openedTrashed: false, window: {}, sessionStarting: false, synced: true, api: async u => calls.push(u) })
  vm.runInContext(fn(zz, 'async function startChangeSession('), c)
  assert.equal(await c.startChangeSession({ id: 'p1', files: [] }, 'A'), undefined)
  assert.deepEqual(calls, [])
})

test('proposal navigation follows click order, not the order the preflights answer', async () => {
  const opened = [], pending = {}
  const c = vm.createContext({ tplName: '',  window: { changeSession: { project: 'p' } }, opened,
    openDoc: async id => opened.push(id), sessionActivate: async () => {}, endChangeSession: async () => true,
    api: (m, u) => new Promise(r => { pending[u.split('/').pop()] = () => r({ project_id: 'p' }) }) })
  vm.runInContext(between(zz, 'const sessionOriginalOpenDoc', 'const sessionOriginalOpenTpl'), c)
  const a = c.openDoc('A'), b = c.openDoc('B')
  pending.B(); await b
  pending.A(); await a
  assert.deepEqual(opened, ['B'])
})

test('the document stash restore only writes into the document editor', () => {
  const src = docs.slice(docs.indexOf("toast(t('docs.stashFound'), async"), docs.indexOf("toast(t('docs.stashRestored'))"))
  assert.match(src, /activeFile && !await switchTab\(''\)/)
  assert.match(src, /activeFile \|\| window\.changeSession \|\| window\.suggestionDraft\) return/)
})

test('a module stash never lands in a proposal that shows the same path', () => {
  const toasts = [], saves = []
  const c = vm.createContext({ tplName: '',  activeFile: 'a.typ', docId: 'd', window: { changeSession: {} }, tabDirty: false, Date, getT: () => 'server',
    localStorage: { getItem: () => JSON.stringify({ t: Date.now(), c: 'server plus' }), removeItem() {} }, toast: (m, fn) => toasts.push(fn), t: k => k,
    fileStashKey: (d, k) => d + k, setT() { saves.push('setT') }, queueFileSave() { saves.push('save') }, queueRender() {} })
  vm.runInContext(fn(files, 'function offerFileStash('), c)
  c.offerFileStash('d', 'a.typ')
  toasts[0]()
  assert.deepEqual(saves, [])
})

test('a save conflict that answers after another document opened offers nothing for it', async () => {
  const toasts = [], save = { textContent: '' }
  let reject
  const c = vm.createContext({ tplName: '',  window: {}, docId: 'A', tplName: '', activeFile: '', synced: true, docRole: 'owner', ytext: { toString: () => 'x' },
    prov: { wsconnected: true }, navigator: { onLine: true }, saveT: 0, tplT: 0, clearTimeout() {}, wsLive: () => true, t: k => k,
    $: () => save, toast: (msg, fn) => toasts.push(fn),
    api: () => new Promise((_, r) => { reject = r }) })
  vm.runInContext(fn(docs, 'async function saveNow('), c)
  const run = c.saveNow(false, false)
  vm.runInContext("docId = 'B'; prov = { wsconnected: true }", c)
  reject(Object.assign(new Error('conflict'), { status: 409 }))
  await run
  assert.deepEqual(toasts, [])
  assert.equal(save.textContent, '')
})

test('a proposal notification stays unread when its proposal did not open', async () => {
  const declined = inboxCtx({ openTopPackage: async () => false, docProject: 'p1' })
  await declined.goInbox({ id: 'n4', type: 'proposal', project_id: 'p1', ref: 'pkg' })
  assert.deepEqual(declined.posts, [])
  const opened = inboxCtx({ openTopPackage: async () => true })
  await opened.goInbox({ id: 'n5', type: 'proposal', project_id: 'p1', ref: 'pkg' })
  assert.deepEqual(opened.posts, ['/api/notifications/n5/read'])
})

test('closing a connected tab stashes text the socket has not sent yet', () => {
  const stash = {}, handlers = {}
  const c = vm.createContext({ tplName: '',  handlers, fetch() {}, addEventListener: (ev, fn) => { handlers[ev] = fn },
    prov: { wsconnected: true, ws: { bufferedAmount: 12 } }, synced: true, ydoc: {}, ytext: { toString: () => 'last words' }, docId: 'd1', docRole: 'owner', openedTrashed: false,
    tplName: '', tplDirty: false, tabDirty: false, activeFile: '', fileLive: null, localStorage: { removeItem() {} }, lsSet: (k, v) => { stash[k] = JSON.parse(v).c },
    $: () => ({ textContent: 'docs.saved' }), t: k => k })
  vm.runInContext(between(login, "addEventListener('pagehide'", 'function oidcErrMsg'), c)
  handlers.pagehide()
  assert.deepEqual(stash, { 'typst-pending-d1': 'last words' })
})

const live = read('web/js/features/file-live.js')
const liveCtx = extra => {
  const stash = {}, handlers = {}, save = { textContent: '' }
  const prov = { wsconnected: true, on: (ev, fn) => { handlers[ev] = fn }, awareness: { on() {} }, destroy() {} }
  const c = vm.createContext({ tplName: '',  stash, handlers, save, TEXT_EXT: /\.typ$/, docProject: 'p', docId: 'd', activeFile: 'a.typ', window: {}, fileLive: null, mainThreads: null,
    location: { protocol: 'http:', host: 'h' }, setTimeout: () => 0, clearTimeout() {}, t: k => k, $: () => save, text: 'abc',
    Y: { Doc: class { getText() { return { observe() {}, toString: () => c.text } } destroy() {} } }, WebsocketProvider: function () { return prov },
    yPush() {}, getT: () => c.text, renderPeers() {}, closePop() {}, loadComments: async () => {}, lsSet: (k, v) => { stash[k] = JSON.parse(v).c },
    fileStashKey: (d, k) => d + '/' + k, ...extra })
  vm.runInContext(live, c)
  return { c, prov, handlers, save, stash }
}

test('typing in a live module while its room is down marks it unsaved and stashes it before the room is dropped', async () => {
  const { c, prov, handlers, save, stash } = liveCtx()
  const opened = c.openFileLive('a.typ')
  handlers.synced(true)
  c.fileLive = await opened
  assert.equal(c.fileLive.ytext.toString(), 'abc')
  prov.wsconnected = false
  c.text = 'abc offline'
  c.fileLocal(null, 3)
  assert.equal(c.fileLive.dirty, true)
  assert.equal(save.textContent, 'docs.offlineRetry')
  c.closeFileLive() // tab switch while offline
  assert.deepEqual({ ...stash }, { 'd/a.typ': 'abc offline' })
})

test('a live module that resyncs after offline typing is clean again and not stashed', async () => {
  const { c, prov, handlers, save, stash } = liveCtx()
  const opened = c.openFileLive('a.typ'); handlers.synced(true); c.fileLive = await opened
  prov.wsconnected = false; c.fileLocal(null, 3)
  handlers.synced(false); prov.wsconnected = true; handlers.synced(true)
  assert.equal(c.fileLive.dirty, false)
  assert.equal(save.textContent, 'docs.saved')
  c.closeFileLive()
  assert.deepEqual({ ...stash }, {})
})

test('restoring a module stash is a normal editor edit (the live room gets it), never a REST save around the room', () => {
  const dispatched = [], toasts = []
  const c = vm.createContext({ tplName: '',  activeFile: 'a.typ', docId: 'd', window: {}, tabDirty: false, text: 'server', Date,
    localStorage: { getItem: () => JSON.stringify({ t: Date.now(), c: 'server plus' }), removeItem() {} },
    getT: () => c.text, liveTab: () => true, toast: (m, fn) => toasts.push(fn), t: k => k, fileStashKey: (d, k) => d + k,
    cm: { dispatch: tr => dispatched.push(tr) }, queueFileSave: () => { throw new Error('no REST save for a live tab') } })
  vm.runInContext(read('web/js/40-editor-sync.js').split('const deltaMap')[0] + fn(files, 'function offerFileStash('), c)
  c.offerFileStash('d', 'a.typ')
  toasts[0]()
  assert.deepEqual(JSON.parse(JSON.stringify(dispatched)), [{ changes: { from: 6, to: 6, insert: ' plus' } }])
  assert.equal(c.tabDirty, false)
  c.window.changeSession = {} // a proposal shows this path now: the stash must not land in it
  toasts[0]()
  assert.equal(dispatched.length, 1)
})

const sync = read('web/js/40-editor-sync.js')

test('a peer edit to the main room in proposal mode moves the document comments, not the module ones', () => {
  const seen = []
  const c = vm.createContext({ tplName: '',  window: { changeSession: {} }, shadow: 'abc', ytext: { toString: () => 'xabc' }, synced: true,
    threads: [{ id: 'module' }], mainThreads: [{ id: 'main' }], queueContentRefresh() {}, sessionRemote() {}, refreshHl() {}, queueRender() {},
    mapThreads: () => seen.push(c.threads[0].id) })
  vm.runInContext(sync.split('function setYText')[0] + fn(sync, 'function pullRemote(') + fn(live, 'function withMainThreads('), c)
  c.pullRemote({ delta: [{ insert: 'x' }] })
  assert.deepEqual(seen, ['main'])
  assert.equal(c.threads[0].id, 'module')
})

test('a tab switch keeps the old room until it commits, and a click back on the shown tab cancels it', async () => {
  const src = fn(files, 'async function switchTab(')
  const order = []
  let release
  const room = { path: 'b.typ', ytext: { toString: () => 'B live' }, shadow: '' }
  const c = vm.createContext({ tplName: '',  window: {}, docId: 'd', openN: 1, tabSeq: 0, activeFile: 'a.typ', tabDirty: false, fileT: 0, lastFiles: [{ path: 'b.typ' }],
    TEXT_EXT: /\.typ$/, fileLive: { path: 'a.typ' }, clearTimeout() {}, flushTab: async () => true, tabSaveState() {}, saveDocScroll() {},
    loadProjectFiles: async () => {}, canFileLive: () => true, openFileLive: () => new Promise(r => { release = () => r(room) }),
    closeFileLive: () => order.push('close'), dropFileLive: r => order.push('drop ' + r.path), setT() { order.push('setT') } })
  vm.runInContext(src, c)
  const pending = c.switchTab('b.typ')
  await new Promise(r => setTimeout(r))
  assert.equal(c.fileLive.path, 'a.typ') // a stays live while b loads
  assert.equal(await c.switchTab('a.typ'), true)
  release()
  assert.equal(await pending, false)
  assert.deepEqual(order, ['drop b.typ']) // only the canceled request's own room goes; a's room is untouched
  assert.equal(c.activeFile, 'a.typ')
})
