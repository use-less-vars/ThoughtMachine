// @vitest-environment jsdom
/*
 * StatusBar.test.jsx
 *
 * Pins the DOM contract that makes PAUSED unmistakable vs the transient PAUSING.
 *
 * WHAT THESE TESTS *DO* PIN
 *   - the state class names (`status-pausing`, `status-paused`, ...) stay distinct
 *   - the `data-state` attribute carries the RAW session state string
 *   - the PAUSED-only "Resume to continue" hint exists and PAUSING never gets it
 *   - the exact label strings (SessionTab.test.jsx matches them with getByText)
 *   - the fallback branch for unknown / missing status
 *
 * WHAT THESE TESTS DO *NOT* PIN
 *   - any *rendered* visual. jsdom does no layout and this component does not
 *     import styles.css, so no computed colour, background, border, padding or
 *     opacity is observable from the DOM. These tests therefore guard the hooks
 *     (`class` + `data-state`) that make the distinction expressible, plus ONE
 *     source-level drift guard that reads src/styles.css from disk and checks the
 *     two state rules have not been collapsed into a single look.
 */
import { existsSync, readFileSync } from 'node:fs'
import path from 'node:path'
import React from 'react'
import { describe, it, expect, afterEach } from 'vitest'
import { render, cleanup } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'

import StatusBar from '../StatusBar'

afterEach(cleanup)

const props = { tokensIn: 12, tokensOut: 34, contextLength: 56 }

function indicatorOf(container) {
  return container.querySelector('.status-indicator')
}

// jsdom rewrites import.meta.url to an http(s) URL, so resolve from the CWD
// (vitest's root is web_ui/frontend; the second entry keeps a repo-root run working).
function resolveStylesCss() {
  const candidates = [
    path.resolve(process.cwd(), 'src/styles.css'),
    path.resolve(process.cwd(), 'web_ui/frontend/src/styles.css'),
  ]
  const found = candidates.find((candidate) => existsSync(candidate))
  if (!found) {
    throw new Error(`src/styles.css not found; tried:\n${candidates.join('\n')}`)
  }
  return found
}

const STYLES_CSS = resolveStylesCss()

/** Body of the FIRST top-level `selector { ... }` rule found in `css`. */
function ruleBody(css, selector) {
  const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const match = css.match(new RegExp(`(?:^|\\n)${escaped}\\s*\\{([^}]*)\\}`))
  return match ? match[1].replace(/\s+/g, ' ').trim() : null
}

/** Value of a single declaration inside an already-extracted rule body. */
function declaration(body, property) {
  const match = body.match(
    new RegExp(`(?:^|;)\\s*${property}\\s*:\\s*([^;]+)`, 'i')
  )
  return match ? match[1].trim() : null
}

describe('StatusBar — PAUSING', () => {
  it('renders the pausing class, raw data-state and no resume hint', () => {
    const { container } = render(<StatusBar status="PAUSING" {...props} />)
    const indicator = indicatorOf(container)

    expect(indicator).toHaveClass('status-indicator', 'status-pausing')
    expect(indicator).not.toHaveClass('status-paused')
    expect(indicator).toHaveAttribute('data-state', 'PAUSING')
    expect(indicator.textContent).toBe('⏸ Pausing…')
    expect(indicator.textContent).toMatch(/Pausing/)

    expect(container.textContent).not.toMatch(/Resume to continue/)
    expect(container.querySelector('.status-hint')).toBeNull()
  })
})

describe('StatusBar — PAUSED', () => {
  it('renders the paused class, raw data-state and the resume hint', () => {
    const { container } = render(<StatusBar status="PAUSED" {...props} />)
    const indicator = indicatorOf(container)

    expect(indicator).toHaveClass('status-indicator', 'status-paused')
    expect(indicator).not.toHaveClass('status-pausing')
    expect(indicator).toHaveAttribute('data-state', 'PAUSED')
    expect(indicator.textContent).toMatch(/Paused/)
    expect(indicator.textContent).toMatch(/Resume to continue/)

    const hint = container.querySelector('.status-hint')
    expect(hint).not.toBeNull()
    expect(hint.textContent).toBe('Resume to continue')
  })
})

describe('StatusBar — PAUSING vs PAUSED distinctness', () => {
  it('differs in both class and data-state, and neither borrows the other class', () => {
    const pausing = render(<StatusBar status="PAUSING" {...props} />)
    const pausingIndicator = indicatorOf(pausing.container)
    const pausingClass = pausingIndicator.className
    const pausingState = pausingIndicator.getAttribute('data-state')
    cleanup()

    const paused = render(<StatusBar status="PAUSED" {...props} />)
    const pausedIndicator = indicatorOf(paused.container)
    const pausedClass = pausedIndicator.className
    const pausedState = pausedIndicator.getAttribute('data-state')

    expect(pausingClass).not.toBe(pausedClass)
    expect(pausingState).not.toBe(pausedState)

    expect(pausingIndicator).not.toHaveClass('status-paused')
    expect(pausedIndicator).not.toHaveClass('status-pausing')
  })
})

