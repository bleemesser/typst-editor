// sync helpers: page hints, editor jumps, cursor follow and link targets through compiler spans
function pvPageHint(pi, total, n, at, frac) { // click page -> source line: section window first, then layout ratio
  const f0 = typeof frac === 'number' && isFinite(frac) ? Math.max(0, Math.min(1, frac)) : 0.5
  if (at && at.sec) {
    const a = at.sec.line, b = at.next ? at.next.line - 1 : total
    const span = at.next ? Math.max(1, at.next.page - at.sec.page) : Math.max(1, n - at.sec.page)
    const f = Math.max(0, Math.min(1, ((pi - at.sec.page) + f0) / Math.max(1, span))) // the page of the next heading, above it: still this section, never past its last line
    return Math.max(1, Math.min(total, Math.round(a + f * Math.max(0, b - a))))
  }
  if (at && at.next) return Math.max(1, Math.min(total, at.next.line)) // above the first heading: that heading is the honest anchor
  return Math.max(1, Math.min(total, Math.round((pi + f0) / Math.max(1, n) * total) + 1))
}
function pvCanvasList() { return [...$('preview').querySelectorAll('.pvPage canvas')] } // page canvases in page order
function syncText(text) {
  return text.normalize('NFKC').toLowerCase().replace(/[\p{sc=Han}\p{sc=Hiragana}\p{sc=Katakana}]/gu, ' $& ').replace(/[^\p{L}\p{N}]+/gu, ' ').trim() // NFKC first (math italic letters become plain ones). Han/kana have no spaces: every character is its own word
}
function syncPlain(text) { // source markup -> the words the PDF actually shows (best effort, no parser)
  return syncText(String(text)
    .replace(/<[A-Za-z_][\w:.-]*>/g, ' ') // labels only: "a < b" stays readable
    .replace(/#[a-zA-Z]\w*(?:\([^()]*(?:\([^()]*\)[^()]*)*\))?\[([^\]]*)\]/g, ' $1 ') // #link(..)[text], #emph[..], #grid(columns: (1fr, 1fr))[..]: keep the visible text
    .replace(/[`*_]/g, ' '))
}
function syncShow(text) { // source markup -> display text: casing kept, labels/markup dropped
  return String(text)
    .replace(/<[A-Za-z_][\w:.-]*>/g, ' ')
    .replace(/#[a-zA-Z]\w*(?:\([^()]*(?:\([^()]*\)[^()]*)*\))?\[([^\]]*)\]/g, ' $1 ')
    .replace(/[`*_]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}
function pvViewPage(pv, off) { // page at the reading point: viewport center, shifted to the last preview click
  const pr = pv.getBoundingClientRect(), mid = pr.top + pv.clientHeight / 2 + (off || 0)
  const slots = pv.querySelectorAll('.pvPage')
  for (let k = 0; k < slots.length; k++) if (slots[k].getBoundingClientRect().bottom > mid) return k
  return -1
}
function syncToPv(force) { // force: explicit navigation (outline/find), works even with follow off
  const edge = force ? 0 : syncEdge // read once: a stale end from an earlier editor scroll never steers a later sync
  syncEdge = 0
  const fileTab = !!activeFile && !window.changeSession && /\.typ$/i.test(activeFile) // an included chapter is on the page too: its text and its own headings (also in the PDF outline) anchor it
  if ((!followAll && !force) || !docId || tplName || (activeFile && !window.changeSession && !fileTab)) return
  if (scrollRestore && !scrollRestore.pv) return // reopened doc: saved preview spot wins over the first follow
  const pv = $('preview')
  if (!pv.scrollHeight || document.body.classList.contains('editonly')) return
  if (edge && !fileTab) { syncView = -1; syncMiss = false; smoothFollow(pv, edge < 0 ? 0 : pv.scrollHeight - pv.clientHeight); return } // the first or last line of the document is on screen: so is the first or last page
  const at = syncView >= 0 ? syncView : cm.state.selection.main.head
  syncView = -1
  if (!spReady()) { syncMiss = true; return } // pages still being indexed: retry once they are
  spFollow(at, fileTab).then(ok => { if (!ok) syncMiss = true }).catch(() => {})
}
async function pvSyncDest(dest) { // internal PDF link: the editor cursor follows the same destination
  if (!syncOn || !docId || tplName || !dest) return // a link click is a click: the eye does not gate it
  await spDest(dest)
}
let syncFlashT = 0
function cmTop(pos) { // scrollTop that centers the line block under pos
  const b = cm.lineBlockAt(pos), sc = cm.scrollDOM
  return b.top + b.height / 2 - sc.clientHeight / 2
}
function cmGlide(pos) { // same rule as the preview: a real jump glides, a small step follows without restart
  try {
    const sc = cm.scrollDOM, y = cmTop(pos)
    if (Math.abs(y - sc.scrollTop) > 300) smoothScroll(sc, y)
    else smoothFollow(sc, y)
  } catch (e) {}
}
function cmJump(pos, holdPv, forcePv) { // smooth editor jump + brief line flash; holdPv: a preview click keeps the preview where it is; forcePv: explicit navigation
  if (syncT) { clearTimeout(syncT); syncT = 0 } // the jump owns the next sync, no stale cursor target
  syncEdge = 0
  const line = cm.state.doc.lineAt(Math.max(0, Math.min(cm.state.doc.length, pos)))
  const deco = Decoration.set([Decoration.line({ class: 'cm-syncLine' }).range(line.from)])
  syncSkip = true // this selection is the jump, not a reader cursor move
  try { cm.dispatch({ selection: { anchor: Math.max(line.from, Math.min(line.to, pos)) }, effects: [setSyncLine.of(deco)] }) } finally { syncSkip = false }
  cm.focus()
  cmGlide(pos)
  if (!holdPv) { syncView = -1; syncToPv(forcePv) } // outline/find jump: both panes start their glide in the same frame
  clearTimeout(syncFlashT)
  syncFlashT = setTimeout(() => { try { cm.dispatch({ effects: setSyncLine.of(Decoration.none) }) } catch (e) {} }, 850)
}
function jumpPos(pos) { cmJump(pos, true) } // preview click: editor glides, the preview stays put
