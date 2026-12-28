/*
 * caseCollision.test.js
 *
 * A guard on FILENAME CASE inside src/ -- the failure mode that shipped as
 * React error #31 on Windows and was invisible on Linux CI.
 *
 * The incident: the pure helper `derivePendingWorkerCalls` lived in
 * `components/waitingOnWorkers.js`, beside the component
 * `components/WaitingOnWorkers.jsx`. The two basenames differed only in CASE.
 * Windows (and macOS by default) treat those as ONE file name, and Vite's
 * default extension order tries `.js` before `.jsx`, so ChatPanel.jsx's
 * `import WaitingOnWorkers from './WaitingOnWorkers'` bound the pure module.
 * React then called it as a component, was handed the summary OBJECT it
 * returns, and threw "Objects are not valid as a React child (found: object
 * with keys {waitingTargets, waitingCalls, runningCalls, calls})" -- minified
 * error #31 -- as soon as a session opened. On Linux the two files are
 * distinct, `./WaitingOnWorkers` resolves to the .jsx, and every test passed.
 *
 * So this file asserts, on whatever filesystem it runs on, that no two files
 * in one directory of src/ share a case-insensitive basename, and that the
 * exact pair from the incident cannot come back. It reads the tree from disk,
 * so it needs no DOM: node environment, deliberately no jsdom pragma (jsdom
 * also rewrites `import.meta.url`, which the root resolution below relies on).
 */
import { existsSync, readdirSync, readFileSync } from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import React from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { describe, it, expect } from 'vitest'

// src/__tests__/caseCollision.test.js -> `../` from this file is src/.
const SRC = fileURLToPath(new URL('../', import.meta.url))

function walk(dir) {
  const found = []
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const full = path.join(dir, entry.name)
    if (entry.isDirectory()) found.push(...walk(full))
    else found.push(full)
  }
  return found
}

/* basename without its extension: `WaitingOnWorkers.jsx` -> `WaitingOnWorkers` */
function stemOf(file) {
  return path.basename(file, path.extname(file))
}

const FILES = walk(SRC)

describe('src/ has no case-insensitive filename collision', () => {
  it('walked the tree, so the guard is not silently checking nothing', () => {
    expect(FILES.length).toBeGreaterThan(30)
  })

  it('no two files in the same directory share a basename modulo case', () => {
    const groups = new Map()
    for (const file of FILES) {
      const key = `${path.dirname(file)}\u0000${stemOf(file).toLowerCase()}`
      const seen = groups.get(key)
      if (seen) seen.push(file)
      else groups.set(key, [file])
    }
    const collisions = [...groups.values()]
      .filter((group) => group.length > 1)
      .map((group) => group.map((file) => path.relative(SRC, file)).join('  <=>  '))
    expect(
      collisions,
      'These files differ only in CASE. On a case-insensitive filesystem they are ' +
        'one file name, and a Vite import can bind the wrong one (.js resolves ' +
        'before .jsx) -- that is React #31. Rename one of them.',
    ).toEqual([])
  })
})

describe('the WaitingOnWorkers / waitingOnWorkers pair stays fixed', () => {
  const COMPONENTS = path.join(SRC, 'components')

  it('the component is WaitingOnWorkers.jsx and the lowercase pure module is gone', () => {
    expect(existsSync(path.join(COMPONENTS, 'WaitingOnWorkers.jsx'))).toBe(true)
    expect(existsSync(path.join(COMPONENTS, 'derivePendingWorkerCalls.js'))).toBe(true)
    // The old spelling: same basename as the component, differing only in
    // case. Its return must stay false.
    expect(existsSync(path.join(COMPONENTS, 'waitingOnWorkers.js'))).toBe(false)
  })

  it('ChatPanel imports the component by its exact on-disk spelling', () => {
    const source = readFileSync(path.join(COMPONENTS, 'ChatPanel.jsx'), 'utf8')
    const match = source.match(/^import\s+WaitingOnWorkers\s+from\s+'([^']+)'\s*$/m)
    expect(match, 'ChatPanel.jsx no longer imports WaitingOnWorkers at all').not.toBeNull()
    // `./WaitingOnWorkers` is what bound the pure module on Windows before the
    // rename -- React was handed an object and refused to render it.
    expect(match[1]).toBe('./WaitingOnWorkers')
  })

  it('that import resolves to the component, which renders nothing for an empty transcript', async () => {
    const { default: WaitingOnWorkers } = await import('../components/WaitingOnWorkers')
    // Both modules default-export a FUNCTION, which is why the collision was a
    // runtime React error rather than a build error: a type check alone would
    // not have caught it. The name and the render are what separate them.
    expect(typeof WaitingOnWorkers).toBe('function')
    expect(WaitingOnWorkers.name).toBe('WaitingOnWorkers')
    // Called straight through the component would throw an invalid-hook-call
    // error (it uses useRef/useState/useEffect), so it is RENDERED here.
    // renderToStaticMarkup needs no DOM, which keeps this a node-env test.
    // Nothing pending => the component returns null => no markup. Had the pure
    // module been bound, React would refuse its returned object instead.
    expect(renderToStaticMarkup(React.createElement(WaitingOnWorkers, { messages: [] }))).toBe('')
  })
})
