// @vitest-environment jsdom
/*
 * SecurityDialog.test.jsx — the approval prompt must name the thing it is
 * asking about.
 *
 * Operator directive: "when the agent needs approval, show me the exact command
 * or file path, not a generic Allow/Deny" — rationale: a prompt that only says
 * "Tool 'host_bash' requires your approval to proceed." trains the user to
 * rubber-stamp, because it carries nothing to decide on.
 *
 * The backend emits no `description`, so the generic sentence is what users
 * actually saw, and the only concrete detail (the arguments) sat in a raw JSON
 * <pre>. The dialog now lifts the salient argument into its own block next to
 * the headline. The rule under test is the one the component implements:
 *
 *   the subject is selected by ARGUMENT KEY, never by tool name, and only for
 *   keys that are real top-level arguments of tools shipped in this repo
 *   (tools/*.py `Field(description=...)`). The label repeats what that field
 *   description already says and nothing more. An argument that is not in the
 *   table is NOT interpreted — it stays in the Arguments JSON block untouched.
 *
 * So the negative tests matter as much as the positive ones: an unknown key
 * (apply_edits' `edits`), a non-string value, or a blank string must produce NO
 * subject rather than a guess. That is the difference between surfacing a fact
 * and inventing one.
 *
 * The prompt and response payloads below mirror the real event shape:
 *   prompt   {request_id, agent_id, tool_name, capabilities, arguments,
 *             session_id, policy_type, policy_target}
 *   response {request_id, approved, remember}
 *
 * STATUS: EXECUTED AND PASSING — 22/22 tests green via
 *   `npx vitest run src/components/__tests__/SecurityDialog.test.jsx`
 */

import React from 'react'
import { describe, it, expect, vi, afterEach } from 'vitest'
import { render, screen, fireEvent, cleanup } from '@testing-library/react'
import '@testing-library/jest-dom/vitest'

import SecurityDialog from '../SecurityDialog'

// One real-shaped prompt; each test overrides only what it is about.
function makePrompt(overrides = {}) {
  return {
    request_id: 'req-1',
    agent_id: 'agent-1',
    tool_name: 'host_bash',
    capabilities: ['host_bash'],
    arguments: { command: 'ls -la' },
    session_id: 'sess-1',
    policy_type: 'tool',
    policy_target: 'host_bash',
    ...overrides,
  }
}

function setup(overrides = {}) {
  const sendCommand = vi.fn()
  const onDismiss = vi.fn()
  render(
    <SecurityDialog
      prompt={makePrompt(overrides)}
      sendCommand={sendCommand}
      onDismiss={onDismiss}
    />
  )
  return { sendCommand, onDismiss }
}

const subjectValues = () => screen.queryAllByTestId('security-dialog-subject-value')

afterEach(() => {
  cleanup()
})

// ────────────────────────────────────────────────────────────────────────────
// The decision itself (regression cover: this file had none before)
// ────────────────────────────────────────────────────────────────────────────
describe('SecurityDialog — approve / deny', () => {
  it('Approve sends approved:true with remember:false and dismisses', () => {
    const { sendCommand, onDismiss } = setup()

    fireEvent.click(screen.getByText('Approve'))

    expect(sendCommand).toHaveBeenCalledTimes(1)
    expect(sendCommand).toHaveBeenCalledWith('security_response', {
      request_id: 'req-1',
      approved: true,
      remember: false,
    })
    expect(onDismiss).toHaveBeenCalledTimes(1)
  })

  it('Deny sends approved:false and dismisses', () => {
    const { sendCommand, onDismiss } = setup()

    fireEvent.click(screen.getByText('Deny'))

    expect(sendCommand).toHaveBeenCalledWith('security_response', {
      request_id: 'req-1',
      approved: false,
      remember: false,
    })
    expect(onDismiss).toHaveBeenCalledTimes(1)
  })

  it("carries the 'Remember this decision' checkbox on the decision", () => {
    const { sendCommand } = setup()

    fireEvent.click(screen.getByRole('checkbox'))
    fireEvent.click(screen.getByText('Deny'))

    expect(sendCommand).toHaveBeenCalledWith('security_response', {
      request_id: 'req-1',
      approved: false,
      remember: true,
    })
  })

  it("backdrop click denies with remember:false even when 'remember' is checked", () => {
    const { sendCommand, onDismiss } = setup()

    fireEvent.click(screen.getByRole('checkbox'))
    fireEvent.click(screen.getByTestId('security-dialog-backdrop'))

    expect(sendCommand).toHaveBeenCalledWith('security_response', {
      request_id: 'req-1',
      approved: false,
      remember: false,
    })
    expect(onDismiss).toHaveBeenCalledTimes(1)
  })

  it('a click inside the card resolves nothing', () => {
    const { sendCommand, onDismiss } = setup()

    fireEvent.click(screen.getByTestId('security-dialog'))

    expect(sendCommand).not.toHaveBeenCalled()
    expect(onDismiss).not.toHaveBeenCalled()
  })
})

