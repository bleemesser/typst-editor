const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const vm = require('node:vm')
const zz = fs.readFileSync('web/js/features/zz-change-packages.js', 'utf8')
const docs = fs.readFileSync('web/js/60-docs.js', 'utf8')
const hlx = fs.readFileSync('web/js/30-highlight-theme.js', 'utf8')
const files = fs.readFileSync('web/js/80-files-images.js', 'utf8')
const plain = value => JSON.parse(JSON.stringify(value))

function node(cls, text) {
  const classSet = n => new Set(String(n.className || '').split(/\s+/).filter(Boolean))
  const n = {
    className: cls || '', textContent: text == null ? '' : String(text), children: [], dataset: {}, title: '', onclick: null, parentNode: null,
    classList: {
      add(...names) { const set = classSet(n); names.forEach(name => set.add(name)); n.className = [...set].join(' ') },
      remove(...names) { const set = classSet(n); names.forEach(name => set.delete(name)); n.className = [...set].join(' ') },
      toggle(name, force) { const has = classSet(n).has(name); const on = force === undefined ? !has : !!force; n.classList[on ? 'add' : 'remove'](name); return on },
      contains(name) { return classSet(n).has(name) },
    },
    append(c) { c.parentNode = this; this.children.push(c); return c },
    appendChild(c) { return this.append(c) },
    prepend(c) { c.parentNode = this; this.children.unshift(c); return c },
    insertBefore(c, ref) {
      let i = ref == null ? this.children.length : this.children.indexOf(ref)
      if (i < 0) i = this.children.length
      c.parentNode = this
      this.children.splice(i, 0, c)
      return c
    },
    get nextSibling() {
      if (!this.parentNode) return null
      const i = this.parentNode.children.indexOf(this)
      return this.parentNode.children[i + 1] || null
    },
    setAttribute() {},
    remove() {
      if (!this.parentNode) return
      const i = this.parentNode.children.indexOf(this)
      if (i >= 0) this.parentNode.children.splice(i, 1)
      this.parentNode = null
    },
    querySelector(sel) {
      const wanted = sel.split('.').filter(Boolean)
      return this.children.find(c => wanted.every(name => classSet(c).has(name)))
    },
  }
  return n
}
function context(extra = {}) {
  const c = vm.createContext({ t: key => key, window: {}, paintSessionSelection: () => {}, toast: () => { throw Error('unexpected toast') }, ...extra })
  return c
}

test('proposal marks wait for their text buffer during document transitions', () => {
  let buffer = '', painted
  const f = { content: 'x'.repeat(41) }
  const c = context({
    window: { changeSession: { files: new Map([['file', f]]) } }, activeFile: '',
    sessionKey: () => 'file', sessionCurrent() {}, threadHighlights: () => [], commentCovers: () => false, getT: () => buffer,
    sessionChangeRanges: () => [{ old: '', a: 0, b: 41 }],
    Decoration: { mark: () => ({ range: (from, to) => ({ from, to }) }) },
    RangeSet: { of: marks => { if (marks.some(r => r.to > buffer.length)) throw RangeError('Out of range'); return marks } },
    setHl: { of: marks => marks }, cm: { dispatch: tr => { painted = tr.effects } },
    gutter() {}, csvGrid: { hidden: true },
  })
  vm.runInContext(zz.slice(zz.indexOf('function sessionPaint() {'), zz.indexOf('function sessionCellChanged')), c)
  c.sessionPaint()
  assert.equal(painted.length, 0)
  buffer = f.content
  c.sessionPaint()
  assert.equal(painted[0].to, 41)
})

// #2: kept package drafts attach inside the owning project group (own or shared), never the sidebar root
test('paintSessionSidebar badges the proposal in its project header', () => {
  let removes = 0, stale = [{ remove: () => removes++ }, { remove: () => removes++ }]
  const head = node('fhd project'), home = node('project-group')
  home.dataset.projectId = 'p1'
  home.appendChild(head)
  const own = node('own')
  own.appendChild(home)
  const doc = {
    querySelectorAll(sel) {
      if (sel === '.package-files') return stale
      if (sel === '#own .project-group, #shared .project-group') return [home]
      return []
    },
  }
  const s = { project: 'p1', package: { title: 'P1' }, files: new Map(), dirty: false, busy: false }
  const c = context({
    window: { changeSession: s }, user: 'u', docRole: 'owner', document: doc, el: (tag, cls, text) => node(cls, text), $: name => own,
    sessionFiles: () => [], sessionKey: k => JSON.stringify(k), sessionRuntime: f => ({ ...f }), sessionStash() {},
    sessionCurrent: () => null, switchTab() {}, sessionActivate() {}, sessionOpenFile() {},
    projectAction() {}, ICO_CHECK: '', ICO_TRASH: '', docRole: 'owner',
  })
  vm.runInContext(zz.slice(zz.indexOf('function paintSessionSidebar() {'), zz.indexOf('async function sessionOpenFile')), c)
  c.paintSessionSidebar()
  assert.equal(removes, 2) // previous groups were cleaned up first
  const caption = head.children[0]
  assert.equal(caption.className, 'package-caption')
  assert.equal(caption.textContent, 'P1')
  assert.equal(own.children[0], home) // no label floating above the project
  assert.equal(home.classList.contains('has-proposal'), true)
  const group = home.children[1]
  assert.equal(group.className, 'package-files') // inside the project group, after its header
  assert.equal(home.children[0], head)
  assert.equal(group.children.length, 0) // the project name is not repeated inside the frame
})

