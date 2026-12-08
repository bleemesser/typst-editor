const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const vm = require('node:vm')
const read = name => fs.readFileSync('web/js/' + name, 'utf8')
const preview = read('50-preview.js')
const sync = read('40-editor-sync.js')

function workerContext() {
  const src = preview.slice(preview.indexOf('const PV_WORKER_SRC = `') + 'const PV_WORKER_SRC = `'.length,
    preview.indexOf('`\nlet pvWorker'))
  const posted = [], state = { resets: 0, mapped: 0, failCompile: false, failMap: false, seen: '' }
  const comp = {
    reset: async () => { state.resets++ },
    compile: async o => {
      state.main = o.mainFilePath
      if (state.failCompile) return { result: null, diagnostics: [{ severity: 'error', message: 'bad' }] }
      return { result: new Uint8Array([1]), diagnostics: [] }
    }
  }
  const T = {
    resetShadow: async () => { state.mapped = 0 },
    mapShadow: async () => { if (state.failMap) throw new Error('map'); state.mapped++ },
    addSource: async (path, text) => { state.seen = String(text); state.path = path },
    getCompiler: async () => comp
  }
  const c = vm.createContext({ self: {}, Uint8Array, TextEncoder, TextDecoder, setTimeout,
    postMessage: m => posted.push(m) })
  vm.runInContext(src + '\n;globalThis.__setT = v => { T = v }; globalThis.__run = onmessage;', c)
  c.__setT(T)
  return { c, posted, state }
}

async function work(c, data) {
  c.__run({ data })
  for (let i = 0; i < 5; i++) await new Promise(resolve => setImmediate(resolve))
}

const job = (id, full) => ({ cmd: 'work', id, full, main: '= Hi', mainPath: '/__doc__.typ', files: [{ name: 'a.png', bytes: [1] }] })

test('an older finished compile is shown while a newer render is still queued', () => {
  const line = preview.slice(preview.indexOf('const pvStale'), preview.indexOf('\n', preview.indexOf('const pvStale')))
  const c = vm.createContext({ shownN: 2, docId: 'doc', tplName: '' })
  vm.runInContext(line + '\n;globalThis.__stale = pvStale', c)
  assert.equal(c.__stale(3, 'doc', ''), false) // finished after the screen, still useful
  assert.equal(c.__stale(2, 'doc', ''), false) // exactly what is on screen
  assert.equal(c.__stale(1, 'doc', ''), true) // older than the screen
  assert.equal(c.__stale(3, 'other', ''), true) // other document
})

test('equal length drift never applies editor changes to the wrong Yjs positions', () => {
  const slice = sync.slice(sync.indexOf('function pushLocal'), sync.indexOf('function pullRemote'))
  const state = { inserted: false, wrote: '' }
  const c = vm.createContext({
    window: {},
    ydoc: { transact: fn => fn() },
    ytext: { length: 3, toString: () => 'abc', insert: () => { state.inserted = true }, delete: () => {} },
    shadow: 'xyz',
    getT: () => 'xQyz',
    setYText: v => { state.wrote = v }
  })
  vm.runInContext(slice + ';globalThis.__push = pushLocal', c)
  const changes = { iterChanges: cb => cb(1, 1, 1, 1, { toString: () => 'Q' }) }
  c.__push(changes, 3)
  assert.equal(state.inserted, false)
  assert.equal(state.wrote, 'xQyz')
  assert.equal(c.shadow, 'xQyz')
})
