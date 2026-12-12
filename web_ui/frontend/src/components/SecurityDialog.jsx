/*
 * SecurityDialog.jsx
 *
 * Modal dialog that prompts the user to approve or deny a tool execution
 * request from the AI agent.  Shown automatically when a SECURITY_PROMPT
 * event arrives over the WebSocket.
 *
 * Props:
 *   prompt      — object with { request_id, tool_name, capabilities, arguments, description }
 *   sendCommand — WS sendCommand function
 *   onDismiss   — called when the dialog is resolved or cancelled
 */
import React, { useCallback, useState } from 'react';

// ── Shared style constants (Catppuccin Mocha) ───────────────────────────────
const BACKDROP = {
  position: 'fixed',
  top: 0, left: 0, right: 0, bottom: 0,
  background: 'rgba(0,0,0,0.6)',
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'center',
  zIndex: 1060, // above provider modals (1050)
};

const CARD = {
  background: '#313244',
  border: '1px solid #585b70',
  borderRadius: '8px',
  padding: '1.25rem',
  width: '520px',
  maxWidth: '90vw',
  boxShadow: '0 4px 20px rgba(0,0,0,0.4)',
  display: 'flex',
  flexDirection: 'column',
  gap: '0.75rem',
};

const BADGE_STYLE = {
  display: 'inline-block',
  background: '#45475a',
  color: '#89b4fa',
  padding: '0.2rem 0.5rem',
  borderRadius: '4px',
  fontSize: '0.75rem',
  fontWeight: 600,
  fontFamily: 'monospace',
};

const CAP_BADGE = {
  display: 'inline-block',
  background: '#1e1e2e',
  color: '#a6e3a1',
  padding: '0.15rem 0.45rem',
  borderRadius: '3px',
  fontSize: '0.72rem',
  fontFamily: 'monospace',
  margin: '0.15rem 0.25rem 0.15rem 0',
};

// ── Salient subject ────────────────────────────────────────────────
// The headline above is generic ("Tool 'x' requires your approval") because the
// backend sends no `description`. What the operator actually needs in order to
// judge the request is the ONE thing the call acts on: the command it will run,
// the file it will touch, the URL it will reach. Those live in `arguments`,
// which used to be reachable only by reading raw JSON.
//
// The table is key-based, never tool-based: every `key` below is a real
// top-level argument of tools shipped in this repo (pydantic `Field(...)`),
// and each label only repeats what the repo's own field description already
// says — e.g. host_bash's `command` is "Shell command to execute on the host
// machine", file_preview's `filename` is "Path to the file to preview",
// mcp_manager's `url` is "URL for HTTP/SSE server". No claim is made about
// what a tool DOES with the value; an argument not listed here is simply left
// in the Arguments block below, untouched and uninterpreted.
const SUBJECT_FIELDS = [
  // execution payloads (tools/: host_bash_tool, docker_code_runner,
  // container_control, mcp_manager)
  { key: 'command', label: 'Command' },
  { key: 'script', label: 'Script' },
  // network targets (tools/: mcp_manager `url`, git_info_tool `clone_url`)
  { key: 'url', label: 'URL' },
  { key: 'clone_url', label: 'Clone URL' },
  // filesystem targets (read_file / code_modifier / apply_edits / field_viewer
  // `file_path`; file_preview / file_summary / file_editor `filename`;
  // file_mover `source_path` / `source_paths` / `destination_path`;
  // directory_tree / glob / file_search `directory`)
  { key: 'file_path', label: 'File' },
  { key: 'filename', label: 'File' },
  { key: 'source_path', label: 'Source' },
  { key: 'source_paths', label: 'Sources' },
  { key: 'destination_path', label: 'Destination' },
  { key: 'directory', label: 'Directory' },
  { key: 'files', label: 'Files' },
  // retrieval / matching selectors (search_codebase / knowledge_base /
  // check_system `query`; file_search / glob `pattern`; apply_edits /
  // refactor_tool `file_pattern`)
  { key: 'query', label: 'Query' },
  { key: 'pattern', label: 'Pattern' },
  { key: 'file_pattern', label: 'Pattern' },
];

