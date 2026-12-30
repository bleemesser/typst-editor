// One working copy for all files in a project; source writes stay on the normal path outside it.
window.changeSession = null
let packageList = [], packageLoad = 0, sessionSequence = 0, sessionStarting = false
const sessionKey = f => [f.kind, f.doc_id || '', f.path].join(':')
const packageOpen = p => !!p?.open
const sessionCommentChanges = s => s.package ? s.package.comment_changes || 0 : (s.draftComments || []).filter(c => c.replaces_id).length
const sessionDocumentTab = file => '@proposal-doc/' + file.doc_id + '.typ'
function sessionTabOf(file) {
  if (!file) return ''
  if (file.kind === 'document') return file.action === 'add' ? sessionDocumentTab(file) : file.doc_id === docId ? '' : '@doc/' + file.doc_id
  return file.path
}
function sessionFirstFile(s) {
  const list = [...(s?.files?.values() || [])]
  return list.find(f => f.kind === 'document' && f.action === 'add')
    || list.find(f => f.kind === 'file' && /\.typ$/i.test(f.path))
    || list[0] || null
}
function sessionIdentity(name) {
  const added = [...(window.changeSession?.files.values() || [])].find(f => f.kind === 'document' && f.action === 'add' && sessionDocumentTab(f) === name)
  return added || (name ? { kind: 'file', doc_id: '', path: name } : { kind: 'document', doc_id: docId, path: '' })
}
const sessionCurrent = () => sessionIdentity(activeFile)
const sessionUrl = s => '/api/projects/' + s.project + '/proposals' + (s.package ? '/' + s.package.id : '')
function sessionRuntime(file) {
  const item = { ...file, id: file.id || 'draft_' + ++sessionSequence }
  if (item.action === 'add') item.initial_content ??= item.content
  if (item.action === 'modify' && item.base == null) throw Error(t('comments.suggestionConflict'))
  if (!item.binary) {
    item.state = EditorState.create({ doc: item.base || '' })
    item.delta = item.state.changes([])
    if (item.action === 'modify' && item.changes?.length && item.changes.every(c => {
      const base = item.base || '', at = base.indexOf(c.old_string)
      return at >= 0 && base.lastIndexOf(c.old_string) === at
    })) {
      const base = item.base || '' // corrupt stash/proposal with null base: the conflict error stays a clean message, not a TypeError
      const edits = item.changes.map(c => {
        const from = base.indexOf(c.old_string), span = diffSpan(c.old_string, c.new_string)
        return { from: from + span.a, to: from + c.old_string.length - span.b, insert: c.new_string.slice(span.a, c.new_string.length - span.b) }
      })
      item.delta = item.state.changes(edits)
    } else if (item.content !== item.base && item.content != null) {
      const span = diffSpan(item.base || '', item.content)
      item.delta = item.state.changes({ from: span.a, to: (item.base || '').length - span.b, insert: item.content.slice(span.a, item.content.length - span.b) })
    }
  }
  return item
}
function sessionChanged(f) { // the painted-set decision lives here alone (sidebar rows, PATCH/POST payloads, accept gating read it)
  if (f.action !== 'modify') return true // add/delete/rename always carry content
  if (f.content == null || f.content === f.base) return false
  return !String(f.id || '').startsWith('draft_') || !!(f.delta && !f.delta.empty) // server ids are backend-validated; draft entries must show a real delta (a wrong-buffer record with an empty delta is a false positive, never paint or send it)
}
function sessionFiles(s = window.changeSession) {
  if (!s) return []
  return [...s.files.values()].filter(f => sessionChanged(f)).map(f => {
    const { state, delta, csvBefore, ...plain } = f
    return plain
  })
}
const sessionStashKey = s => 'typst-package-' + user + '-' + s.project + (s.package ? '-' + s.package.id : '')
let packageDraftDb, packageDraftQueue = Promise.resolve(), sessionStashTimer = 0
function packageDraft(method, key, value) {
  const run = async () => {
    packageDraftDb ||= new Promise((resolve, reject) => {
      const request = indexedDB.open('typst-proposal-drafts', 1)
      request.onupgradeneeded = () => request.result.createObjectStore('drafts')
      request.onsuccess = () => resolve(request.result)
      request.onerror = () => reject(request.error)
    })
    const database = await packageDraftDb
    return new Promise((resolve, reject) => {
      const tx = database.transaction('drafts', method === 'get' ? 'readonly' : 'readwrite', { durability: method === 'get' ? 'default' : 'strict' })
      const store = tx.objectStore('drafts'), request = method === 'put' ? store.put(value, key) : store[method](key)
      tx.oncomplete = () => resolve(request.result)
      tx.onerror = tx.onabort = () => reject(tx.error)
    })
  }
  const result = packageDraftQueue.then(run)
  packageDraftQueue = result.catch(() => {})
  return result
}
async function readSessionDraft(s) {
  const key = sessionStashKey(s)
  try { const saved = await packageDraft('get', key); if (saved) return saved } catch (e) {}
  try { return JSON.parse(localStorage.getItem(key) || 'null') } catch (e) { return null }
}
function sessionStash(immediate = false) {
  const s = window.changeSession
  if (!s || s.busy) return
  clearTimeout(sessionStashTimer)
  const save = async () => {
    const key = sessionStashKey(s), value = { package: s.package && { id: s.package.id, revision: s.package.revision }, title: s.title, files: sessionFiles(s), comments: s.draftComments }
    try {
      await packageDraft('put', key, value)
      try { localStorage.removeItem(key) } catch (e) {}
      s.stashFailed = false
    } catch (e) {
      try { localStorage.setItem(key, JSON.stringify(value)); s.stashFailed = false }
      catch (e) { if (!s.stashFailed) toast(t('comments.draftSaveFailed')); s.stashFailed = true }
    }
  }
  if (immediate) return save()
  sessionStashTimer = setTimeout(save, 250)
}
async function sessionEnsure(identity = sessionCurrent()) {
  const s = window.changeSession, key = sessionKey(identity)
  if (!s) return null
  if (s.files.has(key)) return s.files.get(key)
  let content
  if (identity.kind === 'document') {
    content = identity.doc_id === docId && synced ? shadow : (await api('GET', '/api/docs/' + identity.doc_id)).content
    if (identity.doc_id === docId && synced) content = shadow // live sync may have completed during the read
  }
  else if (TEXT_EXT.test(identity.path)) content = await fileText(identity.path)
  else {
    const response = await fetch(fileUrl(identity.path, s.project))
    if (!response.ok) throw Error(response.statusText)
    content = bytesToBase64(new Uint8Array(await response.arrayBuffer()))
  }
  if (window.changeSession !== s) return null
  const file = sessionRuntime({ ...identity, action: 'modify', base: content, content, binary: identity.kind === 'file' && !TEXT_EXT.test(identity.path), changes: [] })
  s.files.set(key, file)
  return file
}
function bytesToBase64(bytes) { let text = ''; for (let i = 0; i < bytes.length; i += 8192) text += String.fromCharCode(...bytes.subarray(i, i + 8192)); return btoa(text) }
function sessionBytes(file, original = false) {
  const value = original ? file.base : file.content
  if (value == null) return null
  return file.binary ? Uint8Array.from(atob(value), c => c.charCodeAt(0)) : new TextEncoder().encode(value)
}
function sessionMainText() {
  const s = window.changeSession, item = s?.files.get(sessionKey({ kind: 'document', doc_id: docId, path: '' }))
  return s && !s.original && item ? item.content : activeFile ? shadow : getT()
}
async function postReviewComment(s, doc, body, target = null) {
  if (s.package) return api('POST', `/api/docs/${doc}/comments`, { ...body, package_id: s.package.id })
  const id = 'draft-comment-' + crypto.randomUUID()
  s.draftComments.push({
    ...body, text: (body.text || '').trim(), package_id: 'draft', id, doc_id: doc, username: user,
    created_at: new Date().toISOString(), replies: [], ...(target ? { a: target.from, b: target.to } : {}),
  })
  sessionStash(); paintSuggestionControls()
  return { id }
}

