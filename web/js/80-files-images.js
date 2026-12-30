// --- Project files: one tree per project, every document compiles against it; #image() at cursor ---
let filesSig = '', lastFiles = [] // lastFiles: [{path, size, version, doc_id?}] of the open project, filesSig its signature
let activeFile = '', fileT = 0, bibKeys = [] // '' = the document text (Yjs sync), else the project path of the open file
let fileLive = null // live room of the open text file tab: { path, project, doc, ydoc, ytext, prov, shadow, synced, dirty } (features/file-live.js)
let mainThreads = null // the document's comments while a live module tab shows its own: threads = comments of the text in the editor
let docFolder = '' // the open document compiles as <folder>/<title>.typ: its relative paths start in its folder
let docEntryAt = { doc: '', title: '', folder: '', path: '' } // the server's compile path for the open document (resources.entry)
function docMain() { // compile path of the open document, __doc__.typ only while a legacy file holds its name
  const at = docEntryAt
  if (at.path && at.doc === docId && at.title === docTitle && at.folder === docFolder) return '/' + at.path
  const dir = docFolder ? docFolder + '/' : '', stem = String(docTitle || '').replace(/[\\/]+/g, '_').replace(/\.typ$/i, '').trim()
  const own = dir + (stem || '__doc__') + '.typ'
  return '/' + (lastFiles.some(f => f.path === own && !f.doc_id) ? dir + '__doc__.typ' : own)
}
const tabHost = () => docId || (docProject && !tplName ? '@' + docProject : '') // file tabs live next to a document or alone in a project
const fileUrl = (path, project = docProject) => `/api/projects/${project}/files/` + path.split('/').map(encodeURIComponent).join('/')
function refTo(path, dir = activeFile ? activeFile.split('/').slice(0, -1).join('/') : docFolder) { // quoted reference from the text in the editor: relative inside its folder, else from the project root
  return !dir ? path : path.startsWith(dir + '/') ? path.slice(dir.length + 1) : '/' + path
}
const cachedText = path => { const c = fileCache.get(path); return c ? new TextDecoder().decode(c.bytes) : '' } // text the preview already holds
async function fileRead(path) { // UTF-8 text of a project file and the version of exactly these bytes
  const r = await fetch(fileUrl(path))
  if (!r.ok) throw Object.assign(new Error(expMsg(await r.text())), { status: r.status })
  return { text: await r.text(), version: r.headers.get('X-File-Version') || '' }
}
const fileText = async path => (await fileRead(path)).text
async function putFile(url, body) { // raw PUT of a project file (?version= guards an overwrite); errors carry .status like api()
  filesDirty = true
  const r = await fetch(url, { method: 'PUT', body })
  const j = await r.json().catch(() => null)
  if (!r.ok) throw Object.assign(new Error((j && (j.detail?.message || j.detail)) || r.statusText), { status: r.status })
  return j
}
function mediaInsert(name) { // manager chip: loader matches kind (csv is data, fonts set text, rest image)
  if (FONT_EXT.test(name)) return `#set text(font: ${typstStr(projectFontByPath.get(name)?.[0] || name.split('/').pop().replace(/\.[^.]+$/, ''))})`
  name = refTo(name)
  if (/\.typ$/i.test(name)) return `#include "${name}"`
  if (/\.bib$/i.test(name)) return `#bibliography("${name}")`
  if (/\.csv$/i.test(name)) return `#csv("${name}")`
  const ext = name.split('.').pop().toLowerCase()
  const loader = { tsv: 'csv', json: 'json', yaml: 'yaml', yml: 'yaml', toml: 'toml', xml: 'xml', txt: 'read', csl: 'read' }[ext]
  if (loader) return `#let data = ${loader}("${name}"${ext === 'tsv' ? ', delimiter: "\\t"' : ''})`
  return `#image("${name}", width: 80%)`
}
function filesChanged(files) { // the file list changed: tabs follow (only on change, see loadProjectFiles)
  lastFiles = files
  paintTabs()
}
// --- Tabs: the document text and the project files opened next to it ('' = the document text, else a project path) ---
let tabName = k => k || '__doc__.typ'
const tabKind = k => !k ? 'typ' : ((/\.([a-z]+)$/i.exec(k) || [])[1] || 'typ').toLowerCase()
const tabPath = k => k ? '/' + tabName(k) : docMain() // compiler path of the tab's text (diagnostics carry it)
const TEXT_EXT = /\.(typ|bib|csv|tsv|json|yaml|yml|toml|xml|txt|csl)$/i
const tabCanEdit = k => (!k || k.startsWith('@doc/') || TEXT_EXT.test(k)) && !openedTrashed && docRole !== 'reviewer' && (!k || k.startsWith('@doc/') || !docResReadonly)
const tabEditable = k => tabCanEdit(k) && (!!k || synced) // the document text waits for the first live sync: earlier input would merge at the wrong place
const fileStashKey = (d, k) => 'typst-filestash-' + d + '-' + encodeURIComponent(k) // pagehide stash per file tab (keepalive may fail)
let tabSeq = 0 // switch generation: a slow fetch must not write into a newer tab
const tabVersions = new Map()
let tabSaveFlight = null
let tabSig = '', tabT = 0, tabDirty = false
const tabState = new Map() // key -> {a, h, top}: cursor + scroll per tab
function projectTabEntry(key) {
  const added = [...(window.changeSession?.files.values() || [])].find(f => f.kind === 'document' && f.action === 'add' && key === sessionDocumentTab(f))
  if (added) return { document: added.doc_id, name: '' }
  if (key.startsWith('@doc/')) return { document: key.slice(5), name: '' }
  return { document: docId, name: key }
}
// Open tabs (VS Code style): the bar lists only what was opened; closing a tab never deletes anything.
// Entries are stored with stable keys ('d:<doc>', 'f:<path>') per project, in this browser only.
const OPEN_TABS_KEY = 'typst-open-tabs'
let openTabs = [], openTabsScope = '', tabPrev = ''
const tabScope = () => docProject || (docId ? 'doc:' + docId : '')
function tabAbs(k) { // key relative to the open document -> stable key
  if (!k) return 'd:' + docId
  if (k.startsWith('@doc/')) return 'd:' + k.slice(5)
  if (k.startsWith('@proposal-doc/')) return 'x:' + k
  return 'f:' + k
}
function tabRel(a) {
  const v = a.slice(2)
  if (a.startsWith('d:')) return v === docId ? '' : '@doc/' + v
  return v
}
function tabStoreRead() { try { const o = JSON.parse(localStorage.getItem(OPEN_TABS_KEY) || '{}'); return o && typeof o === 'object' ? o : {} } catch (e) { return {} } }
function tabStoreSave() {
  try {
    const all = tabStoreRead(); delete all[openTabsScope]; all[openTabsScope] = openTabs.slice(-60) // re-insert: the oldest scope by last use goes first
    const keys = Object.keys(all); if (keys.length > 40) delete all[keys[0]]
    localStorage.setItem(OPEN_TABS_KEY, JSON.stringify(all))
  } catch (e) {}
}
function tabEnsureOpen() { // scope switch loads that project's tabs; the active tab is always open (next to the previous one)
  const scope = tabScope()
  if (scope !== openTabsScope) {
    openTabsScope = scope; tabPrev = ''
    const stored = tabStoreRead()[scope]
    openTabs = Array.isArray(stored) ? stored.filter(x => typeof x === 'string') : []
  }
  const cur = (docId || activeFile) ? tabAbs(activeFile) : ''
  if (cur && !openTabs.includes(cur)) {
    const at = openTabs.indexOf(tabPrev)
    openTabs.splice(at < 0 ? openTabs.length : at + 1, 0, cur)
    tabStoreSave()
  }
  if (cur) tabPrev = cur
}
function tabRemap(scope, fn) { // renamed or moved entries keep their tab: rewrite the stored keys (memory too when it is the open project)
  const all = tabStoreRead(), list = (scope === openTabsScope ? openTabs : all[scope]) || []
  const next = list.map(fn)
  if (next.some((a, i) => a !== list[i])) {
    if (scope === openTabsScope) openTabs = next
    all[scope] = next
    try { localStorage.setItem(OPEN_TABS_KEY, JSON.stringify(all)) } catch (e) {}
    tabSig = ''
  }
}
const tabRemapEntry = (scope, from, to) => tabRemap(scope, a => a === from ? to : a)
function tabRemapPrefix(scope, from, to) { // folder rename: every tab below it follows
  tabRemap(scope, a => {
    const v = a.slice(2)
    return a.startsWith('f:') && (v === from || v.startsWith(from + '/')) ? 'f:' + to + v.slice(from.length) : a
  })
}
function tabExists(a, entries) {
  if (a.startsWith('x:')) return !!window.changeSession
  const v = a.slice(2)
  if (a.startsWith('d:')) return !entries || entries.documents.some(d => d.id === v)
  return a.startsWith('f:') && [...(entries?.files || []), ...lastFiles].some(f => f.path === v)
}
function tabItems() {
  const project = typeof projects !== 'undefined' && projects.find(p => p.id === docProject)
  const entries = project ? projectEntries(project) : null
  return [...new Set(openTabs.filter(a => tabExists(a, entries)).map(tabRel))]
}
async function closeTab(k) { // closing only hides the tab; the file stays in the project
  const a = tabAbs(k), items = tabItems()
  if (!openTabs.includes(a)) return
  if (k === activeFile) {
    const i = items.indexOf(k), next = items[i - 1] ?? items[i + 1]
    if (next === undefined) { // last tab: back to the empty view
      if (!await flushTab() || !stashRooms()) return
      openTabs = openTabs.filter(x => x !== a); tabStoreSave(); tabSig = ''; closeView(); return
    }
    if (!await switchTab(next)) return
  }
  openTabs = openTabs.filter(x => x !== a); tabStoreSave(); tabSig = ''; paintTabs()
}
async function closeOtherTabs(k) {
  if (k !== activeFile && !await switchTab(k)) return
  openTabs = openTabs.filter(x => x === tabAbs(k)); tabStoreSave(); tabSig = ''; paintTabs()
}
async function closeAllTabs() {
  if (!await flushTab() || !stashRooms()) return
  openTabs = []; tabStoreSave(); tabSig = ''; closeView()
}
function tabRun(fn) { return () => Promise.resolve().then(fn).catch(e => toast(e.message)) }
function tabMenuItems(k, name) {
  const p = typeof projects !== 'undefined' ? projects.find(x => x.id === docProject) : null
  const entry = projectTabEntry(k)
  const items = []
  const proposal = k.startsWith('@proposal-doc/')
  if (p && !proposal && !openedTrashed) {
    const doc = !entry.name ? projectEntries(p).documents.find(d => d.id === entry.document) : null
    if (doc) { // document tab: title actions, exactly like the sidebar row
      if (projectEditable(p)) items.push({ label: t('docs.renameDoc'), run: tabRun(() => renameProjectDocument(doc)) })
      items.push({ label: t('menu.copyTo'), submenu: () => copyTargetItems(p, [{ kind: 'document', doc_id: doc.id, name: doc.title, folder: doc.folder || '' }]) }, { label: t('menu.moveTo'), submenu: () => moveTargetItems(p, [{ kind: 'document', doc_id: doc.id, name: doc.title, folder: doc.folder || '' }]) })
      if (projectEditable(p) || canStageProjectDelete(p.id)) items.push({ label: t('docs.moveTrash'), danger: true, run: tabRun(() => moveDocToTrash(doc)) })
    } else if (entry.name) { // project file tab
      if (projectEditable(p)) items.push({ label: t('files.renameHead'), run: tabRun(() => renameProjectEntry(p, entry.name)) })
      items.push({ label: t('menu.copyTo'), submenu: () => copyTargetItems(p, [{ kind: 'file', name: entry.name }]) }, { label: t('menu.moveTo'), submenu: () => moveTargetItems(p, [{ kind: 'file', name: entry.name }]) })
      if (projectEditable(p) || canStageProjectDelete(p.id)) items.push({ label: t('docs.moveTrash'), danger: true, run: tabRun(() => trashEntries(p, [{ kind: 'file', name: entry.name }])) })
    }
  }
  if (items.length) items.push({ sep: true })
  items.push({ label: t('files.tabClose'), run: tabRun(() => closeTab(k)) })
  if (tabItems().length > 1) items.push(
    { label: t('files.tabCloseOthers'), run: tabRun(() => closeOtherTabs(k)) },
    { label: t('files.tabCloseAll'), run: tabRun(() => closeAllTabs()) }
  )
  return items
}
function tabMenu(k, name, anchor) {
  const items = tabMenuItems(k, name)
  if (window.showMenuAt) window.showMenuAt(anchor, items)
  else askPick(name, items.map(x => x.label)).then(i => { if (i != null && items[i]) items[i].run() })
}
const tabErrs = k => cmpDiags.filter(d => d && d.path === tabPath(k)).length
function scrollTabIntoView(button) { // keep the active tab fully visible without scrolling the page (review #1)
  const bar = $('tabs')
  if (!bar || !button) return
  const pad = 14, r = button.getBoundingClientRect(), br = bar.getBoundingClientRect()
  if (r.left < br.left + pad) bar.scrollLeft -= br.left + pad - r.left
  else if (r.right > br.right - pad) bar.scrollLeft += r.right - br.right + pad
}
function queueTabs() { clearTimeout(tabT); tabT = setTimeout(paintTabs, 350) } // cheap: repaints only when the set or state changed
const tabReq = key => fileUrl(key) + (tabVersions.has(key) ? '?version=' + encodeURIComponent(tabVersions.get(key)) : '') // PUT target of a file tab: the known version guards the overwrite
function paintTabs() {
  updateFileView() // the document text + text files + used templates as tabs, preview stays main
  const bar = $('tabs')
  if (!tabHost() || tplName || openedTrashed) { bar.style.display = 'none'; tabSig = ''; return }
  tabEnsureOpen()
  let items = tabItems()
  if (activeFile && !items.includes(activeFile)) { closeFileLive(); activeFile = ''; tabDirty = false; if (docId) { setT(shadow); gutter(); refreshHl(); paintOutline(); tabEnsureOpen(); items = tabItems() } } // deleted/removed: back to main, editor must show main again (else file text leaks into main)
  const canEdit = docRole !== 'reviewer'
  const labels = typeof projects !== 'undefined' ? (x => x ? projectEntries(x).documents.map(d => d.id + ':' + d.title).join('|') : '')(projects.find(p => p.id === docProject)) : ''
  const proposalState = [...(window.changeSession?.files.values() || [])].map(f => [f.kind, f.doc_id, f.path, f.action, f.target].join(':')).join('|')
  const sig = [docRole, activeFile, $('title').textContent, labels, proposalState, ...items.map(k => k + '\u0001' + tabErrs(k))].join('|')
  if (sig === tabSig && bar.firstChild) { bar.style.display = ''; paintSuggestionControls(); return }
  tabSig = sig
  const fk = bar.contains(document.activeElement) && document.activeElement.dataset ? (document.activeElement.dataset.k ?? null) : null // repaint drops focus: give it back below
  bar.style.display = ''
  bar.setAttribute('role', 'tablist'); bar.setAttribute('aria-label', t('files.tabsAria'))
  bar.replaceChildren()
  for (const k of items) {
    const entry = projectTabEntry(k), main = !entry.name
    const document = typeof projects !== 'undefined' && (x => x && projectEntries(x).documents.find(d => d.id === entry.document))(projects.find(p => p.id === docProject))
    const proposed = window.changeSession?.files.get(['document', entry.document, ''].join(':'))
    const title = ((proposed?.action === 'add' || !window.changeSession?.original) && proposed?.target) || document?.title || (typeof docTitle !== 'undefined' && docTitle) || $('title').textContent
    const on = k === activeFile, nm = main ? title.replace(/\.typ$/i, '') + '.typ' : entry.name
    const staged = window.changeSession?.files.get(main ? ['document', entry.document, ''].join(':') : ['file', '', entry.name].join(':'))
    const deleted = staged?.action === 'delete'
    const w = el('span', 'tabw' + (on ? ' on' : ''))
    w.classList.toggle('package-deleted', deleted)
    const b = el('button', 'tab')
    b.setAttribute('role', 'tab'); b.setAttribute('aria-selected', on ? 'true' : 'false'); b.tabIndex = on ? 0 : -1; b.dataset.k = k
    const ic = el('span', 'ti'); ic.dataset.kind = tabKind(k); ic.setAttribute('aria-hidden', 'true')
    b.title = '/' + nm + (tabCanEdit(k) ? '' : ' · ' + t('projects.readonly'))
    b.append(ic, el('span', 'tn', nm.split('/').pop()))
    const ec = tabErrs(k)
    if (ec) { const e = el('span', 'te', String(ec)); e.title = t('files.tabErrors', { n: ec }); b.appendChild(e) }
    b.setAttribute('aria-label', t('files.editTab', { name: nm }))
    b.onclick = () => switchTab(k)
    b.ondblclick = () => { if (canEdit) { const p = projects.find(p => p.id === docProject); if (main) renameProjectDocument({ id: entry.document, title }); else if (p) renameProjectEntry(p, entry.name); else toast(t('projects.contextGone')) } }
    w.appendChild(b)
    b.onauxclick = e => { if (e.button === 1) { e.preventDefault(); closeTab(k) } }
    b.oncontextmenu = e => { e.preventDefault(); tabMenu(k, nm, b) }
    const x = icoBtn('tx', deleted ? ICO_UNDO : ICO_X)
    x.title = deleted ? t('packages.discardFile') : t('files.tabCloseName', { name: nm }); x.setAttribute('aria-label', x.title); x.tabIndex = -1
    x.onclick = async e => { e.stopPropagation(); try { if (deleted) await discardSessionFile(staged); else await closeTab(k) } catch (error) { toast(error.message) } }
    w.appendChild(x)
    bar.appendChild(w)
  }
  bar.appendChild(el('span', 'tsp'))
  paintSuggestionControls()
  scrollTabIntoView(bar.querySelector('button.tab[aria-selected="true"]'))
  if (fk !== null) for (const b of bar.querySelectorAll('button.tab')) if (b.dataset.k === fk) { b.focus(); break } // focus was inside: same tab keeps it
}
function focusTab(k) { // after keyboard/proxy switches: selection and focus move together
  const tabs = [...$('tabs').querySelectorAll('button.tab')], b = tabs.find(x => x.dataset.k === k)
  if (b) { tabs.forEach(x => { x.tabIndex = x === b ? 0 : -1 }); b.focus() }
}
$('tabs').addEventListener('keydown', e => { // roving focus: arrows, Home/End move between tabs, Enter/Space activates (native), Delete removes a file
  const tabs = [...$('tabs').querySelectorAll('button.tab')], i = tabs.indexOf(document.activeElement)
  if (i < 0) return
  if (e.key === 'Delete' || e.key === 'Backspace') {
    e.preventDefault(); closeTab(document.activeElement.dataset.k)
    return
  }
  if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(e.key)) return
  e.preventDefault()
  const n = e.key === 'Home' ? 0 : e.key === 'End' ? tabs.length - 1 : (i + (e.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length
  tabs.forEach((b, j) => { b.tabIndex = j === n ? 0 : -1 }); tabs[n].focus()
})
async function cycleTab(d) {
  if (!tabHost() || tplName || openedTrashed) return
  const items = tabItems(), i = items.indexOf(activeFile)
  const nk = items[(i + d + items.length) % items.length]
  if (await switchTab(nk)) focusTab(activeFile)
}
function tabSaveState(k) { try { const s = cm.state.selection.main; tabState.set(k, { a: s.anchor, h: s.head, top: cm.scrollDOM.scrollTop }) } catch (e) {} }
function tabRestoreState(k) {
  const s = tabState.get(k), n = cm.state.doc.length
  if (!s) { cm.scrollDOM.scrollTop = 0; pvSelfWrite(cm.scrollDOM); return }
  cm.dispatch({ selection: { anchor: Math.min(s.a, n), head: Math.min(s.h, n) } })
  requestAnimationFrame(() => { cm.scrollDOM.scrollTop = s.top; pvSelfWrite(cm.scrollDOM) })
}
async function switchTab(name, nosave, preserveView = false) { // true = switched, false = blocked/stale (caller keeps focus where it is)
  if (window.suggestionDraft && !await leaveSuggestionDraft()) return false
  if (name?.startsWith('@doc/')) {
    const entry = projectTabEntry(name), p = docProject
    if (entry.document !== docId) await openDoc(entry.document)
    if (docId !== entry.document || docProject !== p) return false
    return switchTab(entry.name, nosave, preserveView)
  }
  if (name === activeFile || !tabHost() || !name && !docId) { tabSeq++; return true } // a click back on the shown tab cancels a pending switch
  const my = ++tabSeq, dk = tabHost(), epoch = openN
  if (!nosave && (!await flushTab(true) || !stashFileLive(fileLive))) return false // save failed: stay on the dirty tab, nothing discarded
  if (my !== tabSeq || dk !== tabHost()) return false // superseded meanwhile
  clearTimeout(fileT) // old tab's pending timer must not fire into the new tab
  if (nosave) tabDirty = false // delete path: old text is gone by design
  tabSaveState(activeFile)
  if (!activeFile) saveDocScroll() // leaving the document text: keep its spot before the file buffer replaces it
  if (name && TEXT_EXT.test(name) || name && !lastFiles.some(f => f.path === name)) { try { await loadProjectFiles(true) } catch (e) {} } // fresh list: a new upload must not be dropped as 'deleted', a text tab starts from the current version
  if (my !== tabSeq || dk !== tabHost()) return false
  if (!name) { closeFileLive(); activeFile = ''; setT(shadow); cm.dispatch({ effects: editableComp.reconfigure(editMode(tabEditable(''))) }); $('cNew').style.display = openedTrashed ? 'none' : ''; $('save').title = ''; paintTabs(); paintOwn(); paintShared(lastShared); gutter(); closePop(); paintOutline(); reanchor(); refreshHl(); tabRestoreState(''); scrollApplyEditor(); paintErr(); queueRender(); pushPresence(); renderPeers(); pushTabActive(); return true }
  let text, room = null // the old tab keeps its room until this switch commits
  const file = lastFiles.find(f => f.path === name)
  if (!TEXT_EXT.test(name)) {
    const kb = Math.round((file?.size || 0) / 1024)
    text = FONT_EXT.test(name)
      ? t('files.fontInfo', { name, kb, family: projectFontByPath.get(name)?.join(', ') || t('files.fontUnknown'), usage: mediaInsert(name) })
      : t('files.binaryInfo', { name, kb })
  } else {
    room = canFileLive(name) ? await openFileLive(name) : null // null: offline or no room, the plain file with versioned saves
    if (!room) {
      let version
      try { ({ text, version } = await fileRead(name)) }
      catch (e) { if (my === tabSeq && dk === tabHost()) toast(e.message); return false }
      if (my !== tabSeq || dk !== tabHost()) return false // late response: must not write into the newer tab
      tabVersions.set(name, version) // from the read itself: a file list refresh racing the open may still miss a new file
    }
  }
  if (my !== tabSeq || dk !== tabHost() || epoch !== openN || tabDirty) { if (room) dropFileLive(room); return false }
  closeFileLive(); fileLive = room
  if (room) text = room.shadow = room.ytext.toString() // peers may have typed since the sync
  activeFile = name; tabDirty = false; setT(text, preserveView)
  if (liveTab(name)) { tabLive(); if (fileCommentsOk()) enterFileComments() } // the compiler reads the live text from here on
  cm.dispatch({ effects: editableComp.reconfigure(editMode(tabEditable(name))) })
  $('cNew').style.display = mainThreads !== null ? '' : 'none'
  $('save').textContent = tabCanEdit(name) ? t('docs.saved') : ''
  $('save').title = tabCanEdit(name) ? '' : t('shell.readOnly')
  tabSig = ''; paintTabs(); paintOwn(); paintShared(lastShared); gutter(); closePop(); paintOutline()
  cm.dispatch({ effects: setHl.of(RangeSet.of([])) }) // file tab: no main highlights as ghosts
  if (!preserveView) tabRestoreState(activeFile)
  if (TEXT_EXT.test(name)) offerFileStash(dk, name) // pagehide stash differs from server: opt-in restore, never silent
  paintErr()
  queueRender()
  pushPresence(); renderPeers(); pushTabActive()
  return true
}
async function openFileOnly(p, path = '') { // a project file with no document to preview it: editor and tabs only
  if (window.suggestionDraft && !await leaveSuggestionDraft()) return false
  const n = ++openN
  if (!await flushTpl() || n !== openN || !await flushTab(true) || n !== openN || !stashRooms()) return false
  autoCloseDrawer()
  leaveDoc()
  hidePops()
  docId = ''; tplName = ''; docTitle = ''; docRole = p.role || ''; docProject = p.id; docFolder = ''
  if (typeof setNavProject === 'function') setNavProject(p.id)
  ydoc = new Y.Doc(); ytext = ydoc.getText('typst') // local only: the edit path needs a text, file tabs never write into it
  synced = true; window.__docSynced = true; shadow = ''
  $('title').classList.remove('is-empty'); $('role').textContent = ''; $('role').onclick = null; $('roBanner').style.display = 'none'
  $('tools').style.display = ''
  for (const b of ['shareBtn', 'histBtn', 'del', 'renBtn', 'cNew', 'imgBtn', 'tplBtn', 'symBtn', 'dlPdf', 'dlPng', 'dlSvg', 'wsDot', 'wsTxt']) $(b).style.display = 'none'
  $('colWrap').hidden = true
  $('dlTyp').style.display = ''; $('save').style.display = ''; $('save').textContent = ''
  if (document.body.classList.contains('read')) setView('split')
  setT(''); gutter(); paintOutline(); paintSuggestionControls()
  if (!await loadProjectFiles(true) || n !== openN) return false
  return path ? switchTab(path) : true
}
function pushTabActive() { // te:active for the shell: what the editor shows now
  dispatchEvent(new CustomEvent('te:active', { detail: { project: docProject, path: activeFile || docEntryPath(), docId } }))
}
function docEntryPath() { return docId ? docMain().slice(1) : '' }
function offerFileStash(dk, name) { // unsent pagehide copy vs fresh server text: user decides (mirror of the document text stash flow)
  const key = fileStashKey(dk, name), o = liveTab(name) ? draftFor(key, fileLive.ydoc, fileLive.ytext) : readDraft(key)
  if (!o || o.c === getT()) return
  toast(t('presentation.fileStashFound'), () => {
    if (activeFile !== name || tabHost() !== dk || window.changeSession || window.suggestionDraft) return
    if (o.update && liveTab(name) && tabCanEdit(name)) { Y.applyUpdate(fileLive.ydoc, draftBytes(o)); return } // merges with what others typed
    const cur = getT(), { a, b } = diffSpan(cur, o.c)
    cm.dispatch({ changes: { from: a, to: cur.length - b, insert: o.c.slice(a, o.c.length - b) } }) // a normal edit: a live room gets it through its Y.Doc, a plain file through the versioned save
    if (!liveTab(name)) tabDirty = true // a read-only tab keeps it as its local draft
    if (!liveTab(name) || tabCanEdit(name)) dropDraft(key, o.c) // restored: leaving stashes unsaved text again
  }, t('docs.restore'), 15000)
}
async function flushTab(allowStash = false) {
  if (window.changeSession) return true // silent save on tab switch; true = clean/saved, false = failed (caller must block the switch, edits stay)
  if (tabSaveFlight) { const ok = await tabSaveFlight; if (!ok) return false }
  if (!activeFile || !tabHost() || !tabDirty) return true
  if (!tabCanEdit(activeFile)) {
    clearTimeout(fileT)
    $('save').textContent = t('projects.localDraft')
    $('save').title = t('projects.readonlyDraft')
    if (!allowStash) return false
    const dk = tabHost(), key = activeFile, epoch = openN
    if (await askPick(t('projects.readonlyDraft'), [[t('projects.keepDraftLeave'), ''], [t('projects.stay'), '']]) !== 0) return false
    if (tabHost() !== dk || activeFile !== key || openN !== epoch) return false
    try {
      const stash = JSON.stringify({ t: Date.now(), user, c: getT(), version: tabVersions.get(key) })
      localStorage.setItem(fileStashKey(dk, key), stash)
      if (localStorage.getItem(fileStashKey(dk, key)) !== stash) return false
    } catch (e) { toast(t('projects.draftStorageFailed')); return false }
    tabDirty = false
    return true
  }
  clearTimeout(fileT)
  const dk = tabHost(), key = activeFile, text = getT(), epoch = openN
  tabSaveFlight = (async () => {
  try {
    const result = await putFile(tabReq(key), text)
    if (tabHost() !== dk) return true // doc switched meanwhile: cache is gone with it
    const bytes = new TextEncoder().encode(text), row = lastFiles.find(f => f.path === key)
    tabVersions.set(key, result.version)
    if (row) { row.version = result.version; row.size = bytes.length }
    if (epoch !== openN) return false
    if (activeFile === key && getT() === text) {
      dropDraft(fileStashKey(dk, key), text)
      tabDirty = false
      fileCache.set(key, { version: result.version, bytes }) // the saved text is the server state: no refetch
      $('save').textContent = t('docs.saved')
    } else if (activeFile === key && tabDirty) { queueFileSave(); return false }
    return true
  } catch (e) {
    if (tabHost() === dk && activeFile === key) { // same tab: error stays visible, dirty stays set (no silent discard)
      $('save').textContent = navigator.onLine === false ? t('docs.offlineRetry') : t('docs.saveError', { msg: e.message })
      if (navigator.onLine !== false) {
        if (e.status === 409) toast(t('templates.saveConflict'), () => loadTabTheirs(dk, key), t('templates.loadTheirs'))
        else toast(t('presentation.saveBlocked', { name: tabName(key), msg: e.message }), () => { flushTab().then(ok => { if (ok) queueRender() }) }, t('common.retry'))
      }
    }
    return false
  }
  })()
  try { return await tabSaveFlight } finally { tabSaveFlight = null }
}
async function loadTabTheirs(dk, key) { // 409 escape: take the server text into the editor (mirror of loadTheirs)
  try {
    const { text, version } = await fileRead(key)
    if (tabHost() !== dk || activeFile !== key) return
    tabVersions.set(key, version)
    tabDirty = false; setT(text)
    try { localStorage.removeItem(fileStashKey(dk, key)) } catch (e) {}
    $('save').textContent = t('docs.saved')
    gutter(); paintOutline(); paintErr(); queueRender()
  } catch (e) { toast(e.message) }
}
function tabLive() { // compiler copy follows typing: the preview updates before the save lands
  const text = getT(), c = fileCache.get(activeFile)
  if (c && c.text === text) return
  fileCache.set(activeFile, { version: c?.version ?? '', bytes: new TextEncoder().encode(text), text })
  queueRender(); queueTabs()
}
function queueFileSave() { // file/template tab: only that text + preview, no Yjs
  clearTimeout(fileT)
  if (!tabCanEdit(activeFile)) return // shared read-only: no save timer
  tabDirty = true
  $('save').textContent = t('docs.saving')
  const dk = tabHost(), key = activeFile
  fileT = setTimeout(async () => {
    if (tabHost() !== dk || activeFile !== key) return // switched meanwhile: the newer tab owns the editor
    if (await flushTab()) queueRender()
  }, SAVE_MS)
}
const bibStaged = () => !!(window.suggestionDraft || window.changeSession) // edits go through the editor into the draft, never into the live text
const mainText = () => bibStaged() ? getT() : (ytext?.toString() ?? shadow ?? '')
const bibRef = (r, folder = docFolder) => (r.startsWith('/') ? r : (folder ? folder + '/' : '') + r).split('/') // a quoted path as project path
  .reduce((a, x) => x === '..' ? a.slice(0, -1) : x && x !== '.' ? [...a, x] : a, []).join('/')
const BIB_GAP = /^(LeftParen|RightParen|Comma|Space|LineComment|BlockComment)$/
const BIB_SCOPE = /^(LetBinding|Closure|Conditional|ForLoop|WhileLoop)$/
function bibCall(s) { // the document's one unambiguous bibliography call: null = none, false = leave to the user
  let found = null, count = 0
  typstParser.parse(s).iterate({ enter(n) {
    if (found === false) return false // ambiguity is sticky: a later valid call never erases it
    if (n.name === 'Ident' && s.slice(n.from, n.to) === 'bibliography') {
      const parent = n.node.parent
      const isCallee = parent?.name === 'FuncCall' && parent.firstChild?.from === n.from
      const isNamedKey = parent?.name === 'Named' && parent.firstChild?.from === n.from
      if (!isCallee && !isNamedKey) { found = false; return false } // indirect reference (e.g. #let refs = bibliography)
      return
    }
    const callee = n.name === 'FuncCall' && n.node.firstChild
    if (!callee || callee.name !== 'Ident' || s.slice(callee.from, callee.to) !== 'bibliography') return
    if (++count > 1) { found = false; return false } // more than one bibliography call: ambiguous
    for (let p = n.node.parent; p; p = p.parent) if (BIB_SCOPE.test(p.name)) { found = false; return false }
    let arg = callee.nextSibling?.firstChild
    while (arg && (BIB_GAP.test(arg.name) || arg.name === 'Named')) arg = arg.nextSibling
    const strs = arg && arg.name !== 'Array' ? [arg] : []
    for (let x = arg?.name === 'Array' ? arg.firstChild : null; x; x = x.nextSibling) if (!BIB_GAP.test(x.name)) strs.push(x)
    found = (!strs.length || strs.some(x => x.name !== 'Str')) ? false : { arg, refs: strs.map(x => s.slice(x.from + 1, x.to - 1)), last: strs.at(-1) }
  } })
  return found
}
function bibReadSource(path) { // cached text of a project file matching its latest known version, or null if missing/stale
  if (typeof fileCache !== 'undefined' && typeof fileCache?.get === 'function') {
    const entry = fileCache.get(path)
    if (!entry) return null
    if (typeof lastFiles !== 'undefined' && typeof lastFiles?.find === 'function') {
      const meta = lastFiles.find(f => f.path === path)
      if (meta && meta.version && entry.version !== meta.version) return null
    }
    return cachedText(path)
  }
  if (typeof cachedText === 'function') { const txt = cachedText(path); return txt == null ? null : txt }
  return null
}
function hasImportedBib(s, folder = docFolder, seen = new Set()) { // true if an imported/included file declares a bibliography or cannot be inspected
  let found = false
  typstParser.parse(s).iterate({ enter(n) {
    if (found) return false
    if (n.name !== 'ModuleImport' && n.name !== 'ModuleInclude') return
    let src = n.node.firstChild
    while (src && /^(Import|Include|Space|LineComment|BlockComment)$/.test(src.name)) src = src.nextSibling
    if (!src || src.name !== 'Str') { found = true; return false } // dynamic include/import: cannot verify
    const target = s.slice(src.from + 1, src.to - 1)
    if (!target || target.startsWith('@')) { found = true; return false } // package import/include: cannot inspect
    const p = bibRef(target, folder)
    if (seen.has(p)) return
    seen.add(p)
    const txt = bibReadSource(p)
    if (txt === null) { found = true; return false } // uncached include: cannot verify safe
    const nextFolder = p.includes('/') ? p.slice(0, p.lastIndexOf('/')) : ''
    if (bibCall(txt) !== null || hasImportedBib(txt, nextFolder, seen)) { found = true; return false }
  } })
  return found
}
const docBibPaths = (text = mainText()) => (bibCall(text) || { refs: [] }).refs.map(r => bibRef(r)) // project paths the bibliography reads
function mainBibliography(path) { // Typst allows one bibliography per document: a further .bib joins its list; false = left to the user
  const staged = bibStaged()
  if (staged ? !!activeFile : (!ytext || docRole === 'reviewer')) return false
  const s = mainText(), c = bibCall(s), ref = refTo(path, docFolder)
  if (c && c.refs.some(r => bibRef(r) === path)) return true
  if (c === false || hasImportedBib(s)) return false
  const [from, to, insert] = !c ? [s.length, s.length, (s && !s.endsWith('\n') ? '\n' : '') + `#bibliography("${ref}")\n`]
    : c.arg.name === 'Str' ? [c.arg.from, c.arg.to, `(${s.slice(c.arg.from, c.arg.to)}, "${ref}")`] : [c.last.to, c.last.to, `, "${ref}"`]
  if (staged) cm.dispatch({ changes: { from, to, insert } })
  else ydoc.transact(() => { ytext.delete(from, to - from); ytext.insert(from, insert) }, 'tabs')
  return true
}
const FILE_TYPES = ['typ', 'bib', 'csv', 'tsv', 'json', 'yaml', 'toml', 'xml', 'txt', 'csl']
function fileTypeMenuItems(run) {
  const labels = [t('files.type_typ'), t('files.type_bib'), t('files.type_csv'), t('files.type_tsv'), t('files.type_json'), t('files.type_yaml'), t('files.type_toml'), t('files.type_xml'), t('files.type_txt'), t('files.type_csl')]
  const hints = ['files.type_typD', 'files.type_bibD', 'files.type_csvD', 'files.type_tsvD', 'files.type_jsonD', 'files.type_yamlD', 'files.type_tomlD', 'files.type_xmlD', 'files.type_txtD', 'files.type_cslD'].map(k => t(k))
  return FILE_TYPES.map((ext, i) => ({ label: labels[i], title: hints[i], kbd: '.' + ext, run: () => run('.' + ext) }))
}
function fileStart(ext) { return ({ json: '{}\n', yaml: '{}\n', yml: '{}\n', toml: '', xml: '<data/>\n', csl: '<?xml version="1.0" encoding="utf-8"?>\n<style xmlns="http://purl.org/net/xbiblio/csl" version="1.0">\n  <info><title>Style</title><id>https://example.com/style</id></info>\n  <citation><layout><text variable="title"/></layout></citation>\n</style>\n' })[ext] || '' }
async function chooseFileType() {
  const labels = [t('files.type_typ'), t('files.type_bib'), t('files.type_csv'), t('files.type_tsv'), t('files.type_json'), t('files.type_yaml'), t('files.type_toml'), t('files.type_xml'), t('files.type_txt'), t('files.type_csl')]
  const i = await pickPop(t('files.chooseType'), FILE_TYPES.map((ext, i) => ['.' + ext, labels[i]]), document.activeElement)
  return Number.isInteger(i) && i >= 0 && i < FILE_TYPES.length ? '.' + FILE_TYPES[i] : null
}
async function deleteFile(name) { // manager chip: same trash path as the sidebar row
  return deleteProjectEntry(projects.find(p => p.id === docProject) || { id: docProject }, name)
}
function insImage(name) { // #image() at cursor
  if (!cm.state.facet(EditorView.editable)) { toast(t('projects.readonly')); return }
  const m = cm.state.selection.main, ins = `#image("${refTo(name)}", width: 80%)`
  cm.dispatch({ changes: { from: m.from, to: m.to, insert: ins }, selection: { anchor: m.from + ins.length } })
  cm.focus()
}
const uploadName = n => n.normalize('NFC').replace(/[\\/:*?"<>|\u0000-\u001f\u007f-\u009f\u2028\u2029\u202a-\u202e\u2066-\u2069\ud800-\udfff]+/gu, '_').replace(/^\.+/, '') // what the server accepts as a path segment: any script, not the file system's delimiters
async function upFile(f, url = fileUrl((docFolder ? docFolder + '/' : '') + uploadName(f.name))) { // upload into the document's folder, returns the project path ('' on error)
  try { return (await putFile(url, f)).path }
  catch (e) { toast(t('files.uploadFail', { msg: e.message }), () => upFile(f, url), t('common.retry')); return '' } // a retry goes where the first try went
}
const uploadHere = () => { const d = docId, n = openN, a = activeFile, s = window.changeSession, g = window.suggestionDraft; return () => d === docId && n === openN && a === activeFile && s === window.changeSession && g === window.suggestionDraft } // a finished upload only inserts/opens where it was started
const TEXT_UP = /\.(typ|bib|csv|tsv|json|yaml|yml|toml|xml|txt|csl)$/i // text file: save + open as tab (no #image)
const textCap = name => /\.bib$/i.test(name) ? 2000 * 1000 : 200 * 1024 // project text files: 200 KB, .bib up to 2 MB
async function upText(f) { // text file next to the document
  if (f.size > textCap(f.name)) { toast(t('files.maxText')); return '' }
  return upFile(f)
}
const ASSET_DIRS = ['images', 'figures', 'img', 'assets']
function assetFolder() { // first asset folder at the project root, else the folder of the text in the editor
  const p = typeof projects !== 'undefined' ? projects.find(x => x.id === docProject) : null
  const roots = new Set([...(p?.folders || []), ...lastFiles.map(f => f.path)].map(x => String(x).split('/')).filter(x => x.length > 1).map(x => x[0]))
  for (const want of ASSET_DIRS) {
    const hit = [...roots].find(r => r.toLowerCase() === want)
    if (hit) return hit
  }
  return activeFile ? activeFile.split('/').slice(0, -1).join('/') : docFolder
}
function assetStem() { // pasted images are named after the text they go into
  const base = activeFile ? activeFile.split('/').pop().replace(/\.[^.]+$/, '') : String(docTitle || '').replace(/\.typ$/i, '')
  return uploadName(base).trim() || 'image'
}
async function uploadAsset(f, ext) { // <folder>/<stem>-<n>.<ext>, the first free n; returns the project path ('' on error)
  if (window.changeSession || window.suggestionDraft) return upFile(new File([f], assetStem() + '.' + ext, { type: f.type })) // packages stage the file
  const folder = assetFolder(), stem = assetStem()
  const taken = new Set(lastFiles.map(x => x.path.toLowerCase()))
  for (let n = 1; n < 200; n++) {
    const path = (folder ? folder + '/' : '') + `${stem}-${n}.${ext}`
    if (taken.has(path.toLowerCase())) continue
    try { return (await putFile(fileUrl(path) + '?conflict=fail', f)).path }
    catch (e) {
      if (e.status === 409) { taken.add(path.toLowerCase()); continue }
      toast(t('files.uploadFail', { msg: e.message })); return ''
    }
  }
  return ''
}
$('imgBtn').onclick = () => openImagePicker()
$('imgPick').onchange = async () => {
  const f = $('imgPick').files[0]; $('imgPick').value = ''
  if (!f || !docId) return
  const same = uploadHere()
  try {
    if (TEXT_UP.test(f.name)) { const n = await upText(f); if (n && same()) switchTab(n) }
    else {
      const name = await upFile(f)
      if (name && FONT_EXT.test(name)) toast(t('files.fontUploaded', { name }))
    }
  } catch (e) { toast(e.message) }
  queueRender()
}
cm.contentDOM.addEventListener('paste', async e => { // paste screenshot/image: upload into the asset folder + #image() at cursor
  const imgs = [...((e.clipboardData && e.clipboardData.files) || [])].filter(f => /^image\//.test(f.type))
  if (!imgs.length || !docId || tplName || openedTrashed || docRole === 'reviewer') return
  e.preventDefault()
  toast(imgs.length > 1 ? t('files.uploadingMany', { n: imgs.length }) : t('files.uploadingOne'))
  const same = uploadHere()
  for (const f of imgs) {
    if (!same()) break // navigated away: the remaining images would land in another document's folder or project
    const ext = ((f.type.split('/')[1] || 'png').replace('jpeg', 'jpg').replace(/\+.*$/, '')).toLowerCase()
    try { const name = await uploadAsset(f, ext); if (name && same()) insImage(name) } catch (err) { toast(err.message) }
  }
  filesDirty = true; await loadProjectFiles(true); queueRender()
})

$('tabs').addEventListener('wheel', e => {
  const bar = $('tabs')
  if (e.ctrlKey || bar.scrollWidth <= bar.clientWidth) return
  const delta = Math.abs(e.deltaX) > Math.abs(e.deltaY) ? e.deltaX : e.deltaY
  if (!delta) return
  e.preventDefault(); bar.scrollLeft += delta * (e.deltaMode === 1 ? 24 : e.deltaMode === 2 ? bar.clientWidth : 1)
}, { passive: false })

function updateFileView() {
  const file = !!tplName // personal module without a document: no preview; file tabs of a document keep the document preview
  const tab = !!activeFile && !!docId && !tplName
  document.body.classList.toggle('file-view', file)
  if (file) { clearTimeout(renderT); ++renderN }
  $('viewSeg').style.display = file || !docId ? 'none' : ''
  $('pvTools').style.display = file || !docId ? 'none' : ''
  const pvFor = $('pvFor')
  pvFor.classList.toggle('on', tab); pvFor.setAttribute('aria-hidden', String(!tab))
  if (tab) pvFor.textContent = t('preview.forDoc', { title: (docTitle || $('title').textContent).replace(/\.typ$/i, '') + '.typ' })
  const filename = tplName || (activeFile ? tabName(activeFile) : (docTitle || 'document').replace(/\.typ$/i, '') + '.typ')
  const extension = filename.split('.').pop().toLowerCase()
  paintImageFile(filename)
  $('fontBtn').classList.toggle('type-hidden', $('cmWrap').hidden) // font slider belongs to the source view, not the rendered files
  $('dlTyp').dataset.extension = extension
  $('dlTyp').dataset.kind = file ? 'file' : 'document'
  $('dlTyp').textContent = '.' + extension
  $('dlZip').style.display = docProject && !tplName ? '' : 'none'
  for (const id of ['dlPdf', 'dlPng', 'dlSvg']) $(id).style.display = file || !docId ? 'none' : ''
  if (docId && !openedTrashed) $('histBtn').style.display = ''
  if (!tplName && tabHost()) { // topbar shows the active file, doc title stays in docTitle
    const want = activeFile ? folderBase(tabName(activeFile)) : docTitle // the breadcrumb shows the folder
    if (want && $('title').textContent !== want) $('title').textContent = want
    $('renBtn').style.display = activeFile ? 'none' : (docRole === 'owner' && !openedTrashed ? '' : 'none')
  }
  paintNoMain(!docId && !tplName && !!docProject)
}
function paintNoMain(on) { // a project file open without any document: the preview says why it is empty
  const pv = $('preview'), shown = pv.querySelector(':scope > .pvNoMain')
  if (!on) { if (shown) shown.remove(); return }
  const p = typeof projects !== 'undefined' ? projects.find(x => x.id === docProject) : null
  const main = p?.main_path || ''
  const offer = !main && !!p && projectEditable(p) && !window.changeSession && !activeFile.startsWith('@') && /\.typ$/i.test(activeFile)
  const key = docProject + '\u0001' + activeFile + '\u0001' + offer + '\u0001' + main
  if (shown?.dataset.key === key) return
  const box = el('div', 'pvNoMain'); box.dataset.key = key; box.setAttribute('role', 'status')
  box.append(el('b', null, t(main ? 'files.noPreview' : 'files.noMain')), el('p', null, main ? t('files.noPreviewMain', { name: main }) : t(offer ? 'files.noMainTyp' : 'files.noMainHint')))
  if (main) {
    const go = el('button', 'primary', t('files.openMain', { name: folderBase(main) })); go.type = 'button'
    go.onclick = () => { const file = activeFile; openDoc(p.main_doc).then(() => { if (file && docProject === p.id) return switchTab(file) }).catch(e => toast(e.message)) }
    if (p.main_doc) box.append(go)
  } else if (offer) {
    const set = el('button', 'primary', t('files.setMain')); set.type = 'button'
    const path = activeFile
    set.onclick = () => setMainPath(p, path).catch(e => toast(e.message))
    box.append(set)
  }
  pv.replaceChildren(box)
}
addEventListener('online', () => { if (tabHost() && activeFile && tabDirty && !liveTab(activeFile)) flushTab().then(ok => { if (ok) queueRender() }) }) // offline PUT failed: save once the connection is back
