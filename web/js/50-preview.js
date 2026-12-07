// --- Typst preview: main file + uploads as shadow files in compiler ---
let renderN = 0, shownN = 0, pvMetaGen = 0, renderT = 0, pvTexts = [] // renderN: newest request, shownN: newest result on screen, pvMetaGen: render that owns the page state (text anchors below)
let pvLinks = [], pvOutline = [], pvOutlineGen = -1 // link boxes per page (viewport units) + outline with pages + render generation it belongs to
let pvImgs = [] // image boxes per page
let cmpWarns = [] // compiler warnings of the last good render (shown as yellow marks, never block)
let cmpWait = 0, lastInfra = false // compiler missing / last render infra error (watchdog heals)
const typstReady = () => pvWorkerOk // the engine lives in the worker: exports and preview share it
const PV_ENGINE_JS = '@@typst-editor-wasm@@' // typst-editor-wasm glue (wasm/ in this repo), built from the Typst crates
const PV_ENGINE_WASM = '@@typst-editor-wasm-bg@@'
const PV_WORKER_SRC = `
var E = null, baseFontBytes = [], loadedFontSig = '|', pages = []
function diagOut(d) { // engine diagnostic -> the shape paintErr and diagRange read (compiler path with a leading slash, "sl:sc-el:ec")
  var r = d.range, p = d.path || null
  return { severity: d.severity, message: d.message, hints: d.hints || [], path: p ? '/' + p : null,
    package: p && p.charAt(0) === '@' ? p.split('/')[0] + '/' + p.split('/')[1] : undefined,
    range: r ? r[0] + ':' + r[1] + '-' + r[2] + ':' + r[3] : null }
}
function fetchPackage(url) { // sync XHR: the compiler asks for a package in the middle of a compile. A number is the failed status (0: no response)
  try {
    var x = new XMLHttpRequest()
    x.open('GET', url, false)
    x.overrideMimeType('text/plain;charset=x-user-defined')
    x.send(null)
    if (x.status !== 200) return x.status || 0
    var t = x.responseText, b = new Uint8Array(t.length)
    for (var i = 0; i < t.length; i++) b[i] = t.charCodeAt(i) & 255
    return b
  } catch (e) { return 0 }
}
function applyFonts(j) {
  if (j.fontSig === loadedFontSig) return
  var all = baseFontBytes.concat((j.serverFonts || []).concat(j.projectFonts || []).map(function (f) { return new Uint8Array(f.bytes) }))
  E.set_fonts(all)
  loadedFontSig = j.fontSig
}
function load(j) { // fonts, files (full remap only when the file set changed) and the document text
  applyFonts(j)
  if (j.full) {
    E.clear_files()
    var fs = j.files || []
    for (var k = 0; k < fs.length; k++) E.set_file(fs[k].name, new Uint8Array(fs[k].bytes))
  }
  E.set_main(j.mainPath.replace(/^\\//, ''), j.main)
}
function compileNow(j) {
  var r = E.compile()
  pages = r.pages || []
  return { ok: !!r.ok, diags: (r.diagnostics || []).map(diagOut) }
}
async function bitmaps(list) { // [{i, ppp}] -> transferable page bitmaps of the current document
  var out = [], tr = []
  for (var k = 0; k < list.length; k++) {
    var q = list[k]
    if (q.i >= pages.length || (q.have && pages[q.i].hash === q.have)) continue // the main thread already shows this page at this scale
    var r = E.render_page(q.i, q.ppp)
    var bmp = await createImageBitmap(new ImageData(r.data, r.width, r.height), { premultiplyAlpha: 'none' }) // the engine hands over its own copy (straight alpha): no second copy, no premultiply pass
    out.push({ i: q.i, ppp: q.ppp, hash: pages[q.i].hash, bmp: bmp })
    tr.push(bmp)
  }
  return { out: out, tr: tr }
}
var queued = [], initFailed = false
onmessage = function (e) {
  var j = e.data || {}
  if (j.cmd === 'init') {
    import(j.engine).then(async function (m) {
      await m.default({ module_or_path: j.wasm })
      var raw = await Promise.all((j.fonts || []).map(function (u) {
        return fetch(u).then(function (r) { return r.ok ? r.arrayBuffer() : null }).then(function (b) { return b ? new Uint8Array(b) : null }).catch(function () { return null })
      }))
      baseFontBytes = raw.filter(Boolean)
      E = new m.Engine()
      E.set_fonts(baseFontBytes) // the default text set: font signature '|' means no extra fonts on top of it
      E.set_package_fetcher(fetchPackage)
      postMessage({ kind: 'ready' })
      queued.splice(0).forEach(function (q) { onmessage({ data: q }) }) // work that arrived while the engine was loading
    }).catch(function (err) {
      initFailed = true
      postMessage({ kind: 'ready', fail: String((err && err.message) || err) })
      queued.splice(0).forEach(function (q) { postMessage({ kind: 'done', id: q.id, fail: 'init' }) })
    })
    return
  }
  if (!E && !initFailed) { queued.push(j); return } // first job before the engine is up: wait for it instead of failing
  if (!E) { if (j.id != null) postMessage({ kind: 'done', id: j.id, fail: 'init' }); return }
  ;(async function () {
    var mapped = false, fontsApplied = false
    try {
      if (j.cmd === 'work' || j.cmd === 'export') {
        mapped = !j.full
        applyFonts(j); fontsApplied = true
        load(j); mapped = true
        var c = compileNow(j)
        if (j.cmd === 'export') {
          if (!c.ok) { postMessage({ kind: 'done', id: j.id, fail: (c.diags[0] && c.diags[0].message) || 'content', diags: c.diags, mapped: mapped, fontsApplied: fontsApplied }); return }
          if (j.fmt === 'svg') { postMessage({ kind: 'done', id: j.id, svg: E.svg_merged(), mapped: mapped, fontsApplied: fontsApplied }); return }
          var pdf = E.pdf()
          postMessage({ kind: 'done', id: j.id, pdf: pdf, mapped: mapped, fontsApplied: fontsApplied }, [pdf.buffer])
          return
        }
        if (!c.ok) { postMessage({ kind: 'done', id: j.id, fail: (c.diags[0] && c.diags[0].message) || 'content', diags: c.diags, mapped: mapped, fontsApplied: fontsApplied }); return }
        var known = new Set(j.known || []), meta = {}
        for (var i = 0; i < pages.length; i++) if (!known.has(pages[i].hash)) meta[i] = E.page_meta(i) // pages the main thread has no anchors for yet
        var bm = await bitmaps(j.render || [])
        postMessage({ kind: 'done', id: j.id, pages: pages, meta: meta, outline: E.outline(), diags: c.diags, bitmaps: bm.out, mapped: mapped, fontsApplied: fontsApplied }, bm.tr)
        return
      }
      if (j.cmd === 'render') { var b = await bitmaps(j.pages || []); postMessage({ kind: 'done', id: j.id, bitmaps: b.out }, b.tr); return }
      if (j.cmd === 'meta') {
        var m2 = {}
        for (var q = 0; q < (j.pages || []).length; q++) { var pi = j.pages[q]; if (pi < pages.length) m2[pi] = E.page_meta(pi) }
        postMessage({ kind: 'done', id: j.id, meta: m2, pages: pages })
        return
      }
      if (j.cmd === 'jump') { postMessage({ kind: 'done', id: j.id, jump: E.jump_from_click(j.page, j.x, j.y) || null }); return }
      if (j.cmd === 'cursor') { postMessage({ kind: 'done', id: j.id, spots: E.jump_from_cursor(j.path, j.offset) || [] }); return }
      if (j.cmd === 'standalone') { // a text without project files (read view): compile it apart, the next preview job remaps
        E.clear_files()
        applyFonts(j)
        E.set_main('main.typ', j.main)
        var cs = compileNow(j)
        if (!cs.ok) { postMessage({ kind: 'done', id: j.id, fail: 'content', diags: cs.diags }); return }
        var sp = E.pdf()
        postMessage({ kind: 'done', id: j.id, pdf: sp, pages: pages }, [sp.buffer])
        return
      }
      postMessage({ kind: 'done', id: j.id, fail: 'unknown-job' })
    } catch (err) {
      postMessage({ kind: 'done', id: j.id, fail: String((err && err.message) || err), mapped: mapped, fontsApplied: fontsApplied })
      if (err instanceof WebAssembly.RuntimeError) setTimeout(function () { throw err }) // a Rust panic aborts the module: crash the worker so the page starts a fresh one
    }
  })()
}
`
let pvWorker = null, pvWorkerOk = false, pvWorkerFail = false, pvJobN = 0 // compile worker: null until first render, Fail sticks (the preview shows the engine error)
let pvMapped = false, pvSentSig = '', pvBibSig = '' // worker file state: remap only on change
const FONT_EXT = /\.(ttf|otf|ttc|otc)$/i
const typstStr = s => '"' + s.replace(/[\\"]/g, '\\$&') + '"' // Typst string literal: font names may contain quotes or backslashes
const BUILTIN_FONTS = ['DejaVu Sans Mono', 'Libertinus Serif', 'New Computer Modern', 'New Computer Modern Math']
const SERVER_FONT_EAGER_FILES = 25, SERVER_FONT_EAGER_BYTES = 25 * 1024 * 1024
let serverFonts = [], serverFontFamilies = [] // catalog from GET /api/fonts
const serverFontBytes = new Map() // id -> Uint8Array
let projectFontByPath = new Map(), projectFontFamilies = [], pvFontMetaSig = ''
function isValidFontBytes(b) {
  if (!b || b.length < 12) return false
  const tag = String.fromCharCode(b[0], b[1], b[2], b[3])
  return (b[0] === 0 && b[1] === 1 && b[2] === 0 && b[3] === 0) || tag === 'OTTO' || tag === 'ttcf' || tag === 'true' || tag === 'typ1'
}
function parseFontFamiliesJS(bytes) { // pure-JS SFNT/TTC name-table parser: project font families for autocomplete and insert
  if (!isValidFontBytes(bytes)) return []
  const dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength)
  const u16 = o => dv.getUint16(o, false), u32 = o => dv.getUint32(o, false)
  const tagAt = o => String.fromCharCode(bytes[o], bytes[o + 1], bytes[o + 2], bytes[o + 3])
  const decode = (off, len, pid, eid) => {
    if (off + len > bytes.length) return ''
    try {
      if (pid === 0 || (pid === 3 && (eid === 0 || eid === 1 || eid === 10))) {
        let s = ''
        for (let i = 0; i + 1 < len; i += 2) s += String.fromCharCode((bytes[off + i] << 8) | bytes[off + i + 1])
        return s.replace(/\0/g, '').trim()
      }
      if (pid === 1 && eid === 0) {
        let s = ''
        for (let i = 0; i < len; i++) s += String.fromCharCode(bytes[off + i])
        return s.replace(/\0/g, '').trim()
      }
    } catch (e) {}
    return ''
  }
  const prio = (pid, eid, lid) => (pid === 3 && (eid === 1 || eid === 10)) ? (lid === 0x0409 ? 0 : 2) : pid === 0 ? 1 : (pid === 1 && eid === 0) ? (lid === 0 ? 3 : 4) : (pid === 3 && eid === 0) ? 5 : 99
  const face = base => {
    if (base + 12 > bytes.length) return ''
    const nt = u16(base + 4)
    if (!nt || nt > 256 || base + 12 + nt * 16 > bytes.length) return ''
    let no = 0, nl = 0
    for (let i = 0; i < nt; i++) {
      const r = base + 12 + i * 16
      if (tagAt(r) === 'name') { no = u32(r + 8); nl = u32(r + 12); break }
    }
    if (!no || nl < 6 || no + nl > bytes.length) return ''
    const cnt = u16(no + 2), so = u16(no + 4)
    if (!cnt || 6 + cnt * 12 > nl || so > nl) return ''
    let b16 = null, b1 = null, decodes = 0
    for (let i = 0; i < cnt && decodes < 32; i++) { // decode only records that would win: hostile name tables stay cheap
      const r = no + 6 + i * 12, pid = u16(r), eid = u16(r + 2), lid = u16(r + 4), nid = u16(r + 6), ln = u16(r + 8), off = u16(r + 10)
      if ((nid !== 1 && nid !== 16) || !ln) continue
      const pr = prio(pid, eid, lid), best = nid === 16 ? b16 : b1
      if (pr >= 99 || (best && pr >= best[0])) continue
      decodes++
      const val = decode(no + so + off, ln, pid, eid); if (!val) continue
      if (nid === 16) { if (!b16 || pr < b16[0]) b16 = [pr, val] }
      else if (!b1 || pr < b1[0]) b1 = [pr, val]
    }
    return b16 ? b16[1] : (b1 ? b1[1] : '')
  }
  try {
    const out = [], seen = new Set()
    if (tagAt(0) === 'ttcf') {
      const n = Math.min(256, u32(8)), offs = new Set()
      for (let i = 0; i < n && 12 + (i + 1) * 4 <= bytes.length; i++) offs.add(u32(12 + i * 4))
      for (const o of offs) {
        const f = face(o)
        if (f && !seen.has(f.toLowerCase())) { seen.add(f.toLowerCase()); out.push(f) }
      }
    } else {
      const f = face(0)
      if (f) out.push(f)
    }
    return out
  } catch (e) { return [] }
}
function updateProjectFontMeta() {
  const sig = [...fileCache].filter(([n]) => FONT_EXT.test(n)).map(([n, c]) => pvFileSig(n, c)).join(',')
  if (sig === pvFontMetaSig) return
  pvFontMetaSig = sig
  projectFontByPath = new Map()
  const seen = new Map()
  for (const [n, c] of fileCache) {
    if (!FONT_EXT.test(n) || !c?.bytes) continue
    const fams = parseFontFamiliesJS(c.bytes)
    if (fams.length) projectFontByPath.set(n, fams)
    for (const f of fams) if (!seen.has(f.toLowerCase())) seen.set(f.toLowerCase(), f)
  }
  projectFontFamilies = [...seen.values()].sort((a, b) => a.localeCompare(b))
}
function availableFonts() { // unified deduplicated list for editor autocomplete (project > server > builtin)
  const map = new Map()
  const add = (family, source) => {
    const k = String(family || '').trim().toLowerCase()
    if (k && !map.has(k)) map.set(k, { family: String(family).trim(), source })
  }
  for (const f of projectFontFamilies) add(f, 'project')
  for (const f of serverFontFamilies) add(f, 'server')
  for (const f of BUILTIN_FONTS) add(f, 'builtin')
  return [...map.values()]
}
async function loadServerFonts() { // catalog on boot/login: powers autocomplete immediately without downloading binaries
  try {
    const r = await api('GET', '/api/fonts')
    serverFonts = Array.isArray(r?.fonts) ? r.fonts : []
    serverFontFamilies = Array.isArray(r?.families) ? r.families : []
    if (docId) queueRender()
  } catch (e) {} // offline/error: built-in + project fonts still work
}
function selectServerFontCatalog(main) {
  if (!serverFonts.length) return []
  const totalBytes = serverFonts.reduce((s, f) => s + (f.size || 0), 0)
  if (serverFonts.length <= SERVER_FONT_EAGER_FILES && totalBytes <= SERVER_FONT_EAGER_BYTES) return serverFonts
  const refs = new Set()
  const scan = txt => {
    for (const m of String(txt || '').matchAll(/"([^"\n]{1,120})"/g)) refs.add(m[1].trim().toLowerCase())
  }
  scan(main)
  const dec = new TextDecoder()
  for (const [n, c] of fileCache) {
    if (!/\.typ$/i.test(n) || !c?.bytes || c.bytes.length > 262144) continue
    try { scan(dec.decode(c.bytes)) } catch (e) {}
  }
  return serverFonts.filter(f => Array.isArray(f.families) && f.families.some(fam => refs.has(fam.toLowerCase())))
}
async function collectRenderFonts(main) { // active server fonts (fetched + cached) + valid project fonts + stable fontSig
  const picked = selectServerFontCatalog(main)
  await Promise.all(picked.map(async f => {
    if (serverFontBytes.has(f.id)) return
    try {
      const r = await fetch(f.url)
      if (!r.ok) return
      const b = new Uint8Array(await r.arrayBuffer())
      if (isValidFontBytes(b)) serverFontBytes.set(f.id, b)
    } catch (e) {}
  }))
  const sFonts = picked.filter(f => serverFontBytes.has(f.id)).sort((a, b) => a.id.localeCompare(b.id))
    .map(f => ({ id: f.id, bytes: serverFontBytes.get(f.id) }))
  const pFonts = [...fileCache].filter(([n, c]) => FONT_EXT.test(n) && isValidFontBytes(c?.bytes))
    .sort(([a], [b]) => a.localeCompare(b))
    .map(([name, c]) => ({ name, sig: pvFileSig(name, c), bytes: c.bytes }))
  const fontSig = sFonts.map(f => f.id).join(',') + '|' + pFonts.map(f => f.sig).join(',')
  return { serverFonts: sFonts, projectFonts: pFonts, fontSig }
}
let pvTextDone = [] // per-page text index state: filled from the engine after each compile
const PV_HASH_MAX = 262144 // hash files up to 256KB: live same-length edits change the sig, big binaries use mtime+length only
function pvHash(b) { // FNV-1a over bytes: cheap change detector for text files (no crypto needed)
  let h = 2166136261
  for (let i = 0; i < b.length; i++) { h ^= b[i]; h = Math.imul(h, 16777619) }
  return (h >>> 0).toString(36)
}
const pvHashMemo = new WeakMap() // bytes -> hash: a render per keystroke must not rehash every project file
function pvBytesHash(b) { let h = pvHashMemo.get(b); if (h == null) { h = pvHash(b); pvHashMemo.set(b, h) } return h }
const pvFileSig = (n, c) => n + ':' + c.version + ':' + c.bytes.length + (c.bytes.length <= PV_HASH_MAX ? ':' + pvBytesHash(c.bytes) : '')
const pvJobs = new Map() // worker round-trips by job id
let pvScale = 2, pvPageSize = null, pvSlots = [], pvObs = null // virtual list: one slot per page, only visible ones rasterized
let pvZoomMode = 'page' // pct | width | page (persisted below; page is the calm default for a fresh browser)
let typstPm = null // compiler loads async: UI stays clickable while WASM loads
let typstWarned = false // max 1 warning: no endless retry on blocked CDN
const typstFonts = [ // self-hosted default text set (see vendor/manifest.json): replaces the bundle's remote default
  '/vendor/font-DejaVuSansMono-Bold-bce60f1b4421.ttf', '/vendor/font-DejaVuSansMono-BoldOblique-91713a71d550.ttf',
  '/vendor/font-DejaVuSansMono-Oblique-742097840c54.ttf', '/vendor/font-DejaVuSansMono-b4a6c3e4faab.ttf',
  '/vendor/font-LibertinusSerif-Bold-0264914210ed.otf', '/vendor/font-LibertinusSerif-BoldItalic-47a665259f09.otf',
  '/vendor/font-LibertinusSerif-Italic-9a393d63d6e0.otf', '/vendor/font-LibertinusSerif-Regular-fcf06307a773.otf',
  '/vendor/font-LibertinusSerif-Semibold-a4b3f28e8588.otf', '/vendor/font-LibertinusSerif-SemiboldItalic-397f0d7aba35.otf',
  '/vendor/font-NewCM10-Bold-947931c42ca3.otf', '/vendor/font-NewCM10-BoldItalic-0ddd9bab5b7d.otf',
  '/vendor/font-NewCM10-Italic-70c9c811bb0e.otf', '/vendor/font-NewCM10-Regular-2f751e3082ce.otf',
  '/vendor/font-NewCMMath-Bold-8956f7ef6c21.otf', '/vendor/font-NewCMMath-Book-b2e655d5cae5.otf',
  '/vendor/font-NewCMMath-Regular-bfd2f9b22caa.otf']
function ensureTypst() { // engine boot for callers that need it before the first render (read view, exports)
  if (pvWorkerOk) return Promise.resolve()
  if (typstPm) return typstPm
  if (!pvEnsureWorker()) return Promise.reject(new Error(t('downloads.compilerLoading')))
  typstPm = new Promise((ok, bad) => {
    const t0 = Date.now()
    const tick = () => {
      if (pvWorkerOk) { typstPm = null; ok(); return }
      if (pvWorkerFail || Date.now() - t0 > 60000) {
        typstPm = null
        if (!typstWarned) { typstWarned = true; console.warn(t('downloads.compilerLoading')) }
        bad(new Error(t('downloads.compilerLoading')))
        return
      }
      setTimeout(tick, 100)
    }
    tick()
  })
  return typstPm
}
setTimeout(() => {
  if (!typstReady()) $('cdnLine').style.display = 'block'
  else $('cdnLine').style.display = 'none'
}, 5000)
function updExports() {
  const r = typstReady(), tip = r ? '' : t('preview.stillLoading')
  for (const id of ['dlPdf', 'dlSvg']) { const b = $(id); if (!b) continue; b.disabled = !r; b.title = r ? b.getAttribute('aria-label') : tip }
}
const updExportsT = setInterval(() => { updExports(); if (typstReady()) clearInterval(updExportsT) }, 2000)
function pvEnsureWorker() { // compile worker (Blob URL: no shell/backend change needed, CSP allows worker-src blob:)
  if (pvWorker || pvWorkerFail) return pvWorker
  let w = null
  try {
    w = new Worker(URL.createObjectURL(new Blob([PV_WORKER_SRC], { type: 'text/javascript' })), { type: 'module' })
  } catch (e) { pvWorkerFail = true; return null } // no Worker (exotic browser): render shows the error
  pvWorker = w
  w.onmessage = e => {
    const m = e.data || {}
    if (m.kind === 'ready') {
      if (m.fail) { // engine blocked (adblock, old browser): give up, render shows the error
        pvWorkerFail = true
        try { w.terminate() } catch (_) {}
        pvWorker = null; pvMapped = false
        for (const [, j] of pvJobs) j.bad(Object.assign(new Error(m.fail), { diags: m.diags }))
        pvJobs.clear()
      } else { pvWorkerOk = true; $('cdnLine').style.display = 'none'; updExports(); if (docId) render() }
      if (m.fail && docId) render() // worker dead on arrival: show the error without waiting for the watchdog
      return
    }
    if (m.kind !== 'done') return
    const j = pvJobs.get(m.id)
    if (!j) return
    pvJobs.delete(m.id)
    if (m.fail) j.bad(Object.assign(new Error(m.fail), { diags: m.diags, mapped: !!m.mapped, fontsApplied: !!m.fontsApplied }))
    else j.ok(m)
  }
  w.onerror = () => { // worker died: pending jobs fail into the error path. The first crashes get a fresh worker, repeated ones give up
    pvEnsureWorker.crashes = (pvEnsureWorker.crashes || 0) + 1
    if (pvEnsureWorker.crashes >= 3) pvWorkerFail = true
    try { w.terminate() } catch (_) {}
    pvWorker = null; pvWorkerOk = false; pvMapped = false; pvSentFontSig = '|'
    for (const [, j] of pvJobs) j.bad(new Error(t('preview.compileFailed')))
    pvJobs.clear()
    if (docId) render()
  }
  try { w.postMessage({ cmd: 'init', engine: location.origin + PV_ENGINE_JS, wasm: location.origin + PV_ENGINE_WASM, fonts: typstFonts.map(f => location.origin + f) }) } // blob workers resolve no relative/absolute paths: fully qualified or it 404s in the worker
  catch (e) { pvWorkerFail = true; try { w.terminate() } catch (_) {} pvWorker = null; return null }
  return pvWorker
}
function pvKill(w) { // a job that never answers (wasm trap, hung package fetch) must not block every later one: fresh worker on the next render
  try { w.terminate() } catch (_) {}
  if (pvWorker === w) { pvWorker = null; pvWorkerOk = false }
  pvMapped = false; pvSentFontSig = '|'
  if (docId) setTimeout(() => render(), 0)
}
let pvTail = Promise.resolve() // compile queue: one worker round-trip at a time (parallel resetShadow/compile races corrupt the shadow)
let pvSentFontSig = '|' // font signature last applied inside the worker (rebuilt only on change)
function pvCall(job, id) { // one compile round-trip (rejects into the render error path, keeps last good preview)
  return new Promise((ok, bad) => {
    pvTail = pvTail.then(() => new Promise(done => {
      if (id != null && id !== renderN) { done(); ok({ skip: true }); return } // stale: newer render queued, spare the worker (exports pass no id)
      const w = pvEnsureWorker()
      if (!w || pvWorkerFail || !pvWorkerOk) { done(); bad(new Error(t('preview.compileFailed'))); return }
      const message = { ...job, full: job.sig !== pvSentSig || !pvMapped }
      if (!message.full) delete message.files
      if (job.fontSig === pvSentFontSig) { delete message.serverFonts; delete message.projectFonts }
      let hang = 0
      pvJobs.set(job.id, {
        ok: m => { clearTimeout(hang); pvSentSig = job.sig; pvMapped = true; if (m.fontsApplied && job.fontSig != null) pvSentFontSig = job.fontSig; done(); ok(m) },
        bad: e => { // worker mapped the files before the content error: no full resend next keystroke
          clearTimeout(hang)
          if (e && e.mapped) { pvSentSig = job.sig; pvMapped = true } else pvMapped = false
          if (e && e.fontsApplied && job.fontSig != null) pvSentFontSig = job.fontSig
          done(); bad(e)
        }
      })
      hang = setTimeout(() => { if (pvJobs.has(job.id)) { pvJobs.delete(job.id); pvKill(w); done(); bad(new Error(t('preview.compileFailed'))) } }, 90000)
      try { w.postMessage(message) } catch (e) { clearTimeout(hang); pvJobs.delete(job.id); pvMapped = false; done(); bad(e) }
    }))
  })
}
function pvJob(msg, live) { // one non-compile round-trip (render, anchors, jumps) behind the compile queue, skipped when live() is false at dequeue
  return new Promise((ok, bad) => {
    pvTail = pvTail.then(() => new Promise(done => {
      if (live && !live()) { done(); ok(null); return }
      const w = pvEnsureWorker()
      if (!w || pvWorkerFail || !pvWorkerOk) { done(); bad(new Error(t('preview.compileFailed'))); return }
      const jid = ++pvJobN
      let hang = 0
      pvJobs.set(jid, { ok: m => { clearTimeout(hang); done(); ok(m) }, bad: e => { clearTimeout(hang); done(); bad(e) } })
      hang = setTimeout(() => { if (pvJobs.has(jid)) { pvJobs.delete(jid); pvKill(w); done(); bad(new Error(t('preview.compileFailed'))) } }, 30000)
      try { w.postMessage({ ...msg, id: jid }) } catch (e) { clearTimeout(hang); pvJobs.delete(jid); done(); bad(e) }
    }))
  })
}
async function pvExport(fmt) { // the open document as 'pdf' bytes or 'svg' text, from the same engine as the preview
  await ensureTypst()
  const main = activeFile ? shadow : getT()
  const pf = await pvFiles()
  if (!pf) throw new Error(t('preview.compileFailed'))
  const rf = await collectRenderFonts(main)
  const m = await pvCall({ cmd: 'export', fmt, id: ++pvJobN, main, mainPath: docMain(), sig: pf.sig,
    files: [...fileCache].map(([n, c]) => ({ name: n, bytes: c.bytes })),
    fontSig: rf.fontSig, serverFonts: rf.serverFonts, projectFonts: rf.projectFonts }, null)
  return fmt === 'svg' ? m.svg : m.pdf
}
async function pvStandalone(text) { // a text without project files (read view), base fonts only: { pdf, pages }. Later render jobs draw its pages
  await ensureTypst()
  try {
    const m = await pvJob({ cmd: 'standalone', main: String(text || ''), fontSig: 'standalone', serverFonts: [], projectFonts: [] })
    return m && { pdf: m.pdf, pages: m.pages }
  } finally { pvMapped = false; pvSentFontSig = '|' } // the worker dropped the project files and fonts: the next preview job maps them again
}
let typstT0 = 0 // load start: hint only on real stall, not on slow net
function noteCompiler(preview) { // hint instead of endless rendering note (only on stall)
  if (!typstT0) typstT0 = Date.now()
  $('cdnLine').style.display = 'block'
  if (++cmpWait >= 8 && Date.now() - typstT0 > 25000 && !preview.querySelector('.pvPage[data-done], canvas')) {
    preview.innerHTML = '<p class="empty">' + t('preview.needsInternet') + ' <button>' + t('preview.tryAgain') + '</button></p>'
    preview.querySelector('button').onclick = () => render()
  }
}
setInterval(() => { // watchdog: dead render (init race, dropped retry) heals itself
  if (docId && !tplName && lastInfra && !$('preview').querySelector('.pvPage[data-done], canvas')) render()
}, 3000)
const fileCache = new Map() // project path -> {version, bytes}: reload only on change
function queueRender() { clearTimeout(renderT); renderT = setTimeout(render, RENDER_MS) } // short debounce: incremental compiles are cheap, stale ones are skipped in pvCall
async function pvFiles() { // stale list after a co-editor deleted a file: refresh once, then compile without it
  try { return await pvFilesOnce() } catch (e) {
    if (!e || e.status !== 404) throw e
    filesDirty = true
    if (e.fileName) { lastFiles = lastFiles.filter(f => f.path !== e.fileName); fileCache.delete(e.fileName) } // the dead file stays out even when the list refresh fails (429/offline): no endless 404 loop
    return pvFilesOnce()
  }
}
async function loadProjectFiles(force) { // the project file list (compile root of the open document); false = superseded
  if (!docId || !docProject) return true
  if (!force && !filesDirty && Date.now() - filesAt < FILES_TTL) return true // list only when changed/stale, not per keystroke
  const id = docId, epoch = openN, n = ++filesLoadN
  let r
  try { r = await api('GET', `/api/projects/${docProject}/files`) }
  catch (e) { console.warn('file list stale, using cache', e); return id === docId && epoch === openN } // 429/offline: reuse lastFiles, no wipe
  if (id !== docId || epoch !== openN || n !== filesLoadN) return false
  lastFiles = r.files; docResReadonly = r.readonly !== false
  filesDirty = false; filesAt = Date.now()
  const sig = docResReadonly + '|' + lastFiles.map(f => f.path + ':' + f.version).join('|')
  if (sig !== lastMedia) { lastMedia = sig; renderMediaChips(lastFiles); tabSig = ''; queueTabs(); globalThis.zoteroFollowTab?.() } // manager chips and tabs only on change
  return true
}
let filesLoadN = 0
async function pvFilesOnce() { // file list + bytes + bib keys (no compiler mapping: worker preview and main-thread export share it)
  const myDoc = docId, epoch = openN
  if (!myDoc) return null
  if (!await loadProjectFiles() || myDoc !== docId || epoch !== openN) return null
  const files = lastFiles, project = docProject
  const seen = new Set()
  await Promise.all(files.map(async f => { // parallel: no serial fetch for many files
    seen.add(f.path)
    const c = fileCache.get(f.path)
    if (!(c && f.path === activeFile && (tabDirty || liveTab(f.path))) && (!c || c.version !== f.version)) { // an unsaved draft is cached by its live text: no refetch per keystroke
      let rr
      for (let attempt = 0; attempt < 2; attempt++) {
        try {
          rr = await fetch(fileUrl(f.path, project))
          if (rr.ok || rr.status < 500 || attempt) break
        } catch (e) { if (attempt) throw e }
        await new Promise(resolve => setTimeout(resolve, 500)) // one retry for network/server failures, never loop on denied/missing files
        if (myDoc !== docId || epoch !== openN) return
      }
      if (myDoc !== docId || epoch !== openN) return // next doc: drop, never fill its cache (nor evict from its list)
      if (!rr.ok) {
        const message = t('preview.fileLoadFailed', { name: f.path, status: rr.status })
        throw Object.assign(new Error(message), { status: rr.status, fileName: f.path, diags: [{ severity: 'error', message }] }) // never compile with a missing or outdated input
      }
      const bytes = new Uint8Array(await rr.arrayBuffer())
      if (myDoc !== docId || epoch !== openN) return
      const now = fileCache.get(f.path)
      if (now && now !== c || f.path === activeFile && (tabDirty || (c && liveTab(f.path)))) return // server bytes must not replace the live draft, nor bytes written while this fetch ran
      fileCache.set(f.path, { version: f.version, bytes })
      // All current inputs must survive until compilation; prune removed files below.
    }
  }))
  if (myDoc !== docId || epoch !== openN) return null // switched or reopened mid-fetch: the cache may be half filled, never compile it
  for (const k of [...fileCache.keys()]) if (!seen.has(k)) fileCache.delete(k)
  const sig = myDoc + '\u0002' + docMain() + '\u0002' + [...fileCache].map(([n, c]) => pvFileSig(n, c)).join('|')
  if (sig !== pvBibSig) { // files changed: recollect #cite sources once
    pvBibSig = sig
    bibKeys = []
    const bibSeen = new Set()
    const collect = txt => {
      try {
        for (const m of String(txt).matchAll(/@\w+\s*\{\s*([^,\s}]+)/g))
          if (!bibSeen.has(m[1])) { bibSeen.add(m[1]); bibKeys.push(m[1]) }
      } catch (e) {}
    }
    const dec = new TextDecoder()
    for (const [n, c] of fileCache) {
      if (!/\.bib$/i.test(n)) continue
      try { collect(dec.decode(c.bytes)) } catch (e) {}
    }
  }
  updateProjectFontMeta()
  return { sig, doc: myDoc }
}
const pvStale = (id, myDoc, myTplName) => id < shownN || myDoc !== docId || myTplName !== tplName // a newer result is on screen: drop older work
const pvDecoded = new WeakMap() // bytes -> decoded text
function pvSrcList() { // live source texts for honest cross-file anchors: [{key, text}]
  const out = []
  try {
    out.push({ key: '', text: activeFile ? shadow : getT() })
    const dec = new TextDecoder()
    for (const [n, c] of fileCache) {
      if (!/\.(typ|bib|csv)$/i.test(n) || n === activeFile) continue
      if (!c || !c.bytes || c.bytes.length > 262144) continue
      try {
        let text = pvDecoded.get(c.bytes) // decoded once per cached file: sync asks for every source several times per cursor move
        if (text == null) { text = dec.decode(c.bytes); pvDecoded.set(c.bytes, text) }
        out.push({ key: n, text })
      } catch (e) {}
    }
    if (activeFile && !out.some(s => s.key === activeFile)) out.push({ key: activeFile, text: getT() })
  } catch (e) {}
  return out
}
let pvPageInfo = [], pvSessGen = 0 // pages of the document on screen ({w, h, hash} in points) and the render that owns them
const pvMetaByHash = new Map() // page hash -> anchors from the engine (points, page-relative)
let pvMetaVer = 0 // bumped whenever page anchors change (span sync memos)
let pvSrcFresh = [] // per page: its source offsets come from the latest compile (unchanged pages keep older offsets until the idle refresh)
const pvSameLayout = info => pvSlots.length === info.length && pvSlots[0] && pvSlots[0].isConnected &&
  info.every((v, k) => +pvSlots[k].dataset.w === v.w && Math.abs(+pvSlots[k].dataset.r - v.h / v.w) < 1e-9)
const pvKey = (hash, ppp) => hash + '@' + ppp
window.__pvTexts = () => pvTexts // test hook: engine anchors of the pages on screen
function pvEngineDown(preview) { // no worker or no engine: say so instead of a blank pane
  lastInfra = true
  if (preview.querySelector('.pvPage[data-done]')) return
  preview.innerHTML = '<p class="empty">' + t('preview.engineFailed') + ' <button>' + t('preview.tryAgain') + '</button></p>'
  preview.querySelector('button').onclick = () => { pvWorkerFail = false; pvEnsureWorker.crashes = 0; render() }
}
function pvVisibleNeeds(margin) { // connected slots near the viewport -> render requests (the worker skips pages whose hash still matches)
  const pv = $('preview'), out = []
  if (!pv || !pvSlots.length || !pvSlots[0].isConnected) return out
  const pr = pv.getBoundingClientRect(), pad = (margin || 0) * pr.height
  pvSlots.forEach((sl, i) => {
    const r = sl.getBoundingClientRect(), info = pvPageInfo[i]
    if (!info || r.bottom < pr.top - pad || r.top > pr.bottom + pad) return
    const ppp = pvRaster(info), key = sl.dataset.key || ''
    out.push({ i, ppp, have: sl.dataset.done && key.endsWith('@' + ppp) ? key.slice(0, key.lastIndexOf('@')) : '' })
  })
  return out
}
function pvApplyBitmap(b) { // one rendered page -> its slot (same backing size: paint over, else swap a new canvas)
  const sl = pvSlots[b.i], info = pvPageInfo[b.i]
  if (!sl || !info || info.hash !== b.hash) { try { b.bmp.close() } catch (e) {} return false } // a newer compile changed this page
  const old = sl.firstChild
  if (sl.dataset.done && old && old.width === b.bmp.width && old.height === b.bmp.height) {
    const g = old.getContext('2d')
    g.clearRect(0, 0, old.width, old.height) // a page without fill would show the old text through the new
    g.drawImage(b.bmp, 0, 0)
    old.dataset.s = b.ppp
  }
  else {
    const c = document.createElement('canvas')
    c.width = b.bmp.width; c.height = b.bmp.height
    c.getContext('2d').drawImage(b.bmp, 0, 0)
    c.dataset.s = b.ppp
    c.setAttribute('role', 'img'); c.setAttribute('aria-label', t('preview.pageLabel', { n: b.i + 1 }))
    pvFitCanvas(c) // CSS size only, not canvas.width
    if (old) sl.replaceChild(c, old); else sl.prepend(c)
  }
  try { b.bmp.close() } catch (e) {}
  sl.dataset.key = pvKey(b.hash, b.ppp)
  sl.dataset.done = '1'
  delete sl.dataset.retry
  return true
}
function pvConvMeta(raw, i) { // engine anchors (points) -> the viewport-unit shapes the sync code reads
  const info = pvPageInfo[i], S = pvScale, vw = info.w * S, vh = info.h * S
  const texts = (raw.texts || []).map(t => {
    const x0 = t.x * S, w = t.w * S, h = t.size * S, y0 = t.y * S, ang = t.angle || 0
    const src = t.src ? { key: keyForPath('/' + t.src[0]), path: t.src[0], at: t.src[1] } : null
    return { s: t.s, x: x0 + w / 2, x0, w, h, y: y0 - h / 2, y0, ang, vw, vh, rot: Math.abs(ang) >= 0.01, fam: t.font || '', src }
  })
  const links = []
  for (const L of raw.links || []) {
    const box = { x0: L.x0 * S, y0: L.y0 * S, x1: L.x1 * S, y1: L.y1 * S, vw, vh }
    if (box.x1 - box.x0 < 1 || box.y1 - box.y0 < 1) continue // invisible/degenerate: never a click target
    if (L.url && PV_LINK_SCHEME.test(L.url)) links.push({ ...box, url: L.url })
    else if (L.dest) { const dh = (pvPageInfo[L.dest.page] || info).h; links.push({ ...box, dest: { page: L.dest.page, top: dh - L.dest.y, left: L.dest.x } }) } // top: points from the page bottom, like a PDF destination
  }
  const imgs = (raw.images || []).map(m => ({ x0: m.x0 * S, y0: m.y0 * S, x1: m.x1 * S, y1: m.y1 * S, w: (m.x1 - m.x0) * S, h: (m.y1 - m.y0) * S, id: String(m.id), sig: String(m.id), vw, vh }))
  return { texts, links, imgs }
}
function pvSetMeta(i, raw, fresh) {
  const c = pvConvMeta(raw, i)
  pvTexts[i] = c.texts; pvLinks[i] = c.links; pvImgs[i] = c.imgs
  pvTextDone[i] = true; pvSrcFresh[i] = !!fresh
  pvMetaVer++
  pvPaintLinks(pvSlots[i], i)
}
function pvApplyMeta(prev, scaleChanged, fresh) { // anchors for every page right after the compile. fresh: meta this compile computed, by page index
  const n = pvPageInfo.length
  for (const arr of [pvTexts, pvLinks, pvImgs, pvTextDone, pvSrcFresh]) arr.length = n
  for (let i = 0; i < n; i++) {
    if (pvTexts[i] == null) pvTexts[i] = []
    if (pvLinks[i] == null) pvLinks[i] = []
    if (pvImgs[i] == null) pvImgs[i] = []
    const h = pvPageInfo[i].hash, same = prev && prev[i] && prev[i].hash === h
    if (fresh && fresh[i]) { pvSetMeta(i, fresh[i], true); continue } // by index: two identical pages share a hash, not their source offsets
    if (same && !scaleChanged && pvTextDone[i]) { pvSrcFresh[i] = false; continue } // unchanged page: offsets may have moved, the idle refresh fixes them
    const raw = pvMetaByHash.get(h)
    if (raw) pvSetMeta(i, raw, false) // cached from an older compile: the idle refresh renews its offsets
    else { pvTextDone[i] = false; pvSrcFresh[i] = false }
  }
  const keep = new Set(pvPageInfo.map(p => p.hash))
  for (const k of [...pvMetaByHash.keys()]) if (!keep.has(k)) pvMetaByHash.delete(k)
}
function pvApplyOutline(list, id) { // headings with their page and height, straight from the compiler
  const min = Math.min(...(list || []).map(o => o.depth || 0))
  pvOutline = (list || []).map(o => ({ title: String(o.title || ''), page: o.page, depth: (o.depth || 0) - (isFinite(min) ? min : 0),
    top: ((pvPageInfo[o.page] || {}).h || 0) - o.y, src: o.src ? { key: keyForPath('/' + o.src[0]), at: o.src[1] } : null }))
  pvOutlineGen = id
  try { paintOutline() } catch (e) {}
}
const PV_META_MS = 300 // quiet time before unchanged pages get fresh source offsets
let pvMetaT = 0
function pvMetaSoon(id) {
  clearTimeout(pvMetaT)
  pvMetaT = setTimeout(async () => {
    if (id !== shownN || id !== renderN) return
    const want = []
    for (let i = 0; i < pvPageInfo.length; i++) if (!pvSrcFresh[i] || !pvTextDone[i]) want.push(i)
    if (!want.length) return
    let m = null
    try { m = await pvJob({ cmd: 'meta', pages: want }, () => id === shownN && id === renderN) } catch (e) { return }
    if (!m || id !== shownN) return
    for (const k in m.meta) {
      const i = +k, h = m.pages[i] && m.pages[i].hash
      if (!h || !pvPageInfo[i] || pvPageInfo[i].hash !== h) continue
      pvMetaByHash.set(h, m.meta[k])
      pvSetMeta(i, m.meta[k], true)
    }
    if (syncMiss) queueSyncPv() // a sync that ran before the page text was indexed: retry once it is
    if (syncEdMiss) { syncEdMiss = false; queueSyncEd() }
  }, PV_META_MS)
}
async function render() {
  const id = ++renderN, preview = $('preview'), myDoc = docId, myTplName = tplName, myEpoch = openN
  const mySynced = !!window.__docSynced // read before the text: a render of the empty pre-sync buffer must not use up the saved scroll spot
  if (!myDoc || myTplName) return
  pvBar() // zoom pill extras once (needs consts from later files)
  if (pvWorkerFail || !pvEnsureWorker()) { pvEngineDown(preview); return }
  if (!pvWorkerOk) { noteCompiler(preview); lastInfra = true; return } // worker boots: ready-handler re-renders
  cmpWait = 0; typstT0 = 0; $('cdnLine').style.display = 'none'
  let wDiags = null
  try {
    const main = window.changeSession ? sessionMainText() : activeFile ? shadow : getT() // file tab: preview still compiles the document text
    const pf = await pvFiles()
    if (!pf) { if (myEpoch === openN && myDoc === docId) queueRender(); return } // a resource poll superseded the list load: retry, no other render would
    if (pvStale(id, myDoc, myTplName)) return // stale: skip wasted compile
    const rf = await collectRenderFonts(main)
    if (pvStale(id, myDoc, myTplName)) return
    const job = { cmd: 'work', id: ++pvJobN, main, mainPath: docMain(), sig: pf.sig,
      files: [...fileCache].map(([n, c]) => ({ name: n, bytes: c.bytes })),
      fontSig: rf.fontSig, serverFonts: rf.serverFonts, projectFonts: rf.projectFonts,
      known: [...pvMetaByHash.keys()], render: pvVisibleNeeds(0) } // visible pages ride along: one round-trip per keystroke
    const m = await pvCall(job, id) // compile and draw off the main thread: typing stays fluid
    if (!m || m.skip) return
    wDiags = m.diags
    const info = m.pages || []
    for (const k in m.meta || {}) if (info[k]) pvMetaByHash.set(info[k].hash, m.meta[k])
    if (pvStale(id, myDoc, myTplName)) { for (const b of m.bitmaps || []) try { b.bmp.close() } catch (e) {} return }
    const n = info.length
    if (!n) throw new Error(t('preview.compileFailed'))
    const oldScale = pvScale
    pvScale = n > 60 ? 1 : n > 25 ? 1.4 : 2 // layout scale of the text anchors (viewport units)
    const prev = pvPageInfo
    pvPageInfo = info
    if (pvSameLayout(info)) { // same pages: repaint in place, unchanged pages keep their pixels
      shownN = id; pvSessGen = id
      pvApplyMeta(prev, oldScale !== pvScale, m.meta)
      for (const b of m.bitmaps || []) pvApplyBitmap(b)
      pvWatch(null, id, myDoc, myTplName)
      for (const sl of pvSlots) if (sl.dataset.done) pvDraw(sl, id).catch(() => {})
      if (mySynced) scrollApplyPreview() // the first synced render may keep the layout of the empty pre-sync one
    } else {
      pvMetaGen = id
      pvPageSize = { width: info[0].w, height: info[0].h }
      pvModeApply() // width/page zoom follows current layout
      pvTexts = []; pvTextDone = []; pvLinks = []; pvImgs = []; pvSrcFresh = []
      pvSlots = info.map((v, k) => {
        const sl = document.createElement('div')
        sl.className = 'pvPage'; sl.dataset.page = k + 1; sl.dataset.r = v.h / v.w; sl.dataset.w = v.w
        sl.style.width = pvCssW(v.w) + 'px'; sl.style.height = pvCssW(v.h) + 'px'
        const c = document.createElement('canvas')
        c.width = 16; c.height = 16 // blank until rasterized: slot keeps layout, backing stays tiny
        pvBlank(c)
        sl.appendChild(c)
        return sl
      })
      pvSessGen = id
      pvApplyMeta(null, true, m.meta)
      for (const b of m.bitmaps || []) pvApplyBitmap(b) // pages drawn for the old layout still fit when their hash and size match
      const a0 = pvAnchorRead(preview) // rough anchor: which pages will be in view after the swap
      const first = a0.page >= 0 ? Math.min(a0.page, n - 1) : 0, hv = Math.max(1, Math.ceil(preview.clientHeight / Math.max(1, parseFloat(pvSlots[0].style.height) || 600)) + 1)
      const pre = []
      for (let k = first; k < Math.min(n, first + hv + 1); k++) pre.push(pvDraw(pvSlots[k], id, true).catch(() => {})) // no blank flash: visible pages are ready before the old ones go
      await Promise.all(pre)
      if (pvStale(id, myDoc, myTplName) || id !== pvSessGen) return
      const anchor = pvAnchorRead(preview)
      shownN = id
      preview.replaceChildren(...pvSlots)
      pvAnchorBack(preview, anchor)
      if (mySynced) scrollApplyPreview() // first synced render of a reopened doc: back to its saved page + offset (a pre-sync render shows the empty buffer)
      pvWatch(null, id, myDoc, myTplName) // visible pages (+ buffer) rasterize, far ones evict
    }
    pvApplyOutline(m.outline, id)
    preview.dataset.shown = String(id) // render generation on screen (slots persist across renders)
    clearErr() // running again: clear marks
    cmpWarns = (wDiags || []).filter(d => d && d.severity === 'warning'); if (cmpWarns.length) paintErr()
    lastInfra = false
    if (syncMiss) queueSyncPv()
    pvMetaSoon(id)
  } catch (e) {
    if (!pvStale(id, myDoc, myTplName) && id >= pvMetaGen) { // error: keep last render, red lines, never wrong empty text
      cmpDiags = ((e && e.diags) || wDiags || []).filter(d => d && d.severity === 'error'); paintErr()
      const firstMsg = (errLines[0] && errLines[0].msg || '').split('\n')[0].slice(0, 200)
      const lined = errLines.some(e => e.line)
      if (!$('preview').querySelector('.pvPage[data-done]')) {
        const p = el('p', 'empty') // real message, not generic: package errors live in other files
        p.append(document.createTextNode(firstMsg ? t('preview.couldNotRender', { msg: firstMsg }) : t('preview.couldNotRenderBare')))
        const btn = el('button', null, t('preview.tryAgain')); btn.onclick = () => render(); p.appendChild(btn)
        if (pvObs) pvObs.disconnect()
        pvSlots = []; pvPageSize = null
        $('preview').replaceChildren(p)
        if (firstMsg) { if (navigator.onLine !== false) toast(t('preview.typstError', { msg: firstMsg.slice(0, 140) })) } // offline: inline message suffices, no toast spam
        else if (navigator.onLine !== false) toast(t('preview.loadFailed'), () => render())
      } else if (errLines.length && !lined && errKey !== lastErrToast && navigator.onLine !== false) { lastErrToast = errKey; toast(t('preview.typstError', { msg: firstMsg.slice(0, 140) })) } // line errors: red marks + badge suffice, no toast per keystroke
      lastInfra = !errLines.length && !$('preview').querySelector('.pvPage[data-done]') // infra (not content): watchdog retries
    }
  }
}
function pvCssW(w) { return w * pvZoom / 100 } // css px at current zoom (backing/pvScale = true size)
function pvBlank(c) { c.style.width = '100%'; c.style.height = '100%' } // unrasterized: fill the slot (white page look)
function pvFitCanvas(c) { // CSS size from zoom, scale-aware (sizeCanvas in 90-settings assumes scale 2)
  const s = +c.dataset.s || pvScale
  c.style.width = (c.width / s * pvZoom / 100) + 'px'
  c.style.maxWidth = 'none' // none: zoom may exceed container, preview scrolls
  c.style.height = 'auto'
}
const PV_RASTER_MAX_PX = 12e6 // backing pixels per page canvas
function pvRaster(v) { // device pixels per point: zoom times devicePixelRatio, capped per page (rounded: equal requests share a cache key)
  const w = v.w != null ? v.w : v.width, h = v.h != null ? v.h : v.height
  const want = pvZoom / 100 * (window.devicePixelRatio || 1)
  const cap = Math.sqrt(PV_RASTER_MAX_PX / Math.max(1, w * h))
  return Math.round(Math.max(0.5, Math.min(want, cap)) * 100) / 100
}
const pvDrawQ = new Map() // slot index -> resolvers of draws waiting for the next batched render job
function pvDropPages() { // leaving a document: no page state, queued draw or late bitmap may reach the next one
  for (const q of pvDrawQ.values()) for (const r of q) r.ok()
  pvDrawQ.clear(); pvMetaByHash.clear()
  pvPageInfo = []; pvSrcFresh = []; pvImgs = []; pvSessGen = -1
}
let pvDrawFlushing = false
function pvDraw(slot, id, detached) { // queue one slot for the next render job (visible pages go in one batch)
  if ((!detached && !slot.isConnected) || id !== pvSessGen) return Promise.resolve()
  const i = +slot.dataset.page - 1, info = pvPageInfo[i]
  if (!info || pvSlots[i] !== slot) return Promise.resolve()
  if (slot.dataset.done && slot.dataset.key === pvKey(info.hash, pvRaster(info))) return Promise.resolve() // same page at the same scale: nothing to do
  return new Promise((ok, bad) => {
    const q = pvDrawQ.get(i) || []
    q.push({ ok, bad })
    pvDrawQ.set(i, q)
    if (!pvDrawFlushing) { pvDrawFlushing = true; Promise.resolve().then(pvFlushDraws) }
  })
}
async function pvFlushDraws() {
  pvDrawFlushing = false
  const gen = pvSessGen, batch = [...pvDrawQ]
  pvDrawQ.clear()
  if (!batch.length) return
  const req = []
  for (const [i] of batch) { const info = pvPageInfo[i]; if (info) { req.push({ i, ppp: pvRaster(info) }); if (pvSlots[i]) pvSlots[i].dataset.busy = '1' } }
  try {
    const m = await pvJob({ cmd: 'render', pages: req }, () => gen === pvSessGen)
    for (const b of (m && m.bitmaps) || []) { if (gen === pvSessGen) pvApplyBitmap(b); else try { b.bmp.close() } catch (e) {} }
    for (const [, q] of batch) for (const r of q) r.ok()
  } catch (e) {
    for (const [, q] of batch) for (const r of q) r.bad(e)
  } finally {
    for (const [i] of batch) { const sl = pvSlots[i]; if (sl) { delete sl.dataset.busy; if (sl.isConnected) pvSweep() } }
  }
}
function pvEvict(slot) { // free backing of far pages (slot keeps layout, text anchors stay for sync)
  if (!slot.dataset.done || slot.dataset.busy) return
  delete slot.dataset.done
  delete slot.dataset.key
  const c = slot.firstChild
  if (c) { c.width = 16; c.height = 16; pvBlank(c) }
}
function pvSweep() {
  if (window.Present?.isOn()) return // evict rasterized slots far outside the viewport
  if (!pvSlots.length) return
  const pv = $('preview'), pr = pv.getBoundingClientRect(), pad = 2 * pr.height
  for (const s of pvSlots) {
    if (!s.dataset.done || s.dataset.busy) continue
    const r = s.getBoundingClientRect()
    if (r.bottom < pr.top - pad || r.top > pr.bottom + pad) pvEvict(s)
  }
}
function pvWatch(doc, id, myDoc, myTplName) { // draw on scroll into view (+2 viewports buffer), sweep the rest
  if (pvObs) pvObs.disconnect()
  pvObs = new IntersectionObserver(es => {
    if (id !== pvSessGen || (myDoc !== undefined && (myDoc !== docId || myTplName !== tplName))) return
    for (const en of es) if (en.isIntersecting) pvDraw(en.target, id).catch(() => {})
    pvSweep()
  }, { root: $('preview'), rootMargin: '200% 0' + 'px' }) // string split: one literal with space+letters trips check_i18n
  for (const s of pvSlots) pvObs.observe(s)
}
function pvImgBoxes() { // stable images in reading order: a logo repeated at the same spot on many pages is decoration
  const out = []
  for (let pi = 0; pi < pvImgs.length; pi++) for (const b of pvImgs[pi] || []) {
    if (!b.id || pvImgRepeat(pi, b)) continue
    out.push({ ...b, page: pi })
  }
  out.sort((a, b) => a.page - b.page || a.y0 - b.y0 || a.x0 - b.x0)
  return out
}
function pvImgRepeat(pi, b) { // same size and spot on another page: header/footer decoration (ids differ per page)
  for (let k = 0; k < pvImgs.length; k++) {
    if (k === pi) continue
    const hit = (pvImgs[k] || []).some(o => (!b.sig || !o.sig || b.sig === o.sig) // content equal; no fingerprint: geometry only
      && Math.abs(o.x0 - b.x0) <= 2 && Math.abs(o.y0 - b.y0) <= 2 && Math.abs(o.w - b.w) <= 2 && Math.abs(o.h - b.h) <= 2)
    if (hit) return true
  }
  return false
}
const PV_LINK_SCHEME = /^(https?|mailto):/i // only schemes a browser tab may open safely from a PDF
function pvPaintLinks(slot, pi) { // percent boxes: zoom and relayout need no update, browser does hit testing
  if (!slot) return
  const old = slot.querySelector('.pvLinks')
  if (old) old.remove()
  const links = pvLinks[pi] || []
  if (!links.length) return
  const box = document.createElement('div')
  box.className = 'pvLinks'
  links.forEach((L, i) => {
    const a = document.createElement('a')
    a.style.left = (L.x0 / L.vw * 100) + '%'
    a.style.top = (L.y0 / L.vh * 100) + '%'
    a.style.width = ((L.x1 - L.x0) / L.vw * 100) + '%'
    a.style.height = ((L.y1 - L.y0) / L.vh * 100) + '%'
    if (L.url) { a.href = L.url; a.target = '_blank'; a.rel = 'noopener noreferrer'; a.title = L.url }
    else { // internal destination: scrolls the preview, and click sync takes the source along
      a.href = '#'; a.title = t('preview.linkPage', { n: L.dest.page + 1 })
      a.dataset.pvLink = String(i)
    }
    a.setAttribute('aria-label', a.title)
    box.appendChild(a)
  })
  slot.appendChild(box)
}
const scrollAnims = new WeakMap() // one animation per element: a jump and a follow never fight
const selfTops = new WeakMap() // last scrollTop this app wrote per element (editor and preview)
let pvSelfTop = -1 // last preview scrollTop this app wrote: a user scroll differs and moves the editor
function pvSelfWrite(el) {
  if (!el) return
  selfTops.set(el, el.scrollTop)
  if (el.id === 'preview') pvSelfTop = el.scrollTop
}
function smoothWrote(el) { // a scroll event caused by our own glide/follow, not by the reader
  const t = selfTops.get(el)
  return t != null && Math.abs((el.scrollTop || 0) - t) < 2
}
function smoothStop(el) {
  const a = scrollAnims.get(el)
  if (a) { cancelAnimationFrame(a.raf); scrollAnims.delete(el) }
}
function smoothScroll(el, y) { // jump: quintic in-out, one fixed duration so editor and preview arrive together
  const max = Math.max(0, el.scrollHeight - el.clientHeight)
  const target = Math.max(0, Math.min(max, y))
  const running = scrollAnims.get(el)
  if (running && running.jump && Math.abs(running.target - target) < 1) return // already flying there
  smoothStop(el)
  let calm = false
  try { calm = matchMedia('(prefers-reduced-motion: reduce)').matches } catch (e) {}
  const from = el.scrollTop, dy = target - from
  if (calm || Math.abs(dy) < 1) { el.scrollTop = target; pvSelfWrite(el); return }
  pvSelfWrite(el) // mark the start: a scroll event still in flight from before must not stop this animation
  const dur = 320, t0 = performance.now(), a = { jump: true, target, raf: 0 }
  const step = now => {
    if (!smoothWrote(el)) { scrollAnims.delete(el); return } // someone else moved it (reader, scrollbar, CM): their position wins
    const k = Math.min(1, (now - t0) / dur)
    el.scrollTop = from + dy * k * k * k * (k * (6 * k - 15) + 10) // smootherstep: no overshoot, no hard start
    pvSelfWrite(el)
    if (k < 1) a.raf = requestAnimationFrame(step)
    else scrollAnims.delete(el)
  }
  scrollAnims.set(el, a)
  a.raf = requestAnimationFrame(step)
}
function smoothFollow(el, y) { // cursor/scroll follow: new targets keep position and speed, so nothing restarts
  const max = Math.max(0, el.scrollHeight - el.clientHeight)
  const target = Math.max(0, Math.min(max, y))
  let calm = false
  try { calm = matchMedia('(prefers-reduced-motion: reduce)').matches } catch (e) {}
  if (calm) { smoothStop(el); el.scrollTop = target; pvSelfWrite(el); return }
  let a = scrollAnims.get(el)
  if (a && a.follow) { a.target = target; return }
  smoothStop(el)
  if (Math.abs(target - el.scrollTop) < 1) { el.scrollTop = target; pvSelfWrite(el); return }
  pvSelfWrite(el) // mark the start: a scroll event still in flight from before must not stop this follow
  a = { follow: true, target, v: 0, t: performance.now(), omega: 28, raf: 0 }
  const step = now => {
    if (!smoothWrote(el)) { scrollAnims.delete(el); return } // someone else moved it (reader, scrollbar, CM): their position wins
    const dt = Math.max(0.001, Math.min(0.05, (now - a.t) / 1000))
    a.t = now
    const x = el.scrollTop, c = x - a.target, e = Math.exp(-a.omega * dt)
    const nx = a.target + (c + (a.v + a.omega * c) * dt) * e
    a.v = (a.v - (a.v + a.omega * c) * a.omega * dt) * e
    el.scrollTop = nx
    pvSelfWrite(el)
    if (Math.abs(nx - a.target) < 0.5 && Math.abs(a.v) < 4) {
      el.scrollTop = a.target
      pvSelfWrite(el)
      scrollAnims.delete(el)
      return
    }
    a.raf = requestAnimationFrame(step)
  }
  scrollAnims.set(el, a)
  a.raf = requestAnimationFrame(step)
}
function pvScrollStop() { try { smoothStop($('preview')) } catch (e) {} } // any deliberate scroll wins over a jump still in flight
function pvScrollTo(pv, y) { smoothScroll(pv, y) }
const pvBox0 = $('preview') // guarded: unit tests slice this file with a bare $ stub
if (pvBox0 && pvBox0.addEventListener) pvBox0.addEventListener('wheel', pvScrollStop, { passive: true }) // user scroll wins over a jump animation
function pvGotoTarget(target) { // internal jump: destination page, refined by its top coordinate
  if (!target) return
  const pv = $('preview'), s = pvSlots[target.page]
  if (s) {
    const pr = pv.getBoundingClientRect(), sr = s.getBoundingClientRect()
    const hPt = +s.dataset.w * +s.dataset.r, cssH = parseFloat(s.style.height) || 0
    let y = 0
    if (target.top != null && hPt > 0 && cssH > 0) y = Math.max(0, Math.min(cssH, cssH * (1 - target.top / hPt))) // dest.top and hPt are both PDF points (slots come from a scale-1 viewport)
    pvScrollTo(pv, pv.scrollTop + sr.top - pr.top + y - pv.clientHeight * 0.12)
    return
  }
  const cv = pvCanvasList()[target.page] // fallback path: bare canvases, page top only
  if (!cv) return
  const pr = pv.getBoundingClientRect(), cr = cv.getBoundingClientRect()
  pvScrollTo(pv, pv.scrollTop + cr.top - pr.top - pv.clientHeight * 0.12)
}
function srcMask(t) { // document with raw blocks, URLs and comments blanked (newlines kept): structure regexes only see real markup
  const s = String(t), n = s.length, out = [], urlRe = /https?:\/\/[^\s`<]*/y // one pass, left to right: whatever opens first wins (a "/*" inside `raw` or a URL is no comment)
  const blank = (a, b) => s.slice(a, b).replace(/[^\n]/g, ' ')
  let from = 0, i = 0
  const cut = (a, b, text) => { out.push(s.slice(from, a), text); from = i = b }
  while (i < n) {
    const c = s.charCodeAt(i)
    if (c === 96) { // `
      let r = 1
      while (s.charCodeAt(i + r) === 96) r++
      if (r >= 3) { const e = s.indexOf('`'.repeat(r), i + r), end = e < 0 ? n : e + r; cut(i, end, blank(i, end)); continue }
      if (r === 2) { cut(i, i + 2, '  '); continue }
      const nl = s.indexOf('\n', i), lim = nl < 0 ? n : nl, e = s.indexOf('`', i + 1)
      if (e > 0 && e < lim) { cut(i, e + 1, blank(i, e + 1)); continue }
      i += r; continue
    }
    if (c === 104) { // h: a lowercase http(s) URL is one literal token, no markup or comment starts inside
      urlRe.lastIndex = i
      const m = urlRe.exec(s)
      if (m) { cut(i, i + m[0].length, ' '.repeat(m[0].length)); continue }
    } else if (c === 47) { // /
      const d = s.charCodeAt(i + 1)
      if (d === 42) { const e = s.indexOf('*/', i + 2), end = e < 0 ? n : e + 2; cut(i, end, blank(i, end)); continue }
      if (d === 47) { const e = s.indexOf('\n', i), end = e < 0 ? n : e; cut(i, end, ' '.repeat(end - i)); continue } // only lowercase http(s) is a URL, every other // is a comment
    }
    i++
  }
  out.push(s.slice(from))
  return out.join('')
}
function srcHeadings(t) { // source headings outside raw blocks/comments (line, level, raw title)
  const lines = String(t).split('\n'), mask = srcMask(t).split('\n'), out = []
  for (let i = 0; i < lines.length && i < mask.length; i++) {
    const m = mask[i].match(/^(=+)\s+/)
    if (!m) { // #heading(level: 2)[Title] is a heading too: it has a bookmark, a page and a place in the section chain
      const fm = mask[i].match(/^\s*#heading\s*(?:\(([^()]*)\))?\s*\[/)
      const body = fm && lines[i].match(/^\s*#heading\s*(?:\([^()]*\))?\s*\[(.*)\]\s*(?:\/\/.*)?$/)
      if (body && body[1].trim()) out.push({ line: i + 1, level: Math.max(1, +((fm[1] || '').match(/level\s*:\s*(\d+)/) || [0, 1])[1]), title: body[1].trim() })
      continue
    }
    const L = lines[i], pre = (L.match(/^=+\s+/) || m)[0].length, urls = [...L.matchAll(/https?:\/\/[^\s`<]*/g)].map(u => [u.index, u.index + u[0].length]) // raw prefix: the mask turns a leading `raw` title into blanks the prefix would swallow
    let end = L.length // a trailing "// TODO" is a comment, not part of the title (URLs keep their slashes)
    for (let k = pre; k < L.length - 1; k++) {
      if (L[k] === '/' && L[k + 1] === '/' && mask[i][k] === ' ' && !urls.some(([a, b]) => k >= a && k < b)) { end = k; break }
    }
    out.push({ line: i + 1, level: m[1].length, title: L.slice(pre, end).trimEnd() })
  }
  return out
}
function pvOlNorm(s) { return syncPlain(String(s)).replace(/^\d+(?:\s+\d+)*\s+/, '') } // heading text: no labels/markup, no "1.2 "
function pvOlBare(s) { return pvOlNorm(s).replace(/^(?:\d+(?:\s+\d+)*|[a-z]|[ivxlcdm]+)\s+/, '') } // also letters/roman: template numbering
function pvOlMatch(text, from, anyGen) { // PDF bookmark index for a source heading, in document order; -1: not in the outline
  if (!pvOutline.length || (!anyGen && pvOutlineGen !== shownN)) return -1
  const want = pvOlNorm(text)
  if (!want) return -1
  for (let k = from; k < pvOutline.length; k++) if (pvOlNorm(pvOutline[k].title) === want) return k
  const bare = pvOlBare(text)
  for (let k = from; k < pvOutline.length; k++) if (bare && pvOlBare(pvOutline[k].title) === bare) return k
  return -1
}
let pvSecMemo = null // { doc, outline, gen, out }
function pvSections() { // source heading line -> PDF page, in document order (the anchor chain)
  if (pvOutlineGen !== shownN) return [] // outline of an older render: no pages it could honestly give
  const doc = typeof cm !== 'undefined' && cm && cm.state ? cm.state.doc : null // the same text, outline and render: the cursor and image/formula lookups ask many times per move
  if (doc && pvSecMemo && pvSecMemo.doc === doc && pvSecMemo.outline === pvOutline && pvSecMemo.gen === pvOutlineGen) return pvSecMemo.out
  const out = []
  let at = 0
  for (const h of srcHeadings(getT())) {
    const k = pvOlMatch(h.title, at)
    if (k < 0) continue
    at = k + 1
    out.push({ line: h.line, page: pvOutline[k].page, title: h.title })
  }
  if (doc) pvSecMemo = { doc, outline: pvOutline, gen: pvOutlineGen, out }
  return out
}
function pvSecAtLine(line) { // source line -> its section with inclusive page and line bounds
  const secs = pvSections()
  let i = -1
  for (let k = 0; k < secs.length && secs[k].line <= line; k++) i = k
  if (i < 0) return null
  const sec = secs[i], next = secs[i + 1] || null
  return { ...sec, endPage: next ? next.page : Math.max(0, pvTexts.length - 1), endLine: next ? next.line - 1 : Infinity }
}
function pvSecAtY(pi, y) { // preview point -> section: several headings share a page, so their height decides
  const secs = pvSections(), lines = getT().split('\n')
  let sec = null, next = null
  for (const s of secs) {
    if (s.page > pi) { next = s; break }
    if (s.page < pi) { sec = s; continue }
    const hit = syncAnchor(lines, s.line)
    if (!hit || hit.it.y <= y) sec = s
    else { next = s; break }
  }
  return { sec, next }
}
if (pvBox0 && pvBox0.addEventListener) pvBox0.addEventListener('click', e => { // internal PDF destination: external links open natively
  const a = e.target.closest ? e.target.closest('.pvLinks a[data-pv-link]') : null
  if (!a) return
  e.preventDefault() // hash href: never let a stale link layer touch the URL and the app scroll
  const slot = a.closest('.pvPage'), pi = slot ? +slot.dataset.page - 1 : -1
  const L = pi >= 0 ? (pvLinks[pi] || [])[+a.dataset.pvLink] : null
  if (!L || !L.dest) return
  pvGotoTarget(L.dest)
  pvSyncDest(L.dest) // follow mode: the editor moves to the same destination
})
function pvAnchorRead(pv) { // first visible slot + offset (scrollTop alone drifts when heights change)
  const pr = pv.getBoundingClientRect(), top = pv.scrollTop
  const slots = pv.querySelectorAll('.pvPage')
  for (let k = 0; k < slots.length; k++) {
    const r = slots[k].getBoundingClientRect()
    if (r.bottom > pr.top + 1) return { top, page: k, off: r.top - pr.top }
  }
  return { top, page: -1, off: 0 } // no slots (first render, error text): keep scrollTop below
}
function pvAnchorBack(pv, a) {
  const slots = pv.querySelectorAll('.pvPage')
  if (a && a.page >= 0 && slots.length && a.page < slots.length) {
    const r = slots[a.page].getBoundingClientRect(), pr = pv.getBoundingClientRect()
    pv.scrollTop += (r.top - pr.top) - a.off
  } else if (a) pv.scrollTop = Math.min(a.top, Math.max(0, pv.scrollHeight - pv.clientHeight))
  pvSelfWrite(pv)
}
// --- Per-document scroll memory: editor + preview spot, this browser/device only ---
const SCROLL_KEY = 'typst_scroll' // localStorage stays on this device: another machine keeps its own spots
const SCROLL_MAX = 200 // bounded store: oldest documents fall out instead of growing forever
function scrollMap() { // read at every use: another tab may have saved a different document since load
  try {
    const s = JSON.parse(localStorage.getItem(SCROLL_KEY) || '{}')
    if (s && typeof s === 'object' && !Array.isArray(s)) return s
  } catch (e) {}
  return {}
}
let scrollRestore = null // loaded on open; editor and preview apply it once their content is ready
let scrollT = 0
const scrollNum = v => Number.isFinite(+v) ? +v : 0
function scrollRead(id) { // snapshot: a later save must not change the values this open restores
  const s = scrollMap()[id]
  if (!s || typeof s !== 'object') return null
  return { doc: id, epoch: 0, l: Math.max(1, scrollNum(s.l) || 1), lo: Math.max(0, scrollNum(s.lo)), p: s.p == null ? -1 : scrollNum(s.p), po: scrollNum(s.po), pt: Math.max(0, scrollNum(s.pt)), ed: false, pv: false }
}
function saveDocScroll() { // scroll, doc switch and pagehide write the latest spot: it survives reloads
  if (!docId || tplName || openedTrashed || !synced || window.suggestionDraft || window.changeSession) return // loading/trash/review: never overwrite a good spot with another buffer
  const pending = scrollRestore && scrollRestore.doc === docId ? scrollRestore : null
  const all = scrollMap() // merge with what another tab may have written: only this document changes below
  const prev = all[docId] && typeof all[docId] === 'object' ? all[docId] : {}
  const e = Object.assign({}, prev)
  if (!activeFile && cm.scrollDOM.clientHeight && (!pending || pending.edApplied)) { // file tab, hidden editor, or restore not yet painted: keep the saved spot
    const ed = cm.scrollDOM, block = cm.lineBlockAtHeight(ed.scrollTop)
    e.l = cm.state.doc.lineAt(block.from).number
    e.lo = Math.max(0, Math.round(ed.scrollTop - block.top))
  }
  const pv = $('preview')
  if (pv.clientHeight && pv.querySelector('.pvPage') && (!pending || pending.pv)) { // hidden/empty/error preview or restore pending: keep the last good preview spot
    const a = pvAnchorRead(pv)
    e.p = a.page; e.po = Math.round(a.off); e.pt = Math.round(a.top)
  }
  e.t = Date.now()
  all[docId] = e
  const keys = Object.keys(all)
  if (keys.length > SCROLL_MAX) keys.sort((a, b) => scrollNum(all[a].t) - scrollNum(all[b].t)).slice(0, keys.length - SCROLL_MAX).forEach(k => delete all[k])
  try { localStorage.setItem(SCROLL_KEY, JSON.stringify(all)) } catch (e) {} // quiet: a lost scroll spot must never evict draft stashes
}
function queueDocScroll() {
  clearTimeout(scrollT)
  scrollT = setTimeout(saveDocScroll, 300) // one write after a scroll gesture, not per pixel
}
function scrollApplyEditor() { // after Yjs sync: line + offset survive edits above the saved spot
  const r = scrollRestore
  if (!r || r.doc !== docId || r.epoch !== openN || r.ed || activeFile || window.suggestionDraft || window.changeSession || (!synced && !openedTrashed)) return
  if (!cm.scrollDOM.clientHeight) return // read-only view: setView retries once the editor is visible
  r.ed = true
  const line = Math.max(1, Math.min(cm.state.doc.lines, r.l))
  const top = Math.max(0, cm.lineBlockAt(cm.state.doc.line(line).from).top + r.lo)
  requestAnimationFrame(() => {
    if (r.epoch !== openN || r.doc !== docId) return
    cm.scrollDOM.scrollTop = Math.min(top, Math.max(0, cm.scrollDOM.scrollHeight - cm.scrollDOM.clientHeight))
    pvSelfWrite(cm.scrollDOM) // restore, not a reader scroll: the saved preview spot must win
    r.edApplied = true
  })
}
function scrollApplyPreview() { // page + offset survive new page sizes and zoom changes
  const r = scrollRestore
  if (!r || r.doc !== docId || r.epoch !== openN || r.pv || window.suggestionDraft || window.changeSession) return
  const pv = $('preview')
  if (!pv.clientHeight) return // editor-only view: setView retries once the preview is visible
  const pages = pv.querySelectorAll('.pvPage').length ? pv.querySelectorAll('.pvPage') : pv.querySelectorAll('canvas')
  if (r.p >= 0) {
    if (!pages.length) return // first render still pending: keep the saved page for the next call
    const node = pages[Math.min(r.p, pages.length - 1)], nr = node.getBoundingClientRect(), pr = pv.getBoundingClientRect()
    pv.scrollTop += (nr.top - pr.top) - r.po
  } else if (r.pt) {
    if (pv.scrollHeight <= pv.clientHeight) return
    pv.scrollTop = Math.min(r.pt, pv.scrollHeight - pv.clientHeight)
  }
  pvSelfWrite(pv)
  r.pv = true
}

let lastErrToast = '' // same non-line error: toast once, not per render
let errKey = '', errLines = [], cmpDiags = [] // compiler errors: lint renders ranges (F1+F20), badge keeps one row per line
function keyForPath(path) { // compiler path -> tab key (null: package or unknown file, nowhere to jump)
  const n = String(path || '').replace(/^\//, '')
  if (!n) return null
  if (/(^|\/)__doc__\.typ$/.test(n)) return ''
  return lastFiles.some(x => x.path === n) ? n : null
}
function clearErr() { errKey = ''; errLines = []; cmpDiags = []; errTipHide(); cm.dispatch({ effects: setErrLine.of(RangeSet.of([])) }); cm.dispatch(setDiagnostics(cm.state, [])); updErrBadge() }
// <diagRange>
function diagRange(d, doc) { // F20: real column ranges from compiler diagnostics (0-based) -> doc offsets; null = no position in this doc
  if (!d || !doc || doc.lines < 1) return null
  let sl = -1, sc = 0, el = -1, ec = 0, explicit = true
  const raw = d.range != null ? d.range : (d.span != null ? d.span : d.location)
  if (typeof raw === 'string') {
    let m = raw.match(/(\d+)\s*:\s*(\d+)\s*[-–;]\s*(\d+)\s*:\s*(\d+)/) // "sl:sc-el:ec"
    if (m) { sl = +m[1]; sc = +m[2]; el = +m[3]; ec = +m[4] }
    else if ((m = raw.match(/(\d+)\s*:\s*(\d+)/))) { sl = +m[1]; sc = +m[2]; el = sl; ec = sc } // point: "sl:sc"
    else if ((m = raw.match(/(\d+)/))) { sl = +m[1]; sc = 0; el = sl; ec = -1; explicit = false } // line only: whole line (legacy)
  } else if (raw && typeof raw === 'object') {
    const num = v => { const n = +v; return Number.isFinite(n) ? n : null }
    const s = raw.start != null ? raw.start : raw, e = raw.end != null ? raw.end : raw
    const so = s && typeof s === 'object' ? s : null, eo = e && typeof e === 'object' ? e : null
    if (so && (num(so.line) != null)) {
      sl = num(so.line); sc = num(so.column != null ? so.column : so.col) || 0
      el = eo && num(eo.line) != null ? num(eo.line) : sl; ec = eo && (num(eo.column != null ? eo.column : eo.col) != null) ? num(eo.column != null ? eo.column : eo.col) : sc
    } else if (num(raw.startLine) != null || num(raw.line) != null) {
      sl = num(raw.startLine) != null ? num(raw.startLine) : num(raw.line)
      sc = num(raw.startColumn) != null ? num(raw.startColumn) : (num(raw.startCol) != null ? num(raw.startCol) : (num(raw.column) != null ? num(raw.column) : (num(raw.col) || 0)))
      el = num(raw.endLine) != null ? num(raw.endLine) : sl
      ec = num(raw.endColumn) != null ? num(raw.endColumn) : (num(raw.endCol) != null ? num(raw.endCol) : (raw.end != null && typeof raw.end !== 'object' && num(raw.end) != null ? num(raw.end) : sc))
    } else if (num(raw.from) != null && num(raw.to) != null && raw.line == null) {
      const bf = Math.max(0, Math.min(doc.length, num(raw.from))), bt = Math.max(0, Math.min(doc.length, Math.max(bf + 1, num(raw.to)))), bl = doc.lineAt(bf)
      return { from: bf, to: bt, line: bl.number, col: bf - bl.from + 1, explicit: true } // bare offsets: line/col from the doc, not hardcoded
    }
  } else if (typeof d.line === 'number') { sl = d.line; sc = typeof d.column === 'number' ? d.column : (typeof d.col === 'number' ? d.col : 0); el = typeof d.endLine === 'number' ? d.endLine : sl; ec = typeof d.endColumn === 'number' ? d.endColumn : (typeof d.endCol === 'number' ? d.endCol : sc) } // top-level line/col shape
  if (sl < 0) return null
  const last = doc.lines - 1
  sl = Math.max(0, Math.min(last, sl)); el = Math.max(0, Math.min(last, el < 0 ? sl : el))
  if (el < sl || (el === sl && ec < sc && ec >= 0)) { const tl = sl; sl = el; el = tl; const tc = sc; sc = ec < 0 ? 0 : ec; ec = tc } // reversed: normalize
  const sLine = doc.line(sl + 1), eLine = doc.line(el + 1)
  const sLen = sLine.to - sLine.from, eLen = eLine.to - eLine.from
  sc = Math.max(0, Math.min(sLen, sc))
  let from = sLine.from + sc, to
  if (ec < 0) to = eLine.to // whole line (legacy): no column info
  else to = eLine.from + Math.max(0, Math.min(eLen, ec))
  if (to <= from) { to = Math.min(sLine.to, from + 1); if (to <= from) to = Math.min(doc.length, from + 1) } // point/empty: widen to 1 char
  if (to <= from) {
    if (doc.length < 1 || from < doc.length) return null // empty doc edge: nothing to mark
    from = doc.length - 1; to = doc.length // empty span at EOF (e.g. lone `#` with no trailing newline): anchor on the last char instead of dropping the mark
    const bl = doc.lineAt(from); sl = bl.number - 1; sc = from - bl.from
  }
  return { from, to, line: sl + 1, col: sc + 1, explicit }
}
// </diagRange>
function diagText(d, quoted) { // Typst reports a missing file as "failed to load file (access denied)": name the file instead
  const m = String((d && d.message) || '')
  if (!/failed to load file|file not found|access denied/i.test(m)) return m || t('preview.typstErrorBare')
  const path = ((quoted || '').match(/"([^"\n]+)"/) || [])[1]
  return path ? t('preview.fileMissing', { path }) : t('preview.fileMissingBare')
}
function paintErr() { // compile errors via lint (F1): every column range renders (F20), badge keeps one row per line
  const doc = cm.state.doc, diags = [], byLine = new Map(), general = []
  for (const d of cmpDiags) {
    const r = d && d.path === tabPath(activeFile) ? diagRange(d, doc) : null // marks for the text in the editor (the document text or the open tab)
    const msg = diagText(d, r ? doc.sliceString(r.from, r.to) : '')
    if (r) {
      diags.push({ from: r.from, to: r.to, severity: 'error', message: msg + (d.hints && d.hints.length ? '\n' + d.hints.map(h => '→ ' + h).join('\n') : ''), source: 'typst' })
      if (!byLine.has(r.line)) byLine.set(r.line, { line: r.line, col: r.explicit ? r.col : 0, from: r.from, to: r.to, raw: msg, msg: msg + t('preview.lineSuffix', { line: r.line, col: r.explicit ? ':' + r.col : '' }) })
    } else { // foreign file (package) or no position: no mark possible, but never drop it
      let where = (d && d.package ? d.package + ' ' : '') + (d && d.path && !/(^|\/)__doc__\.typ$/.test(d.path) ? d.path : '')
      const at = String((d && (d.range || d.span || d.location)) || '').match(/(\d+)/)
      if (where && at) where += ':' + (+at[1] + 1)
      const full = (where ? where + ' · ' : '') + msg
      if (!general.some(g => g.msg === full)) general.push({ line: 0, col: 0, from: -1, raw: msg, msg: full, tab: keyForPath(d && d.path), jl: at ? +at[1] + 1 : 0 })
    }
  }
  const keyOf = d => { // stable across compiles: object ranges need JSON (String() collapses them to "[object Object]")
    let r = ''
    try { const v = d && (d.range != null ? d.range : (d.span != null ? d.span : d.location)); r = v != null && typeof v === 'object' ? JSON.stringify(v) : String(v || '') } catch (_) { r = '[unserializable]' }
    const p = d ? [d.line, d.column, d.col, d.endLine, d.endColumn, d.endCol].map(v => v != null ? v : '').join(',') : ''
    return ((d && d.path) || '') + '|' + r + '|' + String(p) + '|' + ((d && d.message) || '')
  }
  const key = activeFile + '\u0003' + cmpDiags.map(keyOf).join('\n') + '\u0004' + cmpWarns.map(keyOf).join('\n')
  if (key === errKey) return // nothing new: no dispatch, no loop (lint maps positions across edits)
  errKey = key
  for (const d of cmpWarns) { // warnings: only for the text in the editor, yellow squiggle + message on hover
    const r = d && d.path === tabPath(activeFile) ? diagRange(d, doc) : null
    if (r) diags.push({ from: r.from, to: r.to, severity: 'warning', message: (d.message || '') + (d.hints && d.hints.length ? '\n' + d.hints.map(h => '→ ' + h).join('\n') : ''), source: 'typst' })
  }
  errLines = [...byLine].map(([, e]) => e).sort((a, b) => a.line - b.line).concat(general)
  const lineDeco = []
  for (const [, e] of byLine) { try {
    const ln = doc.line(e.line)
    lineDeco.push(Decoration.line({ class: 'cm-errLine' }).range(ln.from))
    if (ln.to > ln.from) lineDeco.push(Decoration.mark({ class: 'cm-errMark', attributes: { 'data-err': e.msg, 'data-line': String(e.line) } }).range(ln.from, Math.max(e.to || ln.from, ln.from + 1))) // trigger carrier: line start through error end (hover fires anywhere on the line)
    else if (ln.from < doc.length) lineDeco.push(Decoration.mark({ class: 'cm-errMark', attributes: { 'data-err': e.msg, 'data-line': String(e.line) } }).range(ln.from, ln.from + 1)) // empty error line: carrier on the newline keeps hover + cursor tooltip working
  } catch (_) {} }
  cm.dispatch({ effects: setErrLine.of(RangeSet.of(lineDeco, true)) })
  cm.dispatch(setDiagnostics(cm.state, diags))
  updErrBadge()
} // no cursor steal: typing stays put
function errLivePos(e) { // lint maps ranges across edits: jump to the live spot, fall back to the stored one
  if (e.from < 0) return -1
  let best = e.from, bestD = Infinity
  try { forEachDiagnostic(cm.state, (d, from) => { if (d.message !== e.raw) return; const dd = Math.abs(from - e.from); if (dd < bestD) { bestD = dd; best = from } }) } catch (_) {}
  return best
}
function updErrBadge() { // error counter in header: touch-friendly, hover not needed
  queueTabs() // per-tab error counts follow the compiler
  const b = $('eBadge')
  if (!b) return
  if (!errLines.length) { b.style.display = 'none'; if ($('pop').classList.contains('errs')) closePop(true); return }
  b.style.display = ''
  b.textContent = errLines.length === 1 ? t('preview.badgeOne', { n: errLines.length }) : t('preview.badgeMany', { n: errLines.length })
  b.title = t('preview.showErrors', { list: errLines.map(e => e.line ? t('preview.lineRef', { line: e.line, col: e.col ? ':' + e.col : '' }) : e.msg.split('\n')[0].slice(0, 60)).join(', ') })
  b.setAttribute('aria-label', b.title)
  const ep = $('pop'); if (ep.classList.contains('errs') && ep.style.display !== 'none') showErrList() // live: list follows the compiler
}
function showErrList() { // click badge: list errors, click row jumps to the exact spot
  if (!errLines.length) return
  hidePops(); errTipHide() // only one error surface at a time
  const eb = $('eBadge'); if (eb) { eb.setAttribute('aria-expanded', 'true'); if (!eb.getAttribute('aria-controls')) eb.setAttribute('aria-controls', 'pop') }
  const box = $('pop')
  box.replaceChildren()
  const hd = el('div', 'eh'); hd.appendChild(el('b', null, errLines.length === 1 ? t('preview.badgeOne', { n: errLines.length }) : t('preview.badgeMany', { n: errLines.length })))
  const cx = icoBtn('ib', ICO_X); cx.title = t('common.close'); cx.setAttribute('aria-label', t('common.close')); cx.onclick = () => closePop(true); hd.appendChild(cx)
  box.appendChild(hd)
  errLines.forEach(e => { // no line (package error): text row, nowhere to jump
    const r = el(e.line || e.tab != null ? 'button' : 'div', 'er')
    if (e.line) r.appendChild(el('span', 'ln', t('preview.errRow', { line: e.line, col: e.col ? ':' + e.col : '' })))
    r.appendChild(el('span', 'em', e.msg.split('\n')[0].replace(/ · (line|Zeile) \d+(:\d+)?$/, '')))
    if (!e.line && e.tab != null) r.onclick = async () => { await switchTab(e.tab); if (e.jl && e.jl <= cm.state.doc.lines) { const p = cm.state.doc.line(e.jl).from; cm.dispatch({ selection: { anchor: p } }); cmGlide(p); cm.focus() } }
    if (e.line) r.onclick = () => { const p = errLivePos(e); cm.dispatch({ selection: { anchor: Math.max(0, Math.min(cm.state.doc.length, p)) } }); cmGlide(p); cm.focus() } // list stays open: only the x closes it
    box.appendChild(r)
  })
  box.classList.add('errs')
  const hb = document.querySelector('header').getBoundingClientRect().bottom // always below the top bar, never over the title
  if (eb) { const rc = eb.getBoundingClientRect(); box.style.setProperty('--eTop', Math.round(hb + 8) + 'px'); box.style.setProperty('--eLeft', Math.round(Math.max(16, Math.min(rc.right - Math.min(440, innerWidth - 32), innerWidth - Math.min(440, innerWidth - 32) - 16))) + 'px') }
  box.style.display = 'block'; paintCardView()
}
document.addEventListener('pointerdown', e => { const p = $('pop'); if (p.classList.contains('errs') && p.style.display !== 'none' && !p.contains(e.target) && !e.target.closest('#eBadge')) closePop(true) }) // error list: x or outside click
try {
  const m = localStorage.getItem('typst_pv_mode')
  if (m === 'width' || m === 'page') pvZoomMode = m
  else if (m === 'pct' || localStorage.getItem('typst_pv') !== null) pvZoomMode = 'pct' // an explicit zoom wins over the page default
} catch (e) {}
function pvModeSet(m) { pvZoomMode = m; lsSet('typst_pv_mode', m); pvModePaint() } // explicit % (stepPv/Ctrl+0) always leaves fit modes
function pvModePaint() {
  const w = $('fitBtn'), p = $('fitPageBtn')
  if (w) w.classList.toggle('on', pvZoomMode === 'width')
  if (p) { p.classList.toggle('on', pvZoomMode === 'page'); p.setAttribute('aria-pressed', pvZoomMode === 'page' ? 'true' : 'false') }
}
function pvModeApply() { // width/page zoom follows layout (render + resize); % mode keeps pvZoom
  if (pvZoomMode === 'pct' || !pvPageSize) { pvModePaint(); return }
  const pv = $('preview')
  if (!pv) return
  if (pvZoomMode === 'width') {
    const avail = pv.clientWidth - 32
    if (avail > 0) pvZoom = Math.max(PV_MIN, Math.min(PV_MAX, Math.round(avail / pvPageSize.width * 100)))
  } else {
    const avail = pv.clientHeight - 92, width = pv.clientWidth - 32 // page fills the space above the zoom pill
    if (avail > 0 && width > 0) pvZoom = Math.max(PV_MIN, Math.min(PV_MAX, Math.floor(Math.min(avail / pvPageSize.height, width / pvPageSize.width) * 100)))
  }
  applyPv(); saveSet(); pvModePaint()
}
function pvRelayout() {
  if (window.Present?.isOn()) return // any zoom change (pill, settings, Ctrl+0): slots follow, done canvases rescale
  if (!pvSlots.length || !pvPageSize) return
  for (const s of pvSlots) {
    const w = pvCssW(+s.dataset.w || pvPageSize.width)
    s.style.width = w + 'px'; s.style.height = (w * +s.dataset.r) + 'px'
    const c = s.firstChild
    if (c && s.dataset.done) pvFitCanvas(c) // sizeCanvas above assumed scale 2: corrected here
  }
  pvRerasterSoon()
}
let pvRerasterT = 0
function pvRerasterSoon() { // after zoom or DPR changes settle, redraw visible pages whose raster is too coarse or too large
  clearTimeout(pvRerasterT)
  pvRerasterT = setTimeout(() => {
    const id = pvSessGen
    if (!pvPageInfo.length || id !== shownN) return
    const pv = $('preview'), pr = pv.getBoundingClientRect()
    for (const s of pvSlots) {
      const c = s.firstChild
      if (!s.dataset.done || !c || s.dataset.busy) continue
      const r = s.getBoundingClientRect()
      if (r.bottom < pr.top - pr.height || r.top > pr.bottom + pr.height) { pvEvict(s); continue } // offscreen: redraws on scroll at the new scale
      const want = pvRaster({ width: +s.dataset.w, height: +s.dataset.w * +s.dataset.r }), have = +c.dataset.s || 0
      if (have !== want) pvDraw(s, id).catch(() => {}) // a larger raster shrunk by the browser looks soft too
    }
  }, 150)
}
let pvBarDone = false
function pvBar() { // page-fit button next to fit-width (shell untouched: button built here)
  if (pvBarDone) return
  pvBarDone = true
  const f = $('fitBtn')
  if (!f) return
  const b = document.createElement('button')
  b.id = 'fitPageBtn'
  b.innerHTML = '<svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="4.5" y="2" width="7" height="12" rx="1"/><path d="M1.5 5.5v5M1.5 5.5l1.3 1.3M1.5 5.5L.2 6.8M14.5 10.5v-5M14.5 10.5l1.3-1.3M14.5 10.5l-1.3-1.3"/></svg>'
  const tip = t('preview.zoomPage')
  b.title = tip; b.setAttribute('aria-label', tip); b.setAttribute('aria-pressed', 'false')
  b.setAttribute('data-i18n-title', 'preview.zoomPage'); b.setAttribute('data-i18n-aria', 'preview.zoomPage') // future language switch picks it up via applyI18n
  b.onclick = () => { pvModeSet('page'); pvModeApply(); pvRelayout() }
  f.after(b)
  f.onclick = () => { pvModeSet('width'); pvModeApply(); pvRelayout() } // replaces scale-2 fitPv: exact at any pvScale, immediate (no wait for next render)
  $('zMinus').addEventListener('click', () => pvModeSet('pct'))
  $('zPlus').addEventListener('click', () => pvModeSet('pct'))
  pvModePaint()
}
const zoomV0 = $('zoomV') // guarded: a missing node must never kill the rest of the module (boot)
if (zoomV0) new MutationObserver(() => pvRelayout()).observe(zoomV0, { childList: true, characterData: true, subtree: true }) // any zoom change relayouts slots
addEventListener('resize', () => { if (!window.Present?.isOn() && pvZoomMode !== 'pct' && pvPageSize) { pvModeApply(); pvRelayout() } })
function pvWatchDpr() { // moving the window to another display changes devicePixelRatio without a zoom change
  try { matchMedia('(resolution: ' + (window.devicePixelRatio || 1) + 'dppx)').addEventListener('change', () => { pvRerasterSoon(); pvWatchDpr() }, { once: true }) } catch (e) {}
}
pvWatchDpr()
new ResizeObserver(() => { if (pvZoomMode !== 'pct' && pvPageSize && !window.Present?.isOn()) { pvModeApply(); pvRelayout() } }).observe($('preview'))
cm.scrollDOM.addEventListener('scroll', queueDocScroll)
$('preview').addEventListener('scroll', queueDocScroll)
addEventListener('pagehide', () => { clearTimeout(scrollT); saveDocScroll() }) // reload/close: drop the pending debounce, keep the spot
addEventListener('visibilitychange', () => { if (document.visibilityState === 'hidden') { clearTimeout(scrollT); saveDocScroll() } })