function sessionDraftComments(s) {
  return (s.draftComments || []).map(th => {
    const base = { client_id: th.id, doc_id: th.doc_id, quote: th.quote || '', text: th.text || '', parent_id: th.parent_id }
    if (th.replaces_id) return { ...base, quote: '', replaces_id: th.replaces_id, deleted: !!th.deleted, resolved: th.resolve ?? null, base: th.base, anchor: 1, anchor_quote: '' }
    if (th.parent_id) return { ...base, anchor: Math.max(1, th.anchor || 1), anchor_quote: '' }
    const file = s.files.get(sessionKey({ kind: 'document', doc_id: th.doc_id, path: '' }))
    const content = file?.content ?? file?.base, mapped = content != null && th.a != null
    const anchor = mapped ? content.slice(0, th.a).split('\n').length : Math.max(1, th.anchor || 1)
    const anchor_quote = mapped && th.b > th.a ? content.slice(th.a, th.b).slice(0, 500) : th.anchor_quote || ''
    return { ...base, anchor, anchor_quote }
  })
}
function sessionRemote(old, current, delta) {
  const s = window.changeSession, key = sessionKey({ kind: 'document', doc_id: docId, path: '' }), f = s?.files.get(key)
  if (!f || s.package || f.binary || f.base !== old || !f.delta) return
  const state = EditorState.create({ doc: old }), spec = []
  if (delta) {
    let pos = 0
    for (const d of delta) {
      if (d.retain) pos += d.retain
      else if (d.delete) { spec.push({ from: pos, to: pos + d.delete }); pos += d.delete }
      else if (typeof d.insert === 'string') spec.push({ from: pos, insert: d.insert })
    }
  } else {
    const { a, b } = diffSpan(old, current)
    spec.push({ from: a, to: old.length - b, insert: current.slice(a, current.length - b) })
  }
  const remote = state.changes(spec)
  let overlaps = false
  remote.iterChangedRanges((from, to) => f.delta.iterChangedRanges((a, b) => { overlaps ||= from <= b && a <= to }))
  if (overlaps) return
  const incoming = remote.map(f.delta, true)
  const showing = !activeFile && sessionKey(sessionCurrent()) === key && getT() === (s.original ? old : f.content)
  f.content = incoming.apply(EditorState.create({ doc: f.content }).doc).toString()
  f.base = current
  f.state = EditorState.create({ doc: current })
  f.delta = normalizeSuggestionChanges(f.state, f.content, f.delta.map(remote))
  f.changes = suggestionChanges(f.base, f.content, f.delta).map((c, i) => ({ ...c, id: f.id + '_' + i }))
  const map = range => {
    const point = range.from === range.to
    const replacement = !point && commentReplacement(fn => incoming.iterChangedRanges(fn), range.from, range.to)
    range.from = incoming.mapPos(range.from, 1)
    range.to = point ? range.from : Math.max(range.from, incoming.mapPos(range.to, -1))
    if (replacement) { range.from = Math.min(range.from, replacement.from); range.to = Math.max(range.to, replacement.to) }
  }
  for (const range of s.commentRanges.values()) if (range.doc === docId) map(range)
  for (const th of s.draftComments || []) if (th.doc_id === docId && th.a != null) {
    const range = { from: th.a, to: th.b }
    map(range); th.a = range.from; th.b = range.to
  }
  if (showing) {
    applying = true
    try { cm.dispatch({ changes: s.original ? remote : incoming, annotations: NO_HIST }) } finally { applying = false }
  }
  s.previewRevision++; sessionStash()
  queueMicrotask(() => { if (window.changeSession === s) { sessionPaint(); paintSuggestionControls(); paintSessionSidebar() } })
}
function sessionRecord(changes, oldLen) {
  const s = window.changeSession, f = s?.files.get(sessionKey(sessionCurrent()))
  if (!f || s.original || s.busy) return
  if (!activeFile) {
    for (const th of threads) if (th.package_id && th.a != null && !s.commentRanges.has(th.id)) s.commentRanges.set(th.id, { doc: docId, from: th.a, to: th.b })
    const len = oldLen ?? changes.length
    const map = range => {
      const point = range.from === range.to
      const replacement = !point && commentReplacement(fn => changes.iterChangedRanges(fn), range.from, range.to)
      range.from = changes.mapPos(Math.min(range.from, len), 1)
      range.to = point ? range.from : Math.max(range.from, changes.mapPos(Math.min(range.to, len), -1))
      if (replacement) { range.from = Math.min(range.from, replacement.from); range.to = Math.max(range.to, replacement.to) }
    }
    for (const range of s.commentRanges.values()) {
      if (range.doc === docId) map(range)
    }
    for (const th of s.draftComments || []) if (th.doc_id === docId) {
      const range = s.commentRanges.get(th.id)
      if (range) { th.a = range.from; th.b = range.to }
    }
  }
  f.content = getT()
  f.delta = normalizeSuggestionChanges(f.state, f.content, f.delta.compose(changes))
  if (f.action === 'modify' || f.action === 'rename') f.changes = suggestionChanges(f.base, f.content, f.delta).map((c, i) => ({ ...c, id: f.id + '_' + i }))
  s.dirty = true; s.previewRevision++
  if (window.suggestionPopup) closePop(true)
  else if (popAnchor != null) requestAnimationFrame(movePop)
  queueRender(); sessionStash()
  queueMicrotask(() => { if (window.changeSession === s) { sessionPaint(); paintSuggestionControls(); paintSessionSidebar() } })
}
async function sessionActivate(preserveView = false) {
  const s = window.changeSession
  if (!s || s.project !== docProject) return
  const identity = sessionCurrent(), key = sessionKey(identity)
  if (identity.kind === 'document' && !identity.doc_id) {
    setT('', preserveView)
    cm.dispatch({ effects: editableComp.reconfigure(editMode(false)) })
    paintFileExtras(); paintCsv(); fmtSync(); sessionPaint(); paintSuggestionControls(); paintSessionSidebar()
    return
  }
  let item
  try { item = await sessionEnsure(identity) }
  catch (e) { // a package file deleted/failed since the proposal must degrade, never crash the open
    if (window.changeSession !== s || key !== sessionKey(sessionCurrent())) return
    toast(e.message)
    if (window.changeSession === s && identity.kind !== 'document' && s.files.has(key)) { s.files.delete(key); s.dirty = true; sessionStash(); return sessionActivate() } // drop the broken file/resource entry once, keep the rest of the session
    if (window.changeSession === s) await endChangeSession(true) // document entry unreadable: close the session without prompts and reopen the plain doc
    return
  }
  if (!item || window.changeSession !== s || key !== sessionKey(sessionCurrent())) return
  const text = s.original || item.action === 'delete' ? item.base : item.content
  if (!item.binary && (!preserveView || getT() !== (text || ''))) setT(text || '', preserveView)
  cm.dispatch({ effects: editableComp.reconfigure(editMode(!s.original && !s.busy && s.package?.files?.length !== 0 && !item.binary && item.action !== 'delete' && !zoteroMirror(identity) && (!s.package || s.package.author === user || ['owner', 'editor'].includes(docRole)))) })
  const zlink = identity.kind === 'file' && window.projectZoteroLink?.(docProject, identity.path)
  if (zlink) toast(t(zlink.direction === 'both' ? 'zotero.proposalPushes' : 'zotero.mirrorReadonly', { name: zlink.linked_by }), null, null, 6000)
  tabDirty = false
  if ((s.package || s.draftComments) && !activeFile) loadComments().catch(() => {})
  paintFileExtras(); paintCsv(); fmtSync(); sessionPaint(); paintSuggestionControls(); paintSessionSidebar(); queueRender()
}
const zoteroMirror = identity => identity?.kind === 'file' && window.projectZoteroLink?.(docProject, identity.path)?.direction === 'pull' // the change belongs into Zotero
window.zoteroMirror = zoteroMirror
async function startChangeSession(proposal = null, project = docProject) { // project: the one the proposal belongs to, captured before any fetch
  if (!docProject || openedTrashed || window.changeSession || sessionStarting) return
  if (!synced) { // a document opened a moment ago (topbar chip, inbox) syncs first
    const doc = docId
    for (let i = 0; !synced && i < 50; i++) await new Promise(resolve => setTimeout(resolve, 100))
    if (doc !== docId || window.changeSession || sessionStarting) return
  }
  if (!synced) { toast(t('docs.offlineRetry')); return }
  if (project !== docProject) return
  const current = docId, epoch = openN, editable = cm.state.facet(EditorView.editable)
  sessionStarting = true
  try {
    cm.dispatch({ effects: editableComp.reconfigure(editMode(false)) }); paintSuggestionControls()
    if (window.suggestionDraft && !await leaveSuggestionDraft()) return
    if (window.suggestionDraft || window.changeSession) return
    if (!await flushTab() || !await flushTpl()) return
    await api('GET', '/api/projects/' + project + '/proposals') // membership, not document-only guest access
    const s = { project, files: new Map(), commentRanges: new Map(), draftComments: [], package: proposal, title: proposal?.title || '', original: false, dirty: false, busy: false, previewRevision: ++sessionSequence }
    if (proposal) {
      proposal.files.forEach(f => s.files.set(sessionKey(f), sessionRuntime(f)))
      try {
        const saved = await readSessionDraft(s)
        if (saved?.package?.id === proposal.id && saved.package.revision === proposal.revision && saved.files?.length && await ask(t('comments.draftRestore'), { noInput: true })) {
          s.files = new Map(saved.files.map(f => [sessionKey(f), sessionRuntime(f)])); s.dirty = true
        }
      } catch (e) {}
    }
    else {
      try {
        const saved = await readSessionDraft(s)
        if ((saved?.files?.length || saved?.comments?.length) && !saved.package && await ask(t('comments.draftRestore'), { noInput: true })) {
          for (const f of saved.files || []) s.files.set(sessionKey(f), sessionRuntime(f))
          s.title = saved.title || ''; s.dirty = true
          s.draftComments = saved.comments || []
        }
      } catch (e) {}
    }
    if (project !== docProject || docId !== current || openN !== epoch || window.changeSession || window.suggestionDraft) return
    closePop(true); closeFileLive() // a proposal edits through the session, not the module's room; its comments give way to the document's
    window.changeSession = s
    if (!docId && (!activeFile || !s.files.has(sessionKey(sessionCurrent())))) {
      const first = sessionFirstFile(s)
      if (first) { activeFile = sessionTabOf(first); tabDirty = false; tabSig = '' }
    }
    await sessionActivate()
    paintOwn(); paintShared(lastShared); paintTabs()
    return window.changeSession === s
  } finally {
    sessionStarting = false
    if (!window.changeSession && docId === current && openN === epoch) cm.dispatch({ effects: editableComp.reconfigure(editMode(editable)) })
    paintSuggestionControls()
  }
}
async function refreshSessionPackage() { // accepted or discarded elsewhere: an open review turns into a record without a reopen
  const s = window.changeSession
  if (!s?.package || s.busy || !s.package.open) return
  const fresh = await api('GET', sessionUrl(s)).catch(e => { if (e.status === 404) return { ...s.package, open: false }; throw e })
  if (window.changeSession !== s || fresh.open) return
  Object.assign(s.package, { open: false, comment_changes: fresh.comment_changes, accepted: fresh.accepted })
  sessionStash(); paintSuggestionControls(); invalidateCommentCache(); await loadComments(true)
}
async function saveSessionCorrections() {
  const s = window.changeSession
  if (!s?.package || !s.dirty) return true
  if (s.busy) return false
  s.busy = true; cm.dispatch({ effects: editableComp.reconfigure(editMode(false)) }); paintFileExtras(); paintSuggestionControls()
  try {
    const result = await api('PATCH', sessionUrl(s), { title: s.title, revision: s.package.revision, files: sessionFiles(s) })
    if (window.changeSession !== s) return false
    s.package = result; s.dirty = false; sessionStash(); return true
  } catch (e) { toast(e.message); return false }
  finally { s.busy = false; if (window.changeSession === s) { sessionStash(); const item = s.files.get(sessionKey(sessionCurrent())); cm.dispatch({ effects: editableComp.reconfigure(editMode(!s.original && s.package.files.length !== 0 && !item?.binary && item?.action !== 'delete' && !zoteroMirror(sessionCurrent()) && (s.package.author === user || ['owner', 'editor'].includes(docRole)))) }); paintFileExtras(); paintSuggestionControls() } }
}
async function submitChangeSession() {
  const s = window.changeSession
  if (!s || s.busy) return false
  if (s.package) return saveSessionCorrections()
  const files = sessionFiles(s)
  if (!files.length && !s.draftComments?.length) return endChangeSession(true)
  const title = await ask(t('packages.title'), { value: s.title || docTitle, maxLen: 100 })
  if (title == null || window.changeSession !== s) return false
  s.busy = true; cm.dispatch({ effects: editableComp.reconfigure(editMode(false)) }); paintFileExtras(); paintSuggestionControls()
  try {
    await api('POST', sessionUrl(s), { title: title.trim() || t('packages.untitled'), files, comments: sessionDraftComments(s) })
    s.dirty = false; await endChangeSession(true); toast(t('comments.draftSent')); return true
  } catch (e) { toast(e.status === 409 && /^Original (file|passage) changed/.test(e.message) ? t('packages.sourceConflict') : e.message); return false }
  finally { s.busy = false; if (window.changeSession === s) { sessionStash(); await sessionActivate() } paintSuggestionControls() }
}
async function endChangeSession(discard = false, preserveView = false, mainText = null, keepHost = false) {
  const s = window.changeSession
  if (!s) return true
  if (s.busy && !discard) return false
  if (!discard && s.package && !await saveSessionCorrections()) return false
  if (!discard && !s.package && (sessionFiles(s).length || s.draftComments?.length)) {
    const choice = await askPick(t('comments.draftLeave'), [[t('comments.draftSend'), ''], [t('comments.draftDiscard'), ''], [t('projects.stay'), '']])
    if (window.changeSession !== s || choice !== 0 && choice !== 1) return false
    if (choice === 0) return submitChangeSession()
  }
  const addedTab = [...s.files.values()].some(f => f.action === 'add' && sessionKey(f) === sessionKey(sessionCurrent()))
  closePop(true)
  window.changeSession = null
  clearTimeout(sessionStashTimer)
  packageDraft('delete', sessionStashKey(s)).catch(() => {})
  try { localStorage.removeItem(sessionStashKey(s)) } catch (e) {}
  filesDirty = true; fileCache.clear(); pvSentSig = ''; pvMapped = false; tabSig = ''
  const current = docId, key = addedTab ? '' : activeFile
  if (addedTab) activeFile = ''
  if (current) {
    if (key) {
      activeFile = ''
      if (!await sessionOriginalSwitchTab(key, true, preserveView)) setT(shadow)
    }
    else setT(mainText ?? shadow, preserveView && !addedTab)
    cm.dispatch({ effects: editableComp.reconfigure(editMode(tabCanEdit(activeFile))) })
    paintTabs(); paintFileExtras(); paintOutline(); loadComments().catch(() => {}); reanchor(); gutter(); refreshHl(); queueRender()
  } else if (key) {
    activeFile = ''
    if (await sessionOriginalSwitchTab(key, true, preserveView)) {
      cm.dispatch({ effects: editableComp.reconfigure(editMode(tabCanEdit(activeFile))) })
      paintTabs(); paintFileExtras(); paintOutline(); gutter(); refreshHl()
    }
  }
  paintSuggestionControls(); await sidebar()
  if (!keepHost && !docId && !activeFile && !window.changeSession && typeof openProjectOnly === 'function' && typeof projects !== 'undefined' && projects.some(p => p.id === s.project)) {
    await openProjectOnly(s.project)
  }
  return true
}
function packageSummary(p) {
  const n = p.change_count + p.comment_changes
  return [agentLabel(p.author_name, p.author), n === 1 ? t('comments.draftCountOne') : n > 1 ? t('comments.draftCountMany', { n }) : '',
    new Date(p.updated_at).toLocaleString(), !p.open ? t('comments.completedPackage') : p.accepted ? t('packages.partial') : ''].filter(Boolean).join(' · ')
}
async function choosePackage(targetProject = '', anchor = reviewButton) {
  try {
    const project = targetProject || docProject
    if (!project) return
    const epoch = ++packageLoad, previous = window.changeSession
    const response = await api('GET', '/api/projects/' + project + '/proposals?include_closed=true')
    if (epoch !== packageLoad || (!targetProject && project !== docProject)) return
    packageList = response.packages
    const original = !!previous && (!previous.project || previous.project === project) && !previous.original // already looking at the original: no entry for it
    const choice = await pickPop(t('packages.choose'), [...original ? [[t('packages.original'), '']] : [], ...packageList.map(p => [p.title,
      packageSummary(p)])], anchor)
    if (choice == null || window.changeSession !== previous || (!targetProject && project !== docProject)) return
    if (original && choice === 0) {
      if (previous?.package) { closePop(true); previous.original = true; await sessionActivate() }
      else await endChangeSession()
      return
    }
    const selected = packageList[choice - +original]
    if (!selected) return
    if (project !== docProject) { await openTopPackage({ project, id: selected.id }); return }
    const stale = previous?.package?.id === selected.id && !previous.dirty && (selected.revision !== previous.package.revision || selected.open !== previous.package.open)
    if (previous?.package?.id === selected.id && !stale) { closePop(true); previous.original = false; await sessionActivate(); return } // changed elsewhere and nothing unsaved here: reopen the current version
    if (previous && !await endChangeSession()) return
    const proposal = await api('GET', '/api/projects/' + project + '/proposals/' + selected.id)
    await startChangeSession(proposal, project)
  } catch (e) { toast(e.message) }
}
window.choosePackage = choosePackage
// topbar chip opener - entry {project|project_id, title?, id?, author?, updated_at?}
async function openTopPackage(entry) { // true once the proposal (or, when it is closed, its project) is shown
  const pid = entry?.project ?? entry?.project_id
  if (!pid) return false
  if (entry.id && docProject === pid && window.changeSession?.package?.id === entry.id) return true // this package is already active
  if (window.changeSession && !await endChangeSession()) return // standard save/discard prompts
  let emptyHost = false
  if (docProject !== pid) {
    const row = [...(lastOwn || []), ...(lastShared || [])].find(x => x.project_id === pid)
    if (row) {
      await openDoc(row.id)
      if (docProject !== pid) return // open failed or raced
    } else {
      const proj = (typeof projects !== 'undefined' && projects.find(p => p.id === pid))
        || (typeof refreshProject === 'function' ? await refreshProject(pid) : null)
      if (!proj || typeof openFileOnly !== 'function') { toast(t('projects.openLinkedDoc')); await sidebar(); return }
      if (!await openFileOnly(proj, '')) return
      if (docProject !== pid) return
      emptyHost = true
    }
  }
  try {
    if (!entry.id) { await choosePackage(); return false } // entry without id: fall back to the in-project picker
    const proposal = await api('GET', '/api/projects/' + pid + '/proposals/' + entry.id).catch(e => { if (e.status === 404) return null; throw e })
    if (!packageOpen(proposal)) {
      if (emptyHost && typeof openProjectOnly === 'function') await openProjectOnly(pid)
      return docProject === pid || emptyHost // accepted or discarded meanwhile: the project is enough
    }
    await startChangeSession(proposal, pid)
    if (emptyHost && !window.changeSession && typeof openProjectOnly === 'function') await openProjectOnly(pid)
    return window.changeSession?.package?.id === entry.id
  } catch (e) {
    if (emptyHost && !window.changeSession && typeof openProjectOnly === 'function') await openProjectOnly(pid)
    toast(e.message); return false
  }
}
window.openTopPackage = openTopPackage
async function acceptSessionSelection(fileId = '', changeId = '', cell = null, fieldEdit = null, includeDependencies = false) {
  const s = window.changeSession
  if (!s?.package || s.busy || s.accepting) return
  s.accepting = true
  let acceptTogether = false
  try {
    if (!await saveSessionCorrections() || window.changeSession !== s) return
    s.busy = true; cm.dispatch({ effects: editableComp.reconfigure(editMode(false)) }); paintFileExtras(); paintSuggestionControls()
    const proposal = await api('POST', sessionUrl(s) + '/accept', { revision: s.package.revision, file_id: fileId, change_id: changeId, cell, field_edit: fieldEdit, include_dependencies: includeDependencies })
    if (window.changeSession !== s) return
    if (fileId && proposal.files.some(f => f.id === fileId && f.stale)) toast(t('packages.staleChange'), null, null, 6000, 'error') // the text moved on: nothing was applied
    const activeRename = [...s.files.values()].find(f => f.kind !== 'document' && f.action === 'rename' && sessionKey(f) === sessionKey(sessionCurrent()) && !proposal.files.some(p => p.id === f.id && p.action === 'rename'))
    if (activeRename) {
      activeFile = activeRename.target
      tabDirty = false; tabSig = ''
    }
    const deletedCurrent = [...s.files.values()].some(f => f.kind === 'document' && f.doc_id === docId && f.action === 'delete' && !proposal.files.some(p => sessionKey(p) === sessionKey(f)))
    const deletedActive = [...s.files.values()].some(f => f.kind !== 'document' && sessionKey(f) === sessionKey(sessionCurrent()) && f.action === 'delete' && !proposal.files.some(p => sessionKey(p) === sessionKey(f)))
    const acceptedDocuments = [...s.files.values()].filter(f => f.kind === 'document' && f.action !== 'delete' && !proposal.files.some(p => sessionKey(p) === sessionKey(f)))
    const renamedDocument = [...s.files.values()].find(f => f.kind === 'document' && f.action === 'rename' && f.doc_id === docId && !proposal.files.some(p => p.id === f.id && p.action === 'rename'))
    if (renamedDocument) { docTitle = renamedDocument.target; tabSig = '' }
    const acceptedAddedDocument = [...s.files.values()].find(f => f.kind === 'document' && f.action === 'add' && sessionDocumentTab(f) === activeFile && !proposal.files.some(p => p.id === f.id && p.action === 'add'))
    const createdDoc = acceptedAddedDocument || acceptedDocuments.find(f => f.action === 'add')
    const createdFile = [...s.files.values()].find(f => f.kind === 'file' && f.action === 'add' && f.path === activeFile && !proposal.files.some(p => p.id === f.id && p.action === 'add'))
      || [...s.files.values()].find(f => f.kind === 'file' && f.action === 'add' && !proposal.files.some(p => p.id === f.id && p.action === 'add'))
    if (acceptedAddedDocument) { activeFile = ''; tabDirty = false; tabSig = '' }
    s.package = proposal; s.files = new Map(proposal.files.map(f => [sessionKey(f), sessionRuntime(f)]))
    s.dirty = false
    if (!deletedCurrent) {
      await loadProjectFiles(true)
      if (window.changeSession !== s) return
    }
    if (proposal.files.length) for (const old of acceptedDocuments) {
      const current = await api('GET', '/api/docs/' + old.doc_id)
      if (window.changeSession !== s) return
      s.files.set(sessionKey(old), sessionRuntime({ ...old, action: 'modify', base: current.content, content: current.content, changes: [] }))
    }
    s.commentRanges.clear(); s.dirty = false; s.previewRevision++; s.original = false; filesDirty = true; fileCache.clear(); pvSentSig = ''; closePop(true)
    for (const th of threads) if (th.package_id) { th.a = null; th.b = null }
    invalidateCommentCache()
    if (deletedActive && !deletedCurrent) {
      lastFiles = lastFiles.filter(f => f.path !== activeFile)
      activeFile = ''; tabDirty = false; setT(shadow); tabSig = ''
    }
    if (deletedCurrent) {
      const deletedId = docId
      activeFile = ''; tabDirty = false
      s.busy = false; await endChangeSession(true); closeView()
      const fallback = (x => x && projectEntries(x).documents.find(d => d.id !== deletedId))(projects.find(p => p.id === s.project))
      if (fallback) { await openDoc(fallback.id); if (packageOpen(proposal)) await startChangeSession(proposal, s.project) }
    }
    else if (!packageOpen(proposal)) {
      const accepted = acceptedDocuments.find(f => f.doc_id === docId)
      const main = accepted && shadow === accepted.base ? accepted.content : shadow // WS echo may arrive after the accept response
      s.busy = false
      if (!docId && (createdDoc || createdFile)) {
        await endChangeSession(true, true, main, true)
        if (createdDoc) await openDoc(createdDoc.doc_id)
        else if (createdFile && typeof projects !== 'undefined' && typeof openFileOnly === 'function') {
          const proj = projects.find(x => x.id === s.project)
          if (proj) await openFileOnly(proj, createdFile.path)
        }
      } else {
        await endChangeSession(true, true, main)
      }
    }
    else {
      s.busy = false
      const openAdded = acceptedAddedDocument || (!docId ? createdDoc : null)
      if (openAdded) await openDoc(openAdded.doc_id)
      else if (!docId && !activeFile) {
        const next = sessionFirstFile(s)
        if (next) activeFile = sessionTabOf(next)
      }
      await sessionActivate(true); await sidebar()
    }
  } catch (e) {
    if (fileId && !includeDependencies && e.status === 409 && e.detail?.code === 'proposal_dependencies') {
      acceptTogether = await ask(t('packages.acceptRelated'), { noInput: true, ok: t('packages.acceptRelatedAction') })
    } else toast(e.message)
  }
  finally {
    s.busy = false
    try { if (window.changeSession === s) await sessionActivate(true); paintSuggestionControls() }
    finally { s.accepting = false }
  }
  if (acceptTogether && window.changeSession === s) return acceptSessionSelection(fileId, changeId, cell, fieldEdit, true)
}
async function deleteSelectedPackage() {
  const s = window.changeSession
  if (!s?.package || s.busy || !await ask(t('packages.deleteConfirm'), { noInput: true, danger: true }) || window.changeSession !== s) return
  s.busy = true; paintSuggestionControls()
  try { await api('DELETE', sessionUrl(s)); await endChangeSession(true) } catch (e) { toast(e.message) }
  finally { s.busy = false; paintSuggestionControls() }
}
function sessionChangeRanges(file) {
  const ranges = []
  if (!file.delta) return ranges
  file.delta.iterChanges((from, to, a, b) => ranges.push({ from, to, a, b, old: (file.base || '').slice(from, to), next: (file.content || '').slice(a, b) }))
  return ranges
}
async function acceptSessionRange(file, range) {
  if (file.action !== 'modify') return acceptSessionSelection(file.id)
  const match = file.changes?.find(c => { const start = file.base.indexOf(c.old_string); return start >= 0 && range.from >= start && range.to <= start + c.old_string.length })
  if (match) return acceptSessionSelection(file.id, match.id)
  toast(t('comments.suggestionConflict'))
}
class PackageDeletion extends WidgetType {
  constructor(range, index, commented = false) { super(); this.range = range; this.index = index; this.commented = commented }
  get lineBreaks() { return this.range.old.split('\n').length - 1 }
  eq(other) { return other instanceof PackageDeletion && this.range.old === other.range.old && this.index === other.index && this.commented === other.commented }
  toDOM() {
    const node = el('span', 'cm-hl cm-suggestion suggestionDeleted', this.range.old)
    if (this.commented) node.classList.add('cm-hl-mix')
    node.contentEditable = 'false'; node.dataset.packageChange = this.index
    node.tabIndex = 0; node.setAttribute('role', 'button'); node.setAttribute('aria-label', t('comments.suggestMode'))
    node.onmousedown = e => { e.preventDefault(); e.stopPropagation(); openSessionChange(this.index) }
    node.onclick = e => e.stopPropagation() // mousedown already opened it: the editor's click handler must not reopen
    node.onkeydown = e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); e.stopPropagation(); openSessionChange(this.index) } }
    return node
  }
}
function sessionPaint() {
  const s = window.changeSession, f = s?.files.get(sessionKey(sessionCurrent()))
  if (!s) return
  const marks = !activeFile ? threadHighlights() : []
  // Opening a document briefly installs an empty buffer before its session text.
  // Decorations belong to the session buffer, never to that intermediate state.
  if (!s.original && f && !f.binary && getT() === (f.content || '')) sessionChangeRanges(f).forEach((r, i) => {
    if (r.old) marks.push(Decoration.widget({ widget: new PackageDeletion(r, i, commentCovers(r.a, r.a)), side: -1 }).range(r.a))
    if (r.b > r.a) marks.push(Decoration.mark({ class: 'cm-hl cm-draft-change' + (commentCovers(r.a, r.b) ? ' cm-hl-mix' : ''), attributes: { 'data-package-change': String(i) } }).range(r.a, r.b))
  })
  cm.dispatch({ effects: setHl.of(RangeSet.of(marks, true)) })
  gutter()
  if (!csvGrid.hidden) csvPaintSelection()
}
function sessionCellChanged(r, c) {
  const s = window.changeSession, f = s?.files.get(sessionKey(sessionCurrent()))
  if (!f || s.original || f.binary) return false
  const before = f.csvBefore ||= parseCsv(f.base || '', csvDelimiter)
  return (before[r]?.[c] || '') !== (csvRows[r]?.[c] || '')
}
function sessionFieldIndex(from, to, before = null) {
  const s = window.changeSession, file = s?.files.get(sessionKey(sessionCurrent()))
  if (!file || s.original || getT() !== file.content) return -1
  return sessionChangeRanges(file).findIndex(r =>
    from != null && (r.a === r.b ? r.a >= from && r.a <= to : r.a < to && r.b > from) ||
    before && r.from < before.to && r.to > before.from)
}
function openSessionField(from, to, node, before = null, cell = null, bibField = null) {
  const index = sessionFieldIndex(from, to, before)
  if (index >= 0) openSessionChange(index, [node], cell, bibField)
}
function openSessionChange(index, anchors = null, cell = null, bibField = null) {
  const s = window.changeSession, file = s?.files.get(sessionKey(sessionCurrent())), range = file && sessionChangeRanges(file)[index]
  if (!range || s.original) return
  s.navIndex = index
  const nodes = anchors || [...cm.dom.querySelectorAll('[data-package-change]')].filter(n => n.dataset.packageChange === String(index))
  const label = cell ? csvColumn(cell.column) + (cell.row + 1) : anchors ? anchors[0].querySelector('label')?.textContent || anchors[0].querySelector('span')?.textContent : ''
  openPop(cm.state.doc.lineAt(range.a).number, false, { session: true, index, from: range.a, to: range.b, nodes, cell, label, bibField })
}
function stepSessionChange(dir) { // next/previous change of the open file, wrapping around
  const s = window.changeSession, file = s?.files.get(sessionKey(sessionCurrent()))
  if (!s || s.original || s.busy || !file || file.binary || getT() !== (file.content || '')) return
  const ranges = sessionChangeRanges(file), n = ranges.length
  if (!n) return
  const index = s.navIndex == null || s.navIndex >= n ? (dir > 0 ? 0 : n - 1) : (s.navIndex + dir + n) % n
  closePop(true)
  cm.dispatch({ selection: { anchor: ranges[index].a }, effects: EditorView.scrollIntoView(ranges[index].a, { y: 'center' }) })
  requestAnimationFrame(() => { if (window.changeSession === s) openSessionChange(index) })
}
function openSessionLine(lineNumber, focus = null, nodes = []) {
  const line = cm.state.doc.line(Math.max(1, Math.min(cm.state.doc.lines, lineNumber)))
  openPop(line.number, false, { session: true, line: line.number, focus, from: line.from, to: line.to, nodes })
}
function sessionBibEntryPending(file, entry) {
  if (!file || window.changeSession?.original) return false
  const before = parseBib(file.base || '').find(old => old.key === entry.key)
  return !before || before.type !== entry.type || before.fields.length !== entry.fields.length ||
    entry.fields.some(field => before.fields.find(old => old.name === field.name)?.value !== field.value)
}
function sessionBibField(file, selector) {
  const before = parseBib(file.base || ''), after = parseBib(file.content || '')
  const next = after[selector.entry], old = before.find(e => e.key === next?.key)
  const removed = before.some(e => !after.some(n => n.key === e.key))
  const field = e => !e ? null : selector.name === '$key' ? { from: e.keyFrom, to: e.keyTo, value: e.key } : selector.name === '$type' ? { from: e.typeFrom, to: e.typeTo, value: e.type } : e.fields.find(f => f.name === selector.name)
  return { old, next, before: field(old), after: field(next), ambiguous: !old && removed }
}
function sessionBibPatch(file, selector, accept) {
  const field = sessionBibField(file, selector), text = accept ? file.base || '' : file.content
  if (field.ambiguous) return null
  const target = accept ? field.old : field.next, source = accept ? field.next : field.old
  const previous = accept ? field.before : field.after, value = accept ? field.after : field.before
  const sourceText = accept ? file.content : file.base || ''
  if (!target) {
    if (!source) return null
    const body = value && !selector.name.startsWith('$') ? selector.name + ' = ' + sourceText.slice(value.from, value.to) + ',\n' : ''
    return { from: text.length, to: text.length, insert: '\n@' + source.type + '{' + source.key + ',\n' + body + '}\n' }
  }
  if (selector.name.startsWith('$')) {
    if (!value) return { from: target.from, to: target.to, insert: '' }
    return { from: previous.from, to: previous.to, insert: value.value }
  }
  if (!value) return previous ? { from: previous.statementFrom, to: previous.statementTo, insert: '' } : null
  const raw = sourceText.slice(value.from, value.to)
  if (previous) return { from: previous.from, to: previous.to, insert: raw }
  const following = source.fields.slice(source.fields.indexOf(value) + 1).map(f => target.fields.find(t => t.name === f.name)).find(Boolean)
  const at = following ? following.statementFrom : target.end
  const prefix = text.slice(target.from, at).trimEnd().endsWith(',') ? '' : ','
  return { from: at, to: at, insert: prefix + sourceText.slice(value.statementFrom, value.statementTo) }
}
function sessionRangeOnLine(range, line) {
  return range.a === range.b ? range.a >= line.from && range.a <= line.to : range.a <= line.to && range.b >= line.from
}
function sessionCard(box) {
  const s = window.changeSession, file = s?.files.get(sessionKey(sessionCurrent())), ranges = file ? sessionChangeRanges(file) : []
  const lineNumber = Math.min(cm.state.doc.lines, box.line || cm.state.doc.lineAt(ranges[box.index]?.a ?? 0).number)
  const line = cm.state.doc.line(lineNumber)
  const indexes = box.cell || box.bibField ? [box.index].filter(i => ranges[i]) : ranges.map((_, i) => i).filter(i => sessionRangeOnLine(ranges[i], line))
  const lineThreads = activeFile ? [] : threads.filter(th => {
    if (th.a == null) return false
    const r = threadEditorRange(th)
    return r.from <= line.to && r.to >= line.from
  })
  const talk = index => lineThreads.filter(th => { // proposal threads written on a change belong to its card
    const r = threadEditorRange(th), c = ranges[index]
    const touches = c.a === c.b || r.from === r.to ? r.from <= c.b && r.to >= c.a : r.from < c.b && r.to > c.a
    return th.package_id && !box.cell && !box.bibField && touches
  })
  const attached = new Set(indexes.flatMap(i => talk(i)))
  if (!indexes.length && !lineThreads.length) { closePop(true); return }
  const renderMain = index => {
    const range = ranges[index]
    const card = el('div', 'th'), header = el('div', 'hd')
    const author = agentLabel(s.package?.author_name, s.package?.author) || user || '?'
    const av = el('span', 'av', author.slice(0, 1).toUpperCase()); av.style.background = colOf(s.package?.author || author); av.setAttribute('aria-hidden', 'true')
    paintAvatar(av, s.package?.author || author, colOf(s.package?.author || author))
    const meta = el('span', 'hdMeta')
    const nm = el('b', 'nm', author)
    if (s.package?.author_name) nm.classList.add('agentName')
    meta.append(nm)
    const acts = el('span', 'acts')
    const reviewing = s.package && ['owner', 'editor'].includes(docRole)
    const reject = async () => {
      if (s.busy) return
      closePop(true)
      if (box.cell) {
        const { row, column } = box.cell, before = parseCsv(file.base || '', csvDelimiter)
        csvPut(row, column, before[row]?.[column] || ''); csvSave(); csvWindow = ''; csvRender()
      } else if (box.bibField) {
        const patch = sessionBibPatch(file, box.bibField, false)
        if (patch) cm.dispatch({ changes: patch })
      } else cm.dispatch({ changes: { from: range.a, to: range.b, insert: range.old } })
      if (s.package) await saveSessionCorrections() // the verdict is stored now, not only when the review closes
    }
    if (!reviewing && (!s.package || s.package.author === user)) {
      const remove = icoBtn('ib', ICO_TRASH); remove.classList.add('danger'); remove.title = t('comments.draftDiscard'); remove.setAttribute('aria-label', remove.title)
      remove.onclick = reject
      acts.append(remove)
    }
    header.append(av, meta, acts)
    card.append(header)
    const sugWrap = el('div', 'suggestionCard')
    if (box.cell) {
      const { row, column } = box.cell
      const old = parseCsv(file.base || '', csvDelimiter)[row]?.[column] || '', next = csvRows[row]?.[column] || ''
      const table = el('table', 'proposalCells')
      const tr = el('tr')
      tr.append(el('th', null, csvColumn(column) + (row + 1)))
      if (old) { const before = el('td', 'qt suggestionDeleted', old); if (!next) before.colSpan = 2; tr.append(before) }
      if (next) { const after = el('td', 'tx', next); if (!old) after.colSpan = 2; tr.append(after) }
      table.append(tr)
      sugWrap.append(table)
    } else if (box.bibField) {
      const field = sessionBibField(file, box.bibField), diff = el('div', 'sugDiff')
      if (field.before?.value) diff.append(el('div', 'sugDel', field.before.value))
      if (field.after?.value) diff.append(el('div', 'sugAdd', field.after.value))
      if (diff.children.length) sugWrap.append(diff)
    } else if (range.old || range.next) {
      const diff = el('div', 'sugDiff')
      if (range.old) diff.append(el('div', 'sugDel', visibleChange(range.old)))
      if (range.next) diff.append(el('div', 'sugAdd', visibleChange(range.next)))
      sugWrap.append(diff)
    }
    if (s.package && ['owner', 'editor'].includes(docRole)) {
      const actions = el('div', 'sugActs')
      const accept = el('button', 'sugAccept', t('comments.accept'))
      accept.onclick = async () => {
        if (!await saveSessionCorrections()) return
        const actual = s.files.get(sessionKey(sessionCurrent()))
        if (!actual || window.changeSession !== s) return
        if (actual.action === 'rename' || actual.action === 'add' && !box.cell && !box.bibField) {
          await acceptSessionSelection(actual.id); return
        }
        if (box.cell) { await acceptSessionSelection(actual.id, '', box.cell); return }
        if (box.bibField) {
          const patch = sessionBibPatch(actual, box.bibField, true)
          if (!patch) return
          const state = EditorState.create({ doc: actual.base || '' }), delta = state.changes(patch)
          const edits = suggestionChanges(actual.base || '', delta.apply(state.doc).toString(), delta)
          if (edits.length === 1) await acceptSessionSelection(actual.id, '', null, edits[0])
          return
        }
        await acceptSessionRange(actual, range)
      }
      const rejectButton = el('button', 'sugReject', t('packages.reject'))
      rejectButton.title = t('packages.rejectHint')
      rejectButton.onclick = reject
      actions.append(accept, rejectButton)
      sugWrap.append(actions)
    }
    card.append(sugWrap)
    const replies = talk(index)
    for (const th of replies) { const thread = threadCard(th); thread.classList.add('changeTalk'); card.append(thread) }
    if (!openedTrashed && !activeFile && !replies.length) {
      const row = el('div', 'rr')
      const inp = el('input'); inp.id = 'popPackageComment-' + index; inp.maxLength = 2000; inp.dataset.commentDraft = ''; inp.value = popDrafts.get(inp.id) || ''; inp.placeholder = t('comments.newPh'); inp.setAttribute('aria-label', t('comments.newAria'))
      wireMentions(inp)
      const ok = icoBtn('ib', ICO_SEND); ok.title = t('comments.send'); ok.setAttribute('aria-label', ok.title)
      const doc = docId, epoch = openN, pkgId = commentPackage()
      const post = async () => {
        if (doc !== docId || epoch !== openN || window.changeSession !== s || s.original || !inp.value.trim() || ok.disabled) return
        ok.disabled = true
        const text = inp.value; inp.value = ''
        try {
          const anchor = cm.state.doc.lineAt(Math.min(range.a, cm.state.doc.length)).number
          const quote = (range.next || range.old || '').slice(0, 500)
          const res = await postReviewComment(s, doc, { anchor, text, quote, anchor_quote: range.next.trim() ? range.next.slice(0, 500) : '', package_id: pkgId }, { from: range.a, to: range.b })
          if (doc === docId && epoch === openN && window.changeSession === s) {
            s.commentRanges.set(res.id, { doc, from: range.a, to: range.b })
            await loadComments(true)
          }
        } catch (e) { inp.value = text; toast(e.message) } finally { ok.disabled = false }
      }
      ok.onclick = post; inp.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); e.stopPropagation(); post() } else if (e.key === 'Escape') closePop() }
      row.append(inp, ok); card.append(row)
    }
    return card
  }
  const owner = indexes.find(i => talk(i).some(th => 't:' + th.id === box.focus)) // a thread written on a change opens that change's card
  popThreadId ||= owner !== undefined ? 's:' + owner : box.focus || 's:' + box.index
  paintPopItems([
    ...indexes.map(i => ({ id: 's:' + i, render: () => renderMain(i) })),
    ...lineThreads.filter(th => !attached.has(th)).map(th => ({ id: 't:' + th.id, render: () => threadCard(th) })),
  ])
}
function paintSessionSelection() {
  const s = window.changeSession
  if (!s) return
  const current = sessionKey(sessionCurrent())
  document.querySelectorAll('#own [data-package-key], #shared [data-package-key]').forEach(row => {
    row.classList.toggle('cur', row.closest('.project-group')?.dataset.projectId === s.project && row.dataset.packageKey === current)
  })
}
function paintSessionSidebar() {
  const s = window.changeSession
  document.querySelectorAll('.package-files').forEach(node => node.remove())
  document.querySelectorAll('.package-caption').forEach(node => node.remove())
  document.querySelectorAll('.project-group.has-proposal').forEach(node => node.classList.remove('has-proposal'))
  document.querySelectorAll('.package-accept-action, .package-discard-action').forEach(node => node.remove())
  document.querySelectorAll('.project-group .package-modified, .project-group .package-deleted').forEach(node => node.classList.remove('package-modified', 'package-deleted'))
  if (!s) return
  const canDiscard = !s.package || s.package.author === user || ['owner', 'editor'].includes(docRole)
  const group = el('div', 'package-files')
  const caption = el('span', 'package-caption', s.package?.title || t('packages.draftBadge'))
  caption.title = s.package?.title || t('packages.draft')
  sessionFiles(s).forEach(file => {
    const existing = [...document.querySelectorAll('[data-package-key]')].find(row => row.closest('.project-group')?.dataset.projectId === s.project && row.dataset.packageKey === sessionKey(file))
    if (existing) {
      existing.classList.add('package-modified'); existing.classList.toggle('package-deleted', file.action === 'delete')
      if (file.action === 'rename') {
        const name = file.kind === 'document' ? file.original_title : file.path
        const label = existing.querySelector('.t')
        if (label) label.textContent = name + ' → ' + file.target
        existing.title = name + ' → ' + file.target
      }
      if (canDiscard && (!s.package || ['add', 'delete', 'rename'].includes(file.action))) {
        const discard = projectAction(existing, ICO_TRASH, t('comments.draftDiscard'), () => discardSessionFile(file))
        discard.classList.add('package-discard-action')
      }
      sessionActionButton(existing, file)
      return
    }
    const documentTitle = file.kind === 'document' && (file.target || (x => x && projectEntries(x).documents.find(d => d.id === file.doc_id)?.title)(projects.find(p => p.id === s.project)) || (file.doc_id === docId ? docTitle : ''))
    const name = documentTitle ? documentTitle.replace(/\.typ$/i, '') + '.typ' : file.path
    const row = el('div', 'doc sub package-file'), label = el('span', 't', (file.action === 'add' ? '+ ' : file.action === 'delete' ? '− ' : '') + name)
    row.dataset.packageKey = sessionKey(file)
    if (file.action === 'delete' || file.action === 'rename') label.classList.add('suggestionDeleted')
    row.append(label); row.title = file.action === 'rename' ? file.path + ' → ' + file.target : name
    row.onclick = () => sessionOpenFile(file)
    if (canDiscard) projectAction(row, ICO_TRASH, t('comments.draftDiscard'), () => discardSessionFile(file))
    sessionActionButton(row, file)
    group.append(row)
  })
  // kept drafts belong to the project they were made in (never the top root): attach under that project's group, own or shared
  const home = [...document.querySelectorAll('#own .project-group, #shared .project-group')].find(g => g.dataset.projectId === s.project)
  if (home) {
    const head = home.querySelector('.fhd.project')
    home.classList.add('has-proposal')
    head?.insertBefore(caption, head.children[1] || null) // badge right after the project name, before its actions
    home.insertBefore(group, head?.nextSibling || null) // visible even while the group is collapsed
    paintSessionSelection()
    return
  }
  group.prepend(el('span', 'package-caption origin-gone', t('packages.originGone'))) // project list lagging (e.g. left)/project gone: keep the draft reachable, say where it came from
  $('own').prepend(group)
  paintSessionSelection()
}
let pendingProposals = {}, pendingLoad = 0, pendingTimer = 0 // project id -> open proposals
const pendingText = n => n === 1 ? t('packages.pendingOne') : t('packages.pendingMany', { n })
function paintPendingProposals() {
  document.querySelectorAll('.proposal-count').forEach(node => node.remove())
  document.querySelectorAll('.project-group.proposal-pending').forEach(node => node.classList.remove('proposal-pending'))
  for (const group of document.querySelectorAll('#own .project-group, #shared .project-group')) {
    const pid = group.dataset.projectId
    const n = pendingProposals[pid]
    const head = group.querySelector('.fhd.project')
    if (!n || !head) continue
    group.classList.add('proposal-pending')
    const badge = el('button', 'proposal-count', String(n))
    badge.type = 'button'
    badge.title = t('packages.choose') + ' · ' + pendingText(n)
    badge.setAttribute('aria-label', badge.title)
    badge.onclick = e => { e.stopPropagation(); choosePackage(pid, badge) }
    head.insertBefore(badge, head.children[1] || null)
  }
}
function refreshPendingProposals() { // debounced: sidebar refreshes come in bursts
  clearTimeout(pendingTimer)
  pendingTimer = setTimeout(async () => {
    const my = ++pendingLoad
    try {
      const counts = (await api('GET', '/api/proposals/pending')).projects
      if (my !== pendingLoad) return
      pendingProposals = counts
      if (window.__landingProposals) window.__landingProposals.count = -1
      paintPendingProposals(); paintSuggestionControls()
      if (typeof welcomeOn === 'function' && welcomeOn() && typeof paintWelcome === 'function') paintWelcome()
    } catch (e) {}
  }, 150)
}
function sessionActionButton(row, file) {
  const s = window.changeSession
  if (!s?.package || !['owner', 'editor'].includes(docRole) || !['add', 'delete', 'rename'].includes(file.action)) return
  const button = projectAction(row, ICO_CHECK, t('packages.acceptAction'), () => acceptSessionSelection(file.id, '@action'))
  button.classList.add('package-accept-action')
}
async function discardSessionFile(file) {
  const s = window.changeSession
  if (!s || s.busy || s.original) return
  const current = sessionKey(file) === sessionKey(sessionCurrent())
  if (file.action === 'add') s.files.delete(sessionKey(file))
  else s.files.set(sessionKey(file), sessionRuntime({ ...file, action: 'modify', content: file.base, changes: [], target: undefined }))
  s.dirty = true; s.previewRevision++; sessionStash(); paintSessionSidebar()
  if (file.action === 'add' && current) {
    if (docId) await switchTab('')
    else {
      const next = sessionFirstFile(s)
      if (next) await switchTab(sessionTabOf(next))
      else if (typeof lastFiles !== 'undefined' && lastFiles.length) await switchTab(lastFiles[0].path)
      else { activeFile = ''; await sessionActivate() }
    }
  }
  else await sessionActivate()
  paintTabs()
}
async function sessionOpenFile(file) {
  if (file.kind === 'document' && file.action === 'add') return switchTab(sessionDocumentTab(file))
  if (file.doc_id && file.doc_id !== docId) { await openDoc(file.doc_id); if (docId !== file.doc_id) return }
  await switchTab(file.kind === 'document' ? '' : file.path)
}
function sessionFileName(raw) { // backend-safe path: sanitize each segment, keep folders and the extension
  const parts = String(raw || '').replace(/\\/g, '/').split('/').filter(seg => seg && seg !== '.')
  if (!parts.length || parts.some(seg => seg === '..')) throw Error(t('files.nameBad'))
  const clean = parts.map((seg, i) => {
    let s = uploadName(seg)
    if (!s) throw Error(t('files.nameBad'))
    if (s.length <= 100) return s
    const dot = i === parts.length - 1 ? s.lastIndexOf('.') : -1
    const ext = dot > 0 ? s.slice(dot) : ''
    return ext && ext.length < 100 ? s.slice(0, 100 - ext.length) + ext : s.slice(0, 100)
  }).join('/')
  if (clean.length <= 240) return clean
  const dot = clean.lastIndexOf('.'), ext = dot > clean.lastIndexOf('/') ? clean.slice(dot) : ''
  return ext && ext.length < 240 ? clean.slice(0, 240 - ext.length) + ext : clean.slice(0, 240)
}
async function sessionAddFile(file) {
  const s = window.changeSession
  if (!s || s.original || s.busy || s.package && !s.package.open) return ''
  if (file.size > (TEXT_EXT.test(file.name) ? textCap(file.name) : 10 * 1024 * 1024)) throw Error(t('docs.maxKb'))
  const name = sessionFileName(file.name)
  const identity = { kind: 'file', doc_id: '', path: name }
  if (s.files.has(sessionKey(identity)) || lastFiles.some(f => f.path === name)) throw Error(t('common.nameExists'))
  const binary = !TEXT_EXT.test(name), content = binary ? bytesToBase64(new Uint8Array(await file.arrayBuffer())) : await file.text()
  if (window.changeSession !== s) return ''
  s.files.set(sessionKey(identity), sessionRuntime({ ...identity, action: 'add', base: null, content, binary, changes: [] }))
  s.dirty = true; s.previewRevision++; sessionStash(); tabSig = ''; paintTabs(); paintSessionSidebar(); queueRender(); return name
}
async function sessionReplaceFile(name, file) { // swap an existing file's content inside the package (backend file modify: base + content, changes [])
  const s = window.changeSession
  if (!s || s.original || s.busy || s.package && !s.package.open) return ''
  if (file.size > 10 * 1024 * 1024) throw Error(t('docs.maxKb'))
  const identity = { kind: 'file', doc_id: '', path: name }, key = sessionKey(identity)
  if (!s.files.has(key) && !lastFiles.some(x => x.path === name)) throw Error(t('packages.fileAbsent'))
  const had = s.files.get(key)
  const base = had?.base ?? (await sessionEnsure(identity))?.base
  if (window.changeSession !== s || base == null) return ''
  const binary = had?.binary ?? !TEXT_EXT.test(name)
  const content = binary ? bytesToBase64(new Uint8Array(await file.arrayBuffer())) : await file.text()
  if (window.changeSession !== s) return ''
  const entry = sessionRuntime({ ...identity, id: had?.id, action: 'modify', base, content, binary, changes: [] }) // keep the proposal file id: the PATCH updates the existing entry
  if (!binary) entry.changes = suggestionChanges(entry.base, entry.content, entry.delta).map((c, i) => ({ ...c, id: entry.id + '_' + i }))
  s.files.set(key, entry)
  s.dirty = true; s.previewRevision++; sessionStash(); tabSig = ''; paintTabs(); paintSessionSidebar(); queueRender()
  if (activeFile === name) await sessionActivate()
  return name
}
const reviewTools = el('span', 'fmt package-tools')
const reviewButton = icoBtn('ib', svgI('<path d="M3 3h10v10H3zM5 6h6M5 9h3"/>'))
const originalButton = icoBtn('ib', svgI('<path d="M1 8s2-4 7-4 7 4 7 4-2 4-7 4-7-4-7-4z"/><circle cx="8" cy="8" r="2"/>'))
const acceptFileButton = icoBtn('ib', svgI('<path d="M3 1h7l3 3v10H3zM5 9l2 2 4-4"/>'))
const deletePackageButton = icoBtn('ib', ICO_TRASH)
const packageActions = icoBtn('ib', ICO_MORE)
packageActions.classList.add('sugMore')
const discardFileButton = icoBtn('ib', ICO_TRASH)
const reviewBadge = el('span', 'reviewBadge')
reviewButton.append(reviewBadge)
const prevChangeButton = icoBtn('ib', svgI('<path d="M4 10l4-4 4 4"/>')), nextChangeButton = icoBtn('ib', svgI('<path d="M4 6l4 4 4-4"/>'))
prevChangeButton.id = 'sugPrev'; nextChangeButton.id = 'sugNext'
prevChangeButton.classList.add('sugMore'); nextChangeButton.classList.add('sugMore')
prevChangeButton.onclick = () => stepSessionChange(-1); nextChangeButton.onclick = () => stepSessionChange(1)
reviewTools.append(reviewButton, originalButton)
$('sugBar').insertBefore(prevChangeButton, $('sugSend'))
$('sugBar').insertBefore(nextChangeButton, $('sugSend'))
$('sugBar').insertBefore(packageActions, $('sugSend')) // mode actions live in one place: the bar above the text
packageActions.onclick = async () => {
  const s = window.changeSession
  if (!s || s.busy) return
  const actions = [acceptFileButton, discardFileButton, deletePackageButton].filter(button => !button.hidden && !button.disabled)
  const choice = await pickPop(s.package?.title || t('packages.draft'), actions.map(button => [button.title, '']), packageActions)
  if (choice != null && window.changeSession === s && !s.busy) actions[choice]?.click()
}
$('tools').insertBefore(reviewTools, $('tools').querySelector('.tsp'))
reviewButton.onclick = () => choosePackage()
originalButton.onclick = async () => { const s = window.changeSession; if (s && !s.busy) { closePop(true); s.original = !s.original; await sessionActivate() } }
acceptFileButton.onclick = () => { const f = window.changeSession?.files.get(sessionKey(sessionCurrent())); if (f) acceptSessionSelection(f.id) }
deletePackageButton.onclick = deleteSelectedPackage
discardFileButton.onclick = () => { const file = window.changeSession?.files.get(sessionKey(sessionCurrent())); if (file) discardSessionFile(file) }
const oldSuggestionControls = paintSuggestionControls
paintSuggestionControls = () => {
  oldSuggestionControls()
  const s = window.changeSession, member = docRole === 'owner' || projects.some(p => p.id === docProject && p.role !== 'guest')
  const available = !!docProject && member && !window.suggestionDraft && !openedTrashed && !tplName
  reviewTools.hidden = !available
  const labels = [t('packages.choose'), t('packages.original'), t('packages.acceptFile'), t('packages.delete')]
  ;[reviewButton, originalButton, acceptFileButton, deletePackageButton].forEach((button, i) => { button.title = labels[i]; button.setAttribute('aria-label', labels[i]); button.disabled = !!s?.busy })
  packageActions.setAttribute('aria-label', t('packages.actions')); packageActions.setAttribute('aria-haspopup', 'dialog'); packageActions.disabled = !!s?.busy
  reviewButton.hidden = !!s && !s.package
  const pending = pendingProposals[docProject] || 0
  reviewBadge.textContent = pending ? String(pending) : ''
  reviewBadge.hidden = !pending
  reviewButton.classList.toggle('on', !!s?.package)
  reviewButton.title = s?.package?.title || (pending ? labels[0] + ' · ' + pendingText(pending) : labels[0]); reviewButton.setAttribute('aria-label', reviewButton.title)
  const steps = !!s && !s.original && sessionChangeRanges(s.files.get(sessionKey(sessionCurrent())) || {}).length > 0
  for (const [button, key] of [[prevChangeButton, 'packages.prevChange'], [nextChangeButton, 'packages.nextChange']]) {
    button.hidden = !steps; button.disabled = !!s?.busy
    button.title = t(key); button.setAttribute('aria-label', button.title)
  }
  originalButton.hidden = !s; originalButton.classList.toggle('on', !!s?.original); originalButton.setAttribute('aria-pressed', String(!!s?.original))
  acceptFileButton.hidden = !s?.package || s.package.files?.length === 0 || !['owner', 'editor'].includes(docRole)
  const currentFile = s?.files.get(sessionKey(sessionCurrent()))
  acceptFileButton.disabled = !!s?.busy || !currentFile || !sessionFiles(s).some(f => f.id === currentFile.id)
  deletePackageButton.hidden = !s?.package || s.package.author !== user && docRole !== 'owner'
  discardFileButton.title = t('packages.discardFile'); discardFileButton.setAttribute('aria-label', discardFileButton.title)
  discardFileButton.hidden = !currentFile || !sessionFiles(s).some(f => f.id === currentFile.id) || !!s?.package && s.package.author !== user && !['owner', 'editor'].includes(docRole)
  discardFileButton.disabled = !!s?.busy || !!s?.original
  packageActions.hidden = !s?.package || [acceptFileButton, discardFileButton, deletePackageButton].every(button => button.hidden)
  const bar = $('sugBar')
  if (bar && s) {
    bar.hidden = false
    const label = bar.querySelector('b')
    if (label) { label.hidden = false; label.textContent = s.package ? t('packages.reviewMode') : t('packages.draftMode') }
    const n = sessionFiles(s).reduce((sum, f) => sum + Math.max(1, f.changes?.length || 0), 0) + sessionCommentChanges(s)
    const comments = s.package ? 0 : (s.draftComments || []).filter(c => !c.replaces_id).length
    $('sugCount').textContent = [
      s.package?.title,
      n === 1 ? t('comments.draftCountOne') : n > 1 ? t('comments.draftCountMany', { n }) : '',
      comments === 1 ? t('packages.commentCountOne') : comments > 1 ? t('packages.commentCountMany', { n: comments }) : '',
    ].filter(Boolean).join(' · ')
    const send = $('sugSend'), disc = $('sugDiscard')
    send.disabled = !!s.busy
    if (s.package) {
      send.hidden = !packageOpen(s.package) || !['owner', 'editor'].includes(docRole)
      send.textContent = t(s.package.files.length || s.package.comment_changes ? 'packages.acceptPackage' : 'comments.done')
      send.onclick = () => acceptSessionSelection()
    } else {
      send.hidden = !n && !comments
      send.textContent = t('comments.draftSend')
      send.onclick = () => submitChangeSession()
    }
    disc.textContent = s.package ? t('packages.exit') : t('comments.draftDiscard')
    disc.disabled = !!s.busy
    disc.onclick = async () => {
      if (s.package) return endChangeSession()
      if (!sessionFiles(s).length && !s.draftComments?.length || await ask(t('packages.discardConfirm'), { noInput: true, danger: true })) await endChangeSession(true)
    }
  }
  if (available) {
    $('suggestionToggle').hidden = !!s?.package
    $('suggestionToggle').disabled = sessionStarting || !!s?.busy || !synced
    $('suggestionToggle').setAttribute('aria-busy', String(sessionStarting))
    $('suggestionToggle').classList.toggle('on', !!s); $('suggestionToggle').setAttribute('aria-pressed', String(!!s))
    $('suggestionToggle').onclick = () => s ? endChangeSession() : startChangeSession().catch(e => toast(e.message))
  }
}
const sessionOriginalSwitchTab = switchTab
switchTab = async (name, nosave, preserveView = false) => {
  const s = window.changeSession
  if (!s) return sessionOriginalSwitchTab(name, nosave, preserveView)
  if (s.busy) return false
  if (name?.startsWith('@doc/')) {
    const entry = projectTabEntry(name)
    if (entry.document !== docId) await openDoc(entry.document)
    if (docId !== entry.document || window.changeSession !== s) return false
    name = entry.name
  }
  const identity = sessionIdentity(name)
  if (!s.files.has(sessionKey(identity))) {
    const switched = await sessionOriginalSwitchTab(name, nosave, preserveView)
    if (!switched || window.changeSession !== s) return false
  } else { tabSaveState(activeFile); activeFile = name; tabDirty = false; tabSig = '' }
  await sessionActivate(preserveView); paintTabs(); return true
}
const sessionOriginalOpenDoc = openDoc
let sessionNav = 0 // the latest click wins, not the fastest preflight
openDoc = async id => {
  const s = window.changeSession, my = ++sessionNav
  if (s) {
    if (s.busy) return
    const target = await api('GET', '/api/docs/' + id)
    if (my !== sessionNav || window.changeSession !== s) return
    if (target.project_id !== s.project && (!await endChangeSession() || my !== sessionNav)) return
  }
  await sessionOriginalOpenDoc(id)
  if (window.changeSession) await sessionActivate()
}
const sessionOriginalOpenTpl = openTpl
openTpl = async name => { if (window.changeSession && !await endChangeSession()) return; return sessionOriginalOpenTpl(name) }
const sessionOriginalRefreshHl = refreshHl
refreshHl = () => window.changeSession ? sessionPaint() : sessionOriginalRefreshHl()
const sessionOriginalTabItems = tabItems
tabItems = () => {
  const items = sessionOriginalTabItems(), s = window.changeSession
  if (!s) return items
  for (const f of s.files.values()) {
    const item = f.kind === 'document' ? f.action === 'add' ? sessionDocumentTab(f) : f.doc_id === docId ? '' : '@doc/' + f.doc_id  : f.path
    if (!items.includes(item)) items.push(item)
  }
  return items
}
const sessionOriginalPvFiles = pvFiles
pvFiles = async () => {
  const s = window.changeSession, pf = await sessionOriginalPvFiles()
  if (!pf || !s || s !== window.changeSession) return pf
  for (const f of s.files.values()) if (f.kind === 'file') {
    const bytes = sessionBytes(f, s.original)
    if (!s.original && (f.action === 'delete' || f.action === 'rename')) fileCache.delete(f.path)
    if (bytes && (s.original || f.action !== 'delete')) fileCache.set(!s.original && f.action === 'rename' ? f.target : f.path, { bytes, mtime: 'proposal', version: 'proposal:' + s.previewRevision + ':' + s.original })
  }
  pf.sig += '\u0002package:' + s.previewRevision + ':' + s.original
  return pf
}
const sessionOriginalUpFile = upFile, sessionOriginalUpText = upText
const stageToPackage = async file => { // suggest-mode drafts must never write the live project - offer the package flow instead
  if (!window.suggestionDraft) return false
  if (!await leaveSuggestionDraft()) return true // user keeps the draft: the upload is abandoned
  if (window.suggestionDraft || window.changeSession || !(await startChangeSession())) return true
  try { await sessionAddFile(file) } catch (e) { toast(e.message) }
  return true
}
upFile = async file => {
  if (window.changeSession) return sessionAddFile(file)
  return (await stageToPackage(file)) ? '' : sessionOriginalUpFile(file)
}
upText = async file => {
  if (window.changeSession) return sessionAddFile(file)
  return (await stageToPackage(file)) ? '' : sessionOriginalUpText(file)
}
const sessionOriginalDeleteEntry = deleteProjectEntry, sessionOriginalRenameEntry = renameProjectEntry
async function stageSessionDelete(identity) {
  const s = window.changeSession
  if (!s || !canStageProjectDelete(s.project)) return
  const f = await sessionEnsure(identity)
  if (!f || window.changeSession !== s || !canStageProjectDelete(s.project)) return
  if (f.action === 'add') {
    const current = sessionKey(f) === sessionKey(sessionCurrent())
    s.files.delete(sessionKey(f))
    if (current) { activeFile = ''; tabDirty = false; tabSig = '' }
  }
  else { f.action = 'delete'; f.content = null; f.changes = [] }
  s.dirty = true; s.previewRevision++; sessionStash(); paintSessionSidebar(); await sessionActivate(); paintTabs()
}
async function stageDocumentDelete(document) {
  if (!window.changeSession && window.suggestionDraft) {
    try {
      if (!await leaveSuggestionDraft() || window.suggestionDraft || !await startChangeSession()) return true
    } catch (e) { toast(e.message); return true }
  }
  const s = window.changeSession
  if (!s) return false
  if (!(x => x && projectEntries(x).documents.some(d => d.id === document))(projects.find(p => p.id === s.project)) && ![...s.files.values()].some(f => f.kind === 'document' && f.doc_id === document && f.action === 'add')) { toast(t('packages.sourceBlocked')); return true }
  try { await stageSessionDelete({ kind: 'document', doc_id: document, path: '' }) } catch (e) { toast(e.message) }
  return true
}
const originalDeleteProjectEntry = async (project, name) => {
  const s = window.changeSession
  if (!s || s.project !== project?.id) return sessionOriginalDeleteEntry(project, name)
  await stageSessionDelete({ kind: 'file', doc_id: '', path: name })
}
deleteProjectEntry = async (project, name) => { // suggest-mode deletes stage into a package too - the suggester's trash is never touched (accept archives it in the project owner's trash)
  if (!window.changeSession && window.suggestionDraft) {
    if (!await leaveSuggestionDraft()) return
    if (window.suggestionDraft || !await startChangeSession()) return
    return deleteProjectEntry(project, name) // session is open now: this same override stages the delete
  }
  return originalDeleteProjectEntry(project, name)
}
const sessionOriginalDeleteFile = deleteFile
deleteFile = async name => { // media-manager chip delete must stage - the plain DELETE endpoint is source-blocked in-session and would live-write in suggest mode
  if (window.changeSession || window.suggestionDraft) {
    try { await deleteProjectEntry({ id: docProject }, name) } catch (e) { toast(e.message) }
    return
  }
  return sessionOriginalDeleteFile(name)
}
renameProjectEntry = async (project, name, host) => {
  const s = window.changeSession
  if (!s || s.project !== project?.id) return sessionOriginalRenameEntry(project, name, host)
  if (s.original || s.busy) return
  host = sidebarLiveHost(host, ['file', '', name].join(':'))
  const label = host?.querySelector('.t')
  const target = label ? await sidebarInlineRename(host, label, name, { label: t('docs.renameDoc'), maxLen: 240, stem: true }) : await ask(t('projects.copyName'), { value: name, maxLen: 240, stem: true })
  if (!target?.trim() || target.trim() === name) return
  const f = await sessionEnsure({ kind: 'file', doc_id: '', path: name })
  if (!f || window.changeSession !== s) return
  f.action = 'rename'; f.target = target.trim(); s.dirty = true; s.previewRevision++; sessionStash(); paintSessionSidebar(); queueRender()
}
const sessionOriginalNewResource = newProjectResource
const sessionOriginalNewDocument = newProjectDoc, sessionOriginalRenameDocument = renameProjectDocument
newProjectDoc = async (project, folder = '') => {
  const s = window.changeSession
  if (!s || s.project !== project) return sessionOriginalNewDocument(project, folder)
  if (s.original || s.busy) return
  const choice = await askNewDoc()
  if (!choice?.title?.trim() || window.changeSession !== s) return
  const file = sessionRuntime({ kind: 'document', doc_id: 'd_' + crypto.randomUUID().replaceAll('-', ''), path: '', action: 'add', target: choice.title.trim(), content: galleryContent(choice.tpl) })
  s.files.set(sessionKey(file), file); s.dirty = true; s.previewRevision++; sessionStash()
  await sessionOpenFile(file); paintSessionSidebar(); return file.doc_id
}
renameProjectDocument = async (document, host) => {
  const s = window.changeSession
  if (!s) return sessionOriginalRenameDocument(document, host)
  if (s.original || s.busy) return
  host = sidebarLiveHost(host, ['document', document.id, ''].join(':'))
  const label = host?.querySelector('.t')
  const title = label ? await sidebarInlineRename(host, label, document.title, { label: t('docs.renameDoc'), maxLen: 100 }) : await ask(t('docs.renameDoc'), { value: document.title, maxLen: 100 })
  if (!title?.trim() || title.trim() === document.title || window.changeSession !== s) return
  const file = await sessionEnsure({ kind: 'document', doc_id: document.id, path: '' })
  if (window.changeSession !== s) return
  if (file.action !== 'add') { file.action = 'rename'; file.original_title ||= document.title }
  file.target = title.trim()
  s.dirty = true; s.previewRevision++; sessionStash(); paintSessionSidebar(); paintTabs()
}
const sessionOriginalTabName = tabName
tabName = name => {
  const file = [...(window.changeSession?.files.values() || [])].find(f => f.kind === 'document' && f.action === 'add' && sessionDocumentTab(f) === name)
  return file ? file.target.replace(/\.typ$/i, '') + '.typ' : sessionOriginalTabName(name)
}
newProjectResource = async (project, folder = '', chosenExt = '') => {
  if (!window.changeSession || window.changeSession.project !== project) return sessionOriginalNewResource(project, folder, chosenExt)
  const ext = chosenExt || await chooseFileType(); if (!ext) return
  const name = await ask(t('files.newFileHead'), { value: 'file' + ext, maxLen: 240 }); if (!name?.trim()) return
  const typed = name.trim().endsWith(ext) ? name.trim() : name.trim() + ext, path = folder ? folder + '/' + typed : typed
  const file = new File([fileStart(ext.slice(1))], path, { type: 'text/plain' })
  const added = await sessionAddFile(file); if (added) await switchTab(added)
}
addEventListener('pagehide', () => sessionStash(true))
paintSuggestionControls()

