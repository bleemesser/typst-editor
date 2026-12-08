// Reference warnings before destructive file actions, and copy-first transfers between projects.
const docEntryFile = (folder, title) => joinFolder(folder || '', String(title).replace(/\.typ$/i, '') + '.typ')
function entryPaths(p, entry) { // project paths an entry stands for (a folder: everything below it)
  if (entry.kind === 'document') return [docEntryFile(entry.folder, entry.name)]
  if (entry.kind !== 'folder') return [entry.name]
  const inside = folderContents(p, entry.name)
  return [...inside.files.map(f => f.path), ...inside.documents.map(d => docEntryFile(d.folder, d.title))]
}
const refMissing = e => [404, 405].includes(e?.status)
function refSplit(line) { // fallback rows read "<text>: <quoted path>"
  const at = String(line).indexOf(': ')
  return at < 0 ? { in: String(line), ref: '' } : { in: line.slice(0, at), ref: line.slice(at + 2) }
}
async function entryRefs(p, paths) { // {path: [{in, ref}]}: who quotes each path
  if (!paths.length) return {}
  try { return (await api('POST', `/api/projects/${p.id}/refs`, { paths })).refs || {} }
  catch (e) { if (!refMissing(e)) throw e }
  const out = {}
  for (const path of paths.slice(0, 80)) {
    if (!lastFilesOf(p).some(f => f.path === path)) continue // documents are never quoted before the file model lands
    try { out[path] = ((await api('POST', `/api/projects/${p.id}/files-move-preview`, { path, target: path })).references || []).map(refSplit) }
    catch (e) { if (e.status !== 404) throw e }
  }
  return out
}
function lastFilesOf(p) { const files = projectEntries(p).files; return files.length || p.id !== docProject ? files : lastFiles }
function refsFrom(refs, gone) { // references that stay behind: their text is not part of what goes
  const leaving = text => gone.some(g => insideFolder(text, g) || text.replace(/\.typ$/i, '') === g.replace(/\.typ$/i, ''))
  const out = []
  for (const list of Object.values(refs)) for (const r of list || []) if (!leaving(r.in) && !out.some(x => x.in === r.in && x.ref === r.ref)) out.push(r)
  return out
}
function refListBody(text, refs, note = '') {
  const body = el('div', 'mBody refWarn')
  body.append(el('p', 'mText', text))
  const list = el('div', 'mChanges')
  refs = [...refs].sort((a, b) => a.in.localeCompare(b.in, undefined, { sensitivity: 'base' }) || a.ref.localeCompare(b.ref))
  for (const r of refs.slice(0, 12)) {
    const row = el('div', 'mChange')
    row.append(el('span', 'mIn', r.in), el('code', null, r.ref))
    list.append(row)
  }
  if (refs.length > 12) list.append(el('div', 'mChange refMore', t('files.refsMore', { n: refs.length - 12 })))
  body.append(list)
  if (note) body.append(el('p', 'mNote', note))
  return body
}
async function confirmTrashItems(items) { // items: [{p, entry}]; true = go ahead
  const refs = []
  for (const p of [...new Set(items.map(x => x.p))]) {
    const mine = items.filter(x => x.p === p), gone = mine.flatMap(x => x.entry.kind === 'folder' ? [x.entry.name] : entryPaths(p, x.entry))
    try { refs.push(...refsFrom(await entryRefs(p, mine.flatMap(x => entryPaths(p, x.entry))), gone)) } catch (e) { toast(e.message) }
  }
  const many = items.length > 1
  if (!refs.length) return !many || ask(t('menu.selTrashConfirm', { n: items.length }), { noInput: true, danger: true, ok: t('docs.moveTrash') })
  const what = many ? t('menu.selCount', { n: items.length }) : items[0].entry.kind === 'folder' ? items[0].entry.name : entryPaths(items[0].p, items[0].entry)[0]
  const body = refListBody(t('files.refsTrash', { n: refs.length, what }), refs, t('files.refsTrashNote'))
  return ask(t('files.refsTrashHead'), { noInput: true, danger: true, body, ok: t('files.trashAnyway') })
}
async function trashEntries(p, entries) { // one entry keeps its own undo toast, several go in one step
  const items = entries.map(entry => ({ p, entry }))
  if (items.length > 1) return sideSelTrash(items)
  if (!items.length || !window.changeSession && !window.suggestionDraft && !await confirmTrashItems(items)) return // a package stages the delete: nothing breaks yet
  const [{ entry }] = items
  if (entry.kind === 'folder') return deleteFolder(p, entry.name)
  return entry.kind === 'document' ? moveDocToTrash({ id: entry.doc_id, title: entry.name }) : deleteProjectEntry(p, entry.name)
}
async function transferBroken(items, target) { // references a move would break: texts that stay behind and quote what goes
  const out = []
  for (const p of [...new Set(items.map(x => x.p))]) {
    const mine = items.filter(x => x.p === p)
    let preview = null
    try {
      const lists = await Promise.all(mine.map(({ entry }) => api('POST', `/api/projects/${p.id}/transfer-preview`, {
        kind: entry.kind, doc_id: entry.doc_id || '', name: entry.name, target_project_id: target.id, move: true })))
      preview = lists.flatMap(r => r.broken || [])
    } catch (e) { if (!refMissing(e) && e.status !== 422) throw e }
    if (!preview) {
      const gone = mine.flatMap(x => x.entry.kind === 'folder' ? [x.entry.name] : entryPaths(p, x.entry))
      preview = refsFrom(await entryRefs(p, mine.flatMap(x => entryPaths(p, x.entry))), gone)
    }
    for (const r of preview) if (!out.some(x => x.in === r.in && x.ref === r.ref)) out.push(r)
  }
  return out
}
async function confirmCrossMove(items, target) {
  const broken = await transferBroken(items, target)
  if (!broken.length) return true
  const body = refListBody(t('files.refsMove', { n: broken.length, project: target.title }), broken, t('files.refsMoveNote'))
  return ask(t('files.refsMoveHead'), { noInput: true, danger: true, body, ok: t('files.moveAnyway') })
}
function itemLabel(p, entry) { return entry.kind === 'folder' ? entry.name + '/' : entryPaths(p, entry)[0] }
async function crossProjectDrop(items, target, folder) { // a drop on another project copies; moving is an explicit second choice
  const movable = items.every(x => projectEditable(x.p) && !window.changeSession && !window.suggestionDraft)
  const body = el('div', 'mBody')
  body.append(el('p', 'mText', folder ? t('files.copyAsk', { project: target.title, folder: '/' + folder }) : t('files.copyAskRoot', { project: target.title })))
  const list = el('div', 'mChanges')
  for (const { p, entry } of items.slice(0, 8)) { const row = el('div', 'mChange'); row.append(el('span', 'mIn', p.title), el('code', null, itemLabel(p, entry))); list.append(row) }
  if (items.length > 8) list.append(el('div', 'mChange refMore', t('files.refsMore', { n: items.length - 8 })))
  body.append(list)
  const choice = await ask(t('files.copyHead', { project: target.title }), { noInput: true, body, ok: t('files.copyAction'), alt: movable ? t('files.moveInstead') : undefined })
  if (!choice) return
  return crossProjectTransfer(items, target, folder, choice === 'alt')
}
async function crossProjectTransfer(items, target, folder, move) {
  if (move) {
    try { if (!await confirmCrossMove(items, target)) return } catch (e) { toast(e.message); return }
  }
  let done = 0, failed = null
  for (const { p, entry } of items) {
    try {
      const r = entry.kind === 'folder' ? await folderTransferTo(p, entry.name, target, folder, move)
        : await transferEntryTo(p, entry, target, folder, move, { askName: false, keepPath: !folder })
      if (r) done++
    } catch (e) { failed = e }
  }
  if (failed) toast(failed.message, null, null, 8000, 'error')
  else if (done) toast(t(move ? 'files.movedTo' : 'files.copiedTo', { project: target.title }))
}
