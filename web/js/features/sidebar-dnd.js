// Sidebar transfers reuse the same copy/restore actions as the menus.
const SIDEBAR_DRAG = 'application/x-typst-project-entry'
let sidebarDragData = null, sidebarDropWatch = null
function sidebarDragEnd() { // one reset for internal drags and OS-file drops
  sidebarDragData = null
  document.body.classList.remove('dnd-active')
  document.querySelectorAll('.dragging, .drop-target, .dndGhost').forEach(node => node.classList.remove('dragging', 'drop-target'))
  document.querySelectorAll('.dndGhost').forEach(node => node.remove())
  if (window.__sidebarDeferred) { window.__sidebarDeferred = false; setTimeout(() => sidebar().catch(() => {}), 0) } // catch up after the drag
}
function sidebarWatchDrop() { // OS-file drags: no dragend reaches our rows, drops can land outside every row
  if (sidebarDropWatch || typeof addEventListener !== 'function') return
  const clear = () => { sidebarDropWatch = null; removeEventListener('drop', clear, true); removeEventListener('dragend', clear, true); sidebarDragEnd() }
  sidebarDropWatch = clear
  addEventListener('drop', clear, true); addEventListener('dragend', clear, true)
}
function sidebarCanDrop(data, target) {
  if (!data?.entry) return false
  if (data.items) return target === 'trash'
  if (target === 'trash') return ['document', 'resource', 'file'].includes(data.entry.kind) && !data.trashed // resource = a personal module row
  if (target === 'documents') return !!data.trashed && data.entry.kind === 'document' && !data.trashId
  if (data.trashed) return !!data.trashId && (data.entry.kind !== 'file' || TEXT_EXT.test(data.entry.name))
  return !data.trashed && !data.personal && data.entry.kind === 'file' && TEXT_EXT.test(data.entry.name)
}
function markDropTarget(node) { // exactly one target at a time, no flicker between a row and its label
  document.querySelectorAll('.drop-target').forEach(n => { if (n !== node) n.classList.remove('drop-target') })
  node?.classList.add('drop-target')
}
function entryFolder(entry) { // folder an entry already lives in: dropping there changes nothing
  if (!entry) return ''
  if (entry.kind === 'folder') return entry.name.split('/').slice(0, -1).join('/')
  return entry.kind === 'document' ? entry.folder || '' : entry.name.split('/').slice(0, -1).join('/')
}
document.addEventListener('dragover', e => { // moving off every zone leaves no stale highlight
  if (!e.target.closest?.('.drop-target')) document.querySelectorAll('.drop-target').forEach(n => n.classList.remove('drop-target'))
}, true)
function sidebarDrag(row, data, effect = 'copy') {
  row.draggable = true
  row.ondragstart = e => {
    if (e.target.closest('button,input')) { e.preventDefault(); return }
    const many = sideSelDragData(row, data) // a selected row carries the whole selection
    e.stopPropagation(); sidebarDragData = many || data
    ;(many ? sideSelRows().filter(r => sideSel.has(r.dataset.selKey)) : [row]).forEach(r => r.classList.add('dragging')); document.body.classList.add('dnd-active')
    const ghost = dragGhost(row, many && t('menu.selCount', { n: many.items.length }))
    if (ghost) e.dataTransfer.setDragImage(ghost, 12, 16)
    e.dataTransfer.setData(SIDEBAR_DRAG, JSON.stringify(sidebarDragData)); e.dataTransfer.effectAllowed = effect
  }
  row.ondragend = sidebarDragEnd
}
function dragGhost(row, text) { // small card under the cursor instead of the browser's faded row snapshot
  const label = text || (row.querySelector('.t') || row.querySelector('b'))?.textContent?.trim()
  if (!label) return null
  const g = el('div', 'dndGhost', label)
  document.body.appendChild(g)
  return g
}
function sidebarDropTarget(row, target) {
  row.ondragover = e => {
    const types = e.dataTransfer.types
    if (sidebarDragData && !sidebarCanDrop(sidebarDragData, target)) return
    if (!(types.includes(SIDEBAR_DRAG) || target !== 'trash' && types.includes('Files'))) return
    e.preventDefault(); e.stopPropagation(); markDropTarget(row); sidebarWatchDrop()
    e.dataTransfer.dropEffect = target === 'trash' || sidebarDragData?.trashed ? 'move' : 'copy'
  }
  row.ondragenter = row.ondragover // highlight on entry; a stationary cursor may not produce another dragover
  row.ondrop = async e => {
    if (!e.dataTransfer.types.includes(SIDEBAR_DRAG) && !e.dataTransfer.files.length) return
    e.preventDefault(); e.stopPropagation(); row.classList.remove('drop-target')
    try {
      if (e.dataTransfer.files.length) {
        if (target === 'modules') await uploadModuleFiles([...e.dataTransfer.files])
        else if (target === 'documents') await uploadToProject([...e.dataTransfer.files])
        return
      }
      const data = JSON.parse(e.dataTransfer.getData(SIDEBAR_DRAG))
      if (!sidebarCanDrop(data, target)) return
      if (target === 'trash') await trashSidebarEntry(data)
      else if (target === 'documents' && data.trashed) await restoreSidebarDocument(data)
      else if (target === 'modules' && data.trashed) await restoreSidebarDocument(data, null, true)
      else if (target === 'modules' && !data.trashed && !data.personal) await copyFileToPersonal(data.project, data.entry.name)
    } catch (error) { toast(error.message) }
  }
}
const TRASH_KINDS = new Set(['personal', 'file'])
function trashEntryUrl(entry) { return (TRASH_KINDS.has(entry.kind) ? '/api/trash/' : '/api/docs/') + entry.id }
async function trashSidebarEntry(data) {
  if (data.items) return sideSelTrash(sideSelResolve(data.items))
  const project = projects.find(p => p.id === data.project)
  if (project && !data.personal) return trashEntries(project, [data.entry])
  if (data.entry.kind === 'document') return trashSidebarDocument(data.entry.doc_id)
  if (data.personal) {
    if (!await flushTpl()) return
    await api('DELETE', '/api/templates/' + encodeURIComponent(data.entry.name))
    if (tplName === data.entry.name) { clearTimeout(tplT); tplDirty = false; closeView() }
    await loadTpl(); await sidebar()
  } else {
    if (!await flushTab() || !await flushTpl()) return
    await deleteProjectEntry(project, data.entry.name)
  }
}
async function trashSidebarDocument(document) {
  if (docId === document && window.suggestionDraft && !await leaveSuggestionDraft()) return
  if (!await flushTab() || !await flushTpl()) return
  await api('POST', '/api/docs/' + document + '/trash', {})
  if (docId === document) closeView()
  await sidebar()
}
async function restoreSidebarDocument(data, target = null, modules = false) {
  const document = data.entry.doc_id
  const result = await api('POST', data.trashId ? '/api/trash/' + data.trashId + '/restore' : '/api/docs/' + document + '/restore', {})
  if (data.trashId) {
    await loadTpl(); await sidebar()
    if (target && result.kind === 'personal') return pullLibrary({ source_scope: 'personal', source: result.name }, { scope: 'project', project_id: target.id })
    if (modules && result.kind === 'file') return copyFileToPersonal(result.project_id, result.name)
    if (target && result.project_id && result.project_id !== target.id) {
      const source = projects.find(p => p.id === result.project_id)
      if (source) await transferProjectEntry(source, { kind: result.kind, name: result.name }, true, target, true)
    }
    if (docProject === result.project_id) { filesDirty = true; await loadProjectFiles(true); queueRender() }
    return
  }
  await sidebar()
  if (target) {
    const restored = lastOwn.find(d => d.id === document)
    if (restored && restored.project_id !== target.id) {
      const source = projects.find(p => p.id === restored.project_id)
      if (!source) return
      await transferProjectEntry(source, { kind: 'document', doc_id: document, name: restored.title, folder: restored.folder || '' }, true, target, true)
    }
  }
  if (docId === document && openedTrashed) await openDoc(document)
}
async function uploadModuleFiles(files) {
  try {
    for (const file of files) {
      if (!TEXT_EXT.test(file.name)) { await uploadToProject([file]); continue }
      if (file.size > 200 * 1024) { toast(t('files.maxText')); continue }
      if (/\.typ$/i.test(file.name)) {
        const choice = await pickPop(file.name, [[t('docs.pickDoc'), ''], [t('projects.newResource'), t('projects.newResourceHint')]], $('tplH'))
        if (choice !== 0 && choice !== 1) continue
        if (choice === 0) {
          const result = await api('POST', '/api/docs/create', { title: file.name.replace(/\.typ$/i, '').slice(0, 100), content: await file.text(), folder: '' })
          await openDoc(result.id); continue
        }
      }
      await loadTpl()
      let name = file.name
      while (myTpl.some(r => r.name === name)) {
        name = await ask(t('projects.copyConflict'), { value: name, maxLen: 100 })
        if (!name?.trim()) break
        name = name.trim()
      }
      if (!name?.trim()) continue
      try { await api('POST', '/api/templates', { name, content: await file.text(), folder: '' }) }
      catch (error) { toast(error.message) }
    }
  } finally { await loadTpl(); await sidebar() }
}