const sessionOriginalPaintOwn = paintOwn
paintOwn = () => { sessionOriginalPaintOwn(); paintSessionSidebar(); paintPendingProposals(); refreshPendingProposals() }
const sessionOriginalPaintShared = paintShared
paintShared = list => { sessionOriginalPaintShared(list); paintSessionSidebar(); paintPendingProposals() } // shared projects rebuild their rows too: keep the draft group attached
const sessionOriginalCloseView = closeView
closeView = () => { if (window.changeSession) { sessionStash(true); window.changeSession = null } sessionOriginalCloseView(); paintSuggestionControls() }
const sessionOriginalSourceMap = sourceToEditor, sessionOriginalEditorMap = editorToSource
sourceToEditor = (pos, end = false) => {
  const s = window.changeSession, f = s?.files.get(sessionKey(sessionCurrent()))
  if (!s || activeFile || !f?.delta) return sessionOriginalSourceMap(pos, end)
  const basePos = diffMap(shadow, f.base || '')(Math.min(pos, shadow.length), end) // stale source pos must not overflow the changeset (add/empty-base files: changeset length 0)
  if (s.original || f.action === 'delete') return basePos
  return f.delta.mapPos(Math.max(0, Math.min(basePos, f.delta.length)), end ? 1 : -1)
}
editorToSource = (pos, end = false) => {
  const s = window.changeSession, f = s?.files.get(sessionKey(sessionCurrent()))
  if (!s || activeFile || !f?.delta) return sessionOriginalEditorMap(pos, end)
  if (s.original || f.action === 'delete') return diffMap(f.base || '', shadow)(pos, end)
  const basePos = f.delta.invertedDesc.mapPos(Math.max(0, Math.min(pos, f.delta.invertedDesc.length)), end ? 1 : -1)
  return diffMap(f.base || '', shadow)(basePos, end)
}
const sessionSourceApi = api
api = async (method, url, body, tries) => {
  if (window.changeSession && method !== 'GET' && /^\/api\/(docs|projects|templates|library)(\/|$)/.test(url)
      && !/\/proposals(?:\/|$)/.test(url) && !/\/comments(?:\/|$)/.test(url) && !/\/suggestions\/[^/]+\/(accept|reject)$/.test(url) && !/\/(render|export)(?:\/|$)/.test(url)) {
    throw Error(t('packages.sourceBlocked'))
  }
  return sessionSourceApi(method, url, body, tries)
}
const sessionUploadProject = uploadProjectFiles
uploadProjectFiles = async (project, files, folder = '') => {
  if (!window.changeSession) return sessionUploadProject(project, files, folder)
  if (window.changeSession.project !== project.id) throw Error(t('packages.sourceBlocked'))
  for (const file of files) {
    const at = folder ? new File([file], folder + '/' + file.name, { type: file.type }) : file
    await sessionAddFile(at)
  }
}
const sessionImportUpload = importUpload
importUpload = async file => {
  if (!window.changeSession) return sessionImportUpload(file)
  try { await sessionAddFile(file) } catch (e) { toast(e.message) }
}
const sessionPullLibrary = pullLibrary
pullLibrary = async (source, target, targetFolder = '') => {
  const s = window.changeSession
  if (!s) return sessionPullLibrary(source, target, targetFolder)
  if (source.source_scope !== 'personal' || target.scope !== 'project' || target.project_id !== s.project) throw Error(t('packages.sourceBlocked'))
  const available = (await api('GET', '/api/templates')).templates
  const root = available.find(f => f.name === source.source)
  if (!root) throw Error(t('files.tplGone'))
  // Personal modules keep their collection folder; a drop or the folder's + menu wins over it.
  const folder = targetFolder || root.folder || ''
  const dest = item => folder ? folder + '/' + item.name.split('/').pop() : item.name
  const pending = [root], seen = new Set()
  let added = ''
  while (pending.length && window.changeSession === s) {
    const item = pending.shift()
    const name = dest(item)
    if (seen.has(name)) continue
    seen.add(name)
    if (!s.files.has(sessionKey({ kind: 'file', path: name })) && !lastFiles.some(f => f.path === name)) {
      const stored = await sessionAddFile(new File([item.content], name))
      if (item === root) added = stored
    }
    for (const match of item.content.matchAll(/"([^"\n]+)"/g)) {
      const dependency = available.find(f => f.name === match[1])
      if (dependency) pending.push(dependency)
    }
  }
  return added || root.name
}

const sessionOriginalLinePop = openLinePop
openLinePop = line => {
  const s = window.changeSession, f = s?.files.get(sessionKey(sessionCurrent()))
  if (!s || s.original || !f) return sessionOriginalLinePop(line)
  openSessionLine(line)
}
