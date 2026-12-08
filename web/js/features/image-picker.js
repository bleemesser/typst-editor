// Insert > Image from project: thumbnails, search, upload new; inserts #image("<relative path>") at the cursor.
const PICK_IMAGE = /\.(png|jpe?g|gif|svg|webp)$/i
let lastTypTab = null // {host, key}: the .typ text an image insert goes back to
addEventListener('te:active', () => { if (tabHost() && tabKind(activeFile) === 'typ') lastTypTab = { host: tabHost(), key: activeFile } })
async function typTextForInsert() { // the .typ text in the editor, switching back from an image tab when needed
  if (editorDropOpen()) return true
  if (lastTypTab && lastTypTab.host === tabHost() && lastTypTab.key !== activeFile && await switchTab(lastTypTab.key)) return editorDropOpen()
  return false
}
async function insertImageRef(path) {
  if (!await typTextForInsert()) { toast(t('files.insertNoText')); return false }
  const m = cm.state.selection.main, ins = `#image("${refTo(path)}")`
  cm.dispatch({ changes: { from: m.from, to: m.to, insert: ins }, selection: { anchor: m.from + ins.length } })
  cm.focus()
  editorDropGlow(m.from, m.from + ins.length)
  return true
}
const IMG_TYPES = { jpg: 'image/jpeg', jpeg: 'image/jpeg', svg: 'image/svg+xml', png: 'image/png', gif: 'image/gif', webp: 'image/webp' }
async function thumbUrl(path) { // object URL of the bytes, typed so SVG renders too
  const cached = fileCache.get(path)
  const bytes = cached ? cached.bytes : new Uint8Array(await (await fetch(fileUrl(path))).arrayBuffer())
  return URL.createObjectURL(new Blob([bytes], { type: IMG_TYPES[path.split('.').pop().toLowerCase()] || 'application/octet-stream' }))
}
let imagePickerClose = null
async function openImagePicker() {
  imagePickerClose?.()
  if (!docProject || !tabHost()) { toast(t('files.insertNoText')); return }
  const project = docProject, p = projects.find(x => x.id === project) || { id: project, title: '', role: docRole }
  const canUpload = projectEditable(p) && !docResReadonly && docRole !== 'reviewer'
  try { await loadProjectFiles(true) } catch (e) {}
  const urls = []
  const ov = el('div', 'imgPickOv'), card = el('div', 'imgPicker')
  card.id = 'imgPicker'; card.setAttribute('role', 'dialog'); card.setAttribute('aria-modal', 'true'); card.setAttribute('aria-label', t('files.pickerHead'))
  const head = el('div', 'ipHead'), search = el('input', 'ipSearch')
  search.type = 'search'; search.placeholder = t('files.pickerSearch'); search.setAttribute('aria-label', search.placeholder)
  head.append(el('b', null, t('files.pickerHead')), search)
  const grid = el('div', 'ipGrid'); grid.setAttribute('role', 'listbox'); grid.setAttribute('aria-label', t('files.pickerHead'))
  const foot = el('div', 'ipFoot'), up = el('button', null, t('files.pickerUpload')), cancel = el('button', null, t('common.cancel'))
  up.type = cancel.type = 'button'; up.hidden = !canUpload
  foot.append(up, el('span', 'tsp'), cancel)
  card.append(head, grid, foot); ov.append(card); document.body.append(ov)
  const prev = document.activeElement
  modalInert(true)
  const close = () => {
    if (!ov.isConnected) return
    ov.remove(); modalInert(false); imagePickerClose = null
    urls.forEach(u => URL.revokeObjectURL(u))
    try { prev?.focus?.() } catch (e) {}
  }
  imagePickerClose = close
  const choose = async path => { close(); if (docProject === project) await insertImageRef(path) }
  const paint = () => {
    const q = search.value.trim().toLowerCase()
    const files = lastFiles.filter(f => PICK_IMAGE.test(f.path) && (!q || f.path.toLowerCase().includes(q)))
    grid.replaceChildren()
    if (!files.length) { grid.append(el('div', 'ipEmpty', t(q ? 'files.pickerNone' : 'files.pickerEmpty'))); return }
    for (const f of files) {
      const tile = el('button', 'ipTile'); tile.type = 'button'; tile.setAttribute('role', 'option'); tile.dataset.path = f.path; tile.title = f.path
      const img = el('img'); img.alt = ''; img.loading = 'lazy'
      const thumb = el('span', 'ipThumb'); thumb.append(img)
      const dir = f.path.includes('/') ? f.path.slice(0, f.path.lastIndexOf('/')) : ''
      tile.append(thumb, el('span', 'ipName', f.path.split('/').pop()), el('span', 'ipDir', dir ? '/' + dir : t('menu.projectRoot')))
      tile.onclick = () => choose(f.path)
      grid.append(tile)
      thumbUrl(f.path).then(u => { urls.push(u); if (ov.isConnected) img.src = u; else URL.revokeObjectURL(u) }).catch(() => thumb.classList.add('broken'))
    }
  }
  paint()
  search.oninput = paint
  cancel.onclick = close
  ov.onmousedown = e => { if (e.target === ov) close() }
  up.onclick = async () => {
    const [file] = await pickFiles(false)
    if (!file || docProject !== project) return
    if (!PICK_IMAGE.test(file.name)) { toast(t('files.pickerNotImage')); return }
    const target = joinFolder(assetFolder(), uploadName(file.name))
    let path = ''
    try { path = await uploadOne(p, target, file, { all: '' }, 0) } catch (e) { toast(t('files.uploadFail', { msg: e.message })); return }
    if (!path) return
    filesDirty = true; await loadProjectFiles(true)
    refreshAfter(p.id).catch(() => {})
    await choose(path)
  }
  card.onkeydown = e => {
    if (e.key === 'Escape') { e.preventDefault(); e.stopPropagation(); close(); return }
    const tiles = [...grid.querySelectorAll('.ipTile')], i = tiles.indexOf(document.activeElement)
    if (e.key === 'ArrowDown' && document.activeElement === search && tiles.length) { e.preventDefault(); tiles[0].focus(); return }
    if (i < 0 || !['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(e.key)) {
      if (e.key === 'Tab') { const f = [search, ...tiles, up, cancel].filter(x => !x.hidden); const j = f.indexOf(document.activeElement); if (e.shiftKey && j <= 0) { e.preventDefault(); f[f.length - 1].focus() } else if (!e.shiftKey && j === f.length - 1) { e.preventDefault(); f[0].focus() } }
      return
    }
    e.preventDefault()
    const cols = Math.max(1, Math.round(grid.clientWidth / (tiles[0].offsetWidth || 1)))
    const step = { ArrowLeft: -1, ArrowRight: 1, ArrowUp: -cols, ArrowDown: cols }[e.key]
    const next = tiles[i + step]
    if (next) next.focus()
    else if (e.key === 'ArrowUp') search.focus()
  }
  setTimeout(() => search.focus(), 0)
}
