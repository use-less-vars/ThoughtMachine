// @vitest-environment jsdom
/*
 * SetupDoctorPanel.test.jsx — the 'Setup Doctor' install-health panel.
 *
 * The panel is a READ-ONLY report over GET /api/setup/status. Two behaviours are
 * load-bearing and pinned here:
 *
 *   - it is collapsed by default and does NOT fetch until the user expands it
 *     (the selector view is rendered by other suites with per-URL fetch stubs, so
 *     a fetch on mount would break them);
 *   - a row is ADVISORY only when `check.advisory === true` — a missing flag is
 *     REQUIRED (fail-safe), and an advisory row is never rendered red.
 *
 * Fetch stubbing follows the per-file convention used by Navigation.test.jsx:
 * a local jsonOk() + a local URL-substring-branching fetch stub installed with
 * vi.stubGlobal('fetch', ...), torn down in afterEach.
 */
import React from 'react'
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, cleanup, fireEvent, waitFor } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import SetupDoctorPanel from '../SetupDoctorPanel'

function jsonOk(data, status = 200) {
  return { ok: true, status, json: async () => data, text: async () => JSON.stringify(data) }
}

function stubFetchByUrl(routes) {
  const fetchMock = vi.fn(async (url) => {
    const key = Object.keys(routes)
      .filter((k) => String(url).includes(k))
      .sort((a, b) => b.length - a.length)[0]
    if (!key) return jsonOk({})
    const resp = routes[key]
    return typeof resp === 'function' ? resp(url) : resp
  })
  vi.stubGlobal('fetch', fetchMock)
  return fetchMock
}

const STATUS_URL = '/api/setup/status'

const REQUIRED_CLASS = 'setup-doctor-row-required'
const ADVISORY_CLASS = 'setup-doctor-row-advisory'
const OK_CLASS = 'setup-doctor-row-ok'
const WARN_CLASS = 'setup-doctor-row-warn'
const FAIL_CLASS = 'setup-doctor-row-fail'

function expand() {
  fireEvent.click(screen.getByRole('button', { name: /expand details/i }))
}

function allRows() {
  return Array.from(document.querySelectorAll('.setup-doctor-rows .setup-doctor-row'))
}

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
  vi.restoreAllMocks()
})

describe('SetupDoctorPanel', () => {
  it('starts collapsed and does NOT fetch until it is expanded', () => {
    const fetchMock = stubFetchByUrl({ [STATUS_URL]: jsonOk({ ok: true, checks: [] }) })

    render(<SetupDoctorPanel />)

    expect(screen.getByRole('button', { name: /expand details/i })).toBeInTheDocument()
    expect(document.querySelector('.setup-doctor-panel-body')).toBeNull()
    expect(fetchMock).toHaveBeenCalledTimes(0)
  })

  it('after expanding, the overall line reflects ok:true and a required fail row is red', async () => {
    const fetchMock = stubFetchByUrl({
      [STATUS_URL]: jsonOk({
        ok: true,
        checks: [
          { id: 'python', status: 'ok', detail: 'python 3.12 found', advisory: false },
          { id: 'disk', status: 'fail', detail: 'no space left on the install volume', advisory: false },
        ],
      }),
    })

    render(<SetupDoctorPanel />)
    expand()

    await waitFor(() => expect(screen.getByText('Install usable')).toBeInTheDocument())
    expect(fetchMock).toHaveBeenCalledTimes(1)
    expect(fetchMock.mock.calls[0][0]).toBe(STATUS_URL)

    const failRow = document.querySelector(`.${FAIL_CLASS}`)
    expect(failRow).not.toBeNull()
    expect(failRow.classList.contains(REQUIRED_CLASS)).toBe(true)
    expect(failRow.classList.contains(ADVISORY_CLASS)).toBe(false)
    expect(failRow.textContent).toContain('no space left on the install volume')

    // the healthy required row is the neutral/green tone
    const okRow = document.querySelector(`.${OK_CLASS}`)
    expect(okRow).not.toBeNull()
    expect(okRow.classList.contains(REQUIRED_CLASS)).toBe(true)
  })

  it('an advisory warn row is amber and never red', async () => {
    stubFetchByUrl({
      [STATUS_URL]: jsonOk({
        ok: true,
        checks: [
          { id: 'macos_signing', status: 'warn', detail: 'launcher is not notarised', advisory: true },
        ],
      }),
    })

    render(<SetupDoctorPanel />)
    expand()

    await waitFor(() => expect(screen.getByText('Install usable')).toBeInTheDocument())

    const row = document.querySelector(`.${ADVISORY_CLASS}`)
    expect(row).not.toBeNull()
    expect(row.classList.contains(WARN_CLASS)).toBe(true)
    expect(row.classList.contains(FAIL_CLASS)).toBe(false)
    expect(document.querySelector(`.${FAIL_CLASS}`)).toBeNull()
    expect(row.textContent).toContain('does not block install')
  })

  it('fail-safe: a check with NO advisory key renders as required, not advisory', async () => {
    stubFetchByUrl({
      [STATUS_URL]: jsonOk({
        ok: false,
        checks: [
          { id: 'home', status: 'ok', detail: 'home directory resolved' },
          { id: 'interpreter', status: 'fail', detail: 'no python on PATH' },
        ],
      }),
    })

    render(<SetupDoctorPanel />)
    expand()

    await waitFor(() => expect(screen.getByText('Install is not usable')).toBeInTheDocument())

    expect(document.querySelector(`.${ADVISORY_CLASS}`)).toBeNull()
    const rows = allRows()
    expect(rows.length).toBe(2)
    rows.forEach((row) => {
      expect(row.classList.contains(REQUIRED_CLASS)).toBe(true)
      expect(row.textContent).not.toContain('does not block install')
    })
    // a flagless 'fail' therefore keeps the required red treatment
    expect(document.querySelector(`.${FAIL_CLASS}`)).not.toBeNull()
  })

  it('the advisory/required split is driven by the flag, not by the id', async () => {
    stubFetchByUrl({
      [STATUS_URL]: jsonOk({
        ok: false,
        checks: [
          { id: 'zzz_advisory', status: 'warn', detail: 'nickname collision', advisory: true },
          { id: 'aaa_required', status: 'fail', detail: 'interpreter missing', advisory: false },
        ],
      }),
    })

    render(<SetupDoctorPanel />)
    expand()

    await waitFor(() => expect(screen.getByText('Install is not usable')).toBeInTheDocument())

    const rows = allRows()
    expect(rows.map((row) => row.querySelector('.setup-doctor-row-id').textContent)).toEqual([
      'aaa_required',
      'zzz_advisory',
    ])

    // required row first, red, without the advisory copy
    expect(rows[0].classList.contains(REQUIRED_CLASS)).toBe(true)
    expect(rows[0].classList.contains(FAIL_CLASS)).toBe(true)
    expect(rows[0].classList.contains(ADVISORY_CLASS)).toBe(false)
    expect(rows[0].textContent).not.toContain('does not block install')

    // advisory row second, amber, never red
    expect(rows[1].classList.contains(ADVISORY_CLASS)).toBe(true)
    expect(rows[1].classList.contains(WARN_CLASS)).toBe(true)
    expect(rows[1].classList.contains(FAIL_CLASS)).toBe(false)
    expect(rows[1].classList.contains(REQUIRED_CLASS)).toBe(false)
    expect(rows[1].textContent).toContain('does not block install')
  })
})