test('paintSessionSidebar keeps drafts reachable at the root when the origin project is gone', () => {
  let removes = 0, stale = [{ remove: () => removes++ }]
  const own = node('own')
  const doc = { querySelectorAll() { return false } } // no .package-files found, no home either
  const doc2 = {
    querySelectorAll(sel) {
      if (sel === '.package-files') return stale
      return []
    },
  }
  const s = { project: 'gone', package: null, files: new Map(), dirty: false, busy: false }
  const c = context({
    window: { changeSession: s }, document: doc2, el: (tag, cls, text) => node(cls, text), $: name => own,
    sessionFiles: () => [], sessionKey: k => JSON.stringify(k), sessionRuntime: f => ({ ...f }), sessionStash() {},
    sessionCurrent: () => null, switchTab() {}, sessionActivate() {}, sessionOpenFile() {},
    projectAction() {}, ICO_CHECK: '', ICO_TRASH: '', docRole: 'owner',
  })
  vm.runInContext(zz.slice(zz.indexOf('function paintSessionSidebar() {'), zz.indexOf('async function sessionOpenFile')), c)
  c.paintSessionSidebar()
  assert.equal(removes, 1)
  assert.equal(own.children.length, 1) // fallback: still reachable at the top of the sidebar
  const group = own.children[0]
  assert.equal(group.className, 'package-files')
  assert.equal(group.children[0].className, 'package-caption origin-gone') // note says where the draft came from
  assert.equal(group.children[0].textContent, 'packages.originGone')
  assert.equal(doc.querySelectorAll(), false) // housekeeping of the offline doc stub
})

test('paintOwn and paintShared keep the draft group attached after every project render', () => {
  const hooks = zz.slice(zz.indexOf('const sessionOriginalPaintOwn = paintOwn'), zz.indexOf('const sessionOriginalCloseView = closeView'))
  const calls = []
  const c = context({
    window: { changeSession: null },
    paintOwn: () => calls.push('own'), paintShared: () => calls.push('shared'),
    paintSessionSidebar: () => calls.push('sidebar'), paintSuggestionControls() {},
    paintPendingProposals: () => calls.push('pending'), refreshPendingProposals() {},
    addEventListener() {},
  })
  vm.runInContext(hooks, c)
  c.paintOwn(); c.paintShared()
  assert.deepEqual(calls, ['own', 'sidebar', 'pending', 'shared', 'sidebar', 'pending'])
})

// #3: hover-claim lights up every fragment of a thread/suggestion/patch, clears everywhere else
function frag(kind, id) {
  const e = { claims: new Set(), closest(sel) { const k = sel.slice(1, -1); return this[k] != null ? this : null }, classList: { add: names => e.claims.add(names), remove: names => e.claims.delete(names) } }
  if (kind) e[kind] = id
  e.getAttribute = key => e[key]
  return e
}
function hoverDom(elements) {
  return {
    listeners: {},
    addEventListener(type, fn) { this.listeners[type] = fn },
    querySelectorAll(sel) {
      if (sel === '.cm-hl-claim') return elements.filter(e => e.claims.has('cm-hl-claim'))
      if (sel.startsWith('[')) return elements.filter(e => e[sel.slice(1, -1)] != null)
      return []
    },
  }
}
test('claimSet claims all fragments sharing the id and clears on plain text or mouseleave', () => {
  const c1a = frag('data-comment-id', 'c1'), c1b = frag('data-comment-id', 'c1'), s1 = frag('data-suggestion-id', 's1')
  const dom = hoverDom([c1a, c1b, s1])
  const c = context({ cm: { dom } })
  vm.runInContext(hlx.slice(hlx.indexOf('const CLAIM_KINDS'), hlx.indexOf("cm.dom.addEventListener('mouseleave', clearClaim)") + "cm.dom.addEventListener('mouseleave', clearClaim)".length), c)
  c.claimSet(c1a)
  assert.equal(c1a.claims.has('cm-hl-claim'), true)
  assert.equal(c1b.claims.has('cm-hl-claim'), true) // sibling fragment lights up too
  assert.equal(s1.claims.has('cm-hl-claim'), false)
  c.claimSet(c1b) // same id: idempotent, stays claimed
  assert.equal(c1a.claims.has('cm-hl-claim'), true)
  c.claimSet(s1)
  assert.equal(s1.claims.has('cm-hl-claim'), true)
  assert.equal(c1a.claims.has('cm-hl-claim'), false) // switching ids clears the previous claim
  assert.equal(c1b.claims.has('cm-hl-claim'), false)
  c.claimSet({ closest: () => null }) // plain editor text
  assert.equal(s1.claims.has('cm-hl-claim'), false)
  c.claimSet(s1)
  dom.listeners.mouseleave()
  assert.equal(s1.claims.has('cm-hl-claim'), false) // leaving the editor clears the claim
})

