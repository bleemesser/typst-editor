// Uploads into a project folder: a name that exists asks Replace, Keep both or Skip (optionally for all).
function uploadConflictAsk(path, left) { // 'replace' | 'rename' | 'skip', plus whether it holds for the rest
  const body = el('div', 'mBody upConflict')
  body.append(el('p', 'mText', t('files.existsText', { name: path.split('/').pop(), folder: path.includes('/') ? '/' + folderParent(path) : t('menu.projectRoot') })))
  let all = null
  if (left > 0) {
    const label = el('label', 'mCheck upAll')
    all = document.createElement('input'); all.type = 'checkbox'
    label.append(all, el('span', null, t('files.applyAll', { n: left })))
    body.append(label)
  }
  const no = $('mNo'), was = no.textContent
  no.textContent = t('files.skip')
  return ask(t('files.existsHead'), { noInput: true, body, ok: t('files.keepBoth'), alt: t('files.replace') }).then(v => {
    no.textContent = was
    return { choice: v === 'alt' ? 'replace' : v ? 'rename' : 'skip', all: !!all?.checked }
  })
}
function freeName(path, taken) { // name-2.png, name-3.png ...
  const dir = path.includes('/') ? path.slice(0, path.lastIndexOf('/') + 1) : '', base = path.slice(dir.length)
  const dot = base.lastIndexOf('.'), stem = dot > 0 ? base.slice(0, dot) : base, ext = dot > 0 ? base.slice(dot) : ''
  for (let n = 2; ; n++) { const next = `${dir}${stem}-${n}${ext}`; if (!taken.has(next.toLowerCase())) return next }
}
async function putUpload(project, path, file, mode) { // conflict=fail|replace|rename; returns the saved path
  const q = mode === 'replace' ? '?conflict=replace&force=true' : '?conflict=' + mode
  return (await putFile(fileUrl(path, project) + q, file)).path || path
}
async function uploadOne(p, path, file, state, left) {
  try { return await putUpload(p.id, path, file, 'fail') }
  catch (e) { if (e.status !== 409) throw e }
  let decision = state.all
  if (!decision) {
    const answer = await uploadConflictAsk(path, left)
    decision = answer.choice
    if (answer.all) state.all = decision
  }
  if (decision === 'skip') return ''
  if (decision === 'replace') return putUpload(p.id, path, file, 'replace')
  try {
    const saved = await putUpload(p.id, path, file, 'rename')
    if (saved !== path) return saved
  } catch (e) { if (e.status !== 409) throw e }
  const taken = new Set((await api('GET', `/api/projects/${p.id}/files`)).files.map(f => f.path.toLowerCase()))
  return putUpload(p.id, freeName(path, taken), file, 'fail') // older servers know no rename mode
}
async function uploadWithConflicts(p, files, folder = '') { // returns the saved paths
  if (!projectEditable(p)) return []
  const saved = [], state = { all: '' }
  try {
    for (let i = 0; i < files.length; i++) {
      const file = files[i]
      try {
        if (/\.zip$/i.test(file.name)) {
          const documents = await zipDocuments(file, p.title)
          if (documents == null) continue
          const body = new FormData(); body.append('f', file); body.append('folder', folder); body.append('documents', JSON.stringify(documents))
          const response = await fetch(`/api/projects/${p.id}/import-zip`, { method: 'POST', body })
          if (!response.ok) throw new Error(expMsg(await response.text()))
          continue
        }
        if (TEXT_EXT.test(file.name) && file.size > textCap(file.name)) { toast(t('files.maxText')); continue }
        const path = await uploadOne(p, joinFolder(folder, uploadName(file.name)), file, state, files.length - i - 1)
        if (path) saved.push(path)
      } catch (e) { toast(t('files.uploadFail', { msg: e.message })) }
    }
  } finally {
    shut.delete('project:' + p.id); saveShut()
    await refreshAfter(p.id)
    if (docProject === p.id && tabHost()) { filesDirty = true; await loadProjectFiles(true); queueRender() }
  }
  if (saved.length) toast(saved.length === 1 ? t('files.uploadedOne', { name: saved[0] }) : t('files.uploadedMany', { n: saved.length }))
  return saved
}
let activeFilePicker = null // hold the detached input while the OS dialog is open so GC cannot collect it
function pickFiles(multiple = true) { // the browser chooser as a promise ([] when dismissed)
  return new Promise(resolve => {
    const input = document.createElement('input'); input.type = 'file'; input.multiple = multiple
    activeFilePicker = input
    const done = files => { if (activeFilePicker === input) activeFilePicker = null; resolve(files) }
    input.onchange = () => done([...input.files])
    input.addEventListener('cancel', () => done([]))
    input.click()
  })
}
async function uploadNewVersion(p, path) { // same path, new bytes: every reference keeps working
  const [file] = await pickFiles(false)
  if (!file) return
  if (window.changeSession) { if (await sessionReplaceFile(path, file)) queueRender(); return } // a package stages the new bytes
  if (!await flushTab()) return
  const ext = s => (/\.([^.]+)$/.exec(s) || [])[1]?.toLowerCase() || ''
  if (ext(file.name) !== ext(path) && !await ask(t('files.versionType', { name: file.name, path }), { noInput: true, ok: t('files.replace') })) return
  try { await putUpload(p.id, path, file, 'replace') } catch (e) { toast(t('files.uploadFail', { msg: e.message })); return }
  if (docProject === p.id) {
    fileCache.delete(path); filesDirty = true; await loadProjectFiles(true)
    if (activeFile === path) { const k = activeFile; await switchTab('', true); if (docId) await switchTab(k) }
    queueRender()
  }
  await refreshAfter(p.id)
  toast(t('files.versionDone', { name: path }))
}