// ────────────────────────────────────────────────────────────────────────────
// The salient subject — the whole point of this change
// ────────────────────────────────────────────────────────────────────────────
describe('SecurityDialog — salient subject', () => {
  it('surfaces the shell command verbatim, above the raw Arguments JSON', () => {
    setup({ arguments: { command: 'rm -rf build && echo done' } })

    // The exact string, unmodified and unaugmented by any prose of ours.
    expect(subjectValues()).toHaveLength(1)
    expect(subjectValues()[0]).toHaveTextContent('rm -rf build && echo done')
    expect(subjectValues()[0]).toHaveAttribute('data-subject-key', 'command')
    expect(screen.getByText('Command:')).toBeInTheDocument()

    // It is ABOVE the JSON block, so it reads before the raw dump rather than
    // after it.
    const argumentsLabel = screen.getByText('Arguments:')
    expect(
      subjectValues()[0].compareDocumentPosition(argumentsLabel) &
        Node.DOCUMENT_POSITION_FOLLOWING
    ).toBeTruthy()

    // The raw arguments are still there, verbatim — the subject is an addition,
    // not a replacement (the user keeps the full evidence).
    expect(document.querySelector('pre').textContent).toContain(
      '"command": "rm -rf build && echo done"'
    )
  })

  it('surfaces a file path for file_path arguments (read_file / ApplyEdits shape)', () => {
    setup({
      tool_name: 'read_file',
      capabilities: ['filesystem:read'],
      arguments: { file_path: '/workspace/wt/report.md' },
    })

    expect(subjectValues()).toHaveLength(1)
    expect(subjectValues()[0]).toHaveTextContent('/workspace/wt/report.md')
    expect(subjectValues()[0]).toHaveAttribute('data-subject-key', 'file_path')
    expect(screen.getByText('File:')).toBeInTheDocument()
  })

  it('surfaces a file path for filename arguments (file_preview shape)', () => {
    setup({
      tool_name: 'FilePreviewTool',
      capabilities: ['filesystem:read'],
      arguments: { filename: 'src/components/SecurityDialog.jsx' },
    })

    expect(subjectValues()[0]).toHaveTextContent('src/components/SecurityDialog.jsx')
    expect(subjectValues()[0]).toHaveAttribute('data-subject-key', 'filename')
    expect(screen.getByText('File:')).toBeInTheDocument()
  })

  it('surfaces a URL for url arguments (mcp_manager shape)', () => {
    setup({
      tool_name: 'mcp_connect',
      capabilities: ['network'],
      arguments: { url: 'http://127.0.0.1:8000/mcp', transport: 'http' },
    })

    expect(subjectValues()[0]).toHaveTextContent('http://127.0.0.1:8000/mcp')
    expect(subjectValues()[0]).toHaveAttribute('data-subject-key', 'url')
    expect(screen.getByText('URL:')).toBeInTheDocument()
  })

  it('surfaces directory and query arguments with their own labels', () => {
    setup({
      tool_name: 'FileSearchTool',
      capabilities: ['filesystem:read'],
      arguments: { directory: '/workspace/wt/live-view-observe-only', query: 'approval prompt' },
    })

    expect(screen.getByText('Directory:')).toBeInTheDocument()
    expect(screen.getByText('Query:')).toBeInTheDocument()
    expect(subjectValues().map((el) => el.getAttribute('data-subject-key'))).toEqual([
      'directory',
      'query',
    ])
  })

  it('keeps several subjects in a stable order (command before directory)', () => {
    setup({ arguments: { directory: '/workspace', command: 'pytest -q' } })

    expect(subjectValues().map((el) => el.getAttribute('data-subject-key'))).toEqual([
      'command',
      'directory',
    ])
  })

  it('renders both file_path and filename when a tool sends both', () => {
    setup({ arguments: { file_path: '/a/b.py', filename: '/c/d.py' } })

    expect(screen.getAllByText('File:')).toHaveLength(2)
    expect(subjectValues().map((el) => el.textContent)).toEqual(['/a/b.py', '/c/d.py'])
  })

  it('lists every path of an array argument on its own line', () => {
    setup({
      tool_name: 'ApplyEdits',
      capabilities: ['filesystem:write'],
      arguments: { files: ['/a.py', '/b.py'], edits: [{ find: 'x', replace: 'y' }] },
    })

    const values = subjectValues()
    expect(values).toHaveLength(2)
    expect(values.map((el) => el.textContent)).toEqual(['/a.py', '/b.py'])
    expect(values.every((el) => el.getAttribute('data-subject-key') === 'files')).toBe(true)
    expect(screen.getByText('Files:')).toBeInTheDocument()
  })
})

