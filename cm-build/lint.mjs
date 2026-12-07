// Lint the frontend as the browser runs it: web/build.py inlines every web/js file into one module
// script (one shared scope), so the files are joined in shell order and errors map back to file:line.
import fs from 'node:fs'
import path from 'node:path'
import { ESLint } from 'eslint'
import globals from 'globals'

const WEB = path.resolve(import.meta.dirname, '../web')
const RULES = {
  'no-undef': 'error', 'no-unused-vars': ['error', { vars: 'all', args: 'none', caughtErrors: 'none', ignoreRestSiblings: true }], 'no-dupe-keys': 'error', 'no-dupe-args': 'error', 'no-dupe-else-if': 'error', 'no-duplicate-case': 'error',
  'no-const-assign': 'error', 'no-import-assign': 'error', 'no-self-assign': 'error', 'no-unreachable': 'error',
  'no-unsafe-finally': 'error', 'no-unsafe-negation': 'error', 'use-isnan': 'error', 'valid-typeof': 'error', 'no-compare-neg-zero': 'error',
}

function scripts() { // [{ files: [path], module }] in the order web/index.shell.html includes them
  const out = []
  let cur = null
  for (const line of fs.readFileSync(path.join(WEB, 'index.shell.html'), 'utf8').split(/\r?\n/)) {
    if (/^<script[^>]*>$/.test(line) && !/src=/.test(line)) cur = { files: [], module: /type="module"/.test(line) }
    else if (line === '</script>' && cur) { if (cur.files.length) out.push(cur); cur = null }
    else if (cur && line.startsWith('@@include js/')) cur.files.push(line.slice('@@include '.length, -2))
    else if (cur && line.startsWith('@@include-glob ')) {
      const glob = line.slice('@@include-glob '.length, -2), dir = path.dirname(glob)
      const name = new RegExp('^' + path.basename(glob).replace(/[.+^${}()|[\]\\]/g, '\\$&').replaceAll('*', '[^/]*').replaceAll('?', '[^/]') + '$')
      cur.files.push(...fs.readdirSync(path.join(WEB, dir)).filter(f => name.test(f)).sort().map(f => dir + '/' + f))
    }
  }
  return out
}

let failed = 0
const linted = new Set(scripts().flatMap(s => s.files))
for (const f of fs.readdirSync(path.join(WEB, 'js'), { recursive: true }).map(f => 'js/' + f.split(path.sep).join('/')).filter(f => f.endsWith('.js'))) {
  if (!linted.has(f)) { console.log(`web/${f}: not in any script the shell includes, so not linted`); failed++ }
}
for (const s of scripts()) {
  const spans = [] // [start line, file] of each file inside the joined text
  let text = '', line = 1
  for (const f of s.files) {
    const src = fs.readFileSync(path.join(WEB, f), 'utf8').replace(/\r\n/g, '\n')
    spans.push([line, f])
    text += src.endsWith('\n') ? src : src + '\n'
    line += (src.endsWith('\n') ? src : src + '\n').split('\n').length - 1
  }
  const config = { languageOptions: { ecmaVersion: 'latest', sourceType: s.module ? 'module' : 'script', globals: { ...globals.browser } } }
  const [res] = await new ESLint({ overrideConfigFile: true, overrideConfig: { ...config, rules: RULES } }).lintText(text, { filePath: 'web/app.js' })
  for (const m of res.messages) {
    const [start, file] = spans.findLast(([l]) => l <= m.line) || [1, '?']
    console.log(`web/${file}:${m.line - start + 1}:${m.column}  ${m.message}  (${m.ruleId || 'parse'})`)
    failed++
  }
}
if (failed) { console.log(`${failed} problem(s)`); process.exit(1) }
console.log('frontend lint clean')
