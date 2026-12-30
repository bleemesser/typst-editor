// Current project, its entries and the open routing (main document, files next to it, projects without one).
// Function declarations only: closeView() paints the tree during boot, before later files' top level has run.
function navState() {
  if (!window.__navState) window.__navState = { pid: '', key: '', landing: '', selPath: '', recent: null, flights: new Map() }
  return window.__navState
}
function navPid() { return navState().pid }
function currentProject() {
  const pid = navState().pid
  return (pid && typeof projects !== 'undefined' && projects.find(p => p.id === pid)) || null
}
function navJoin(dir, name) { return dir ? dir + '/' + name : name }
function navDir(path) { const i = String(path).lastIndexOf('/'); return i < 0 ? '' : path.slice(0, i) }
function navBase(path) { return String(path).split('/').pop() }
function navCmp(a, b) { return a.localeCompare(b, undefined, { sensitivity: 'base', numeric: true }) }

function navEntries(p) { return (p && p.entries) || [] }
function navEntry(p, path) {
  const low = String(path || '').toLowerCase()
  return navEntries(p).find(e => e.path.toLowerCase() === low) || null
}
function navDocEntry(p, id) { return navEntries(p).find(e => e.doc_id === id) || null }
function navFolders(p) {
  const set = new Set()
  const add = path => { const parts = path.split('/'); for (let i = 1; i <= parts.length; i++) set.add(parts.slice(0, i).join('/')) }
  for (const f of (p && p.folders) || []) if (f) add(f)
  for (const e of navEntries(p)) { const d = navDir(e.path); if (d) add(d) }
  return set
}
function navMain(p) {
  return (p && p.main_doc && navEntries(p).find(e => e.doc_id === p.main_doc)) || null
}
function navFileHost(p) {
  const main = navMain(p)
  if (main) return main.doc_id
  return docProject === p.id && docId ? docId : ''
}
function navActivePath() {
  if (tplName || !docProject || docProject !== navState().pid) return ''
  if (activeFile) return activeFile
  const p = currentProject()
  return (p && navDocEntry(p, docId)?.path) || ''
}
function navSavedProject() {
  try { return localStorage.getItem('typst_project_' + user) || '' } catch (e) { return '' }
}
function navRecentIds() {
  const s = navState()
  if (!s.recent) { try { s.recent = JSON.parse(localStorage.getItem('typst_recent_' + user) || '[]') } catch (e) { s.recent = [] } }
  return s.recent
}
function setNavProject(pid) {
  const s = navState()
  if (pid) {
    const recent = [pid, ...navRecentIds().filter(x => x !== pid)].slice(0, 12)
    s.recent = recent
    if (user) { lsSet('typst_project_' + user, pid); lsSet('typst_recent_' + user, JSON.stringify(recent)) }
  }
  if (s.pid === pid) return
  s.pid = pid
  if (s.landing && s.landing !== pid) s.landing = ''
  const box = document.getElementById('treeFilter')
  if (box && box.value) { box.value = ''; $('treeFilterClear').hidden = true }
  paintProjectHead()
}
// pick the project the sidebar shows after a list refresh: the open document's, else the last one, else the newest
function navSyncProject() {
  if (typeof projects === 'undefined' || !projects.length) return
  const s = navState()
  if (docProject && projects.some(p => p.id === docProject)) { if (s.pid !== docProject) setNavProject(docProject); return }
  if (s.pid && projects.some(p => p.id === s.pid)) return
  const saved = navSavedProject()
  const pick = projects.find(p => p.id === saved) || navProjectsByRecent()[0]
  s.pid = pick ? pick.id : ''
  paintProjectHead()
}
function navProjectTime(p) {
  let at = String(p.updated_at || p.created_at || '')
  for (const d of [...lastOwn, ...lastShared]) if (d.project_id === p.id && String(d.updated_at || '') > at) at = String(d.updated_at || '')
  for (const e of navEntries(p)) if (String(e.updated_at || '') > at) at = String(e.updated_at || '')
  return at
}
function navProjectsByRecent() {
  const order = navRecentIds()
  const rank = p => { const i = order.indexOf(p.id); return i < 0 ? 1e6 : i }
  return [...projects].sort((a, b) => rank(a) - rank(b) || navProjectTime(b).localeCompare(navProjectTime(a)) || navCmp(a.title, b.title))
}
function navFire(name, detail) {
  try { window.dispatchEvent(new CustomEvent(name, { detail })) } catch (e) {}
}
// called after every tree paint: a changed active entry updates the breadcrumb, reveals the row and tells listeners
function navNoteActive() {
  const s = navState()
  const key = [docProject, docId, activeFile, tplName].join('\u0001')
  paintCrumbs()
  if (key === s.key) {
    if (!s.revealed) s.revealed = revealActive() // the row can arrive after the open (project list still loading)
    return
  }
  s.key = key
  if (docProject && docProject !== s.pid && !tplName) setNavProject(docProject)
  if (docId || activeFile) { s.landing = ''; s.selPath = navActivePath() }
  s.revealed = revealActive()
  navFire('te:active', { project: docProject, path: navActivePath(), docId })
}

