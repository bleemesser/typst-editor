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
  let scale = 1.25, pdfBytes = null, pdfDoc = null, paintGen = 0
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
    if (!pdfDoc) return
    const gen = ++paintGen
    zv.textContent = Math.round((scale / 1.25) * 100) + '%'
    const dpr = Math.min(window.devicePixelRatio || 1, 2)
    body.replaceChildren()
    for (let i = 1; i <= pdfDoc.numPages; i++) {
      const page = await pdfDoc.getPage(i)
      if (gen !== paintGen) return
      const vp = page.getViewport({ scale })
      const c = el('canvas', 'readPage')
      c.width = Math.ceil(vp.width * dpr); c.height = Math.ceil(vp.height * dpr)
      c.style.width = Math.ceil(vp.width) + 'px'; c.style.height = Math.ceil(vp.height) + 'px'
      body.appendChild(c)
      await page.render({ canvasContext: c.getContext('2d'), viewport: page.getViewport({ scale: scale * dpr }) }).promise
      if (gen !== paintGen) return
    }
  }
  zm.onclick = () => { scale = Math.max(0.6, +(scale - 0.15).toFixed(2)); paintPages() }
  zp.onclick = () => { scale = Math.min(2.5, +(scale + 0.15).toFixed(2)); paintPages() }

  try {
    pdfBytes = await pvStandalonePdf(data.content || '')
    if (!pdfBytes || !window.pdfjsLib) throw new Error('pdf')
    pdfDoc = await window.pdfjsLib.getDocument({ data: pdfBytes.slice() }).promise
    dl.disabled = false
    await paintPages()
  } catch (e) {
    const wrap = el('div', 'readFallback')
    wrap.append(el('p', null, t('share.readFallback')), el('pre', 'readSrc', data.content || ''))
    body.replaceChildren(wrap)
  }
}
