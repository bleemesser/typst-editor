// --- Public read-only view (?read=TOKEN, no account required) ---
async function openReadView(token) {
  const host = $('readView')
  if (!host) return
  $('login').style.display = 'none'
  host.hidden = false
  host.replaceChildren(el('div', 'readState', t('share.readLoading')))
  let data
  try {
    const r = await fetch('/api/r/' + encodeURIComponent(token))
    if (!r.ok) throw 0
    data = await r.json()
  } catch (e) {
    const box = el('div', 'readState')
    const link = el('a', 'btn', t('login.signIn')); link.href = '/'
    box.append(el('p', null, t('share.readInvalid')), link)
    host.replaceChildren(box)
    return
  }
  document.title = data.title || 'Typst Editor'
  const head = el('header', 'readHead')
  const left = el('div', 'readLeft')
  const brand = el('a', 'readBrand'); brand.href = '/'; brand.title = 'Typst Editor'
  brand.innerHTML = '<img src="./icon.svg?v=3" alt="" width="24" height="24">'
  const meta = el('div', 'readMeta')
  meta.append(el('h1', null, data.title || ''), el('span', null, t('share.readBy', { owner: data.owner })))
  left.append(brand, meta)
  const right = el('div', 'readActs')
  let scale = 1.25, pdfBytes = null, pages = null, paintGen = 0 // scale: CSS px per point (1.25 shows as 100%)
  const zm = el('button', null, '−'), zv = el('span', 'readZoom', '100%'), zp = el('button', null, '+')
  zm.type = zp.type = 'button'
  zm.setAttribute('aria-label', t('settings.zoomMinus')); zp.setAttribute('aria-label', t('settings.zoomPlus'))
  const dl = el('button', null, t('share.readPdf')); dl.type = 'button'; dl.disabled = true
  dl.onclick = () => {
    if (!pdfBytes) return
    const a = document.createElement('a')
    a.href = URL.createObjectURL(new Blob([pdfBytes], { type: 'application/pdf' }))
    a.download = (data.title || 'document').replace(/[\\/:*?"<>|]/g, '_') + '.pdf'
    a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 2000)
  }
  const home = el('a', 'readLink', t('login.signIn')); home.href = '/'
  right.append(zm, zv, zp, dl, home)
  head.append(left, right)
  const body = el('div', 'readBody')
  body.appendChild(el('div', 'readState', t('share.readLoading')))
  host.replaceChildren(head, body)

  async function paintPages() {
    if (!pages) return
    const gen = ++paintGen
    zv.textContent = Math.round((scale / 1.25) * 100) + '%'
    const dpr = window.devicePixelRatio || 1
    body.replaceChildren()
    for (let i = 0; i < pages.length; i++) {
      const p = pages[i], cap = Math.sqrt(PV_RASTER_MAX_PX / Math.max(1, p.w * p.h))
      const c = el('canvas', 'readPage')
      c.style.width = p.w * scale + 'px'; c.style.height = p.h * scale + 'px'
      body.appendChild(c)
      const m = await pvJob({ cmd: 'render', pages: [{ i, ppp: Math.min(scale * dpr, cap) }] })
      const b = m && m.bitmaps && m.bitmaps[0]
      if (gen !== paintGen) { try { b?.bmp.close() } catch (e) {} return }
      if (!b) continue
      c.width = b.bmp.width; c.height = b.bmp.height
      c.getContext('2d').drawImage(b.bmp, 0, 0)
      try { b.bmp.close() } catch (e) {}
    }
  }
  zm.onclick = () => { scale = Math.max(0.6, +(scale - 0.15).toFixed(2)); paintPages().catch(() => {}) }
  zp.onclick = () => { scale = Math.min(2.5, +(scale + 0.15).toFixed(2)); paintPages().catch(() => {}) }

  try {
    const files = await readFiles(token, data.files)
    const stem = String(data.title || '').replace(/[\\/]+/g, '_').replace(/\.typ$/i, '').trim() || '__doc__'
    const mainPath = '/' + (data.entry || (data.folder ? data.folder + '/' : '') + stem + '.typ') // the document compiles at its own path
    const doc = await pvStandalone(data.content || '', files, mainPath)
    if (!doc || !doc.pdf || !doc.pages?.length) throw new Error('pdf')
    pdfBytes = doc.pdf; pages = doc.pages
    dl.disabled = false
    await paintPages()
  } catch (e) {
    const wrap = el('div', 'readFallback')
    wrap.append(el('p', null, t('share.readFallback')), el('pre', 'readSrc', data.content || ''))
    body.replaceChildren(wrap)
  }
}
async function readFiles(token, list) { // project files the shared document may read: [{name, bytes}], missing ones left out
  if (!Array.isArray(list) || !list.length) return []
  const base = '/api/r/' + encodeURIComponent(token) + '/files/'
  const got = await Promise.all(list.map(async f => {
    try {
      const r = await fetch(base + String(f.path).split('/').map(encodeURIComponent).join('/'))
      return r.ok ? { name: f.path, bytes: new Uint8Array(await r.arrayBuffer()) } : null
    } catch (e) { return null }
  }))
  return got.filter(Boolean)
}
