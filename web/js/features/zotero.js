// Zotero Web API v3 integration: Settings, project .bib import/sync, and unified Cite Picker.
let zoteroStatus = null, zoteroStatusLoading = null, zoteroLibsCache = null, zoteroStatusUser = ''
const zoteroSyncing = new Set()
let zoteroReloadN = 0

function zoteroResetSettings() {
  zoteroStatus = null
  zoteroLibsCache = null
  zoteroStatusUser = typeof user !== 'undefined' ? user : ''
}
window.zoteroResetSettings = zoteroResetSettings

function loadZoteroStatus(force = false) {
  const curUser = typeof user !== 'undefined' ? user : ''
  if (curUser !== zoteroStatusUser) {
    zoteroStatus = null
    zoteroLibsCache = null
    zoteroStatusUser = curUser
  }
  if (zoteroStatusLoading) return zoteroStatusLoading // a running request answers every caller: never a premature null
  if (!force && zoteroStatus !== null) return Promise.resolve(zoteroStatus)
  zoteroStatusLoading = api('GET', '/api/zotero/status')
    .then(d => { if ((typeof user !== 'undefined' ? user : '') === curUser) zoteroStatus = d; return d })
    .catch(() => { zoteroStatus = { connected: false }; return zoteroStatus })
    .finally(() => {
      zoteroStatusLoading = null
      if ($('setPop')?.style.display !== 'none') renderSettings()
    })
  return zoteroStatusLoading
}

function projectZoteroLink(projectId, path) {
  if (!projectId || !path || typeof projects === 'undefined') return null
  const p = projects.find(x => x.id === projectId)
  return p ? projectEntries(p).files.find(f => f.path === path)?.zotero || null : null
}
window.projectZoteroLink = projectZoteroLink

function zoteroLinkLabel(link) { // personal or group library at a glance, then the collection
  if (!link) return ''
  const lib = link.library_type === 'group' ? t('zotero.groupLibrary', { name: link.library_name }) : link.linked_by === user ? t('zotero.myLibrary') : t('zotero.personalLibrary', { name: link.linked_by })
  return link.collection_name ? `${lib} / ${link.collection_name}` : lib
}
const zoteroError = link => link?.last_error === 'local_changes' ? t('zotero.errLocalChanges') : link?.last_error || ''
function zoteroLinkTitle(link) { // source, last sync and the error of a linked file: sidebar badge and toolbar button
  const parts = [t('zotero.linkedBadge', { source: zoteroLinkLabel(link) })]
  if (link.last_synced_at) parts.push(t('zotero.lastSync', { when: ago(link.last_synced_at) }))
  if (link.last_error) parts.push(zoteroError(link))
  return parts.join(' · ')
}
window.zoteroLinkTitle = zoteroLinkTitle

function zoteroSlug(name) {
  const cleaned = String(name || '').normalize('NFKD').replace(/[^\w.-]+/g, '-').replace(/^-+|-+$/g, '').toLowerCase()
  return cleaned || 'references'
}

function zoteroBuildCollectionTree(collections) {
  const byParent = new Map()
  for (const col of collections || []) {
    const parent = col.parent_key || ''
    if (!byParent.has(parent)) byParent.set(parent, [])
    byParent.get(parent).push(col)
  }
  const out = []
  const seen = new Set()
  const walk = (parent, depth) => {
    const kids = (byParent.get(parent) || []).slice().sort((a, b) => a.name.localeCompare(b.name))
    for (const col of kids) {
      if (seen.has(col.key)) continue
      seen.add(col.key)
      out.push({ ...col, depth })
      walk(col.key, depth + 1)
    }
  }
  walk('', 0)
  for (const col of collections || []) {
    if (!seen.has(col.key)) out.push({ ...col, depth: 0 })
  }
  return out
}