describe('StatusBar — regression on the other states', () => {
  it.each([
    ['IDLE', 'status-idle', '● Idle'],
    ['RUNNING', 'status-running', '● Running'],
    ['WAITING_FOR_USER', 'status-waiting', '● Waiting'],
  ])('%s keeps class %s and label %s (no hint)', (state, expectedClass, label) => {
    const { container } = render(<StatusBar status={state} {...props} />)
    const indicator = indicatorOf(container)

    expect(indicator).toHaveClass(expectedClass)
    expect(indicator).toHaveAttribute('data-state', state)
    expect(indicator.textContent).toBe(label)
    expect(container.querySelector('.status-hint')).toBeNull()
  })
})

describe('StatusBar — unknown / missing status fallback', () => {
  // Pins the CURRENT default branch of statusDisplay(): { className: 'status-idle',
  // label: token } — an unknown state renders its own token as the label under
  // the idle class, and gets no hint. The token is the NORMALISED one (trimmed +
  // lower-cased), while `data-state` keeps the raw prop; the label can no longer
  // echo the raw string, because statusDisplay() normalises before matching.
  it('renders an unknown state as its normalised token under the idle class', () => {
    const { container } = render(<StatusBar status="SOMETHING_NEW" {...props} />)
    const indicator = indicatorOf(container)

    expect(indicator).toHaveClass('status-idle')
    expect(indicator).not.toHaveClass('status-paused')
    expect(indicator).not.toHaveClass('status-pausing')
    expect(indicator).toHaveAttribute('data-state', 'SOMETHING_NEW')
    expect(indicator.textContent).toBe('something_new')
    expect(container.querySelector('.status-hint')).toBeNull()
  })

  it('renders a missing status with an empty label and no data-state attribute', () => {
    const { container } = render(<StatusBar {...props} />)
    const indicator = indicatorOf(container)

    expect(indicator).toHaveClass('status-idle')
    expect(indicator.hasAttribute('data-state')).toBe(false)
    expect(indicator.textContent).toBe('')
    expect(container.querySelector('.status-hint')).toBeNull()
  })
})

describe('StatusBar — PAUSING vs PAUSED stay visually distinct', () => {
  it('gives the two states disjoint state classes', () => {
    const pausing = render(<StatusBar status="PAUSING" {...props} />)
    const pausingClasses = indicatorOf(pausing.container).className
      .split(/\s+/)
      .sort()
    cleanup()

    const paused = render(<StatusBar status="PAUSED" {...props} />)
    const pausedClasses = indicatorOf(paused.container).className
      .split(/\s+/)
      .sort()

    expect(pausingClasses).toEqual(['status-indicator', 'status-pausing'])
    expect(pausedClasses).toEqual(['status-indicator', 'status-paused'])
    expect(pausingClasses).not.toEqual(pausedClasses)
  })

  it('treats a lower-case "paused" as PAUSED instead of the idle fallback', () => {
    const { container } = render(<StatusBar status="paused" {...props} />)
    const indicator = indicatorOf(container)

    expect(indicator).toHaveClass('status-paused')
    expect(indicator).not.toHaveClass('status-idle')
    expect(indicator).not.toHaveClass('status-pausing')
    // data-state keeps the RAW prop, so CSS/tests can still see what arrived.
    expect(indicator).toHaveAttribute('data-state', 'paused')
    expect(indicator.textContent).toMatch(/Resume to continue/)
  })
})

describe('StatusBar — styles.css drift guard', () => {
  it('keeps .status-pausing and .status-paused visually different', () => {
    const css = readFileSync(STYLES_CSS, 'utf8')

    const pausingBody = ruleBody(css, '.status-pausing')
    const pausedBody = ruleBody(css, '.status-paused')

    expect(
      pausingBody,
      `no .status-pausing rule found in ${STYLES_CSS}`
    ).not.toBeNull()
    expect(
      pausedBody,
      `no .status-paused rule found in ${STYLES_CSS}`
    ).not.toBeNull()

    const pausingBackground = declaration(pausingBody, 'background-color')
    const pausedBackground = declaration(pausedBody, 'background-color')

    expect(
      pausingBackground,
      '.status-pausing must declare background-color'
    ).not.toBeNull()
    expect(
      pausedBackground,
      '.status-paused must declare background-color'
    ).not.toBeNull()

    // Dimming (an opacity-only difference) is NOT a visible difference — the two
    // states must differ in FILL, not just in brightness:
    //   PAUSING = amber OUTLINE on a transparent background (pulsing border)
    //   PAUSED  = SOLID amber chip with dark text
    expect(
      pausingBackground,
      'PAUSING and PAUSED must not share the same background: a dimmed/opacity-only difference is not distinguishable at a glance. Expected PAUSING = transparent amber outline with a pulsing border, PAUSED = solid amber chip.'
    ).not.toBe(pausedBackground)
  })
})