async function openEntry(p, entry, opts = {}) {
  if (!p || !entry) return false
  const flights = navState().flights, fk = p.id + '\u0001' + entry.path
  if (flights.has(fk)) return flights.get(fk)
  const run = (async () => {
    setNavProject(p.id)
    if (entry.doc_id) {
      if (docId === entry.doc_id && !openingDoc) { if (activeFile && !await switchTab('')) return false }
      else await openDoc(entry.doc_id)
      if (docId !== entry.doc_id) return false
    } else {
      const host = navFileHost(p)
      if (!host) return openProjectOnly(p.id, entry.path, opts)
      if (docId !== host || openingDoc) await openDoc(host)
      if (docId !== host || docProject !== p.id) return false
      if (activeFile !== entry.path && !await switchTab(entry.path)) return false
    }
    if (opts.find) findWith(opts.find)
    if (opts.focusTree) focusTreeRow(entry.path)
    return true
  })()
  flights.set(fk, run)
  try { return await run } finally { flights.delete(fk) }
}
async function openProject(pid, opts = {}) {
  let p = projects.find(x => x.id === pid)
  if (!p) p = await refreshProject(pid)
  if (!p) return false
  setNavProject(pid)
  if (opts.path) {
    const e = navEntry(p, opts.path)
    if (e) return openEntry(p, e)
  }
  if (docProject === pid && (docId || activeFile)) { paintOwn(); revealActive(); return true }
  const main = navMain(p)
  if (main) return openEntry(p, main)
  return openProjectOnly(pid, opts.path || '')
}
// a project with no main document: the tree and the landing page, no room and no preview
async function openProjectOnly(pid, path = '', opts = {}) {
  const p = projects.find(x => x.id === pid)
  setNavProject(pid)
  navState().selPath = path
  if (path && p) { // no preview: the file alone in the editor
    const ok = await window.openFileOnly(p, path)
    if (ok && opts.find) findWith(opts.find)
    return ok
  }
  if (window.suggestionDraft && !await leaveSuggestionDraft()) return false
  if (!(await flushTpl()) || !await flushTab(true) || !stashRooms()) return false
  navState().landing = pid
  if (docId || tplName || docProject || !welcomeOn()) closeView()
  else { paintOwn(); paintWelcome() }
  if (path) focusTreeRow(path)
  return true
}
async function refreshProject(pid = navPid()) {
  if (!pid) return null
  let p
  try { p = await api('GET', `/api/projects/${pid}`) } catch (e) { return null }
  const i = projects.findIndex(x => x.id === pid)
  if (i >= 0) projects[i] = p
  else projects.push(p)
  if (pid === navPid()) { paintOwn(); paintProjectHead() }
  navFire('te:project', { project: p })
  return p
}
function selectedFolder() {
  const p = currentProject(), path = navState().selPath
  if (!p || !path) return ''
  return navFolders(p).has(path) ? path : navDir(path)
}
// unfold the folders above the active entry and scroll its row into view; true once the row was found
function revealActive(opts = {}) {
  const p = currentProject(), path = navActivePath()
  if (!p || !path) return true
  let opened = false
  for (let d = navDir(path); d; d = navDir(d)) if (shut.delete('folder:' + p.id + ':' + d)) opened = true
  if (opened) { saveShut(); paintOwn(); return !!treeRow(path) }
  const row = treeRow(path)
  if (!row) return false
  if (sideOpen() && navPane() === 'files') try { row.scrollIntoView({ block: opts.center ? 'center' : 'nearest' }) } catch (e) {}
  return true
}
function crumbs() {
  const p = projects.find(x => x.id === docProject) || (navState().landing && currentProject())
  if (!p || tplName) return []
  const path = docProject === p.id ? navActivePath() : ''
  const out = [{ kind: 'project', label: p.title, path: '' }]
  const dir = navDir(path)
  if (dir) dir.split('/').forEach((name, i, all) => out.push({ kind: 'folder', label: name, path: all.slice(0, i + 1).join('/') }))
  if (path) out.push({ kind: 'file', label: navBase(path), path })
  return out
}
function paintCrumbs() {
  const nav = document.getElementById('crumbs')
  if (!nav) return
  const list = crumbs(), title = $('title').textContent
  const shown = list.filter(c => c.kind === 'project' || (c.kind === 'folder' && !title.includes('/')))
  nav.hidden = !shown.length
  const sig = shown.map(c => c.kind + c.path + c.label).join('|')
  if (nav.dataset.sig === sig) return
  nav.dataset.sig = sig
  nav.replaceChildren()
  for (const c of shown) {
    const b = el('button', 'crumb' + (c.kind === 'project' ? ' crumbProject' : ''), c.label)
    b.type = 'button'
    b.title = c.kind === 'project' ? t('nav.crumbProject', { project: c.label }) : t('nav.crumbFolder', { folder: c.path })
    b.onclick = () => showInTree(c.kind === 'folder' ? c.path : '')
    nav.append(b, el('span', 'csep', '/'))
  }
}
// breadcrumb click: the Files panel with that folder unfolded and focused
function showInTree(folder) {
  const p = currentProject()
  if (!p) return
  showPane('files', { open: true })
  if (folder) {
    for (let d = folder; d; d = navDir(d)) shut.delete('folder:' + p.id + ':' + d)
    saveShut(); paintOwn()
    navState().selPath = folder
    focusTreeRow(folder)
  } else revealActive({ center: true })
}
