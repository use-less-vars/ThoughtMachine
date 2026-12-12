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
 *   - anything visual. jsdom does no layout and this component does not import
 *     styles.css, so no computed colour, background, border, padding or opacity
 *     is observable here. Making `.status-pausing` and `.status-paused` identical
 *     amber in styles.css leaves every test below green (verified manually). The
 *     visual differentiation is a CSS-only concern; these tests guard the hooks
 *     (`class` + `data-state`) that make it expressible.
 */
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
  // label: status } — an unknown state renders its own raw string as the label
  // under the idle class, and gets no hint.
  it('renders an unknown state as its raw string under the idle class', () => {
    const { container } = render(<StatusBar status="SOMETHING_NEW" {...props} />)
    const indicator = indicatorOf(container)

    expect(indicator).toHaveClass('status-idle')
    expect(indicator).not.toHaveClass('status-paused')
    expect(indicator).not.toHaveClass('status-pausing')
    expect(indicator).toHaveAttribute('data-state', 'SOMETHING_NEW')
    expect(indicator.textContent).toBe('SOMETHING_NEW')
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
