// --- Docs ---
let lastOwn = [], lastShared = [], lastTrash = [], findQ = '', findT = 0
let contentHits = new Map(), contentHitQ = '', searchN = 0
let searchFold = new Set() // folders collapsed during this search; the saved state stays untouched
const SEARCH_DEFAULTS = Object.freeze({ projects: true, modules: true, shared: true, trash: true, outline: false, content: true })
const SEARCH_FILTER_KEY = 'typst_search_filters'
const LAST_DOC_KEY = 'typst_last_doc' // per tab: a reload reopens the document, a new tab starts on the welcome page
const bootDoc = (() => { try { return JSON.parse(sessionStorage.getItem(LAST_DOC_KEY) || 'null') } catch (e) { return null } })() // read before the boot closeView() clears it
let searchFilters = (() => {
  let saved = {}
  try { saved = JSON.parse(sessionStorage.getItem(SEARCH_FILTER_KEY) || '{}') || {} } catch (e) {}
  const next = { ...SEARCH_DEFAULTS }
  for (const k of Object.keys(SEARCH_DEFAULTS)) if (typeof saved[k] === 'boolean') next[k] = saved[k]
  return next
})()
const saveSearchFilters = () => { try { sessionStorage.setItem(SEARCH_FILTER_KEY, JSON.stringify(searchFilters)) } catch (e) {} }
const searchOn = () => findQ.length > 0 && $('side').dataset.pane === 'search' // other panels (outline) stay unfiltered
const searchText = v => String(v || '').toLowerCase()
const searchMatch = (...vals) => { const q = searchText(findQ); return vals.some(v => searchText(v).includes(q)) }
const searchContent = key => searchFilters.content && contentHitQ === findQ ? (contentHits.get(key) || 0) : 0
const searchFindQ = key => searchOn() && searchContent(key) > 0 ? findQ : ''
const searchPending = () => searchOn() && searchFilters.content && contentHitQ !== findQ
function searchFrag(text) { // labels with a <mark> around the query; DOM-built, never innerHTML
  const s = String(text ?? '')
  if (!searchOn() || !findQ) return document.createTextNode(s)
  const hay = s.toLowerCase(), needle = findQ.toLowerCase()
  if (hay.length !== s.length) return document.createTextNode(s) // locale lowercasing changed offsets: keep it plain
  const frag = document.createDocumentFragment()
  let at = 0, hit
  while ((hit = hay.indexOf(needle, at)) >= 0) {
    if (hit > at) frag.appendChild(document.createTextNode(s.slice(at, hit)))
    frag.appendChild(el('mark', 'qhit', s.slice(hit, hit + needle.length)))
    at = hit + needle.length
  }
  if (at < s.length) frag.appendChild(document.createTextNode(s.slice(at)))
  return frag
}
function searchTextEl(cls, text) {
  const span = el('span', cls)
  span.appendChild(searchFrag(text))
  return span
}
function searchHitBadge(row, key) { // content hits are an optional extra: hidden while the toggle is off
  const n = searchContent(key)
  if (!n) return
  const b = el('span', 'hitN', String(n))
  b.title = t('docs.hitCount', { n })
  b.setAttribute('aria-label', b.title)
  const first = row.querySelector('button.mini')
  if (first) row.insertBefore(b, first); else row.appendChild(b)
}
function announceSearch() {
  const qc = $('qCount')
  if (!qc) return
  const searching = findQ.length > 0
  const hits = document.querySelectorAll('#searchRes .sres').length
  const areas = SEARCH_AREAS.some(([k]) => searchFilters[k])
  const empty = searching && areas && !hits && !searchPending()
  $('searchEmpty').hidden = !empty
  $('searchInContent').hidden = searchFilters.content
  $('searchHint').hidden = searching
  qc.textContent = searching ? t('docs.results', { n: hits }) : ''
}
function paintSidebarSearch() {
  paintSearchResults(); paintSecs()
}
function clearSearch(focus = false) {
  const q = $('q')
  q.value = ''
  findQ = ''
  searchFold.clear()
  ++searchN
  contentHits = new Map(); contentHitQ = ''
  $('qClear').hidden = true
  paintSidebarSearch()
  announceSearch()
  if (focus) q.focus()
}
let shut = new Set() // collapsed folders (doc: name, tpl: "tpl:..", shared: "share:..")
try { shut = new Set(JSON.parse(localStorage.getItem('typst_shut') || '[]')) } catch (e) {}
const saveShut = () => lsSet('typst_shut', JSON.stringify([...shut]))
const SEARCH_AREAS = [['projects', 'nav.sfProjects'], ['shared', 'docs.secShared'], ['modules', 'nav.railSnippets'], ['trash', 'docs.trashSec']]
function paintSecs() { // the search panel's "no area" note and the panel drop zones
  $('searchNone').hidden = !(findQ.length > 0 && !SEARCH_AREAS.some(([k]) => searchFilters[k]))
  sidebarDropTarget($('moduleDrop'), 'modules')
  sidebarDropTarget($('trashDrop'), 'trash')
  if (!$('tplAdd')) {
    const add = icoBtn('paneBtn', ICO_PLUS); add.id = 'tplAdd'; add.type = 'button'
    add.title = t('templates.newResource', { kind: resLabel('resource') }); add.setAttribute('aria-label', add.title)
    add.onclick = e => { e.stopPropagation(); openNewResourceMenu(add) }
    $('tplH').after(add)
  }
}
let sideES = null, sideESErr = 0, sideESRearms = 0, sideESTimer = 0
function watchSidebar() { // live sidebar: external list changes (MCP, other tab) repaint without reload
  try {
    if (sideES) sideES.close()
    clearTimeout(sideESTimer)
    sideESErr = 0
    const es = sideES = new EventSource('/api/events')
    es.onopen = () => { sideESErr = 0; sideESRearms = 0; if (user) loadInbox().catch(() => {}) } // (re)connect resets counters
    es.addEventListener('sidebar', () => { if (!user) { if (sideES === es) sideES = null; return es.close() } sideResourcesDirty = true; filesDirty = true; queueSidebar(); refreshSessionPackage().catch(() => {}) })
    es.addEventListener('project', e => { if (user && e.data && e.data === navPid()) queueProjectRefresh() })
    es.addEventListener('comment', e => { if (e.data === docId) loadComments().catch(() => {}) })
    es.addEventListener('notification', () => { if (user) loadInbox().catch(() => {}) })
    es.addEventListener('member', e => { if (e.data === docId) { loadMembers(); sidebar() } })
    es.addEventListener('file', e => { if (e.data === docId) { filesDirty = true; queueRender(); queueSidebar() } })
    es.onerror = () => {
      if (es !== sideES) return // superseded stream: ignore
      if (++sideESErr > 3) {
        es.close(); if (sideES === es) sideES = null
        if (sideESRearms++ < 3) sideESTimer = setTimeout(watchSidebar, 15000 * (sideESRearms + 1)) // capped backoff re-arm: 15/30/45s
      }
    }
  } catch (e) { console.warn('watchSidebar', e) }
}
if (!window.__sideArmed) { window.__sideArmed = true; addEventListener('online', () => { watchSidebar(); sidebar().catch(() => {}) }) } // sleep/offline: re-arm stream + catch up
let sideResourcesDirty = false
let projects = []
let sideN = 0
let sidePending = null, sideAgain = false, sideRetry = 0, sideEventTimer = 0
let projectRefreshT = 0
function queueProjectRefresh() {
  clearTimeout(projectRefreshT)
  projectRefreshT = setTimeout(() => refreshProject().catch(() => {}), 400)
}
function queueSidebar() {
  clearTimeout(sideEventTimer)
  sideEventTimer = setTimeout(() => sidebar().catch(() => {}), 1000)
}
function sidebar() {
  if (document.body.classList.contains('dnd-active')) { window.__sidebarDeferred = true; return Promise.resolve() } // repaint would wipe drag state; refresh after the drag
  if (document.querySelector('aside input.renameInput')) { window.__sidebarDeferred = true; return Promise.resolve() } // keep inline rename alive; refresh after it closes
  if (sidePending) { sideAgain = true; return sidePending }
  sidePending = refreshSidebar().finally(() => {
    sidePending = null
    if (sideAgain) { sideAgain = false; clearTimeout(sideRetry); sideRetry = setTimeout(() => sidebar(), 1200) }
  })
  return sidePending
}
async function sidebarFresh() { // after a write: a refresh that was already running may predate it
  if (sidePending) await sidePending
  return sidebar()
}
async function refreshSidebar() {
  const id = ++sideN, opened = openN
  let d
  try {
    d = await api('GET', '/api/docs')
    if (id !== sideN) return
    const pr = await api('GET', '/api/projects')
    if (id !== sideN) return
    projects = pr.projects; navState().listed = true
    globalThis.syncZoteroToolbarState?.() // a background sync error changes no file version: the toolbar repaints from the link
    const path = navDocEntry(projects.find(p => p.id === docProject), docId)?.path, folder = path == null ? null : navDir(path)
    if (folder != null && folder !== docFolder) { docFolder = folder; pvMapped = false; queueRender() } // moved: relative paths start in the new folder
    paintSuggestionControls()
    if (id !== sideN) return
  }
  catch (e) {
    if (id !== sideN) return
    if (/401|logged|Login/i.test(e.message)) { location.reload(); return }
    if (navigator.onLine === false) return // quiet: offline bar shows it, 'online' event refreshes
    if (e.status === 429) { clearTimeout(sideRetry); sideRetry = setTimeout(() => sidebar(), 15000) }
    return // keep old list
  }
  if (sideResourcesDirty) { sideResourcesDirty = false; await resSync() }
  if (document.body.classList.contains('dnd-active')) { window.__sidebarDeferred = true; return } // a refresh already in flight must not repaint mid-drag
  lastOwn = d.own; lastShared = d.shared; lastTrash = d.trash
  if (opened === openN) {
    if (docId && docRole && ![...d.own, ...d.shared, ...d.trash].some(x => x.id === docId)) closeView()
    refreshDocRole(d)
  }
  const held = sideFocusKey() // the repaint replaces the focused row action: keyboard focus moves to the same action of the new row
  navSyncProject(); paintProjectHead()
  paintOwn(); paintTrash(d.trash); paintShared(d.shared); paintSecs(); paintTabs()
  paintTpls()
  if (welcomeOn()) paintWelcome() // recent documents follow the list
  if (held && !held.el.isConnected) sideFocusBack(held)
  const nv = $('nav'); nv.onscroll = updNavFade; updNavFade()
  if (findQ) paintSearchResults()
  queueContentRefresh() // list changes (new/moved/trashed entries) change the hit set too
  navFire('te:project', { project: currentProject() })
  if (!window.__navFadeArmed) { window.__navFadeArmed = true; addEventListener('resize', updNavFade) } // once: sidebar() runs per SSE push
}
const SIDE_ROW_KEYS = ['docId', 'packageKey', 'resourceName', 'folderPath', 'projectId']
function sideFocusKey() { // focused sidebar row action and the data key of its row (null: focus is elsewhere)
  const el = document.activeElement
  if (!el || !el.closest || !el.closest('aside') || !el.matches('[data-side-menu]')) return null
  for (const k of SIDE_ROW_KEYS) {
    const row = el.closest('[data-' + k.replace(/[A-Z]/g, c => '-' + c.toLowerCase()) + ']')
    if (row) return { el, k, v: row.dataset[k] }
  }
  return null
}
function sideFocusBack(held) {
  const attr = 'data-' + held.k.replace(/[A-Z]/g, c => '-' + c.toLowerCase())
  const row = [...document.querySelectorAll('aside [' + attr + ']')].find(r => r.dataset[held.k] === held.v)
  const btn = row && row.querySelector('[data-side-menu]')
  if (btn && (!document.activeElement || document.activeElement === document.body)) {
    const had = row.classList.contains('menu-open')
    if (!had) row.classList.add('menu-open') // row actions are visibility:hidden until focused
    btn.focus({ preventScroll: true })
    if (!had) row.classList.remove('menu-open')
  }
}
function refreshDocRole(d) {
  if (!docId) return
  const own = d.own.some(x => x.id === docId)
  const row = d.shared.find(x => x.id === docId)
  const role = own ? 'owner' : row?.role
  if (!role || role === docRole) return
  docRole = role
  const ro = openedTrashed || role === 'reviewer'
  cm.dispatch({ effects: editableComp.reconfigure(editMode(window.changeSession ? !window.changeSession.original && !window.changeSession.busy && !window.changeSession.files.get(sessionKey(sessionCurrent()))?.binary && window.changeSession.files.get(sessionKey(sessionCurrent()))?.action !== 'delete' && !window.zoteroMirror?.(sessionCurrent()) && (!window.changeSession.package || window.changeSession.package.author === user || ['owner', 'editor'].includes(role)) && !openedTrashed : window.suggestionDraft ? !window.suggestionDraft.busy && !openedTrashed : tabEditable(activeFile))) })
  $('role').textContent = openedTrashed ? t('docs.trashBadge') : t(({ owner: 'common.roleOwner', editor: 'common.roleEditor', reviewer: 'common.roleReviewer' })[role])
  $('roBanner').style.display = ro ? '' : 'none'
  for (const id of ['renBtn', 'shareBtn', 'del']) $(id).style.display = role === 'owner' && !openedTrashed ? '' : 'none'
  for (const id of ['imgBtn', 'tplBtn', 'symBtn']) $(id).style.display = openedTrashed ? 'none' : ''
  $('histBtn').style.display = openedTrashed ? 'none' : ''
  $('cNew').style.display = (!activeFile || mainThreads !== null) && !openedTrashed ? '' : 'none'
  $('colWrap').hidden = ro
  updCNewTip(); hidePops(); refreshHl()
  tabSig = ''; queueTabs(); filesChanged(lastFiles)
  if (tabDirty && !tabCanEdit(activeFile)) { $('save').textContent = t('projects.localDraft'); $('save').title = t('projects.readonlyDraft') }
}
function updNavFade() { // bottom fade only while more content below
  const n = $('nav')
  n.classList.toggle('at-end', n.scrollHeight - n.scrollTop - n.clientHeight < 8)
}
async function moveDocToTrash(x) { // one path for sidebar rows and tab menus: stage in review, else trash with undo
  if (await stageDocumentDelete(x.id)) return
  try { await api('DELETE', `/api/docs/${x.id}`) } catch (err) { toast(err.message); return }
  if (x.id === docId) closeView()
  sidebar()
  toast(t('docs.moveTrash'), () => api('POST', `/api/docs/${x.id}/restore`, {}).then(() => { sidebar(); openDoc(x.id) }).catch(e => toast(e.message)), t('docs.restore'), 8000)
}
function sidebarRenaming() { // an in-flight or direct repaint must not wipe the inline rename; finish() refreshes after it
  if (!document.querySelector('aside input.renameInput')) return false
  window.__sidebarDeferred = true
  return true
}
function reanchorSideMenu() { // an open row menu moves to the new row instead of hiding its actions
  if (window.reanchorSidebarMenu) window.reanchorSidebarMenu()
}
function paintOwn() { // the Files panel: the current project as a tree
  if (sidebarRenaming()) return
  paintTree()
  navNoteActive()
  reanchorSideMenu()
}
function sharedDocRow(x, p) {
  const row = el('div', 'doc sub shRow' + (x.id === docId && !activeFile ? ' cur' : ''))
  row.dataset.docId = x.id
  row.setAttribute('role', 'button'); row.tabIndex = 0
  const path = navJoin(x.folder || '', x.title + '.typ')
  const ico = el('span', 'ti ti-typ'); ico.innerHTML = treeIcon('typ')
  const label = el('span', 't', x.title); label.append(el('span', 'ext', '.typ'))
  row.append(ico, label)
  if (x.folder) row.append(el('span', 'shSub', x.folder))
  const roleName = ({ owner: t('common.roleOwner'), editor: t('common.roleEditor'), reviewer: t('common.roleReviewer') })[x.role] || x.role || ''
  row.title = t('docs.sharedTitle', { owner: x.owner, title: path, role: roleName })
  const open = () => { const e = p && navDocEntry(p, x.id); return e ? openEntry(p, e) : openDoc(x.id) }
  row.onclick = () => open().catch(e => toast(e.message))
  kb(row, () => open().catch(e => toast(e.message)))
  return row
}
function paintShared(list) { // projects other people share with me, each with the documents I can open
  if (sidebarRenaming()) return
  const box = $('shared'); box.replaceChildren()
  const groups = new Map(), loose = []
  for (const p of projects) if (p.role !== 'owner') groups.set(p.id, { p, docs: [] })
  for (const x of list) { const g = x.project_id && groups.get(x.project_id); if (g) g.docs.push(x); else loose.push(x) }
  const sorted = [...groups.values()].sort((a, b) => navCmp(a.p.title, b.p.title))
  for (const { p, docs } of sorted) {
    const head = el('div', 'shGroup' + (p.id === navPid() ? ' cur' : ''))
    head.dataset.projectId = p.id
    head.setAttribute('role', 'button'); head.tabIndex = 0
    const ico = el('span', 'ti ti-project'); ico.innerHTML = treeIcon('project')
    head.append(ico, el('span', 't', p.title), el('span', 'shOwner', p.owner || ''))
    head.title = t('nav.sharedOpen', { project: p.title, owner: p.owner || '' })
    const open = () => openProject(p.id).then(() => showPane('files')).catch(e => toast(e.message))
    head.onclick = open; kb(head, open)
    box.append(head)
    docs.sort((a, b) => navCmp(navJoin(a.folder || '', a.title), navJoin(b.folder || '', b.title))).forEach(x => box.append(sharedDocRow(x, p)))
  }
  if (loose.length) {
    box.append(el('div', 'shLoose', t('nav.sharedLoose')))
    loose.sort((a, b) => navCmp(a.title, b.title)).forEach(x => box.append(sharedDocRow(x, null)))
  }
  if (!box.hasChildNodes()) box.appendChild(el('div', 'paneEmpty', t('docs.noShared')))
  reanchorSideMenu()
}
function trashKind(x) {
  if (x.kind === 'personal') return 'snippet'
  if (x.kind === 'project') return 'project'
  return x.kind === 'file' ? treeKind(x.path || x.title) : 'typ'
}
function trashPlace(x) {
  const project = x.project_title || projects.find(p => p.id === x.project_id)?.title || ''
  const path = x.path || (x.kind === 'file' ? x.title : '')
  return [project, navDir(path)].filter(Boolean).join(' / ')
}
function trashName(x) {
  if (x.kind === 'file' || x.kind === 'personal' || x.kind === 'project') return navBase(x.path || x.title)
  return navBase(x.path || x.title).replace(/\.typ$/i, '') + '.typ'
}
async function restoreTrashEntry(x) {
  const isEntry = TRASH_KINDS.has(x.kind)
  await api('POST', trashEntryUrl(x) + '/restore', {})
  await sidebar()
  if (!isEntry) { const p = x.project_id && projects.find(q => q.id === x.project_id); const e = p && navDocEntry(p, x.id); if (e) await openEntry(p, e); else await openDoc(x.id) }
  else if (x.kind === 'personal') { await loadTpl() }
  else if (docId && docProject === x.project_id) { filesDirty = true; await loadProjectFiles(true); queueRender() }
}
async function deleteTrashEntry(x) {
  if (!await ask(t('docs.delPermConfirm', { title: trashName(x) }), { noInput: true, ok: t('common.delete'), danger: true })) return
  await api('DELETE', trashEntryUrl(x))
  if (x.id === docId) closeView()
  await sidebar()
}
async function trashPeek(x) { // read-only look with Restore; the text shows where the server hands it out
  const body = el('div', 'mBody trashPeek')
  const meta = [trashPlace(x), x.updated_at ? t('nav.trashedAt', { when: ago(x.updated_at) }) : ''].filter(Boolean).join(' · ')
  if (meta) body.append(el('p', 'mText', meta))
  const pre = el('pre', 'peekText', t('docs.preparing'))
  body.append(pre)
  const fill = async () => {
    if (TRASH_KINDS.has(x.kind)) { pre.textContent = t('nav.peekNone'); return }
    try { const d = await api('GET', `/api/docs/${x.id}/trashed`); pre.textContent = (d.content || '').slice(0, 20000) || t('nav.peekEmpty') }
    catch (e) { pre.textContent = t('nav.peekNone') }
  }
  fill()
  const choice = await ask(trashName(x), { noInput: true, body, ok: t('docs.restore'), alt: t('docs.delPermBtn') })
  if (choice === true) await restoreTrashEntry(x)
  else if (choice === 'alt') await deleteTrashEntry(x)
}
function paintTrash(trash) { // icon, name, project and path, deletion date; click peeks, row buttons restore or delete
  const head = $('trashH').parentElement
  head.querySelector('.trashMore')?.remove()
  if (trash.length) {
    const more = icoBtn('paneBtn', ICO_MORE)
    more.classList.add('trashMore')
    more.title = t('shell.menuMore'); more.setAttribute('aria-label', more.title)
    more.setAttribute('aria-haspopup', 'menu'); more.setAttribute('aria-expanded', 'false')
    more.onclick = e => {
      e.stopPropagation()
      window.showMenuAt(more, [{ label: t('docs.emptyTrashItem'), title: t('docs.emptyTrashTitle'), danger: true, run: () => emptyTrash(trash).catch(err => toast(err.message)) }])
    }
    head.append(more)
  }
  const box = $('trash'); box.replaceChildren()
  if (!trash.length) { box.appendChild(el('div', 'paneEmpty', t('docs.trashEmpty'))); return }
  for (const x of trash) {
    const row = el('div', 'doc sub trRow')
    row.setAttribute('role', 'button'); row.tabIndex = 0
    const kind = trashKind(x), ico = el('span', 'ti ti-' + kind); ico.innerHTML = treeIcon(kind)
    const main = el('span', 'trMain')
    main.append(el('span', 't', trashName(x)))
    const sub = [trashPlace(x), x.updated_at ? ago(x.updated_at) : ''].filter(Boolean).join(' · ')
    if (sub) main.append(el('span', 'trSub', sub))
    row.append(ico, main)
    row.title = trashName(x) + t('docs.trashViewSuffix')
    const isEntry = TRASH_KINDS.has(x.kind)
    sidebarDrag(row, { trashed: true, trashId: isEntry ? x.id : '', project: x.project_id || '', entry: { kind: x.kind || 'document', doc_id: x.doc_id || x.id, name: x.title } }, 'move')
    const peek = () => trashPeek(x).catch(e => toast(e.message))
    row.onclick = peek; kb(row, peek)
    const back = icoBtn('mini', ICO_UNDO); back.title = t('docs.restore'); back.setAttribute('aria-label', back.title)
    back.onclick = e => { e.stopPropagation(); restoreTrashEntry(x).catch(err => toast(err.message)) }
    const kill = icoBtn('mini', ICO_X); kill.title = t('docs.delPermBtn'); kill.setAttribute('aria-label', kill.title)
    kill.onclick = e => { e.stopPropagation(); deleteTrashEntry(x).catch(err => toast(err.message)) }
    row.append(back, kill)
    box.appendChild(row)
  }
}
async function emptyTrash(trash) {
  if (!await ask(trash.length === 1 ? t('docs.emptyTrashConfirmOne') : t('docs.emptyTrashConfirmMany', { n: trash.length }), { noInput: true, ok: t('common.delete'), danger: true })) return
  const result = await api('DELETE', '/api/trash')
  if (result.documents.includes(docId)) closeView()
  await sidebar()
}
function searchResultsList() { // every match as one flat row: name hits first, then content hits by count
  const out = [], seen = new Set()
  const add = (group, label, order, kind, name, sub, key, open) => {
    const n = searchContent(key), named = searchMatch(name)
    if (!named && !n) return
    out.push({ group, label, order, kind, name, sub, key, n, named, open })
  }
  for (const p of projects) {
    const own = p.role === 'owner'
    if (!searchFilters[own ? 'projects' : 'shared']) continue
    const order = p.id === navPid() ? 0 : 1
    for (const e of navEntries(p)) {
      const key = e.doc_id ? 'd:' + e.doc_id : 'f:' + p.id + '/' + e.path
      if (e.doc_id) seen.add(e.doc_id)
      add('p:' + p.id, p.title, order, treeKind(e.path), navBase(e.path), navDir(e.path), key, () => openEntry(p, e, { find: searchFindQ(key) }))
    }
  }
  for (const x of [...lastOwn, ...lastShared]) {
    if (seen.has(x.id) || !searchFilters[lastOwn.includes(x) ? 'projects' : 'shared']) continue
    seen.add(x.id)
    add('docs', t('nav.sharedLoose'), 2, 'typ', x.title + '.typ', x.folder || '', 'd:' + x.id, () => openDoc(x.id).then(() => { const q = searchFindQ('d:' + x.id); if (q) findWith(q) }))
  }
  if (searchFilters.modules) for (const r of resOf('resource')) {
    add('tpl', t('nav.railSnippets'), 3, 'snippet', r.name, r.folder || '', 't:' + r.name, () => openTpl(r.name).then(() => { const q = searchFindQ('t:' + r.name); if (q && tplName === r.name) findWith(q) }))
  }
  if (searchFilters.trash) for (const x of lastTrash) {
    add('trash', t('docs.trashSec'), 4, trashKind(x), trashName(x), trashPlace(x), (TRASH_KINDS.has(x.kind) ? 'tr:' : 'td:') + x.id, () => trashPeek(x))
  }
  return out.sort((a, b) => a.order - b.order || navCmp(a.label, b.label) || Number(b.named) - Number(a.named) || b.n - a.n || navCmp(a.name, b.name))
}
function paintSearchResults() {
  const box = $('searchRes'); box.replaceChildren()
  if (!findQ) { announceSearch(); return }
  const list = searchResultsList()
  const multi = new Set(list.map(x => x.group)).size > 1
  let group = ''
  for (const x of list) {
    if (multi && x.group !== group) { group = x.group; box.append(el('div', 'sgrp', x.label)) }
    const row = el('button', 'sres'); row.type = 'button'
    row.dataset.searchKey = x.key
    const ico = el('span', 'ti ti-' + x.kind); ico.innerHTML = treeIcon(x.kind)
    const main = el('span', 'srMain')
    main.append(searchTextEl('t', x.name))
    if (x.sub) main.append(el('span', 'srSub', x.sub))
    row.append(ico, main)
    if (x.n) { const b = el('span', 'hitN', String(x.n)); b.title = t('docs.hitCount', { n: x.n }); b.setAttribute('aria-label', b.title); row.append(b) }
    row.title = [x.sub, x.name].filter(Boolean).join('/')
    row.onclick = () => Promise.resolve().then(x.open).catch(e => toast(e.message))
    box.append(row)
  }
  announceSearch()
}
$('q').oninput = () => {
  $('qClear').hidden = !$('q').value
  clearTimeout(findT); findT = setTimeout(runSearch, SEARCH_MS)
}
$('q').onkeydown = e => {
  if (e.key === 'ArrowDown') { const first = document.querySelector('#searchRes .sres'); if (first) { e.preventDefault(); first.focus() } return }
  if (e.key !== 'Enter') return
  e.preventDefault(); clearTimeout(findT); runSearch()
}
$('searchRes').onkeydown = e => { // arrows walk the results, Up from the first goes back to the query
  const rows = [...document.querySelectorAll('#searchRes .sres')], i = rows.indexOf(document.activeElement)
  if (i < 0) return
  const to = e.key === 'ArrowDown' ? i + 1 : e.key === 'ArrowUp' ? i - 1 : e.key === 'Home' ? 0 : e.key === 'End' ? rows.length - 1 : null
  if (to == null) return
  e.preventDefault()
  if (to < 0) { $('q').focus(); return }
  rows[Math.min(to, rows.length - 1)].focus()
}
$('qClear').onclick = () => clearSearch(true)
$('searchInContent').onclick = () => toggleSearchFilter('content')
$('qFilter').onclick = e => {
  e.stopPropagation()
  document.getElementById('searchFilters') ? closeSearchFilters() : openSearchFilters()
}
function searchEntryKey(e) {
  const doc = e.doc_id || ''
  if (e.kind === 'doc') return 'd:' + doc
  if (e.kind === 'trash_doc') return 'td:' + doc
  if (e.kind === 'file') return 'f:' + (e.project_id || '') + '/' + e.name
  if (e.kind === 'template') return 't:' + e.name
  if (e.kind === 'trash') return 'tr:' + e.id
  return ''
}
async function runSearch() {
  const prevQ = findQ
  findQ = $('q').value.trim()
  if (findQ !== prevQ) searchFold.clear() // a new query starts with every folder open
  $('qClear').hidden = !$('q').value
  const n = ++searchN
  if (!findQ) { contentHits = new Map(); contentHitQ = ''; paintSidebarSearch(); announceSearch(); return }
  paintSidebarSearch(); announceSearch()
  if (!searchFilters.content) {
    if (contentHits.size || contentHitQ) { contentHits = new Map(); contentHitQ = ''; paintSidebarSearch(); announceSearch() }
    return
  }
  try {
    const r = await api('GET', '/api/search/content?q=' + encodeURIComponent(findQ))
    if (n !== searchN) return // stale: newer query or filter already running
    const next = new Map()
    for (const e of r.entries || []) {
      const k = searchEntryKey(e)
      if (k) next.set(k, e.count)
    }
    contentHits = next; contentHitQ = findQ
  } catch (e) {
    if (n !== searchN) return
    contentHits = new Map(); contentHitQ = findQ // a failed lookup is settled: do not stay "pending"
  }
  paintSidebarSearch(); announceSearch()
}
let contentRefreshT = 0
function queueContentRefresh() { // counts follow edits: re-ask once typing and the save debounce have settled
  if (!searchOn() || !searchFilters.content) return
  clearTimeout(contentRefreshT)
  contentRefreshT = setTimeout(() => { if (searchOn() && searchFilters.content && contentHitQ === findQ) runSearch() }, 3000)
}
function searchFiltersDirty() {
  return Object.keys(SEARCH_DEFAULTS).some(k => searchFilters[k] !== SEARCH_DEFAULTS[k])
}
function updateSearchFilterButton() {
  const b = $('qFilter')
  if (!b) return
  b.classList.toggle('has-filters', searchFiltersDirty())
  b.title = t('docs.sfTitle') // keep the tooltip stable; the filled funnel shows non-default settings
}
function closeSearchFilters() {
  const box = document.getElementById('searchFilters')
  if (!box) return
  box.remove()
  $('qFilter').setAttribute('aria-expanded', 'false')
  document.removeEventListener('pointerdown', searchFiltersOutside, true)
  document.removeEventListener('keydown', searchFiltersEsc, true)
}
function searchFiltersOutside(e) {
  if ($('qFilter').contains(e.target)) return
  const box = document.getElementById('searchFilters')
  if (box && !box.contains(e.target)) closeSearchFilters()
}
function searchFiltersEsc(e) {
  if (e.key !== 'Escape') return
  e.preventDefault(); e.stopPropagation()
  closeSearchFilters(); $('qFilter').focus()
}
function toggleSearchFilter(key) {
  searchFilters[key] = !searchFilters[key]
  saveSearchFilters()
  updateSearchFilterButton()
  const b = document.querySelector(`#searchFilters [data-sf="${key}"]`)
  if (b) {
    b.setAttribute('aria-checked', String(searchFilters[key]))
    const ck = b.querySelector('.ck')
    if (ck) ck.textContent = searchFilters[key] ? '✓' : ''
  }
  if (key === 'content' && !searchFilters.content) { contentHits = new Map(); contentHitQ = '' }
  if (!searchOn()) return
  searchFold.clear() // changed filter set: show all remaining folders open
  if (key === 'content' && searchFilters.content) runSearch()
  else { paintSidebarSearch(); announceSearch() }
}
function applySearchFilters(next) {
  Object.assign(searchFilters, next)
  saveSearchFilters()
  updateSearchFilterButton()
  ++searchN // drop any content lookup that is still in flight
  contentHits = new Map(); contentHitQ = ''
  searchFold.clear()
  document.querySelectorAll('#searchFilters [data-sf]').forEach(b => {
    const on = searchFilters[b.dataset.sf]
    b.setAttribute('aria-checked', String(on))
    const ck = b.querySelector('.ck')
    if (ck) ck.textContent = on ? '✓' : ''
  })
  if (searchOn()) { paintSidebarSearch(); announceSearch() }
}
function resetSearchFilters() { applySearchFilters(SEARCH_DEFAULTS) }
function clearSearchSelection() { // uncheck every area; the query stays
  const none = {}
  for (const k of Object.keys(SEARCH_DEFAULTS)) none[k] = false
  applySearchFilters(none)
}
function openSearchFilters() {
  closeSearchFilters()
  const box = el('div'); box.id = 'searchFilters'; box.setAttribute('role', 'menu')
  box.setAttribute('aria-label', t('docs.sfTitle'))
  const head = el('div', 'mhRow')
  head.appendChild(el('div', 'mh', t('docs.sfAreas')))
  const tools = el('div', 'mhTools')
  const tool = (act, icon, label) => {
    const b = icoBtn('mhBtn', icon); b.type = 'button'; b.dataset.act = act
    b.title = label; b.setAttribute('aria-label', label)
    tools.appendChild(b)
    return b
  }
  tool('clear', ICO_X, t('docs.sfClear')).onclick = e => {
    e.stopPropagation(); clearSearchSelection()
  }
  tool('reset', ICO_RESET, t('docs.sfReset')).onclick = e => {
    e.stopPropagation(); resetSearchFilters()
  }
  head.appendChild(tools)
  box.appendChild(head)
  const addItem = (key, labelKey) => {
    const b = el('button', 'sfItem'); b.type = 'button'; b.dataset.sf = key
    b.setAttribute('role', 'menuitemcheckbox'); b.setAttribute('aria-checked', String(searchFilters[key]))
    const ck = el('i', 'ck', searchFilters[key] ? '✓' : ''); ck.setAttribute('aria-hidden', 'true')
    b.append(ck, el('span', 'ln', t(labelKey)))
    if (key === 'content') b.title = t('docs.sfContentHint')
    b.onclick = e => { e.stopPropagation(); toggleSearchFilter(key) }
    box.appendChild(b)
  }
  SEARCH_AREAS.forEach(([k, label]) => addItem(k, label))
  box.appendChild(el('hr'))
  addItem('content', 'docs.sfContent')
  document.body.appendChild(box)
  const r = $('qFilter').getBoundingClientRect(), w = box.offsetWidth, h = box.offsetHeight, gap = 6
  let left = r.right + gap // open to the right of the button, over the editor
  if (left + w > innerWidth - 8) left = Math.max(8, r.left - w - gap) // narrow viewport: flip back into the sidebar
  box.style.top = Math.max(8, Math.min(r.top, innerHeight - h - 8)) + 'px'
  box.style.left = left + 'px'
  $('qFilter').setAttribute('aria-expanded', 'true')
  setTimeout(() => {
    document.addEventListener('pointerdown', searchFiltersOutside, true)
    document.addEventListener('keydown', searchFiltersEsc, true)
  })
  box.querySelector('.sfItem')?.focus()
}
updateSearchFilterButton()
function resRow(tpl) { // click opens in editor, drag sorts into folder (all three resource kinds share this row)
  const div = document.createElement('div')
  div.className = 'doc private-module sub' + (tpl.name === tplName ? ' cur' : '')
  div.dataset.resourceName = tpl.name // stable across sidebar repaints: an open row menu can refocus its new button
  div.setAttribute('role', 'button')
  div.appendChild(searchTextEl('t', tpl.name)); div.title = tpl.name
  const open = () => {
    const q = searchFindQ('t:' + tpl.name)
    return openTpl(tpl.name).then(() => { if (q && tplName === tpl.name) findWith(q) })
  }
  div.onclick = open
  kb(div, open)
  sidebarDrag(div, { personal: true, entry: { kind: 'resource', name: tpl.name, folder: tpl.folder || '' } }, 'copyMove')
  const ren = projectAction(div, ICO_EDIT, t('templates.renameTpl'), () => renamePersonalResource(tpl.name, div))
  ren.dataset.menuKey = 'rename'; ren.dataset.menuLabel = t('menu.renameShort'); ren.dataset.menuHint = 'menu.renameHint' // key: the menu formats it with the entry type
  const dup = projectAction(div, ICO_DUP, t('docs.duplicate'), () => duplicatePersonalResource(tpl.name))
  dup.dataset.menuKey = 'duplicate'; dup.dataset.menuLabel = t('menu.duplicateShort'); dup.dataset.menuHint = 'menu.duplicateHint'
  const use = projectAction(div, ICO_SEND, t('projects.pullProject'), () => pullPersonalResource(tpl.name))
  use.dataset.menuKey = 'use'; use.dataset.menuLabel = t('menu.useInProject'); use.dataset.menuHint = 'menu.useInProjectHint'
  const del = el('button', 'mini'); del.innerHTML = ICO_TRASH; del.title = t('templates.delRes'); del.setAttribute('aria-label', del.title); del.dataset.menuDanger = ''; del.dataset.menuKey = 'trash'
  del.dataset.menuLabel = t('menu.actionTrash'); del.dataset.menuHint = 'menu.trashHint'
  del.onclick = async e => {
    e.stopPropagation()
    let res
    try { res = await api('DELETE', '/api/templates/' + encodeURIComponent(tpl.name)) } catch (err) { toast(err.message); return }
    if (tpl.name === tplName) { clearTimeout(tplT); tplDirty = false; closeView(); $('viewSeg').style.display = '' } // open resource gone: no zombie save, back to empty
    await loadTpl(); sidebar()
    toast(t('docs.moveTrash'), res?.trash_id ? () => api('POST', `/api/trash/${res.trash_id}/restore`, {}).then(() => { loadTpl(); sidebar() }).catch(e => toast(e.message)) : null, t('docs.restore'), 8000)
  }
  div.appendChild(del)
  compactSidebarActions(div, 0, personalModuleMenu)
  searchHitBadge(div, 't:' + tpl.name)
  return div
}
function paintKind(boxId, kind, emptyKey, key) { // one resource section (.typ/.bib/.csv) from the shared myTpl shelf
  const box = $(boxId); if (!box) return
  box.replaceChildren()
  if (searchOn() && (kind !== 'resource' || !searchFilters.modules)) return
  let rows = resOf(kind)
  if (searchOn()) rows = rows.filter(t => searchMatch(t.name) || searchContent('t:' + t.name) > 0)
  rows.forEach(t => box.appendChild(resRow(t)))
  if (!box.hasChildNodes() && !searchPending()) box.appendChild(el('div', 'empty', searchOn() ? t('docs.noHits') : t(emptyKey))) // create via + New above (type + folder step)
}
function paintTpls() { // templates + libraries + tables sections: click opens in editor
  if (sidebarRenaming()) return
  paintKind('tpls', 'resource', 'templates.noTpls', 'tpl:')
  paintKind('libs', 'library', 'templates.noLibs', 'lib:')
  paintKind('tbls', 'table', 'templates.noTbls', 'tbl:')
  reanchorSideMenu()
}
let tplName = '' // resource in editor (no doc): preview n/a, no read mode
let tplDirty = false, tplVer = '', tplOpenN = 0, tplSaving = null // dirty text, base version and save in flight
const tplCached = name => myTpl.find(x => x.name === name)
const resourceStashKey = name => 'typst-resource-draft-' + user + '-' + encodeURIComponent(name)
async function flushTpl() {
  if (window.changeSession) return true // persist a dirty resource before a view switch; false = stay put, edits preserved
  if (tplSaving) { const ok = await tplSaving; if (!ok) return false }
  if (!tplName || !tplDirty) { clearTimeout(tplT); return true }
  clearTimeout(tplT)
  if (navigator.onLine === false) { $('save').textContent = t('docs.offlineRetry'); return false }
  const key = tplName, text = getT(), epoch = tplOpenN
  tplSaving = (async () => {
  try {
    const r = await api('POST', '/api/templates', { name: key, content: text, ...(tplVer ? { version: tplVer } : {}) })
    if (key !== tplName || epoch !== tplOpenN) return false
    if (r && r.version) { tplVer = r.version; const cc = tplCached(key); if (cc) { cc.content = text; cc.updated_at = r.version } }
    if (getT() !== text) { queueTplSave(); return false }
    tplDirty = false
    try { localStorage.removeItem(resourceStashKey(key)) } catch (e) {}
    $('save').textContent = t('docs.saved')
    loadTpl()
    return true
  } catch (e) {
    if (key !== tplName) return false
    if (e.status === 409) toast(t('templates.saveConflict'), () => loadTheirs(key), t('templates.loadTheirs'))
    else toast(t('templates.saveFail', { msg: e.message }), () => flushTpl(), t('common.retry'))
    $('save').textContent = navigator.onLine === false ? t('docs.offlineRetry') : t('docs.saveError', { msg: e.message })
    return false
  }
  })()
  try { return await tplSaving } finally { tplSaving = null }
}
async function loadTheirs(key) { // conflict escape: take the server text into the editor
  try {
    const r = await api('GET', '/api/templates/' + encodeURIComponent(key))
    if (key !== tplName) return
    tplVer = r.version || ''
    const cc = tplCached(key); if (cc) { cc.content = r.content || ''; cc.updated_at = tplVer }
    try { localStorage.removeItem(resourceStashKey(key)) } catch (e) {}
    tplDirty = false; setT(r.content || ''); $('save').textContent = t('docs.saved'); paintTpls()
  } catch (e) { toast(e.message) }
}
async function resSync() { // SSE follow-up: fresh list first, open resource follows only when clean (dirty editors never wiped)
  try { await loadTpl() } catch (e) {}
  if (!tplName) return
  const cc = tplCached(tplName)
  if (!cc) return
  if (!tplDirty) {
    tplVer = cc.updated_at || tplVer
    if ((cc.content || '') !== getT()) { setT(cc.content || ''); $('save').textContent = t('docs.saved') }
  }
}
function leaveDoc() { // reset sync/peers/threads/media (openTpl/openDoc/del)
  window.__docSynced = false
  setWelcome(false)
  clearTimeout(scrollT)
  saveDocScroll() // previous doc: remember editor + preview spot before the buffers reset
  scrollRestore = null
  try { if (docId && ytext && docRole !== 'reviewer' && !openedTrashed && (!wsLive() || !synced)) { const c = ytext.toString(); if (c) lsSet('typst-pending-' + docId, JSON.stringify({ t: Date.now(), c })) } } catch (e) {} // offline/unsynced main: Yjs dies with the provider, stash offers restore on reopen (openDoc drops it silently if converged)
  if (window.suggestionDraft && !stopSuggestionDraft(false)) stopSuggestionDraft()
  ++renderN; ++tabSeq; clearTimeout(renderT); clearTimeout(syncT); syncT = 0
  pvObs?.disconnect(); pvObs = null; pvSlots = []; pvTexts = []; pvTextDone = []; pvPageSize = null; pvLinks = []; pvOutline = [] // old PDF layer must never badge/link the next doc
  pvDropPages(); spSeq++
  saveBlocked = false; paintSaveBlocked()
  if (window.Present?.isOn()) window.Present.exit()
  openedTrashed = false
  clearTimeout(saveT); clearTimeout(tplT); clearTimeout(anchorT); anchorDirty.clear() // no zombie save into next doc
  clearTimeout(connT); connT = 0 // stale disconnect paint must not fire in the next doc
  if (activeFile && docId && tabDirty) { // pending file/template save: take along silently (keepalive)
    clearTimeout(fileT)
    fetch(tabReq(activeFile), { method: 'PUT', body: getT(), keepalive: true }).catch(() => {})
  }
  cmpWarns = []; cmpDiags = []; errKey = ''; errLines = []; tabDirty = false; tabState.clear(); tabVersions.clear(); tabSig = ''; clearTimeout(tabT)
  prov?.destroy(); ydoc?.destroy(); prov = ydoc = ytext = null
  closeFileLive()
  const wd = $('wsDot'); if (wd) { wd.style.background = '#8e8e93'; wd.title = t('docs.offline') }; const wt0 = $('wsTxt'); if (wt0) wt0.textContent = t('docs.offline')
  threads = []; members = []; lastC = ''; marks = new Set(); syncEdOff = 0; syncEdX = -1; syncEdMiss = false // do not carry click page/reading point into next doc
  docProject = ''; docFolder = ''; docResReadonly = true
  activeFile = ''; clearTimeout(fileT); bibKeys = [] // tabs closed (see paintTabs)
  $('tabs').style.display = 'none'
  fileCache.clear(); filesSig = ''; lastFiles = []
  projectFontByPath.clear(); projectFontFamilies = []; pvFontMetaSig = ''
  filesDirty = true; filesAt = 0; lastPres = ''; lastErrToast = '' // next doc: fresh list + full shadow remap + presence
  closePop()
  cm.dispatch({ effects: setPeer.of(RangeSet.of([])) })
  $('peers').replaceChildren()
  clearPeerEdges()
  $('cBadge').style.display = 'none'
  const eb = $('eBadge'); if (eb) eb.style.display = 'none'
}
async function openTpl(name) {
  if (window.suggestionDraft && !await leaveSuggestionDraft()) return
  const n = ++openN
  if (!(await flushTpl())) return // dirty resource first: failed save keeps the old view, edits preserved
  if (n !== openN || !await flushTab(true) || n !== openN) return
  let tpl = tplCached(name)
  if (!tpl) { // the list refresh can still be in flight right after a create: ask the server for this row
    try {
      const r = await api('GET', '/api/templates/' + encodeURIComponent(name))
      if (n !== openN) return
      tpl = { ...r, updated_at: r.version || '' }
      const i = myTpl.findIndex(x => x.name === name)
      if (i >= 0) myTpl[i] = tpl
      else myTpl.push(tpl)
    } catch (e) { return }
  }
  ++tplOpenN
  autoCloseDrawer()
  leaveDoc()
  docId = ''; tplName = name; docRole = ''; window.__docSynced = true // module: plain REST, no live buffer to wait for
  tplVer = tpl.updated_at || ''; tplDirty = false
  hidePops()
  setView('split') // segment hidden: reset view, else editonly sticks
  $('title').textContent = name; $('title').classList.remove('is-empty')
  $('tools').style.display = ''; $('pvTools').style.display = 'none'
  const low = tpl.name.toLowerCase()
  $('role').textContent = low.endsWith('.bib') ? t('templates.roleLibrary') : /\.(csv|tsv)$/.test(low) ? t('templates.roleTable') : t('templates.roleLabel')
  $('role').onclick = null; $('role').style.cursor = ''; $('role').title = ''; $('roBanner').style.display = 'none'; $('renBtn').style.display = ''
  $('viewSeg').style.display = 'none'; $('cNew').style.display = 'none'
  $('shareBtn').style.display = 'none'; $('imgBtn').style.display = 'none'
  $('del').style.display = ''; $('dlPdf').style.display = 'none'; $('dlPng').style.display = 'none'; $('dlSvg').style.display = 'none'; $('dlZip').style.display = 'none' // template: delete yes, export no
  $('dlTyp').style.display = ''; $('tplBtn').style.display = ''
  $('histBtn').style.display = 'none'; $('symBtn').style.display = ''; $('colWrap').hidden = false
  paintSuggestionControls()
  cm.dispatch({ effects: editableComp.reconfigure(editMode(true)) })
  gutter()
  setT(tpl.content)
  try {
    const draft = JSON.parse(localStorage.getItem(resourceStashKey(name)) || 'null')
    if (draft && typeof draft.c === 'string' && draft.c !== getT() && Date.now() - draft.t < 86400000) {
      toast(t('docs.stashFound'), () => { if (tplName === name) { setT(draft.c); queueTplSave() } }, t('docs.restore'), 15000)
    }
  } catch (e) {}
  paintOutline() // clear old outline from previous doc (templates have none)
  $('preview').innerHTML = '<p class="empty">' + t('templates.previewNa') + '</p>'
  $('save').style.display = '' // template: save feedback back (dots stay hidden, no sync)
  for (const s of ['wsDot', 'wsTxt']) $(s).style.display = 'none' // template: no live sync dots by design
  $('save').textContent = ''
  sidebar()
}
function queueTplSave() {
  clearTimeout(tplT)
  if (!tplName) return
  tplDirty = true
  $('save').textContent = t(navigator.onLine === false ? 'docs.offlineRetry' : 'docs.saving')
  try { localStorage.setItem(resourceStashKey(tplName), JSON.stringify({ c: getT(), t: Date.now() })) } catch (e) {}
  const key = tplName
  tplT = setTimeout(() => { if (key === tplName) flushTpl() }, SAVE_MS)
}
addEventListener('online', () => { if (tplName && tplDirty) flushTpl() })
let openN = 0, openingDoc = false, synced = false // sync state ready? Else no empty save to DB
function wsLive() { return !!(prov && prov.wsconnected) } // Yjs carries the document text; REST autosave would only 409
let connT = 0 // debounced disconnect paint: brief flaps stay invisible, no flicker
function paintConn() { // one status: Live / Offline (browser) / Getrennt (WS down); #save stays with queueSave/saveNow
  connT = 0
  const dot = $('wsDot'), wt = $('wsTxt'), sv = $('save')
  if (!dot || !wt || !docId || tplName || openedTrashed) return
  const off = navigator.onLine === false, live = wsLive()
  const key = off ? 'docs.offline' : live ? 'docs.live' : 'docs.disconnected'
  dot.style.background = live ? '#30d158' : '#8e8e93'; dot.title = t(key)
  wt.textContent = t(key) // #wsTxt has role=status: announced once, not per keystroke
  dot.classList.toggle('is-off', !live); wt.classList.toggle('is-off', !live)
  if (saveBlocked) { paintSaveBlocked(); return }
  if (sv && live && !fileLive?.dirty && (!sv.textContent || sv.textContent === t('docs.offlineRetry'))) sv.textContent = t('docs.saved') // back from offline: Yjs already converged, drop the stale retry note quietly
}
function updConn() { // calm: live/offline paint at once, getrennt after 1200ms grace (reconnect inside cancels it)
  paintSuggestionControls()
  clearTimeout(connT); connT = 0
  if (wsLive() || navigator.onLine === false) { paintConn(); return }
  connT = setTimeout(paintConn, 1200)
}
let openedTrashed = false // trash view: read yes, write no
async function restoreOpen() { // click Trash: restore to life, then connect live
  const id = docId
  try { await api('POST', `/api/docs/${id}/restore`, {}) } catch (e) { toast(e.message); return }
  openDoc(id)
}
function closeView() { // no doc open: buttons off, empty view in
  ++openN; ++tplOpenN
  if (tplName && tplDirty) { // view gone by definition: keepalive carries the bytes, failure surfaces as a toast
    clearTimeout(tplT); tplDirty = false
    try {
      fetch('/api/templates', { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name: tplName, content: getT(), ...(tplVer ? { version: tplVer } : {}) }),
        keepalive: true }).catch(() => toast(t('docs.offlineRetry')))
    } catch (e) { toast(t('docs.offlineRetry')) }
  }
  leaveDoc()
  docId = ''; tplName = ''; lastC = ''; docTitle = ''; paintSuggestionControls()
  for (const b of ['shareBtn', 'histBtn', 'symBtn', 'imgBtn', 'tplBtn', 'del', 'renBtn', 'dlTyp', 'dlPdf', 'dlPng', 'dlSvg', 'dlZip', 'cNew']) $(b).style.display = 'none'; $('colWrap').hidden = true
  for (const s of ['wsDot', 'wsTxt', 'save']) $(s).style.display = 'none' // no doc: no status blobs
  cm.dispatch({ effects: editableComp.reconfigure(editMode(false)) }) // no doc: read-only
  hidePops()
  $('title').textContent = t('docs.welcome'); $('title').classList.add('is-empty'); $('role').textContent = ''; $('role').onclick = null; $('role').title = ''
  $('roBanner').style.display = 'none'
  $('tools').style.display = 'none'; $('pvTools').style.display = 'none'
  setWelcome(true)
  try { sessionStorage.removeItem(LAST_DOC_KEY) } catch (e) {}
  paintTabs() // hides the tab bar: no doc open
  paintOwn(); paintShared(lastShared) // clear the active row highlight
  setT(''); gutter(); paintOutline()
}
async function goHome() { // header home button: same guards as opening another document, then the welcome page
  if (window.suggestionDraft && !await leaveSuggestionDraft()) return
  if (!(await flushTpl()) || !await flushTab(true)) return
  navState().landing = ''
  closeView()
}
window.goHome = goHome
async function openDoc(id, opts) {
  if (window.suggestionDraft && !await leaveSuggestionDraft()) return
  const n = ++openN
  openingDoc = true
  window.__docSynced = false // test hook: an open in flight is not synced yet
  try {
    if (!(await flushTpl())) return // dirty resource first: failed save keeps the old view, edits preserved
    if (n !== openN || !await flushTab(true) || n !== openN) return
    let d
    try { d = await api('GET', `/api/docs/${id}`) }
    catch (e) { toast(e.message); sidebar(); return }
    if (n !== openN) return // stale: newer openDoc already running
    if (tplDirty || tabDirty) return // input while loading: keep the unsaved buffer
    autoCloseDrawer()
    leaveDoc()
    if (tplName) setView('split')
    if (!opts?.keepMenu) hidePops()
    docId = id; docRole = d.role; tplName = ''; docProject = d.project_id || ''; docFolder = d.folder || ''
    try { sessionStorage.setItem(LAST_DOC_KEY, JSON.stringify({ user, id })) } catch (e) {}
    scrollRestore = scrollRead(id)
    if (scrollRestore) scrollRestore.epoch = n
    openedTrashed = !!d.trashed
    if (docProject && !openedTrashed) shut.delete('project:' + docProject)
    const ro = d.role === 'reviewer' || openedTrashed // trash: read yes, write no
    $('title').textContent = d.title; $('title').classList.remove('is-empty'); docTitle = d.title
    $('tools').style.display = ''; $('pvTools').style.display = ''
    $('renBtn').style.display = d.role === 'owner' && !openedTrashed ? '' : 'none'
    $('viewSeg').style.display = ''; $('cNew').style.display = openedTrashed ? 'none' : ''
    const rl = $('role')
    rl.textContent = openedTrashed ? t('docs.trashBadge') : ({ owner: t('common.roleOwner'), editor: t('common.roleEditor'), reviewer: t('common.roleReviewer') })[d.role] || d.role
    rl.title = openedTrashed ? t('docs.clickRestore') : ''
    rl.style.cursor = openedTrashed ? 'pointer' : ''
    rl.onclick = openedTrashed ? restoreOpen : null
    $('roBanner').style.display = ro ? '' : 'none'
    updCNewTip()
    $('del').style.display = !ro ? '' : 'none'
    $('del').title = openedTrashed ? t('docs.delPermBtn') : t('docs.moveTrash')
    $('del').setAttribute('aria-label', $('del').title)
    lastC = ''; synced = false; window.__docSynced = false // test hook: the buffer is empty until the first live sync lands
    cm.dispatch({ effects: editableComp.reconfigure(editMode(false)) }) // editable once the first live sync landed
    $('shareBtn').style.display = d.role === 'owner' && !openedTrashed ? '' : 'none'
    for (const s of ['wsDot', 'wsTxt', 'save']) $(s).style.display = '' // doc open: status back
    $('histBtn').style.display = openedTrashed ? 'none' : '' // project history is readable from every file
    $('imgBtn').style.display = ro ? 'none' : ''
    $('tplBtn').style.display = ro ? 'none' : ''
    $('symBtn').style.display = ro ? 'none' : ''
    $('colWrap').hidden = ro
    paintSuggestionControls()
    $('dlTyp').style.display = ''; $('dlPdf').style.display = ''; $('dlPng').style.display = ''; $('dlSvg').style.display = ''; $('dlZip').style.display = ''
    if (!opts?.keepMenu) hidePops()
    $('leftCol').style.width = clampSplit(parseFloat($('leftCol').style.width) || 50) + '%'
    shares = d.shares
    setT(''); shadow = ''
    if (!openedTrashed) {
      const yy = new Y.Doc(), yt = yy.getText('typst') // start empty, server state arrives via sync
      const wsProto = location.protocol === 'https:' ? 'wss' : 'ws'
      const pp = new WebsocketProvider(`${wsProto}://${location.host}/ws`, id, yy, {}) // cookie is primary (HttpOnly); no ?token= in log
      if (n !== openN) { pp.destroy(); yy.destroy(); return } // superseded meanwhile
      ydoc = yy; ytext = yt; prov = pp
      saveBlocked = false; watchSaveQuota(pp)
      ytext.observe((e, tx) => { if (tx.origin !== 'local') pullRemote(e) }) // only real remote updates touch editor (delta = exact changes)
      prov.awareness.on('change', renderPeers)
      pp.on('status', () => { if (prov === pp) updConn() }); pp.on('connection-close', () => { if (prov === pp) updConn() }); pp.on('connection-error', () => { if (prov === pp) updConn() })
      pp.on('synced', s => { if (s !== true || prov !== pp) return; synced = true; window.__docSynced = true; if (!window.changeSession && !window.suggestionDraft) cm.dispatch({ effects: editableComp.reconfigure(editMode(tabEditable(activeFile))) }); if (prov === pp) { updConn(); scrollApplyEditor(); if (threads.length && threads.some(x => x.a == null)) { reanchor(); loadComments().catch(() => {}) } } }) // re-hoist: WS sync can beat the comments GET, so an already-synced doc must re-run the range pass; loadComments skips the dedupe-render but still repaints missing ranges (only a real sync opens the gates; the vendor emits synced [false] on disconnect, and a destroyed old provider must not)
      updConn()
      pushPresence()
    } else {
      setT(d.content || ''); shadow = d.content || ''; synced = true; window.__docSynced = true // no Yjs in trash: state from DB
      scrollApplyEditor()
    }
    try { // pagehide backup: keepalive misses 409, restore stashed edits here
      let pend = null; const raw = localStorage.getItem('typst-pending-' + id)
      if (raw) {
        try {
          const o = JSON.parse(raw)
          pend = (o && typeof o.c === 'string' && Date.now() - (o.t || 0) <= 24 * 60 * 60 * 1000) ? o.c : null
        } catch (e) { pend = raw } // legacy plain text
        if (pend === null) localStorage.removeItem('typst-pending-' + id)
      }
      if (pend !== null && pend !== (d.content || '') && !openedTrashed && docRole !== 'reviewer') {
        const iv = setInterval(() => { // wait for live sync, then restore stashed stand
          if (n !== openN || synced) {
            clearInterval(iv)
            if (n !== openN || !ytext) return
            if (!synced || pend === ytext.toString()) { localStorage.removeItem('typst-pending-' + id); return } // live WS sync already has it
            toast(t('docs.stashFound'), async () => { // opt-in: others may have edited since, never overwrite silently
              if (n === openN && activeFile && !await switchTab('')) return // the stash is the document text: only into its own editor
              if (n !== openN || !ytext || activeFile || window.changeSession || window.suggestionDraft) return
              localStorage.removeItem('typst-pending-' + id)
              setYText(pend); setT(pend); shadow = pend; reanchor(); gutter(); refreshHl(); queueSave(); queueRender(); paintOutline()
              toast(t('docs.stashRestored'))
            }, t('docs.restore'), 15000)
            setTimeout(() => { if (n === openN) localStorage.removeItem('typst-pending-' + id) }, 15000) // ignored: drop the stash
          }
        }, 400)
        setTimeout(() => clearInterval(iv), 15000)
      } else if (raw) localStorage.removeItem('typst-pending-' + id)
    } catch (e) {}
    gutter()
    $('preview').innerHTML = '<p class="empty" role="status" aria-busy="true"><span class="spin"></span>' + t('docs.preparing') + '</p>' // no stale empty text during first render
    queueRender()
    paintOutline(); paintTabs(); paintOwn()
    const fileDoc = docId
    loadProjectFiles(true).then(() => { if (fileDoc === docId && n === openN) paintTabs() }).catch(console.warn)
    sidebar(); loadComments().catch(e => console.warn('comments failed', e)); loadMembers()
  } finally { if (n === openN) { openingDoc = false; window.__docSynced = synced } }
}
function queueSave() { // the document text: Yjs carries every keystroke (offline too: syncs on reconnect); REST would 409 or fork the text, so never autosave main
  if (window.suggestionDraft) return // draft: an unsent suggestion is no saved doc — no autosave status while editing one
  clearTimeout(saveT)
  if (!tplName && !activeFile) {
    if (wsLive() && navigator.onLine !== false) return // live: nothing to do, status stays Live
    $('save').textContent = t('docs.offlineRetry') // calm: #wsTxt already says Offline/Getrennt, Yjs retries on reconnect
    return // no timer: no REST off the sync path (offline queue applied on top of Yjs sync doubled the text)
  }
  $('save').textContent = t('docs.saving')
  saveT = setTimeout(() => saveNow(false, true), SAVE_MS)
}
async function saveNow(force, auto) {
  if (window.changeSession) { if (!auto) await submitChangeSession(); return } // explicit (Ctrl+S/menu) saves at once; autosave passes auto=true and stays quiet on failure
  if (window.suggestionDraft && !auto) { await sendSuggestionDraft(); return }
  clearTimeout(saveT); clearTimeout(tplT)
  if (docId && !tplName && !activeFile && !synced) { saveT = setTimeout(() => saveNow(false, true), SAVE_MS); return } // sync running: retry later instead of ''
  const saveErr = e => navigator.onLine === false ? t('docs.offlineRetry') : t('docs.saveError', { msg: e.message })
  if (tplName) { await flushTpl(); return } // explicit save: flushTpl carries status + conflict toasts
  if (activeFile && docId) { // file/template tab: save that text, not main
    if (await flushTab() && !fileLive?.dirty) { $('save').textContent = t('docs.saved'); queueRender() }
    return
  }
  if (!docId || docRole === 'reviewer' || !ytext) return
  if (!wsLive() || navigator.onLine === false) { $('save').textContent = t('docs.offlineRetry'); return } // Yjs owns the document text: no REST off the sync path (forked text doubled on reconnect), quiet even when explicit
  if (auto) { if (!window.suggestionDraft) $('save').textContent = t('docs.saved'); paintConn(); return } // reconnect won the race: Yjs has it, no REST; draft must not claim 'saved'
  const doc = docId, p = prov, here = () => docId === doc && prov === p && !activeFile && !tplName && !window.changeSession && !window.suggestionDraft // the answer and any retry belong to this document, room and editing mode only (in a draft saveNow would submit it)
  try { await api('POST', `/api/docs/${doc}/save`, { content: ytext.toString(), ...(force ? { force: true } : {}) }); if (here()) $('save').textContent = t('docs.saved') }
  catch (e) {
    if (!here()) return // another document is open now: its status line and a Force Save are not this one's
    $('save').textContent = saveErr(e)
    if (auto && (navigator.onLine === false || !wsLive())) return // quiet: status line already says it, no toast spam
    const retry = f => () => { if (here()) saveNow(f) }
    if (e.status === 409 && !force) toast(t('docs.saveConflict'), retry(true), t('docs.forceSave'))
    else toast(t('docs.saveFail', { msg: e.message }), retry(force), t('common.retry'))
  }
}
