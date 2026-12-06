// Headless smoke test for the engine, driven by run.py.
const out = (window.__result = { steps: {} })
const check = (name, cond, info) => { out.steps[name] = { ok: !!cond, info } }
try {
  const entry = (await (await fetch('../../vendor/manifest.json')).json()).entry
  const glue = '/vendor/' + entry['typst-editor-wasm'], wasmUrl = '/vendor/' + entry['typst-editor-wasm-bg']
  const mod = await import('../..' + glue)
  await mod.default({ module_or_path: '../..' + wasmUrl })
  const engine = new mod.Engine()
  const fontNames = ['LibertinusSerif-Regular-fcf06307a773.otf', 'LibertinusSerif-Bold-0264914210ed.otf', 'NewCMMath-Regular-bfd2f9b22caa.otf', 'DejaVuSansMono-b4a6c3e4faab.ttf']
  const fonts = await Promise.all(fontNames.map(n => fetch('../../vendor/font-' + n).then(r => r.arrayBuffer()).then(b => new Uint8Array(b))))
  engine.set_fonts(fonts)
  engine.set_package_fetcher(url => {
    const x = new XMLHttpRequest()
    x.open('GET', url, false)
    x.overrideMimeType('text/plain; charset=x-user-defined')
    x.send(null)
    if (x.status !== 200) return null
    return Uint8Array.from(x.responseText, c => c.charCodeAt(0) & 0xff)
  })
  const png = Uint8Array.from(atob('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=='), c => c.charCodeAt(0))
  engine.set_file('img/dot.png', png)
  engine.set_file('chap/part.typ', new TextEncoder().encode('Included zebra text.\n'))
  const src = [
    '#import "@preview/example:0.1.0": add',
    '= Heading One',
    '',
    'Hello wörld UniqueWord here. #link("https://typst.app")[a link] and #link(<sec>)[go].',
    '',
    '$ x^2 + #add(1, 2) $',
    '',
    '#image("../img/dot.png", width: 1cm)',
    '',
    '== Second <sec>',
    '',
    '#include "/chap/part.typ"',
  ].join('\n')
  engine.set_main('doc/main.typ', src)
  let t = performance.now()
  const r = engine.compile()
  out.firstCompileMs = performance.now() - t
  check('compile', r.ok && r.pages.length === 1, { diags: r.diagnostics, pages: r.pages })
  const img = engine.render_page(0, 2)
  check('render', img.width === Math.round(r.pages[0].w * 2) && img.data.length === img.width * img.height * 4, { w: img.width, h: img.height })
  const meta = engine.page_meta(0)
  const word = meta.texts.find(x => x.s.includes('UniqueWord'))
  check('meta.texts', !!word && word.src && word.src[0] === 'doc/main.typ', word)
  check('meta.links', meta.links.some(l => l.url === 'https://typst.app') && meta.links.some(l => l.dest), meta.links)
  check('meta.images', meta.images.length === 1, meta.images)
  const zebra = meta.texts.find(x => x.s.includes('zebra'))
  check('meta.include', zebra && zebra.src && zebra.src[0] === 'chap/part.typ', zebra && zebra.src)
  const ol = engine.outline()
  check('outline', ol.length === 2 && ol[0].title === 'Heading One' && ol[1].depth === 1 && ol[0].src[0] === 'doc/main.typ', ol)
  // click on the U of UniqueWord: left half of its first glyph
  const at = word.s.indexOf('UniqueWord')
  const before = word.s.slice(0, at)
  const frac = before.length / word.s.length
  const jx = word.x + word.w * frac + word.size * 0.15, jy = word.y - word.size * 0.3
  const jump = engine.jump_from_click(0, jx, jy)
  const want = src.indexOf('UniqueWord')
  check('jump_from_click', jump && jump.kind === 'file' && jump.path === 'doc/main.typ' && jump.offset === want, { jump, want })
  const linkBox = meta.links.find(l => l.url)
  const jl = engine.jump_from_click(0, (linkBox.x0 + linkBox.x1) / 2, (linkBox.y0 + linkBox.y1) / 2)
  check('jump_url', jl && jl.kind === 'url', jl)
  const cur = engine.jump_from_cursor('doc/main.typ', want + 2)
  check('jump_from_cursor', cur.length >= 1 && Math.abs(cur[0].y - word.y) < 20, cur)
  const pdf = engine.pdf()
  check('pdf', pdf.length > 1000 && String.fromCharCode(...pdf.slice(0, 5)) === '%PDF-', pdf.length)
  const svg = engine.svg(0)
  check('svg', svg.startsWith('<svg'), svg.length)
  check('svg_merged', engine.svg_merged().startsWith('<svg'), 0)
  // error keeps the last good document
  engine.set_main('doc/main.typ', src + '\n#nosuchfunc()')
  const bad = engine.compile()
  check('error_keeps_doc', !bad.ok && bad.pages.length === 1 && bad.diagnostics.some(d => d.severity === 'error' && d.range && d.path === 'doc/main.typ'), bad.diagnostics)
  // timing on a ~25 page doc
  let body = ''
  for (let i = 0; i < 300; i++) body += `== Section ${i}\nLorem ipsum dolor sit amet $x^${i} + y$ consectetur adipiscing elit, sed do eiusmod tempor incididunt ut labore.\n\n`
  const big = e => `#set page(paper: "us-letter")\n= Title\n${e}\n${body}`
  engine.set_main('doc/main.typ', big('start'))
  t = performance.now(); const b1 = engine.compile(); out.bigFirstMs = performance.now() - t
  out.bigPages = b1.pages.length
  const hashes = b1.pages.map(p => p.hash)
  engine.set_main('doc/main.typ', big('start x'))
  const times = []
  for (let k = 0; k < 5; k++) {
    engine.set_main('doc/main.typ', big('start ' + 'x'.repeat(k + 1)))
    t = performance.now(); engine.compile(); times.push(performance.now() - t)
  }
  out.incrementalCompileMs = times.map(x => +x.toFixed(1))
  const b2 = engine.compile()
  out.changedPages = b2.pages.filter((p, i) => p.hash !== hashes[i]).length
  const rt = []
  for (let p = 0; p < 3; p++) { t = performance.now(); engine.render_page(p, 2); rt.push(+(performance.now() - t).toFixed(1)) }
  out.renderMsAt2x = rt
  t = performance.now(); engine.page_meta(0); out.metaMs = +(performance.now() - t).toFixed(1)
  t = performance.now(); engine.pdf(); out.pdfMs = +(performance.now() - t).toFixed(1)
} catch (e) {
  out.error = String(e && e.stack || e)
}
out.done = true