// Amber (#f9e2af) is the operator's caution / pending-`ask` slot — the colour of
// the `ask` permission pill — and this dialog exists only because an `ask` gate fired.
const SUBJECT_BOX = {
  background: '#181825',
  borderLeft: '3px solid #f9e2af',
  borderRadius: '4px',
  padding: '0.45rem 0.6rem',
  display: 'flex',
  flexDirection: 'column',
  gap: '0.15rem',
  maxHeight: '9rem',
  overflow: 'auto',
};

const SUBJECT_LABEL = {
  fontSize: '0.72rem',
  color: '#f9e2af',
  fontWeight: 600,
};

const SUBJECT_VALUE = {
  fontFamily: 'monospace',
  fontSize: '0.9rem',
  color: '#cdd6f4',
  lineHeight: 1.45,
  whiteSpace: 'pre-wrap',
  wordBreak: 'break-all',
};

// A subject value is one-to-one with what the operator typed/will get: strings
// verbatim (blank ones are not a subject), and string arrays element-by-element
// (apply_edits `files`, file_mover `source_paths`). Anything else — numbers,
// booleans, nested objects — is NOT lifted out: it is left to the JSON block,
// because rendering it as "the subject" would mean inventing a reading of it.
function subjectValues(value) {
  if (typeof value === 'string') {
    return value.trim() ? [value] : [];
  }
  if (Array.isArray(value)) {
    return value.filter((item) => typeof item === 'string' && item.trim());
  }
  return [];
}

function collectSubjects(args) {
  if (!args || typeof args !== 'object') return [];
  const subjects = [];
  for (const field of SUBJECT_FIELDS) {
    if (!Object.prototype.hasOwnProperty.call(args, field.key)) continue;
    const values = subjectValues(args[field.key]);
    if (values.length > 0) subjects.push({ ...field, values });
  }
  return subjects;
}