function zoteroSettingsView() {
  const wrap = el('div', 'grp'), head = el('h4', 'setHead', t('zotero.title'))
  head.appendChild(settingHelp('zoteroHelpCard', t('zotero.about'), 'https://www.zotero.org/', t('zotero.homeLink'), t('zotero.aboutText'), t('zotero.unofficial')))
  wrap.appendChild(head)
  const sec = el('div', 'sec')
  wrap.appendChild(sec)

  if (zoteroStatus === null) {
    sec.appendChild(el('div', 'val', t('settings.loading')))
    if (!zoteroStatusLoading) loadZoteroStatus(true)
    return wrap
  }

  if (zoteroStatus.connected) {
    const info = el('div', 'zoteroStatusRow')
    const meta = el('div', 'zoteroStatusMeta')
    const who = zoteroStatus.zotero_username || zoteroStatus.zotero_user_id
    meta.appendChild(el('b', null, t('zotero.connectedAs', { name: who, id: zoteroStatus.zotero_user_id })))
    if (zoteroStatus.connected_at) {
      meta.appendChild(el('span', 'val', t('zotero.connectedAt', { date: shortD(zoteroStatus.connected_at) })))
    }
    const acc = zoteroStatus.access || {}, write = !!acc.user?.write || Object.values(acc.groups || {}).some(g => g?.write)
    meta.appendChild(el('span', 'val', t(write ? 'zotero.accessWrite' : 'zotero.accessRead')))
    if (zoteroStatus.key_error) meta.appendChild(el('span', 'zoteroErr', t('zotero.keyError', { msg: zoteroStatus.key_error })))
    const disc = el('button', 'btnSecondary', t('zotero.disconnect'))
    disc.type = 'button'
    disc.onclick = async e => {
      e.stopPropagation()
      if (disc.disabled) return
      if (!await ask(t('zotero.disconnectConfirm'), { noInput: true, danger: true, ok: t('zotero.disconnect') })) return
      disc.disabled = true
      try {
        await api('DELETE', '/api/zotero/disconnect')
        zoteroStatus = { connected: false }
        zoteroLibsCache = null
        toast(t('zotero.disconnected'))
        renderSettings()
      } catch (err) {
        settingsError(err.message)
      } finally {
        disc.disabled = false
      }
    }
    info.append(meta, disc)
    sec.appendChild(info)
    return wrap
  }

  const form = el('div', 'zoteroKeyForm'), row = el('div', 'setKeyRow')
  const label = el('label', 'zoteroKeyLabel', t('zotero.apiKeyLabel'))
  const link = el('a', 'ibtn zoteroKeyLink')
  link.innerHTML = svgI('<path d="M9.5 2.5h4v4M13.5 2.5l-6 6"/><path d="M12 9.5v3a1 1 0 0 1-1 1H3.5a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1h3"/>')
  link.href = 'https://www.zotero.org/settings/keys/new'
  link.target = '_blank'
  link.rel = 'noopener noreferrer'
  link.title = t('zotero.createKeyLink'); link.setAttribute('aria-label', link.title)
  const field = el('div', 'vsSecret'), tools = el('span', 'vsTools')
  const inp = el('input')
  inp.type = 'password'
  inp.autocomplete = 'off'
  inp.id = label.htmlFor = 'zoteroApiKey'
  inp.placeholder = t('zotero.apiKeyPh')
  inp.dataset.settingField = 'zoteroApiKey'
  const eye = icoBtn('vsEye', ICO_EYE), clear = icoBtn('vsClear', ICO_X); eye.type = clear.type = 'button'
  clear.title = t('zotero.clearKey'); clear.setAttribute('aria-label', clear.title)
  const show = on => { inp.type = on ? 'text' : 'password'; eye.innerHTML = on ? ICO_EYE_OFF : ICO_EYE; eye.title = t(on ? 'zotero.hideKey' : 'zotero.showKey'); eye.setAttribute('aria-label', eye.title); eye.setAttribute('aria-pressed', String(on)) }
  eye.onclick = e => { e.stopPropagation(); show(inp.type === 'password'); inp.focus() } // the swapped icon leaves the DOM: the outside-click check would close the settings
  clear.onclick = e => { e.stopPropagation(); inp.value = ''; show(false); inp.focus() }
  show(false)
  tools.append(eye, clear); field.append(inp, tools)
  const btn = el('button', null, t('zotero.connect'))
  btn.type = 'button'
  const submit = async e => {
    if (e) e.stopPropagation()
    if (btn.disabled) return
    const key = inp.value.trim()
    if (!key) { settingsError(t('zotero.needApiKey')); inp.focus(); return }
    btn.disabled = true
    btn.textContent = t('zotero.connecting')
    try {
      const res = await api('POST', '/api/zotero/connect', { api_key: key })
      inp.value = ''
      zoteroStatus = res
      zoteroLibsCache = null
      toast(t('zotero.connected'))
      renderSettings()
    } catch (err) {
      settingsError(err.message)
      btn.disabled = false
      btn.textContent = t('zotero.connect')
    }
  }
  btn.onclick = submit
  inp.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); submit(e) } }
  label.appendChild(link)
  row.append(field, btn)
  form.append(label, row)
  sec.appendChild(form)
  return wrap
}

function openZoteroModal(title, contentEl, opts = {}) {
  const prev = document.activeElement
  const overlay = el('div', 'zoteroOverlay')
  overlay.setAttribute('role', 'dialog')
  overlay.setAttribute('aria-modal', 'true')
  const card = el('div', 'zoteroCard' + (opts.wide ? ' wide' : ''))
  const top = el('div', 'mTop')
  const heading = el('b', null, title)
  heading.id = 'zoteroModalTitle'
  overlay.setAttribute('aria-labelledby', heading.id)
  const closeBtn = icoBtn('zoteroClose', ICO_X)
  closeBtn.type = 'button'
  closeBtn.title = t('common.close')
  closeBtn.setAttribute('aria-label', t('common.close'))
  top.append(heading, closeBtn)
  card.append(top, contentEl)
  overlay.appendChild(card)
  document.body.appendChild(overlay)
  modalInert(true)
  let closed = false
  const close = () => {
    if (closed) return
    closed = true
    removeEventListener('keydown', onKey, true)
    overlay.remove()
    modalInert(false)
    if (prev && document.contains(prev)) prev.focus?.()
    opts.onClose?.()
  }
  const focusables = () => [...card.querySelectorAll('button,input,select,textarea,a[href],[tabindex]:not([tabindex="-1"])')].filter(x => !x.disabled && x.getClientRects().length)
  const onKey = e => {
    if ($('modal')?.style.display !== 'none') return
    if (e.key === 'Escape') {
      e.preventDefault()
      e.stopPropagation()
      close()
    } else if (e.key === 'Tab') { // focus stays inside the dialog
      const f = focusables(), i = f.indexOf(document.activeElement)
      if (!f.length) return
      if (e.shiftKey && i <= 0) { e.preventDefault(); f[f.length - 1].focus() }
      else if (!e.shiftKey && (i < 0 || i === f.length - 1)) { e.preventDefault(); f[0].focus() }
    }
  }
  addEventListener('keydown', onKey, true)
  closeBtn.onclick = close
  overlay.onclick = e => { if (e.target === overlay) close() }
  setTimeout(() => { if (!closed && !card.contains(document.activeElement)) (focusables().find(x => x !== closeBtn) || closeBtn).focus() }, 0)
  return { overlay, card, close }
}

async function zoteroReloadTab(projectId, path, selectKey = '') { // typing since the write keeps its text: the normal save conflict takes over
  if (docProject !== projectId || activeFile !== path || tabDirty || window.changeSession) return
  const doc = docId, epoch = openN, before = getT(), n = ++zoteroReloadN
  let read
  try { read = await fileRead(path) } catch (e) { return }
  if (n !== zoteroReloadN || docId !== doc || openN !== epoch || activeFile !== path || tabDirty || window.changeSession || getT() !== before) return // newer reload, typing or a switch meanwhile
  tabVersions.set(path, read.version)
  setT(read.text, true)
  $('save').textContent = t('docs.saved')
  gutter(); paintOutline(); paintErr(); queueRender()
  window.refreshBibAfterSync?.(selectKey)
}