// ────────────────────────────────────────────────────────────────────────────
// What the dialog must NOT do: invent a subject
// ────────────────────────────────────────────────────────────────────────────
describe('SecurityDialog — no invented subject', () => {
  it('does not invent a subject for an unrecognised argument, and keeps it in the JSON block', () => {
    setup({
      tool_name: 'ApplyEdits',
      capabilities: ['filesystem:write'],
      arguments: { edits: [{ find: 'x', replace: 'y' }], preview: true },
    })

    expect(screen.queryByTestId('security-dialog-subject')).toBeNull()
    // Nothing was dropped: the arguments are still fully visible.
    expect(document.querySelector('pre').textContent).toContain('"preview": true')
  })

  it('ignores non-string and blank values instead of stringifying them', () => {
    setup({ arguments: { command: 42, file_path: '   ', keep_recent_turns: 3 } })

    expect(screen.queryByTestId('security-dialog-subject')).toBeNull()
    expect(screen.getByText('Arguments:')).toBeInTheDocument()
  })

  it('renders neither subject nor Arguments when arguments is empty', () => {
    setup({ arguments: {} })

    expect(screen.queryByTestId('security-dialog-subject')).toBeNull()
    expect(screen.queryByText('Arguments:')).toBeNull()
  })

  it('renders neither subject nor Arguments when arguments is missing', () => {
    setup({ arguments: undefined })

    expect(screen.queryByTestId('security-dialog-subject')).toBeNull()
    expect(screen.queryByText('Arguments:')).toBeNull()
  })
})

// ────────────────────────────────────────────────────────────────────────────
// Headline / capabilities
// ────────────────────────────────────────────────────────────────────────────
describe('SecurityDialog — headline and capabilities', () => {
  it('shows the backend description when one is present', () => {
    setup({ description: 'Tool requires your approval.' })

    expect(screen.getByText('Tool requires your approval.')).toBeInTheDocument()
    expect(
      screen.queryByText("Tool 'host_bash' requires your approval to proceed.")
    ).toBeNull()
  })

  it('falls back to the tool-named sentence when there is no description', () => {
    setup({ description: undefined })

    expect(
      screen.getByText("Tool 'host_bash' requires your approval to proceed.")
    ).toBeInTheDocument()
  })

  it("falls back to 'unknown' when the prompt has no tool_name", () => {
    setup({ tool_name: undefined, description: undefined })

    expect(
      screen.getByText("Tool 'unknown' requires your approval to proceed.")
    ).toBeInTheDocument()
  })

  it('renders the required capability chips', () => {
    // Chips only: the fixture's tool_name is 'host_bash', so a capability with
    // that same text would be ambiguous with the header badge.
    setup({ capabilities: ['filesystem:write', 'filesystem:read'] })

    expect(screen.getByText('Required Capabilities:')).toBeInTheDocument()
    expect(screen.getByText('filesystem:write')).toBeInTheDocument()
    expect(screen.getByText('filesystem:read')).toBeInTheDocument()
  })

  it('badges the tool name in the header', () => {
    setup({ tool_name: 'host_bash', capabilities: ['filesystem:read'] })

    expect(screen.getByText('Security Prompt')).toBeInTheDocument()
    expect(screen.getByText('host_bash')).toBeInTheDocument()
  })
})