function SecurityDialog({ prompt, sendCommand, onDismiss }) {
  const [remember, setRemember] = useState(false);
  const subjects = collectSubjects(prompt.arguments);

  const handleApprove = useCallback(() => {
    sendCommand('security_response', {
      request_id: prompt.request_id,
      approved: true,
      remember,
    });
    onDismiss();
  }, [prompt.request_id, remember, sendCommand, onDismiss]);

  const handleDeny = useCallback(() => {
    sendCommand('security_response', {
      request_id: prompt.request_id,
      approved: false,
      remember,
    });
    onDismiss();
  }, [prompt.request_id, remember, sendCommand, onDismiss]);

  const handleBackdropClick = useCallback((e) => {
    // Closing the dialog via backdrop cancels (denies) the prompt
    if (e.target === e.currentTarget) {
      sendCommand('security_response', {
        request_id: prompt.request_id,
        approved: false,
        remember: false,
      });
      onDismiss();
    }
  }, [prompt.request_id, sendCommand, onDismiss]);

  return (
    <div style={BACKDROP} onClick={handleBackdropClick} data-testid="security-dialog-backdrop">
      <div style={CARD} onClick={(e) => e.stopPropagation()} data-testid="security-dialog">
        {/* ── Header ────────────────────────────────────────────── */}
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
          <div style={{ display: 'flex', alignItems: 'center', gap: '0.5rem' }}>
            <span style={{ fontSize: '1.1rem' }}>🔒</span>
            <strong style={{ fontSize: '0.95rem', color: '#f9e2af' }}>
              Security Prompt
            </strong>
          </div>
          {prompt.tool_name && (
            <span style={BADGE_STYLE}>{prompt.tool_name}</span>
          )}
        </div>

        {/* ── Description ───────────────────────────────────────── */}
        <p style={{ fontSize: '0.85rem', color: '#cdd6f4', margin: 0, lineHeight: 1.5 }}>
          {prompt.description || `Tool '${prompt.tool_name || 'unknown'}' requires your approval to proceed.`}
        </p>

        {/* ── Salient subject (the command / file / URL itself) ─── */}
        {subjects.length > 0 && (
          <div
            data-testid="security-dialog-subject"
            style={{ display: 'flex', flexDirection: 'column', gap: '0.4rem' }}
          >
            {subjects.map((subject) => (
              <div key={subject.key} style={SUBJECT_BOX}>
                <div style={SUBJECT_LABEL}>{subject.label}:</div>
                {subject.values.map((value, i) => (
                  <div
                    key={i}
                    data-testid="security-dialog-subject-value"
                    data-subject-key={subject.key}
                    style={SUBJECT_VALUE}
                  >
                    {value}
                  </div>
                ))}
              </div>
            ))}
          </div>
        )}

        {/* ── Capabilities ──────────────────────────────────────── */}
        {prompt.capabilities && prompt.capabilities.length > 0 && (
          <div>
            <div style={{ fontSize: '0.78rem', color: '#a6adc8', marginBottom: '0.25rem', fontWeight: 600 }}>
              Required Capabilities:
            </div>
            <div>
              {prompt.capabilities.map((cap, i) => (
                <span key={i} style={CAP_BADGE}>{cap}</span>
              ))}
            </div>
          </div>
        )}

        {/* ── Arguments (collapsed preview) ─────────────────────── */}
        {prompt.arguments && Object.keys(prompt.arguments).length > 0 && (
          <div>
            <div style={{ fontSize: '0.78rem', color: '#a6adc8', marginBottom: '0.25rem', fontWeight: 600 }}>
              Arguments:
            </div>
            <pre style={{
              background: '#181825',
              color: '#bac2de',
              padding: '0.5rem 0.65rem',
              borderRadius: '4px',
              fontSize: '0.78rem',
              fontFamily: 'monospace',
              overflow: 'auto',
              maxHeight: '120px',
              margin: 0,
              whiteSpace: 'pre-wrap',
              wordBreak: 'break-all',
            }}>
              {JSON.stringify(prompt.arguments, null, 2)}
            </pre>
          </div>
        )}

        {/* ── Remember checkbox ─────────────────────────────────── */}
        <label style={{
          display: 'flex',
          alignItems: 'center',
          gap: '0.4rem',
          fontSize: '0.82rem',
          color: '#a6adc8',
          cursor: 'pointer',
          userSelect: 'none',
        }}>
          <input
            type="checkbox"
            checked={remember}
            onChange={(e) => setRemember(e.target.checked)}
            style={{ accentColor: '#89b4fa', cursor: 'pointer' }}
          />
          Remember this decision for the current session
        </label>

        {/* ── Action buttons ────────────────────────────────────── */}
        <div style={{ display: 'flex', gap: '0.5rem', justifyContent: 'flex-end', marginTop: '0.25rem' }}>
          <button
            onClick={handleDeny}
            style={{
              background: '#45475a',
              color: '#f38ba8',
              border: '1px solid #f38ba8',
              borderRadius: '4px',
              padding: '0.45rem 1.25rem',
              cursor: 'pointer',
              fontWeight: 600,
              fontSize: '0.85rem',
              transition: 'background 0.15s',
            }}
            onMouseEnter={(e) => { e.currentTarget.style.background = '#585b70' }}
            onMouseLeave={(e) => { e.currentTarget.style.background = '#45475a' }}
          >
            Deny
          </button>
          <button
            onClick={handleApprove}
            style={{
              background: '#a6e3a1',
              color: '#1e1e2e',
              border: 'none',
              borderRadius: '4px',
              padding: '0.45rem 1.25rem',
              cursor: 'pointer',
              fontWeight: 600,
              fontSize: '0.85rem',
              transition: 'background 0.15s',
            }}
            onMouseEnter={(e) => { e.currentTarget.style.background = '#94e2d5' }}
            onMouseLeave={(e) => { e.currentTarget.style.background = '#a6e3a1' }}
          >
            Approve
          </button>
        </div>
      </div>
    </div>
  );
}

export default React.memo(SecurityDialog);