async function zoteroNeedsConnect() { // not connected: offer the settings instead of an empty dialog
  const status = await loadZoteroStatus(true)
  if (status?.connected) return false
  if (await ask(t('zotero.notConnectedTitle'), { noInput: true, body: el('p', 'mBody', t('zotero.notConnectedHint')), ok: t('zotero.openSettings') })) {
    window.openSettingsCategory?.('integrations')
  }
  return true
}

async function openZoteroImport(project, folder = '', draft = null) {
  if (!project || await zoteroNeedsConnect()) return
  let libs
  try { libs = zoteroLibsCache = (await api('GET', '/api/zotero/libraries')).libraries || [] } catch (e) { toast(e.message); return }
  if (!libs.length) return
  const body = el('div', 'mBody'), box = el('div'); box.id = 'mExtra'; body.appendChild(box)
  const cell = (key, input) => {
    const c = el('div'), lb = el('label', null, t(key)); lb.htmlFor = input.id = 'zt-' + key.split('.').pop()
    c.append(lb, input); box.appendChild(c); return input
  }
  const libSel = cell('zotero.library', el('select')), colSel = cell('zotero.collection', el('select')), fileInp = cell('zotero.targetFile', el('input'))
  libs.forEach((lib, i) => {
    const opt = el('option', null, lib.type === 'user' ? t('zotero.myLibrary') : lib.name)
    opt.value = String(i)
    libSel.appendChild(opt)
  })
  const defaultPath = (folder ? folder + '/' : '') + 'references.bib'
  fileInp.type = 'text'; fileInp.maxLength = 240; fileInp.placeholder = t('zotero.targetFilePh')
  fileInp.value = draft?.path || defaultPath
  let cols = [], userEditedName = !!draft, colReqSeq = 0, dialogOpen = true
  fileInp.oninput = () => { userEditedName = true }
  const updateSuggestedName = () => {
    if (userEditedName) return
    const col = cols.find(c => c.key === colSel.value)
    fileInp.value = (folder ? folder + '/' : '') + (col ? zoteroSlug(col.name) : 'references') + '.bib'
  }
  const entire = () => { const o = el('option', null, t('zotero.entireLibrary')); o.value = ''; return o }
  const loadCols = async (lib, pick = '') => {
    const seq = ++colReqSeq
    colSel.disabled = $('mYes').disabled = true
    colSel.replaceChildren(el('option', null, t('zotero.loadingCollections')))
    try {
      const r = await api('GET', `/api/zotero/libraries/${encodeURIComponent(lib.type)}/${encodeURIComponent(lib.id)}/collections`)
      if (!dialogOpen || seq !== colReqSeq) return
      cols = zoteroBuildCollectionTree(r.collections || [])
    } catch (e) {
      if (!dialogOpen || seq !== colReqSeq) return
      cols = []
      toast(e.message)
    }
    colSel.replaceChildren(entire())
    for (const c of cols) {
      const opt = el('option', null, '\u00A0\u00A0'.repeat(c.depth) + c.name)
      opt.value = c.key
      colSel.appendChild(opt)
    }
    colSel.value = cols.some(c => c.key === pick) ? pick : ''
    colSel.disabled = $('mYes').disabled = false
    updateSuggestedName()
  }
  libSel.value = String(Math.max(0, libs.findIndex(l => `${l.type}:${l.id}` === draft?.lib)))
  libSel.onchange = () => loadCols(libs[+libSel.value])
  colSel.onchange = updateSuggestedName
  fileInp.onkeydown = e => { if (e.key === 'Enter') { e.preventDefault(); $('mYes').click() } }
  const asked = ask(t('zotero.importTitle'), { noInput: true, body, ok: t('zotero.importBtn') })
  loadCols(libs[+libSel.value], draft?.col || '')
  setTimeout(() => libSel.focus(), 20)
  const confirmed = await asked
  dialogOpen = false
  if (!confirmed) return
  const lib = libs[+libSel.value], col = cols.find(c => c.key === colSel.value)
  let target = fileInp.value.trim().replace(/^\/+/, '') || defaultPath
  if (!target.toLowerCase().endsWith('.bib')) target += '.bib'
  const link = (version = '') => api('POST', `/api/projects/${project.id}/zotero/link`, {
    path: target,
    library_type: lib.type,
    library_id: lib.id,
    library_name: lib.type === 'user' ? t('zotero.myLibrary') : lib.name,
    collection_key: col ? col.key : '',
    collection_name: col ? col.name : '',
    version,
  })
  if (docProject === project.id && activeFile === target && tabDirty && !await flushTab()) return
  toast(t('zotero.importing'))
  let res
  try {
    try { res = await link() } catch (e) {
      if (e.detail?.code !== 'file_exists') throw e
      if (!await ask(t('zotero.overwriteConfirm', { path: target }), { noInput: true, ok: t('zotero.overwrite') })) return
      res = await link(e.detail.version) // the server replaces only this version: a save since then asks again
    }
  } catch (e) {
    toast(e.message)
    openZoteroImport(project, folder, { lib: `${lib.type}:${lib.id}`, col: col ? col.key : '', path: target }) // reopen with what was picked
    return
  }
  shut.delete('project:' + project.id)
  saveShut()
  await sidebarFresh()
  if (docProject === project.id) {
    filesDirty = true
    await loadProjectFiles(true)
    await zoteroReloadTab(project.id, res.path)
    queueRender()
  }
  toast(t('zotero.imported', { n: res.item_count, path: res.path }))
}
window.openZoteroImport = openZoteroImport

