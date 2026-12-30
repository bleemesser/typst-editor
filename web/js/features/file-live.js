// --- Live module files: a text file tab joins that file's own Yjs room, so everybody in the project types into the same module at once ---
const FILE_LIVE_WAIT = 5000 // ms until a tab falls back to the plain file (offline, no access)
function fileRoomName(project, path) { return 'file/' + project + '/' + path.split('/').map(encodeURIComponent).join('/') }
function canFileLive(path) { return TEXT_EXT.test(path) && !!docProject && !openedTrashed && !window.changeSession && !path.startsWith('@') }
function liveTab(path) { return !!fileLive && fileLive.synced && fileLive.path === path && activeFile === path && !window.changeSession }
function closeFileLive() {
  const f = fileLive
  if (!f) return
  fileLive = null
  stashFileLive(f)
  leaveFileComments()
  dropFileLive(f)
  renderPeers()
}
function dropFileLive(f) { f.prov.destroy(); f.ydoc.destroy() }
function stashFileLive(f) { return !f?.edited || !roomUnsent(f.prov, f.ytext, f.path) || stashRoom(fileStashKey(f.doc, f.path), f.ydoc, f.ytext) } // the room dies with the tab, the draft waits for the restore offer
function fileCommentsOk() { const p = typeof projects !== 'undefined' && projects.find(x => x.id === docProject); return !!docId && !!p && p.role !== 'guest' } // module comments are for project members
function enterFileComments() { // the module's comments take over the editor; the document's wait in mainThreads
  if (mainThreads === null) mainThreads = threads
  threads = []; lastC = ''
  closePop(true); gutter(); refreshHl(); paintBadge()
  loadComments(true).catch(e => console.warn('comments failed', e))
}
function leaveFileComments() {
  if (mainThreads === null) return
  threads = mainThreads; mainThreads = null; lastC = ''
  closePop(true)
  loadComments().catch(() => {}) // the document's comments may have moved on meanwhile
}
function withMainThreads(fn) { // run fn on the document's comments while a module tab holds its own
  if (mainThreads === null) return fn()
  const file = threads
  threads = mainThreads; mainThreads = null
  try { return fn() } finally { mainThreads = threads; threads = file }
}
function openFileLive(path) { // resolves with the synced room, null when it is not reachable; the switch that asked commits it as fileLive or drops it
  const yd = new Y.Doc(), yt = yd.getText('typst')
  const pp = new WebsocketProvider(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`, fileRoomName(docProject, path), yd, {})
  const f = { path, project: docProject, doc: tabHost(), ydoc: yd, ytext: yt, prov: pp, shadow: '', synced: false }
  yt.observe((e, tx) => { if (tx.origin !== pp) f.edited = true; if (tx.origin !== 'local') fileRemote(f, e) })
  pp.awareness.on('change', () => { if (fileLive === f) renderPeers() })
  return new Promise(resolve => {
    const done = ok => {
      clearTimeout(timer)
      if (!ok) dropFileLive(f)
      resolve(ok ? f : null)
    }
    const timer = setTimeout(() => done(false), FILE_LIVE_WAIT)
    pp.on('synced', s => {
      if (s === true && !f.synced) { f.synced = true; f.shadow = yt.toString(); done(true) }
      else if (s === true && f.dirty && roomFits(yt, path)) { f.dirty = false; if (liveTab(f.path) && tabHost() === f.doc) $('save').textContent = t('docs.saved') } // back online: the offline edits went out with the resync
    })
    pp.on('connection-close', e => {
      if (!f.synced && e?.code === 4403) done(false)
      if (e?.code === 4410 && fileLive === f) fileRoomPromoted(f).catch(err => toast(err.message))
    })
  })
}
function fileLocal(changes, oldLen) { // own typing in the live tab -> its room
  const f = fileLive
  yPush(f.ydoc, f.ytext, f.shadow, changes, oldLen)
  f.shadow = getT()
  const fits = roomFits(f.ytext, f.path)
  if (!f.prov.wsconnected || !fits) { f.dirty = true; $('save').textContent = t(fits ? 'docs.offlineRetry' : 'docs.maxKb') } // only in this tab's Y.Doc until the room is back, or when too large
}
function fileRemote(f, ev) { // a co-author's typing -> the editor (only while this tab shows that file)
  const v = f.ytext.toString()
  if (!f.synced || v === f.shadow) return
  const old = f.shadow
  f.shadow = v
  if (fileLive !== f || activeFile !== f.path || tabHost() !== f.doc || window.changeSession || window.suggestionDraft) return
  editorTake(v, old, ev && ev.delta)
  if (mainThreads !== null && threads.length) { // relative positions in the room follow the peer's edit
    for (const th of threads) if (th.anchor_range) th.a = th.b = null
    reanchor(); refreshHl()
  }
  tabLive(); gutter(); paintOutline()
}
async function fileRoomPromoted(f) { // the module became a document (4410): open it as one, with this tab's typing
  const p = await api('GET', `/api/projects/${f.project}`)
  const doc = (p.entries || []).find(x => x.path === f.path && x.doc_id)
  if (fileLive !== f || activeFile !== f.path) return
  const mine = Y.encodeStateAsUpdate(f.ydoc)
  closeFileLive()
  if (!doc) return
  await openDoc(doc.doc_id)
  mergePromoted(doc.doc_id, mine)
}
function mergePromoted(id, mine) { // edits the server copy missed (unsent, or after its snapshot) go into the document room
  const until = Date.now() + 2 * FILE_LIVE_WAIT
  const iv = setInterval(() => {
    if (docId !== id || !ydoc || Date.now() > until) return clearInterval(iv)
    if (!synced) return
    clearInterval(iv)
    const have = Y.decodeStateVector(Y.encodeStateVector(ydoc))
    const old = Y.decodeStateVector(Y.encodeStateVectorFromUpdate(mine))
    if (![...old].some(([c, n]) => n > 0 && have.has(c))) return // a document seeded without the module's history would get the text twice
    Y.applyUpdate(ydoc, mine, 'promote')
  }, 50)
}
