// --- Login / Buttons ---
function paintMe() { // own blob in user box (image not color, missing = color)
  const dot = $('meDot')
  paintAvatar(dot, user || '?', colOf(user || '?'))
  dot.title = t('login.meSelf', { name: user || '?' }) // aria-hidden: name lives in #who
  const who = $('who')
  who.innerHTML = ''
  who.appendChild(document.createTextNode(user || ''))
  const sub = document.createElement('small')
  sub.textContent = t('login.settingsLink')
  who.appendChild(sub)
}
let avatarV = 0 // own avatar version: bumped on upload or reset
const AV_TTL = 5 * 60 * 1000 // other people's avatars are probed again after this, so a new image shows without a reload
const avVer = n => n === user ? `s${avatarV}` : `t${Math.floor(Date.now() / AV_TTL)}`
const avUrl = n => `/api/avatar/${encodeURIComponent(n)}?v=${avVer(n)}`
const avProbes = new Map() // name|version -> Promise<bool>: does this person have an image? one request each, not one per render
function avProbe(n) {
  const key = `${n}|${avVer(n)}`
  if (avProbes.has(key)) return avProbes.get(key)
  if (avProbes.size > 500) avProbes.clear()
  if (globalThis.navigator?.onLine === false) return Promise.resolve(false) // offline: spare the request, a later render retries
  avProbes.set(key, new Promise(res => {
    const done = (img, sure) => { if (!sure) avProbes.delete(key); res(img) } // unsure (network down, 5xx): entry dropped, a later render retries
    fetch(avUrl(n)).then(r => done(r.ok, r.ok || r.status === 404)).catch(() => done(false, false)) // 200/404 are final; anything else may recover without a reload
  }))
  return avProbes.get(key)
}
function paintAvatar(node, n, c) { // initials on the color blob; once the image is known to exist it replaces them (no letters over a photo)
  const key = `${n}|${avVer(n)}`
  node.dataset.av = key
  node.style.background = c
  node.textContent = (n || '?').slice(0, 2).toUpperCase()
  if (n === user && !avatarV) return // own account without an image: nothing to fetch
  avProbe(n).then(ok => {
    if (!ok || node.dataset.av !== key) return
    node.style.background = `${c} url("${avUrl(n)}") center/cover`
    node.textContent = ''
  })
}
let regMode = false
const joinToken = () => new URLSearchParams(location.search).get('join') || '' // an invite link also admits its holder on an invite-only server
$('showPw').onclick = () => {
  const on = $('p').type === 'password'
  $('p').type = on ? 'text' : 'password'
  $('showPw').classList.toggle('on', on)
  $('showPw').setAttribute('aria-pressed', String(on))
  const label = t(on ? 'shell.hidePw' : 'shell.showPw')
  $('showPw').setAttribute('aria-label', label)
  $('showPw').title = label
}
let linkSignup = false
function paintRegFields() { // the join link itself admits the new account when the server says so (auth config)
  const code = regMode && !(joinToken() && linkSignup)
  $('inv').style.display = code ? '' : 'none'
  $('regHint').style.display = code ? '' : 'none'
}
$('mode').onclick = e => {
  e.preventDefault(); regMode = !regMode
  $('go').textContent = regMode ? t('login.signUp') : t('login.signIn')
  $('mode').innerHTML = regMode ? t('login.haveAccount') : t('login.noAccount')
  paintRegFields()
  $('err').textContent = ''
}
async function login(u, p) {
  const go = $('go'), mode = $('mode')
  go.disabled = true; mode.disabled = true; go.textContent = regMode ? t('login.signingUp') : t('login.signingIn')
  try {
    const body = regMode ? { username: u, password: p, invite: $('inv').value.trim() || joinToken() || undefined } : { username: u, password: p }
    const d = await api('POST', regMode ? '/api/register' : '/api/login', body)
    user = d.user // session via cookie only (HttpOnly)
    $('p').value = ''; $('inv').value = ''
    try { const who = user, me = await api('GET', '/api/me'); avatarV = me.hasAvatar ? 1 : 0; hasPassword = me.has_password !== false; loadSpell(me.spell_language, who); loadAccountLang(me.ui_language, who) } catch (e) {} // avatar must show without reload
    $('login').style.display = 'none'; $('app').classList.add('on')
    cm.measure() // built hidden (login): remeasure sync now, else cursor/clicks off
    paintMe()
    const hadJoin = !!new URLSearchParams(location.search).get('join')
    try { await sidebar(); } catch (e) {}
    loadInbox().catch(() => {}) // bell + unread count do not wait for the SSE stream
    loadServerFonts()
    watchSidebar()
    await loadTpl(); const joined = await checkJoin()
    if (openN === 0 && !docId && !tplName && !hadJoin && !joined) {
      const pick = (lastOwn.find(x => x.title === 'Tutorial') || lastOwn[0] || lastShared[0])
      if (pick) openDoc(pick.id)
    }
  } finally { go.disabled = false; mode.disabled = false; go.textContent = regMode ? t('login.signUp') : t('login.signIn') }
}
$('login').onsubmit = e => { e.preventDefault(); login($('u').value, $('p').value).catch(err => $('err').textContent = err.message) }
$('out').onclick = () => api('POST', '/api/logout').then(() => { // a failed logout keeps the session: say so, never reload into it as if signed out
  try { clearTimeout(sideESTimer); sideES?.close(); sideES = null } catch (e) {}
  try { sessionStorage.setItem('typst_logged_out', '1') } catch (e) {}
  try { // an explicit logout drops #token (or the legacy ?token) from this tab; a bookmark still has it
    const q = new URLSearchParams(location.search), h = new URLSearchParams((location.hash || '').replace(/^#/, ''))
    const hadQ = q.has('token'), hadH = h.has('token')
    if (hadQ) q.delete('token')
    if (hadH) h.delete('token')
    if (hadQ || hadH) {
      const rest = q.toString(), hash = h.toString()
      history.replaceState(null, '', location.pathname + (rest ? '?' + rest : '') + (hash ? '#' + hash : ''))
    }
  } catch (e) {}
  location.reload()
}).catch(e => toast(e.message))
let renBusy = false // double-click: no second dialog/POST while one rename flies
$('renBtn').onclick = async () => { // pencil behind title (owner only, template too) -> renames inline in sidebar
  if (renBusy) return; renBusy = true
  try {
  if (document.body.classList.contains('noside')) $('navToggle')?.click()
  if (tplName) { await renamePersonalResource(tplName); return }
  if (!docId || docRole !== 'owner') return
  const cur = (typeof docTitle !== 'undefined' && docTitle) || $('title').textContent
  const row = document.querySelector(`aside [data-doc-id="${CSS.escape(docId)}"]`)
  row?.scrollIntoView({ block: 'nearest' })
  await renameProjectDocument({ id: docId, title: cur }, row)
  } finally { renBusy = false }
}
function askNewDoc(uploadTitle, headTitle) { // one dialog: title + folder radio + gallery grid (not 3 cascades)
  return new Promise(res => {
    if (askRes) askRes(null)
    const prev = document.activeElement
    const ov = $('modal'); ov.style.display = 'flex'; modalInert(true)
    const head = headTitle || t('docs.newDocTitle')
    $('mHead').textContent = head
    const inp = $('mInp'); inp.style.display = ''; inp.value = uploadTitle || head; inp.placeholder = t('docs.titlePh'); inp.setAttribute('aria-label', t('docs.titlePh'))
    const row = document.querySelector('#mCard .mRow'); row.style.display = ''
    const yes = $('mYes'); yes.disabled = false; yes.textContent = t('common.create'); yes.style.background = ''; yes.style.color = ''
    const box = document.createElement('div'); box.id = 'mExtra'
    box.appendChild(el('label', null, t('gallery.galLabel')))
    let selT = 0
    const grp = el('div'); grp.id = 'galGrid'; grp.setAttribute('role', 'radiogroup'); grp.setAttribute('aria-label', t('gallery.galLabel'))
    GALLERY.forEach((g, i) => grp.appendChild(galleryCard(g, !i, () => { selT = i; grp.querySelectorAll('.pk').forEach(x => { x.classList.remove('on'); x.setAttribute('aria-pressed', 'false') }); grp.children[i].classList.add('on'); grp.children[i].setAttribute('aria-pressed', 'true') })))
    if (!uploadTitle) box.appendChild(grp); else box.lastChild.remove()
    $('mCard').insertBefore(box, row)
    const done = v => { ov.style.display = 'none'; modalInert(false); box.remove(); askRes = null; prev?.focus?.(); res(v) }
    askRes = () => done(null)
    $('mNo').onclick = () => done(null)
    yes.onclick = () => { done({ title: inp.value, tpl: selT }) }
    inp.onkeydown = e => { if (e.key === 'Enter') yes.onclick() }
    setTimeout(() => { if (ov.style.display !== 'none') { inp.focus(); inp.select() } }, 30)
  })
}
function askNewTpl(uploadName, headTitle) { // one dialog: name + folder radio (like askNewDoc, not 3 cascades)
  return new Promise(res => {
    if (askRes) askRes(null)
    const prev = document.activeElement
    const ov = $('modal'); ov.style.display = 'flex'; modalInert(true)
    $('mHead').textContent = headTitle || (uploadName ? t('files.upload') : t('templates.newTitle'))
    const inp = $('mInp'); inp.style.display = ''; inp.value = uploadName || ''; inp.placeholder = t('templates.namePh'); inp.setAttribute('aria-label', t('templates.nameAria'))
    const row = document.querySelector('#mCard .mRow'); row.style.display = ''
    const yes = $('mYes'); yes.disabled = false; yes.textContent = t('common.create'); yes.style.background = ''; yes.style.color = ''
    const box = document.createElement('div'); box.id = 'mExtra'
    $('mCard').insertBefore(box, row)
    const done = v => { ov.style.display = 'none'; modalInert(false); box.remove(); askRes = null; prev?.focus?.(); res(v) }
    askRes = () => done(null)
    $('mNo').onclick = () => done(null)
    yes.onclick = () => { done({ name: inp.value, folder: '' }) }
    inp.onkeydown = e => { if (e.key === 'Enter') yes.onclick() }
    inp.focus()
    if (inp.value) inp.setSelectionRange(nameStemStart(inp.value), nameStemEnd(inp.value)) // suggested name selected, extension stays out
  })
}
function openNewMenu(anchor) {
  if (!window.showMenuAt) { $('docPick').click(); return }
  window.showMenuAt(anchor, [
    { label: t('docs.newProject'), title: t('docs.pickDocSub'), run: newProjectFromMenu },
    { label: t('docs.pickUp'), title: t('docs.pickUpSub'), run: () => $('docPick').click() },
  ], 'left', { matchWidth: true })
}
function openNewResourceMenu(anchor) {
  if (!window.showMenuAt) { newResource('resource'); return }
  window.showMenuAt(anchor, fileTypeMenuItems(ext => newResource('resource', ext).catch(e => toast(e.message))), 'left')
}
async function newProjectFromMenu() {
  const r = await askNewDoc(null, t('docs.newProjectTitle'))
  if (!r) return
  const b = $('new'); b.disabled = true
  try {
    const title = (r.title || '').trim() || t('projects.new')
    // one request: the project, its main document named after it, and the template text
    const made = await api('POST', '/api/projects', { title, main: true, main_title: title, content: galleryContent(r.tpl) || '' })
    const path = made.main_path || 'main.typ'
    shut.delete('project:' + made.id); saveShut()
    sidebar().catch(() => {}) // the open below fetches the project itself: a slow list must not hold it
    if (typeof openProject === 'function') await openProject(made.id, { path }); else await openDoc(made.doc_id)
  } catch (e) { toast(e.message) } finally { b.disabled = false }
}
window.newProjectFromMenu = newProjectFromMenu // menubar proxy (classic ui-layer): File > New project opens the centered dialog
$('new').onclick = e => { e.stopPropagation(); openNewMenu($('new')) }
let upBusy = false // double-click: no second doc
$('upDoc').onclick = () => $('docPick').click()
async function zipDocuments(f, project = '') { // every .typ of the ZIP with a checkbox: ticked ones become documents, the rest project files (null = cancelled)
  const body = new FormData(); body.append('f', f)
  const response = await fetch('/api/zip-preview', { method: 'POST', body })
  if (!response.ok) throw new Error(expMsg(await response.text()))
  const { entries, suggested, included_by: includedBy = {}, others = [], git = {} } = await response.json()
  const box = el('div', 'mBody zipDocs')
  box.append(el('p', 'mText', t(entries.length ? 'docs.zipDocsNote' : 'docs.zipNoTyp')))
  const list = el('div', 'zipList')
  const checks = entries.map(path => {
    const label = el('label', 'mCheck'), check = document.createElement('input'), cut = path.lastIndexOf('/') + 1
    check.type = 'checkbox'; check.value = path; check.checked = suggested.includes(path)
    const name = el('span', 'zipName')
    if (cut) name.append(el('span', 'zipDir', path.slice(0, cut)))
    name.append(path.slice(cut))
    label.append(check, name)
    if (includedBy[path]) label.append(el('span', 'zipHint', t('docs.zipIncludedBy', { name: includedBy[path] })))
    list.append(label)
    return check
  })
  if (entries.length) box.append(list)
  if (entries.length && others.length) {
    const names = others.slice(0, 3).join(', ') + (others.length > 3 ? ', …' : '')
    box.append(el('p', 'mNote', t(others.length === 1 ? 'docs.zipOtherOne' : 'docs.zipOtherMany', { n: others.length, names })))
  }
  if (!project && git.remote) box.append(el('p', 'mNote', t('docs.zipGitRemote', { remote: git.remote, branch: git.branch }))) // a new project keeps the ZIP's Git history and remote
  else if (!project && git.history) box.append(el('p', 'mNote', t('docs.zipGitHistory')))
  const head = project ? t('docs.zipInto', { name: f.name, project }) : t('docs.zipNew', { name: f.name.replace(/\.zip$/i, '') })
  if (!await ask(head, { noInput: true, body: box, ok: t('docs.zipImport') })) return null
  return checks.filter(c => c.checked).map(c => c.value)
}
async function importUpload(f) {
  if (!f || upBusy) return
  if (f.size > (TEXT_EXT.test(f.name) ? textCap(f.name) : 10 * 1024 * 1024)) { toast(t(TEXT_EXT.test(f.name) ? 'docs.maxKb' : 'docs.maxBinary')); return }
  upBusy = true
  try {
    if (!TEXT_EXT.test(f.name) && !/\.zip$/i.test(f.name)) { await uploadToProject([f]); return }
    if (/\.zip$/i.test(f.name)) {
      const documents = await zipDocuments(f)
      if (documents == null) return
      const body = new FormData(); body.append('f', f); body.append('name', f.name); body.append('documents', JSON.stringify(documents))
      const response = await fetch('/api/docs/import-zip', { method: 'POST', body })
      if (!response.ok) throw new Error(expMsg(await response.text()))
      const result = await response.json()
      upBusy = false // the import is done: opening and repainting must not swallow the next upload
      shut.delete('project:' + result.project_id); saveShut()
      await sidebar()
      const main = result.main || result.id // the main document, not the first helper file
      if (typeof openProject === 'function') await openProject(result.project_id, result.main_path ? { path: result.main_path } : {})
      else if (main) await openDoc(main)
      if (typeof revealActive === 'function') revealActive()
      return
    }
    const txt = await f.text(), isTyp = /\.typ$/i.test(f.name), doc = docId, epoch = openN
    const targets = []
    if (isTyp) targets.push(['doc', t('docs.pickDoc'), t('docs.pickDocSub')])
    targets.push(['resource', t('files.uploadResource'), t('files.uploadResourceD')])
    if (docProject && !docResReadonly && !openedTrashed) targets.push(['file', t('files.uploadLocal'), t('files.uploadLocalD')])
    const i = await pickPop(t('files.uploadTarget'), targets.map(x => [x[1], x[2]]), $('upDoc'))
    if (i == null || !targets[i]) return
    const target = targets[i][0]
    if (target === 'file') { if (doc === docId && epoch === openN) { const path = await upText(f); if (path) await switchTab(path) } return }
    if (target === 'resource') {
      const r = await askNewTpl(f.name)
      if (!r || !r.name.trim()) return
      await loadTpl()
      if (myTpl.some(x => x.name === r.name.trim())) { toast(t('common.nameExists')); return }
      const result = await api('POST', '/api/templates', { name: r.name.trim(), content: txt, folder: '' })
      await loadTpl(); sidebar(); openTpl(result.name || r.name.trim()); return
    }
    const ttl = f.name.replace(/\.typ$/i, '').slice(0, 100)
    const r = await askNewDoc(ttl)
    if (!r) return
    openDoc((await api('POST', '/api/docs/create', { title: r.title.trim() || ttl, content: txt, folder: '' })).id)
  } catch (e) { toast(e.message) } finally { upBusy = false }
}
$('docPick').onchange = async () => {
  const files = [...$('docPick').files]; $('docPick').value = ''
  if (!files.length || upBusy) return
  if (files.length === 1) { await importUpload(files[0]); return }
  upBusy = true
  try { await uploadToProject(files) } catch (e) { toast(e.message) } finally { upBusy = false }
}
$('del').onclick = () => deleteOpen().catch(e => toast(e.message))
async function deleteOpen() {
  const doc = docId, resource = tplName, epoch = openN
  if (window.changeSession || window.suggestionDraft) {
    if (activeFile) await deleteProjectEntry({ id: docProject }, activeFile)
    else await stageDocumentDelete(doc)
    return
  }
  if (tplName) { // delete open template (reversible in trash)
    let res
    try { res = await api('DELETE', '/api/templates/' + encodeURIComponent(resource)) }
    catch (e) { toast(e.message); return }
    if (resource !== tplName || epoch !== openN) { loadTpl(); return }
    tplName = ''; tplDirty = false; clearTimeout(tplT)
    closeView(); $('viewSeg').style.display = '' // segment back: no doc, but view selectable
    await loadTpl(); sidebar()
    toast(t('docs.moveTrash'), res?.trash_id ? () => api('POST', `/api/trash/${res.trash_id}/restore`, {}).then(() => { loadTpl(); sidebar() }).catch(e => toast(e.message)) : null, t('docs.restore'), 8000)
    return
  }
  if (openedTrashed) {
    if (!await ask(t('docs.delGone'), { noInput: true, ok: t('common.delete'), danger: true })) return
  }
  if (!doc || doc !== docId || epoch !== openN) return
  const wasTrashed = openedTrashed
  api('DELETE', `/api/docs/${doc}`).then(() => {
    if (doc === docId) closeView()
    sidebar()
    if (!wasTrashed) toast(t('docs.moveTrash'), () => api('POST', `/api/docs/${doc}/restore`, {}).then(() => { sidebar(); openDoc(doc) }).catch(e => toast(e.message)), t('docs.restore'), 8000)
  }).catch(e => toast(e.message))
}
setInterval(() => {
  if (!docId) return
  loadComments().catch(e => console.warn('comments poll failed', e))
  if (docProject && navigator.onLine !== false) {
    const doc = docId, before = filesSig
    loadProjectFiles(true).then(ok => { if (ok && doc === docId && before !== filesSig) queueRender() }).catch(() => {})
  }
}, POLL_MS)
const unsafeState = () => { // edits that may not have reached the server yet
  if (window.changeSession?.dirty || window.suggestionDraft?.changed || tplDirty || tabDirty || fileLive?.dirty) return true
  const s = $('save').textContent || ''
  if (!docId && !tplName) return false
  if (openedTrashed || docRole === 'reviewer') return false
  const dirtyMark = [t('docs.offlineRetry'), t('docs.saveError', { msg: '' })]
  if (!dirtyMark.some(m => m && s.startsWith(m))) return false
  return !(prov && prov.wsconnected && synced && !activeFile && !tplName) // live the document text: Yjs already carried it
}
addEventListener('beforeunload', e => { if (unsafeState()) { e.preventDefault(); e.returnValue = '' } }) // offline/failed save: browser asks before closing
addEventListener('pagehide', () => { // stash latest edits, 2s save may still be pending
  const live = !!(prov && prov.wsconnected), unsent = (prov?.ws?.bufferedAmount || 0) > 0 // typed but still in the socket's buffer: dies with the tab
  if (!tplDirty && !tabDirty && !fileLive?.dirty && !unsent && $('save').textContent.startsWith(t('docs.saved'))) return // nothing new to stash; an existing copy is cleared by the recovery offer on open (matching text, restore or expiry), never here
  try { if (docId && ytext && docRole !== 'reviewer' && !openedTrashed && (!live || !synced || unsent)) { const c = ytext.toString(); if (c || unsent) lsSet('typst-pending-' + docId, JSON.stringify({ t: Date.now(), c })) } } catch (e) {} // live-but-unsynced too: WS bytes in flight die with the tab, keepalive below only runs when synced (openDoc offers restore, drops silently if converged)
  try { // file/template tab with unsaved edits: stash a copy (keepalive below may fail, switchTab offers restore)
    if (docId && activeFile && tabDirty && typeof fileStashKey === 'function') lsSet(fileStashKey(docId, activeFile), JSON.stringify({ t: Date.now(), c: getT() }))
    stashFileLive(fileLive)
  } catch (e) {}
  const head = { 'Content-Type': 'application/json' }
  if (tplName && tplDirty) {
    lsSet(resourceStashKey(tplName), JSON.stringify({ t: Date.now(), c: getT() }))
    fetch('/api/templates', { method: 'POST', headers: head,
      body: JSON.stringify({ name: tplName, content: getT(), ...(tplVer ? { version: tplVer } : {}) }), keepalive: true })
  } else if (docId && activeFile && tabDirty && tabCanEdit(activeFile)) {
    fetch(tabReq(activeFile), { method: 'PUT', body: getT(), keepalive: true })
  } // the live document text: Yjs persists it; a forced REST save of this tab's snapshot could overwrite a peer's newer edit
})

function oidcErrMsg(code) {
  if (code === 'access_denied') return t('login.oidcAccessDenied')
  if (code === 'registration_disabled') return t('login.oidcRegDisabled')
  if (code === 'state_invalid') return t('login.oidcStateInvalid')
  if (code === 'rate_limited') return t('login.oidcRateLimited')
  return t('login.oidcFailed')
}
function checkOidcError() {
  const q = new URLSearchParams(location.search)
  if (!q.has('oidc_error')) return false
  const code = q.get('oidc_error') || ''
  q.delete('oidc_error')
  const rest = q.toString()
  history.replaceState(null, '', location.pathname + (rest ? '?' + rest : ''))
  $('err').textContent = oidcErrMsg(code)
  return true
}
function consumeLoggedOut() {
  try {
    const v = sessionStorage.getItem('typst_logged_out') === '1'
    if (v) sessionStorage.removeItem('typst_logged_out')
    return v
  } catch (e) { return false }
}
function loadAuthConfig(hadOidcErr, hadInvite, hadLogout = consumeLoggedOut(), badToken = false) {
  return api('GET', '/api/auth/config').then(cfg => {
    if (!cfg) return
    linkSignup = !!cfg.invite_links; paintRegFields()
    const oidc = cfg.oidc || {}
    const joinTok = new URLSearchParams(location.search).get('join') || ''
    const oidcHref = '/api/oidc/login' + (joinTok ? '?join=' + encodeURIComponent(joinTok) : '')
    if (oidc.enabled) {
      const btn = $('oidcBtn')
      if (btn) {
        btn.textContent = t('login.signInWith', { provider: oidc.provider_name || t('login.ssoDefault') })
        btn.href = oidcHref
      }
      $('oidcBox').style.display = ''
      $('oidcBox').classList.toggle('only', cfg.password_login === false)
      if (oidc.auto_redirect && !hadOidcErr && !hadInvite && !hadLogout && !badToken) {
        location.assign(oidcHref)
        return
      }
    }
    if (cfg.password_login === false) {
      $('pwLoginFields').style.display = 'none'
      $('oidcSep').style.display = 'none'
    } else if (cfg.registration === 'closed') {
      if (regMode) {
        $('mode').click()
        $('inv').value = ''
      }
      $('mode').style.display = 'none'
    }
  }).catch(e => console.warn('auth-config', e))
}
const hadOidcErr = checkOidcError()
const hadInvite = new URLSearchParams(location.search).has('invite')
const readTok = new URLSearchParams(location.search).get('read')
if (readTok) {
  openReadView(readTok)
} else {
  $('joinNote').hidden = !joinToken()
  checkInvite() // ?invite=CODE: registration view + prefilled code (join handled separately by checkJoin)
  let tokenInvalid = false
  function bootSession() { // #token= stays in the URL: exchange it for a cookie, then use the normal session path
    let token = ''
    try {
      const h = new URLSearchParams((location.hash || '').replace(/^#/, ''))
      token = h.get('token') || new URLSearchParams(location.search).get('token') || ''
      const q = new URLSearchParams(location.search)
      if (q.has('token')) { q.delete('token'); const rest = q.toString(); history.replaceState(null, '', location.pathname + (rest ? '?' + rest : '') + location.hash) } // the legacy query form reaches request logs and history: drop it, the cookie carries the session
    } catch (e) {}
    if (!token) return api('GET', '/api/me')
    return api('POST', '/api/login/token', { token })
      .catch(e => {
        if (e.status === 401) tokenInvalid = true
        if (e.status !== 409 || e.detail?.code !== 'other_session') return
        if (confirm(t('login.switchAccount', { current: e.detail.current, user: e.detail.user }))) return api('POST', '/api/login/token', { token, switch: true })
        history.replaceState(null, '', location.pathname + location.search) // keep the current session: drop the link so a reload does not ask again
      })
      .then(() => api('GET', '/api/me'))
  }
  bootSession().then(async d => { // session via cookie only (HttpOnly)
    user = d.user; avatarV = d.hasAvatar ? 1 : 0; hasPassword = d.has_password !== false; loadSpell(d.spell_language); loadAccountLang(d.ui_language, user) // persist avatar across reloads
    $('login').style.display = 'none'; $('app').classList.add('on')
    cm.measure() // see above: built hidden -> remeasure sync
    paintMe()
    const hadJoin = !!new URLSearchParams(location.search).get('join')
    try { await sidebar(); } catch (e) {}
    loadInbox().catch(() => {}) // bell + unread count do not wait for the SSE stream
    loadServerFonts()
    watchSidebar()
    await loadTpl(); const joined = await checkJoin()
    if (!docId && !tplName && !hadJoin && !joined && bootDoc?.user === user && [...lastOwn, ...lastShared].some(x => x.id === bootDoc.id)) openDoc(bootDoc.id, { keepMenu: true })
  }).catch(e => { console.warn('session restore failed', e); loadAuthConfig(hadOidcErr, hadInvite, undefined, tokenInvalid).then(() => { if (tokenInvalid) $('err').textContent = t('login.linkInvalid') }) })
  try { (window.requestIdleCallback || (fn => setTimeout(fn, 1500)))(() => ensureTypst().catch(() => {})) } catch (e) {} // warm compiler when idle: UI paints first
}
window.__booted = true // module alive: login guard in classic script stands down
document.getElementById('booterr')?.remove() // module running: remove boot error box
