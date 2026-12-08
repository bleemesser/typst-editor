// --- Editor <-> Y.Text: exact change sets both ways (no whole-doc replace: cursor, selection and undo survive) ---
function diffSpan(old, v) { // common prefix/suffix: fallback when editor and Y drifted apart
  let a = 0; while (a < Math.min(old.length, v.length) && old[a] === v[a]) a++
  let b = 0; while (b < Math.min(old.length - a, v.length - a) && old[old.length - 1 - b] === v[v.length - 1 - b]) b++
  return { a, b }
}
const diffMap = (old, v) => { // position mapper for the diff fallback
  const { a, b } = diffSpan(old, v), d = v.length - old.length
  return (p, end) => p <= a ? p : p >= old.length - b ? p + d : end ? v.length - b : a
}
const deltaMap = delta => (p, end) => { // position mapper from a Y delta (start sticks right, end sticks left: inserts before/after stay out)
  let o = 0, n = 0
  for (const d of delta) {
    if (d.retain) { if (p < o + d.retain) return n + (p - o); o += d.retain; n += d.retain }
    else if (d.delete) { if (p < o + d.delete) return n; o += d.delete }
    else if (d.insert != null) { if (p === o && end) return n; n += typeof d.insert === 'string' ? d.insert.length : 1 }
  }
  return n + (p - o)
}
function setYText(v, yd = ydoc, yt = ytext) { // replace Y content with minimal edit (never delete+reinsert everything: keeps peers' work outside the span)
  const old = yt.toString(), { a, b } = diffSpan(old, v)
  if (a + b === old.length && a + b === v.length) return
  yd.transact(() => {
    if (a + b < old.length) yt.delete(a, old.length - a - b)
    if (a + b < v.length) yt.insert(a, v.slice(a, v.length - b))
  }, 'local')
}
function pushLocal(changes, oldLen) {
  if (window.suggestionDraft || window.changeSession) return
  yPush(ydoc, ytext, shadow, changes, oldLen)
  shadow = getT()
}
function yPush(yd, yt, base, changes, oldLen) { // editor changes -> Y text; base: the text editor and Y shared before this edit
  if (changes && yt.length === oldLen && base.length === oldLen && yt.toString() === base) { // in sync: apply CM changes 1:1
    yd.transact(() => {
      let adj = 0 // later changes shift by earlier ones (iterChanges reports old-doc positions)
      changes.iterChanges((fromA, toA, _fb, _tb, ins) => {
        const s = ins.toString(), del = toA - fromA
        if (del) yt.delete(fromA + adj, del)
        if (s) yt.insert(fromA + adj, s)
        adj += s.length - del
      })
    }, 'local') // own edits: skip pullRemote via observer (see openDoc)
    const now = getT()
    if (yt.length !== now.length || yt.toString() !== now) setYText(now, yd, yt) // the editor started from another text than Y (a session left it behind): the diff repairs it
    return
  }
  setYText(getT(), yd, yt) // drift: diff fallback
}
function editorTake(v, old, delta) { // a peer's text into the editor: exact delta when editor and Y agree, else a minimal replace
  applying = true
  try {
    if (delta && getT() !== v && cm.state.doc.length === old.length) { // an accepted proposal may already display the echoed text: keep its selection and scroll
      const changes = []; let pos = 0
      for (const d of delta) {
        if (d.retain) pos += d.retain
        else if (d.delete) { changes.push({ from: pos, to: pos + d.delete }); pos += d.delete }
        else if (typeof d.insert === 'string') changes.push({ from: pos, insert: d.insert })
      }
      cm.dispatch({ changes, annotations: NO_HIST })
    }
    if (getT() !== v) { // drift fallback: minimal replace, selection mapped by hand
      const sel = cm.state.selection.main, cur = getT(), { a, b } = diffSpan(cur, v), m = diffMap(cur, v)
      cm.dispatch({ changes: { from: a, to: cur.length - b, insert: v.slice(a, v.length - b) }, annotations: NO_HIST,
        selection: { anchor: Math.min(m(sel.anchor, false), v.length), head: Math.min(m(sel.head, true), v.length) } })
    }
  } finally { applying = false }
}
function pullRemote(ev) {
  const v = ytext.toString()
  synced = true // server text arrived: saves now write real content
  if (v === shadow) return
  const old = shadow, delta = ev && ev.delta
  queueContentRefresh() // a peer's edit changes the counts too
  const map = delta ? deltaMap(delta) : diffMap(old, v)
  const ranges = fn => {
    if (!delta) {
      const { a, b } = diffSpan(old, v)
      fn(a, old.length - b, a, v.length - b)
      return
    }
    let a = 0, b = 0, from = 0, to = 0
    for (const d of delta) {
      if (d.retain) {
        fn(from, a, to, b)
        from = a += d.retain
        to = b += d.retain
      } else if (d.delete) a += d.delete
      else if (typeof d.insert === 'string') b += d.insert.length
    }
    fn(from, a, to, b)
  }
  shadow = v
  if (window.suggestionDraft || window.changeSession) {
    if (window.changeSession) sessionRemote(old, v, delta)
    withMainThreads(() => { if (threads.length) mapThreads(map, false, old.length, ranges) }) // a main-room delta only moves the document's comments
    refreshHl(); queueRender()
    return
  }
  if (activeFile) { // file tab open: buffer main only, editor shows file
    withMainThreads(() => { if (threads.length) mapThreads(map, false, old.length, ranges) })
    queueRender()
    return
  }
  editorTake(v, old, delta)
  if (threads.length) mapThreads(map, true, old.length, ranges)
  reanchor()
  paintOutline()
  scrollApplyEditor() // first sync of an opened doc: restore its saved editor spot
  queueRender()
}
const Y_MSG_QUOTA = 4 // server message: [4][state], 1 while the owner is over quota and saves are blocked
let saveBlocked = false
function yReadVarUint(d) { // lib0 varuint from a y-websocket decoder
  let n = 0, m = 1
  for (;;) { const r = d.arr[d.pos++]; n += (r & 127) * m; m *= 128; if (r < 128 || d.pos >= d.arr.length) return n }
}
function watchSaveQuota(pp) { // the save status says so while the server cannot store this document
  pp.messageHandlers[Y_MSG_QUOTA] = (_enc, dec) => {
    const blocked = yReadVarUint(dec) === 1
    if (prov !== pp || blocked === saveBlocked) return
    saveBlocked = blocked
    paintSaveBlocked()
  }
}
function paintSaveBlocked() {
  const sv = $('save')
  if (!sv) return
  sv.classList.toggle('is-blocked', saveBlocked)
  if (saveBlocked) { sv.textContent = t('docs.saveBlockedQuota'); sv.title = t('docs.saveBlockedQuota') }
  else if (sv.textContent === t('docs.saveBlockedQuota')) { sv.textContent = t('docs.saved'); sv.title = '' }
}
