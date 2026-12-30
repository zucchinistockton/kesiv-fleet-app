#!/usr/bin/env node
// Policy lint: rules a type checker cannot see (AGENTS.md security invariants 7 and 8).
import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'

const rules = [
  [/\bv-html\b|\.innerHTML\s*=|insertAdjacentHTML|document\.write\(/, 'raw HTML injection is forbidden (XSS)'],
  // Links to other sites are fine; loading something from them is not.
  [/\bsrc\s*=\s*["'`]https?:|<link\b[^>]*https?:|url\(\s*["']?https?:|@import\s+["']https?:/i, 'no third-party assets: self-host everything'],
  [/\beval\(|new Function\(/, 'eval is forbidden'],
  [/\bconsole\.log\(/, 'remove console.log'],
  [/(local|session)Storage\.setItem\([^)]*(password|secret|token|recovery)/i, 'never keep credentials in browser storage'],
  // Chinese belongs in src/i18n, so that every text exists in both languages.
  [/[\u4e00-\u9fff]/, 'user-facing text must go through i18n', (file) => file.includes('i18n')],
]
let problems = 0
for (const file of ['index.html', ...readdirSync('src', { recursive: true }).map((f) => join('src', String(f)))]) {
  if (!/\.(vue|ts|html|css)$/.test(file) || file.endsWith('.d.ts')) continue
  readFileSync(file, 'utf8').split('\n').forEach((line, i) => {
    for (const [pattern, message, skip] of rules) {
      if (skip?.(file) || !pattern.test(line)) continue
      problems++
      console.error(`${file}:${i + 1}  ${message}\n    ${line.trim()}`)
    }
  })
}
console.error(problems ? `lint: ${problems} problem(s)` : 'lint: ok')
process.exit(problems ? 1 : 0)