async function syncZoteroFile(projectId, path, replace = false) { // replace: Zotero's state wins over edits made here
  const key = projectId + ':' + path
  if (zoteroSyncing.has(key)) return
  zoteroSyncing.add(key)
  window.syncZoteroToolbarState?.()
  try {
    if (docProject === projectId && activeFile === path && tabDirty) {
      if (!await flushTab()) return
    }
    const send = body => api('POST', `/api/projects/${projectId}/zotero/sync`, { path, ...body })
    const confirmed = async (head, version) => await ask(head, { noInput: true, danger: true, ok: t('zotero.overwrite') }) ? send({ force: true, version }) : null
    let res
    if (replace) { // the server only replaces the version the user saw when confirming
      const readVer = () => (docProject === projectId && lastFiles.find(f => f.path === path)?.version) || (x => x && projectEntries(x).files.find(f => f.path === path)?.version)(projects.find(p => p.id === projectId)) || ''
      let version = readVer()
      if (!version) { await sidebarFresh().catch(() => {}); version = readVer() }
      res = await confirmed(t('zotero.forceConfirm', { path }), version)
    } else {
      try {
        res = await send({})
      } catch (e) {
        const code = e.detail?.code
        if (code !== 'local_changes' && code !== 'push_blocked') throw e
        sidebarFresh().catch(() => {}) // the badge shows the paused sync right away
        res = await confirmed(code === 'local_changes' ? t('zotero.localChangesConfirm', { path }) : t('zotero.pushBlocked', { msg: e.message }), e.detail.version)
      }
    }
    if (!res) return
    zoteroSyncing.delete(key)
    await sidebarFresh()
    if (res.unchanged) {
      toast(t('zotero.upToDate'))
      return
    }
    if (docProject === projectId) {
      filesDirty = true
      await loadProjectFiles(true)
      await zoteroReloadTab(projectId, path)
      queueRender()
    }
    toast(t(res.pushed ? 'zotero.syncedPushed' : 'zotero.synced', { n: res.item_count, pushed: res.pushed, path: res.path }))
  } catch (e) {
    zoteroSyncing.delete(key)
    sidebarFresh().catch(() => {})
    toast(e.message, null, null, 5000, 'error')
  } finally {
    zoteroSyncing.delete(key)
    document.querySelectorAll('.zoteroBadge.spinning').forEach(b => { if (b.dataset.zoteroSync === key) b.classList.remove('spinning') })
    window.syncZoteroToolbarState?.()
  }
}
window.syncZoteroFile = syncZoteroFile
window.isZoteroSyncing = (projectId, path) => zoteroSyncing.has(projectId + ':' + path)

async function unlinkZoteroFile(projectId, path) {
  if (!await ask(t('zotero.unlinkConfirm', { path }), { noInput: true, ok: t('zotero.unlinkAction') })) return
  try {
    await api('DELETE', `/api/projects/${projectId}/zotero/link?path=${encodeURIComponent(path)}`)
    await sidebarFresh()
    window.syncZoteroToolbarState?.()
    toast(t('zotero.unlinked'))
  } catch (e) {
    toast(e.message, null, null, 5000, 'error')
  }
}

async function openZoteroSyncSettings(projectId, path) { // how one linked file syncs: only the member whose key it uses may change it
  const link = projectZoteroLink(projectId, path)
  if (!link) return
  const mine = link.linked_by === user, body = el('div', 'mBody'), box = el('div'); box.id = 'mExtra'; body.appendChild(box)
  const status = el('div', 'zoteroSyncStatus')
  status.appendChild(el('span', null, [zoteroLinkLabel(link), link.last_synced_at ? t('zotero.lastSync', { when: ago(link.last_synced_at) }) : t('zotero.neverSynced')].join(' · ')))
  if (link.last_error) {
    const row = el('div', 'zoteroErrRow')
    row.appendChild(el('span', 'zoteroErr', zoteroError(link)))
    const fix = el('button', 'zoteroFix', t('zotero.forceSync')); fix.type = 'button'
    fix.onclick = () => { $('mNo').click(); syncZoteroFile(projectId, path, true) } // closes this dialog, the replace asks on its own
    row.appendChild(fix)
    status.appendChild(row)
  }
  box.appendChild(status)
  const lb = el('label', 'vsSwitch'), auto = el('input', 'settingSwitch'); auto.type = 'checkbox'; auto.setAttribute('role', 'switch'); auto.checked = !!link.auto_sync
  lb.append(el('span', null, t('zotero.autoSync')), auto); box.appendChild(lb)
  const dirWrap = el('div'), dirLb = el('label', null, t('zotero.direction')), dir = el('select'), hint = el('p', 'sub')
  dirLb.htmlFor = dir.id = 'zt-direction'; hint.id = 'zt-direction-hint'; dir.setAttribute('aria-describedby', hint.id)
  for (const v of ['pull', 'both']) { const o = el('option', null, t(v === 'pull' ? 'zotero.directionPull' : 'zotero.directionBoth')); o.value = v; dir.appendChild(o) }
  dir.value = link.direction || 'pull'
  dir.lastChild.disabled = !link.can_push && dir.value !== 'both' // both ways writes with the linker's key: it needs write access
  const paintHint = () => { hint.textContent = t(dir.value === 'both' ? 'zotero.directionBothHint' : 'zotero.directionPullHint') + (link.can_push ? '' : ' ' + t('zotero.directionNoWrite')) }
  dir.onchange = paintHint; paintHint()
  dirWrap.append(dirLb, dir, hint); box.appendChild(dirWrap)
  dir.disabled = !mine
  auto.disabled = !mine
  if (!mine) box.appendChild(el('p', 'sub', t('zotero.settingsOwnerOnly', { name: link.linked_by })))
  const choice = await ask(t('zotero.syncSettingsTitle', { path }), { noInput: true, body, ok: mine ? t('common.save') : t('common.close') })
  const change = { ...(auto.checked !== !!link.auto_sync && { auto_sync: auto.checked }), ...(dir.value !== (link.direction || 'pull') && { direction: dir.value }) }
  if (!choice || !mine || !Object.keys(change).length) return
  try {
    await api('PATCH', `/api/projects/${projectId}/zotero/link`, { path, ...change })
    await sidebarFresh()
    window.syncZoteroToolbarState?.()
    toast(t('zotero.settingsSaved'))
  } catch (e) { toast(e.message, null, null, 5000, 'error') }
}
window.zoteroMenuItems = (projectId, path) => { // the Zotero actions of a linked file besides the sync itself (its own button)
  const link = projectZoteroLink(projectId, path)
  return link ? [
    { label: t('zotero.forceSync'), title: t('zotero.forceSyncHint'), run: () => syncZoteroFile(projectId, path, true) },
    { label: t('zotero.syncSettings'), title: t('zotero.syncSettingsHint'), run: () => openZoteroSyncSettings(projectId, path) },
    { label: t('zotero.unlinkAction'), title: t('zotero.unlinkHint'), run: () => unlinkZoteroFile(projectId, path) },
  ] : []
}