// #8a: shared standalone docs get the duplicate button for editors too (guest_copy)
// #6 opener: open the project document first, then start (or fall back to picker)
test('openTopPackage routes to the document, loads the proposal and avoids double sessions', async () => {
  const calls = [], started = [], toasts = [], picked = []
  const c = context({
    window: {}, docProject: 'p1', lastOwn: [{ id: 'd1', project_id: 'p1' }], lastShared: [],
    t: key => key, toast: msg => toasts.push(msg), sidebar: async () => {}, endChangeSession: async () => true,
    choosePackage: async () => picked.push(true), startChangeSession: async p => started.push(p), packageOpen: p => !!p?.files?.length,
    api: async (method, url) => {
      calls.push([method, url])
      const id = url.slice(url.lastIndexOf('/') + 1)
      if (id === 'gone') throw Object.assign(new Error('Not found'), { status: 404 })
      return { id, title: 'P', files: id === 'done' ? [] : [{ id: 'f' }] }
    },
  })
  c.openDoc = async id => { calls.push(['openDoc', id]); c.docProject = id.indexOf('p2') >= 0 ? 'p2' : 'p1' }
  vm.runInContext(zz.slice(zz.indexOf('// topbar chip opener - entry'), zz.indexOf('window.openTopPackage = openTopPackage') + 'window.openTopPackage = openTopPackage'.length), c)
  // current project already open: load proposal directly
  await c.openTopPackage({ project: 'p1', id: '7' })
  assert.deepEqual(calls.pop(), ['GET', '/api/projects/p1/proposals/7'])
  assert.equal(started[0].id, '7')
  calls.length = 0
  // other project: open one of its documents first (shared list order: own then shared)
  c.lastShared = [{ id: 'd9p2', project_id: 'p2' }]
  await c.openTopPackage({ project: 'p2', id: '8' })
  assert.deepEqual(calls[0], ['openDoc', 'd9p2'])
  assert.deepEqual(calls[1], ['GET', '/api/projects/p2/proposals/8'])
  assert.equal(started[1].id, '8')
  calls.length = 0
  // entry without id: picker fallback
  await c.openTopPackage({ project: 'p1' })
  assert.deepEqual(picked, [true])
  assert.deepEqual(calls.map(x => x[1]), ['d1']) // case 2 left p2 active, so d1 was reopened first
  // duplicate open guard
  c.window.changeSession = { package: { id: '7' } }; calls.length = 0
  await c.openTopPackage({ project: 'p1', id: '7' })
  assert.equal(calls.length, 0)
  c.window.changeSession = null
  // accepted (empty) or discarded (404) meanwhile: only the project opens, no empty review, no error toast
  await c.openTopPackage({ project: 'p1', id: 'done' })
  await c.openTopPackage({ project: 'p1', id: 'gone' })
  assert.equal(started.length, 2)
  assert.deepEqual(toasts, [])
  // unknown project: hint + sidebar refresh, no navigation
  await c.openTopPackage({ project: 'pX', id: '3' })
  assert.deepEqual(toasts, ['projects.openLinkedDoc'])
  // blocked session close aborts
  calls.length = 0; toasts.length = 0
  c.window.changeSession = { package: null }
  c.endChangeSession = async () => false
  await c.openTopPackage({ project: 'p1', id: '7' })
  assert.equal(calls.length, 0)
  c.endChangeSession = async () => true
  // no visible document anywhere: hint + refresh
  c.lastOwn = []; c.lastShared = []
  await c.openTopPackage({ project: 'pX', id: '3' })
  assert.deepEqual(toasts, ['projects.openLinkedDoc'])
  assert.deepEqual(picked, [true])
})
