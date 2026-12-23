// @vitest-environment jsdom
// --- FolderBrowser.test.jsx ---
// Windows first-run: a dead backend must read as a dead backend (not as an
// undeterminable home directory), a backend-answered home problem keeps the
// home-directory message, and a typed path is usable even when browsing fails.

import React from 'react'
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, fireEvent, cleanup, waitFor } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'
import FolderBrowser from '../FolderBrowser'

function jsonOk(data, status = 200) {
  return { ok: true, status, json: async () => data, text: async () => JSON.stringify(data) }
}

function stubFetchByUrl(routes) {
  const calls = []
  const fetchMock = vi.fn(async (input, init) => {
    const url = typeof input === 'string' ? input : String(input)
    calls.push(url)
    const func = routes.find((r) => typeof r.match === 'function' && r.match(url, init))
    const str = routes
      .filter((r) => typeof r.match === 'string' && url.includes(r.match))
      .sort((a, b) => b.match.length - a.match.length)[0]
    const route = func || str
    if (!route) return jsonOk({})
    return typeof route.value === 'function' ? route.value(url, init) : route.value
  })
  vi.stubGlobal('fetch', fetchMock)
  return { fetchMock, calls }
}

const BROWSE_OK = jsonOk({
  success: true,
  current_path: '/home/test',
  entries: [
    { name: 'project', is_dir: true },
    { name: 'notes.txt', is_dir: false },
  ],
})

afterEach(() => {
  cleanup()
  vi.unstubAllGlobals()
})

describe('FolderBrowser', () => {
  it('reports a dead backend when the home lookup rejects', async () => {
    stubFetchByUrl([
      {
        match: '/api/user-home',
        value: () => {
          throw new Error('ECONNREFUSED')
        },
      },
    ])

    render(<FolderBrowser onSelect={vi.fn()} />)

    expect(await screen.findByText(/Backend not running/i)).toBeInTheDocument()
    expect(screen.getByText(/logs\/backend_startup\.log/)).toBeInTheDocument()
    expect(screen.queryByText(/Could not determine home directory/i)).not.toBeInTheDocument()
  })

  it('keeps the home-directory message when the backend answers without a home', async () => {
    stubFetchByUrl([
      { match: '/api/user-home', value: jsonOk({ home: null, error: 'no home directory' }) },
    ])

    render(<FolderBrowser onSelect={vi.fn()} />)

    expect(await screen.findByText(/Could not determine home directory/i)).toBeInTheDocument()
    expect(screen.queryByText(/Backend not running/i)).not.toBeInTheDocument()
  })

  it('hands a typed Windows path to onSelect via "Use This Path"', async () => {
    stubFetchByUrl([
      { match: '/api/user-home', value: jsonOk({ home: '/home/test' }) },
      { match: '/api/browse', value: BROWSE_OK },
    ])
    const onSelect = vi.fn()

    render(<FolderBrowser onSelect={onSelect} />)
    await screen.findByText(/project/)

    const input = screen.getByRole('textbox', { name: /workspace folder path/i })
    fireEvent.change(input, { target: { value: 'C:\\Users\\me\\project' } })
    fireEvent.click(screen.getByRole('button', { name: /use this path/i }))

    await waitFor(() => expect(onSelect).toHaveBeenCalledWith('C:\\Users\\me\\project'))
    expect(onSelect).toHaveBeenCalledTimes(1)
  })
})