window.zoteroFollowTab = () => { // a background sync rewrote the open, unedited file: show Zotero's text instead of a later save conflict
  if (!docProject || !activeFile || tabDirty || !projectZoteroLink(docProject, activeFile)) return
  const row = lastFiles.find(f => f.path === activeFile), seen = tabVersions.get(activeFile)
  if (row && seen && row.version !== seen) zoteroReloadTab(docProject, activeFile)
}

const zoteroCiteTarget = p => /\.bib$/i.test(p) && !projectZoteroLink(docProject, p) // single cites never go into a Zotero mirror
function defaultCiteBibPath() { // a .bib the document already reads, else any project .bib, else a free new name
  const dir = docFolder ? docFolder + '/' : ''
  const used = docBibPaths().find(p => zoteroCiteTarget(p) && lastFiles.some(f => f.path === p)) || lastFiles.find(f => zoteroCiteTarget(f.path))?.path
  for (let i = 1; !used; i++) { const p = dir + (i === 1 ? 'references.bib' : `references-${i}.bib`); if (!lastFiles.some(f => f.path === p)) return p }
  return used
}

const zoteroNormDoi = d => String(d || '').trim().replace(/^https?:\/\/(?:dx\.)?doi\.org\//i, '').trim().toLowerCase()
const zoteroNorm = x => String(x || '').replace(/[^\p{L}\p{N}]+/gu, '').toLowerCase()
const zoteroSplitTop = (raw, sep) => {
  const out = [], s = String(raw || '').replace(/\s+/g, ' ').trim()
  let depth = 0, cur = ''
  for (let i = 0; i < s.length; i++) {
    const c = s[i]
    if (c === '\\' && i + 1 < s.length) { cur += s.slice(i, i + 2); i++; continue }
    if (c === '{') depth++; else if (c === '}') depth--
    if (depth === 0 && s.slice(i, i + sep.length).toLowerCase() === sep) { out.push(cur.trim()); cur = ''; i += sep.length - 1; continue }
    cur += c
  }
  if (cur.trim()) out.push(cur.trim())
  return out.filter(Boolean)
}
const zoteroOuterBraced = p => {
  if (!p.startsWith('{') || !p.endsWith('}')) return false
  let depth = 0
  for (let i = 0; i < p.length; i++) {
    if (p[i] === '\\') { i++; continue }
    if (p[i] === '{') depth++; else if (p[i] === '}') depth--
    if (depth === 0 && i < p.length - 1) return false
  }
  return depth === 0
}
const zoteroBibCreators = (raw, role = 'author') => zoteroSplitTop(raw, ' and ').map(p => {
  if (zoteroOuterBraced(p)) return [role, 'literal', zoteroNorm(p), '']
  const s = p.replace(/[{}]/g, '').trim(), parts = zoteroSplitTop(s, ',')
  if (parts.length > 1) return [role, 'person', zoteroNorm(parts.slice(0, -1).join(' ')), zoteroNorm(parts.at(-1))]
  const w = s.split(/\s+/).filter(Boolean)
  return [role, 'person', zoteroNorm(w.at(-1) || ''), zoteroNorm(w.slice(0, -1).join(' '))]
}).filter(([, , l, f]) => l || f)
const ZOTERO_ROLES = ['author', 'editor', 'translator']
const zoteroEntryCreators = e => ZOTERO_ROLES.flatMap(r => zoteroBibCreators(bibField(e, r)?.value || '', r))
const zoteroHitCreators = hit => {
  const raw = Array.isArray(hit.creators)
    ? hit.creators.map(c => c.literal ? [c.role || 'author', 'literal', zoteroNorm(c.name), ''] : [c.role || 'author', 'person', zoteroNorm(c.last), zoteroNorm(c.first)]).filter(([, , l, f]) => l || f)
    : zoteroBibCreators(hit.author)
  return ZOTERO_ROLES.flatMap(r => raw.filter(c => c[0] === r))
}
const zoteroSameWork = (entry, hit) => { // prefer DOI when both have one; else require title, exact year and full role+kind+name creators
  const da = zoteroNormDoi(entry.doi), db = zoteroNormDoi(hit.doi)
  if (da && db) return da === db
  const year = x => String(x || '').match(/\d{4}/)?.[0] || ''
  const ta = zoteroNorm(entry.title), tb = zoteroNorm(hit.title), ya = year(entry.year), yb = year(hit.year)
  if (!ta || ta !== tb || !ya || ya !== yb) return false
  const ca = Array.isArray(entry.creators) ? entry.creators : zoteroBibCreators(entry.author)
  const cb = zoteroHitCreators(hit)
  return ca.length > 0 && ca.length === cb.length && ca.every((x, i) => x[0] === cb[i][0] && x[1] === cb[i][1] && x[2] === cb[i][2] && x[3] === cb[i][3])
}

function collectLocalCiteEntries() {
  return lastFiles.flatMap(f => {
    const content = cachedText(f.path)
    if (/\.bib$/i.test(f.path)) {
      return parseBib(content).filter(e => e.key && !e.invalid).map(e => ({
        key: e.key,
        title: bibField(e, 'title')?.value || '',
        author: bibField(e, 'author')?.value || bibField(e, 'editor')?.value || '',
        creators: zoteroEntryCreators(e),
        year: bibField(e, 'year')?.value || bibField(e, 'date')?.value || '',
        doi: bibField(e, 'doi')?.value || '',
        path: f.path,
      }))
    }
    if (/\.ya?ml$/i.test(f.path)) {
      try {
        const entries = CMV.parseYaml(content)
        return Object.entries(entries || {})
          .filter(([, v]) => v && typeof v === 'object' && !Array.isArray(v))
          .map(([key, v]) => ({ key, title: String(v.title || ''), author: Array.isArray(v.author) ? v.author.map(a => typeof a === 'string' ? a : a?.name || '').filter(Boolean).join(', ') : String(v.author || ''), year: String(v.date || ''), path: f.path }))
      } catch (e) {}
    }
    return []
  })
}

async function openCitePicker() {
  if (!docId || !/\.typ$/i.test(tabName(activeFile)) || !cm.state.facet(EditorView.editable)) return
  const snap = { doc: docId, project: docProject, resource: tplName, file: activeFile, folder: docFolder, epoch: openN }
  const snapSession = window.changeSession, snapDraft = window.suggestionDraft
  const isStillCurrent = () => docId === snap.doc && docProject === snap.project && tplName === snap.resource && activeFile === snap.file && openN === snap.epoch &&
    window.changeSession === snapSession && window.suggestionDraft === snapDraft && cm.state.facet(EditorView.editable)

  const localEntries = collectLocalCiteEntries()
  const status = await loadZoteroStatus(false)
  if (!isStillCurrent()) return
  let mode = localEntries.length || window.changeSession || window.suggestionDraft ? 'project' : (status?.connected ? 'zotero' : 'project')

  const body = el('div', 'mBody citePicker')
  const tabs = el('div', 'citeTabs')
  tabs.setAttribute('role', 'tablist')
  const tabProj = el('button', 'citeTab', t('zotero.tabProject'))
  tabProj.type = 'button'; tabProj.setAttribute('role', 'tab')
  const tabZot = el('button', 'citeTab', t('zotero.tabZotero'))
  tabZot.type = 'button'; tabZot.setAttribute('role', 'tab')
  tabZot.disabled = !!(window.changeSession || window.suggestionDraft) // the cite would write the live .bib, past the proposal
  tabs.append(tabProj, tabZot)

  const pane = el('div', 'citePane')
  body.append(tabs, pane)
  let dismissed = false
  const dlg = openZoteroModal(t('zotero.citeTitle'), body, { wide: true, onClose: () => { dismissed = true } })

  const insertKey = async (key, bibPath, done = '') => { // leave unverified documents untouched unless the user opts to insert anyway
    if (!isStillCurrent()) return
    const listed = mainBibliography(bibPath)
    if (!listed) {
      const ok = await ask(t('zotero.addBibliography', { path: refTo(bibPath, docFolder) }), { noInput: true, ok: t('zotero.insertAnyway') })
      if (!ok || !isStillCurrent()) return
    }
    const cite = /^[A-Za-z0-9_:-]+(?:\.[A-Za-z0-9_:-]+)*$/.test(key) ? '@' + key : `#cite(label(${JSON.stringify(key)}))`
    addTpl(cite)
    if (listed && done) toast(done, null, null, 3500)
  }

  const setPicking = on => {
    state.picking = on
    tabProj.disabled = on
    tabZot.disabled = on || !!(window.changeSession || window.suggestionDraft)
  }
  const state = { libVal: 'all:', bibPath: defaultCiteBibPath(), query: '', setPicking }

  const renderProjectPane = () => {
    pane.replaceChildren()
    const inp = el('input', 'citeSearch')
    inp.type = 'search'
    inp.placeholder = t('zotero.searchProjectPh')
    inp.setAttribute('aria-label', inp.placeholder)
    const list = el('div', 'citeList')
    pane.append(inp, list)

    const paint = () => {
      list.replaceChildren()
      const q = inp.value.trim().toLowerCase()
      const filtered = localEntries.filter(e =>
        !q || e.key.toLowerCase().includes(q) || e.title.toLowerCase().includes(q) ||
        e.author.toLowerCase().includes(q) || e.path.toLowerCase().includes(q)
      )
      if (!filtered.length) {
        list.appendChild(el('div', 'citeEmpty', t(localEntries.length ? 'editor.noEntriesFound' : 'zotero.noProjectEntries')))
        return
      }
      for (const item of filtered.slice(0, 80)) {
        const b = el('button', 'citeHit')
        b.type = 'button'
        const top = el('div', 'citeHitTop')
        top.append(el('span', 'citeKey', '@' + item.key), el('span', 'citeFile', item.path))
        b.appendChild(top)
        if (item.title) b.appendChild(el('div', 'citeTitle', item.title))
        const sub = [item.author, item.year].filter(Boolean).join(' · ')
        if (sub) b.appendChild(el('div', 'citeMeta', sub))
        b.onclick = () => { if (state.picking) return; dlg.close(); insertKey(item.key, item.path) }
        list.appendChild(b)
      }
    }
    inp.oninput = paint
    inp.onkeydown = e => {
      if (e.key === 'Enter') {
        const first = list.querySelector('button.citeHit')
        if (first) { e.preventDefault(); first.click() }
      }
    }
    paint()
    setTimeout(() => inp.focus(), 20)
  }

  const renderZoteroPane = () => mountZoteroSearchPane(pane, {
    dlg,
    state,
    showBibSelect: true,
    onPick: async item => {
      if (!isStillCurrent()) { dlg.close(); return }
      // Let the server fetch the live Zotero citekey and check every project .bib/.yaml/.yml file atomically.
      const res = await api('POST', `/api/projects/${snap.project}/zotero/cite`, {
        library_type: item.library_type,
        library_id: item.library_id,
        item_key: item.item_key,
        bib_path: state.bibPath,
      })
      if (dismissed) return // closed while Zotero answered: no citation in the text
      dlg.close()
      if (res.added) {
        filesDirty = true
        await loadProjectFiles(true)
        sidebarFresh().catch(() => {})
      }
      insertKey(res.key, res.bib_path, t(res.added ? 'zotero.citedAdded' : 'zotero.citedExisting', { key: res.key, path: res.bib_path }))
    },
  })

  const switchMode = next => {
    mode = next
    tabProj.classList.toggle('on', mode === 'project')
    tabProj.setAttribute('aria-selected', String(mode === 'project'))
    tabZot.classList.toggle('on', mode === 'zotero')
    tabZot.setAttribute('aria-selected', String(mode === 'zotero'))
    if (mode === 'project') renderProjectPane()
    else renderZoteroPane()
  }
  tabProj.onclick = () => { if (!state.picking) switchMode('project') }
  tabZot.onclick = () => { if (!state.picking) switchMode('zotero') }
  switchMode(mode)
}
window.openCitePicker = openCitePicker

async function mountZoteroSearchPane(pane, { dlg, state, showBibSelect, onPick }) {
  pane.replaceChildren()
  const st = await loadZoteroStatus(false)
  if (!st?.connected) {
    const box = el('div', 'citeDisconnected')
    box.appendChild(el('p', null, t('zotero.notConnectedHint')))
    const go = el('button', 'btn', t('zotero.openSettings'))
    go.type = 'button'
    go.onclick = () => { dlg.close(); window.openSettingsCategory?.('integrations') }
    box.appendChild(go)
    pane.appendChild(box)
    setTimeout(() => go.focus(), 20)
    return
  }

  const controls = el('div', 'citeControls' + (showBibSelect ? '' : ' single'))
  const libSel = el('select')
  libSel.setAttribute('aria-label', t('zotero.library'))
  const allOpt = el('option', null, t('zotero.allLibraries'))
  allOpt.value = 'all:'
  libSel.appendChild(allOpt)
  controls.appendChild(libSel)

  if (showBibSelect) {
    const bibSel = el('select')
    bibSel.setAttribute('aria-label', t('zotero.targetBib'))
    const bibPaths = [...new Set([...lastFiles.map(f => f.path).filter(zoteroCiteTarget), state.bibPath])]
    for (const bp of bibPaths) {
      const opt = el('option', null, bp)
      opt.value = bp
      if (bp === state.bibPath) opt.selected = true
      bibSel.appendChild(opt)
    }
    bibSel.onchange = () => { state.bibPath = bibSel.value }
    controls.appendChild(bibSel)
  }

  const inp = el('input', 'citeSearch')
  inp.type = 'search'
  inp.value = state.query
  inp.placeholder = t('zotero.searchZoteroPh')
  inp.setAttribute('aria-label', inp.placeholder)
  const list = el('div', 'citeList')
  pane.append(controls, inp, list)

  const populateLibs = libs => {
    libSel.replaceChildren()
    const ao = el('option', null, t('zotero.allLibraries'))
    ao.value = 'all:'
    libSel.appendChild(ao)
    for (const lib of libs || []) {
      const opt = el('option', null, lib.type === 'user' ? t('zotero.myLibrary') : lib.name)
      opt.value = `${lib.type}:${lib.id}`
      if (opt.value === state.libVal) opt.selected = true
      libSel.appendChild(opt)
    }
  }
  if (zoteroLibsCache) populateLibs(zoteroLibsCache)
  else {
    api('GET', '/api/zotero/libraries')
      .then(r => { zoteroLibsCache = r.libraries || []; populateLibs(zoteroLibsCache) })
      .catch(() => {})
  }

  let searchTimer = 0
  let searchSeq = 0
  const runSearch = async () => {
    const q = inp.value.trim()
    state.query = q
    clearTimeout(searchTimer)
    if (!q) {
      list.replaceChildren(el('div', 'citeEmpty', t('zotero.typeToSearch')))
      return
    }
    const seq = ++searchSeq
    list.replaceChildren(el('div', 'citeEmpty', t('zotero.searching')))
    const [lt, lid] = (libSel.value || 'all:').split(':')
    const qs = new URLSearchParams({ q, library_type: lt || 'all', library_id: lid || '', limit: '25' })
    try {
      const r = await api('GET', '/api/zotero/search?' + qs.toString())
      if (seq !== searchSeq) return
      const hits = r.items || []
      list.replaceChildren()
      if (!hits.length) {
        list.appendChild(el('div', 'citeEmpty', t('zotero.noZoteroHits')))
        return
      }
      for (const item of hits) {
        const b = el('button', 'citeHit')
        b.type = 'button'
        const top = el('div', 'citeHitTop')
        top.appendChild(el('span', 'citeTitle', item.title))
        if (item.citekey) top.appendChild(el('span', 'citeKey', '@' + item.citekey))
        b.appendChild(top)
        const metaParts = [item.authors, item.year, item.library_name].filter(Boolean)
        if (metaParts.length) b.appendChild(el('div', 'citeMeta', metaParts.join(' · ')))
        b.onclick = async () => {
          if (state.picking || b.disabled) return
          if (state.setPicking) state.setPicking(true); else state.picking = true
          b.disabled = true
          try {
            await onPick(item)
          } catch (err) {
            toast(err.message, null, null, 5000, 'error')
          } finally {
            if (state.setPicking) state.setPicking(false); else state.picking = false
            b.disabled = false
          }
        }
        list.appendChild(b)
      }
    } catch (e) {
      if (seq !== searchSeq) return
      list.replaceChildren(el('div', 'citeEmpty zoteroErr', e.message))
    }
  }

  libSel.onchange = () => { state.libVal = libSel.value; if (inp.value.trim()) runSearch() }
  inp.oninput = () => { // old hits and in-flight answers belong to the previous query: Enter must not pick them
    clearTimeout(searchTimer)
    ++searchSeq
    if (!inp.value.trim()) { state.query = ''; list.replaceChildren(el('div', 'citeEmpty', t('zotero.typeToSearch'))); return }
    list.replaceChildren(el('div', 'citeEmpty', t('zotero.searching')))
    searchTimer = setTimeout(runSearch, 300)
  }
  inp.onkeydown = e => {
    if (e.key === 'Enter') {
      e.preventDefault()
      const first = list.querySelector('button.citeHit')
      if (first) first.click()
      else runSearch()
    }
  }
  if (state.query) runSearch()
  else list.appendChild(el('div', 'citeEmpty', t('zotero.typeToSearch')))
  setTimeout(() => inp.focus(), 20)
}

async function openZoteroBibImport(projectId, bibPath) { // no projectId: the open global module
  if (!bibPath || !cm.state.facet(EditorView.editable)) return
  const snap = { doc: docId, project: projectId, resource: tplName, file: bibPath, epoch: openN }
  const isStillCurrent = () => docId === snap.doc && docProject === snap.project && tplName === snap.resource && (snap.resource || activeFile === snap.file) && openN === snap.epoch
  if (await zoteroNeedsConnect() || !isStillCurrent()) return
  const body = el('div', 'mBody citePicker')
  const pane = el('div', 'citePane')
  body.appendChild(pane)
  let dismissed = false
  const dlg = openZoteroModal(t('zotero.importCitationTitle', { path: bibPath }), body, { wide: true, onClose: () => { dismissed = true } })
  const state = { libVal: 'all:', bibPath, query: '' }
  const ref = item => [item.library_type, item.library_id, item.item_key].map(encodeURIComponent).join('/')
  await mountZoteroSearchPane(pane, {
    dlg,
    state,
    showBibSelect: false,
    onPick: async item => {
      if (!projectId) {
        const res = await api('GET', '/api/zotero/items/' + ref(item))
        if (dismissed) return
        dlg.close()
        if (!isStillCurrent() || !cm.state.facet(EditorView.editable)) return
        const before = getT(), parsedBefore = parseBib(before)
        if (parsedBefore.some(e => e.invalid)) { toast(t('editor.bibInvalid'), null, null, 5000, 'error'); return }
        const matches = parsedBefore.filter(e => e.key === res.key)
        if (matches.length > 1) { toast(t('zotero.keyTaken', { key: res.key, path: bibPath }), null, null, 5000, 'error'); return }
        const existing = matches[0]
        if (existing) {
          if (existing.fields.some(f => !f.simple)) { toast(t('zotero.keyTaken', { key: res.key, path: bibPath }), null, null, 5000, 'error'); return }
          const incoming = parseBib(res.biblatex)[0]
          const sameRaw = incoming && existing.type.toLowerCase() === incoming.type.toLowerCase() &&
            existing.fields.length === incoming.fields.length &&
            existing.fields.every(f => { const o = bibField(incoming, f.name); return o && f.value.replace(/\s+/g, ' ').trim() === o.value.replace(/\s+/g, ' ').trim() })
          const meta = e => ({ title: bibField(e, 'title')?.value || '', creators: zoteroEntryCreators(e), year: bibField(e, 'year')?.value || bibField(e, 'date')?.value || '', doi: bibField(e, 'doi')?.value || '' })
          const incMeta = incoming && meta(incoming)
          if (!sameRaw && (!incMeta || !zoteroSameWork(meta(existing), { ...incMeta, creators: incMeta.creators.map(([role, kind, last, first]) => ({ role, literal: kind === 'literal', name: last, last, first })) }))) {
            toast(t('zotero.keyTaken', { key: res.key, path: bibPath }), null, null, 5000, 'error')
            return
          }
        } else {
          const add = (before.trim() ? (before.endsWith('\n') ? '\n' : '\n\n') : '') + res.biblatex.trim() + '\n'
          if (new TextEncoder().encode(before + add).length > 200000) { toast(t('docs.maxKb')); return } // global modules save at most 200 KB
          bibSelected = parseBib(before).length
          replaceBib(before.length, before.length, add)
        }
        window.refreshBibAfterSync?.(res.key)
        toast(t(existing ? 'zotero.bibEntryExists' : 'zotero.citedAdded', { key: res.key, path: bibPath }))
        return
      }
      if (docProject === snap.project && activeFile === snap.file && tabDirty) {
        if (!await flushTab()) return
      }
      const res = await api('POST', `/api/projects/${snap.project}/zotero/cite`, {
        library_type: item.library_type,
        library_id: item.library_id,
        item_key: item.item_key,
        bib_path: snap.file,
      })
      dlg.close()
      if (res.added) {
        filesDirty = true
        await loadProjectFiles(true)
        if (isStillCurrent()) await zoteroReloadTab(snap.project, snap.file, res.key)
        sidebarFresh().catch(() => {})
        queueRender()
        toast(t('zotero.citedAdded', { key: res.key, path: res.bib_path }))
      } else {
        if (isStillCurrent()) {
          window.refreshBibAfterSync?.(res.key)
        }
        toast(t('zotero.bibEntryExists', { key: res.key, path: res.bib_path }))
      }
    },
  })
}
window.openZoteroBibImport = openZoteroBibImport
