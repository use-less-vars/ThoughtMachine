/*
 * noticeSeverity.js
 *
 * The transcript's notice severity scale: who is allowed to shout.
 *
 * There is exactly ONE alarming colour in the transcript and it is reserved
 * for security: a permission change (`kind: 'permissions_changed'`, the F1
 * flow). Warnings are GREY — never amber, which reads as "act now" and would
 * compete with the one red. Everything else is a quieter grey still.
 *
 * Where the kind comes from
 * -------------------------
 * Backend notices are built by agent/core/message.py:make_system_notice, which
 * REQUIRES a `kind` and stamps it into `metadata`:
 *
 *   metadata = { warning_id, system_notice: true, kind }
 *
 * The complete production kind set (grep 'make_system_notice' over the repo;
 * bridge.py:append_system_notice is only a pass-through of what its callers
 * pass in) is:
 *
 *   permissions_changed  web_ui/backend/session_routes.py  → danger
 *   worker_completed     tools/workspace/notice_delivery.py → info
 *   pause_nudge          agent/core/agent.py               → info
 *   resume_notice        agent/core/agent.py               → info
 *   report_required      agent/core/agent.py               → info
 *   stop_notice          agent/core/agent.py               → info
 *
 * Untagged notices (components/chat/adaptWorkerEvent.js)
 * ------------------------------------------------------
 * Some notices never reach the backend's helper at all: the worker-event
 * adapter builds them in the UI, so they carry `is_system_notification: true`
 * and NO metadata — no kind to read. Token / turn / time warnings are real
 * degradations and must be grey-with-a-rule rather than info-quiet, so for
 * those the only signal available is the sentence itself.
 *
 * The content patterns below are a HEURISTIC over the operator-facing text,
 * not a second routing table: they match the wording the monitors actually
 * emit (agent/core/state.py — '**Token usage warning: ...**',
 * 'Token usage is at the critical threshold (...)',
 * '**Turn limit warning/critical**', '**Time warning**', '**Time critical**'),
 * and the all-clear sentences ('Token usage has returned to safe levels after
 * summarization.', 'Context has been summarized. ...') deliberately match
 * nothing, so they stay info. An unrecognised notice is info — the scale fails
 * quiet, never red.
 */

/* ── The scale ── */
export const NOTICE_SEVERITY = Object.freeze({
  DANGER: 'danger',
  WARNING: 'warning',
  INFO: 'info',
})

/* Severity → the modifier class applied to the bubble root in MessageBubble.
 * The colours live in styles.css (.message-severity-*). */
export const SEVERITY_CLASS = Object.freeze({
  danger: 'message-severity-danger',
  warning: 'message-severity-warning',
  info: 'message-severity-info',
})

/* Kinds that must raise the ONE red. Security only: a kind that merely
 * reports bad news belongs in warning. */
export const SECURITY_KINDS = Object.freeze(['permissions_changed'])

/* Degradation kinds. Declared so a producer that starts tagging these gets the
 * right severity from `kind` alone, without depending on its wording. */
export const WARNING_KINDS = Object.freeze([
  'token_warning',
  'turn_warning',
  'time_warning',
  'budget_warning',
])

/* Untagged-notice heuristic: wording that means "this is a degradation".
 * Every branch is a containment test over msg.content. */
const WARNING_TEXT_PATTERNS = Object.freeze([
  /\bwarning\b/i,
  /\bcritical\b/i,
  /\bnearing\b/i,
  /\brunning out of\b/i,
  /\bhas exceeded\b/i,
])

function metadataKind(msg) {
  const metadata = msg && msg.metadata
  if (!metadata) return ''
  const kind = metadata.kind
  return typeof kind === 'string' ? kind.trim() : ''
}

/**
 * Severity of a system notice: 'danger' | 'warning' | 'info'.
 *
 *   danger  — security/F1 (`permissions_changed`)
 *   warning — a degradation (token / turn / time / budget)
 *   info    — everything else, including any kind this scale does not know
 *
 * A message with no kind at all falls back to the content heuristic above and
 * then to 'info': quiet, never alarming.
 */
export function noticeSeverity(msg) {
  const kind = metadataKind(msg)
  if (SECURITY_KINDS.includes(kind)) return NOTICE_SEVERITY.DANGER
  if (WARNING_KINDS.includes(kind)) return NOTICE_SEVERITY.WARNING
  /* An explicit, recognised-but-benign kind is info — no need to read prose. */
  if (kind) return NOTICE_SEVERITY.INFO

  const content = msg && typeof msg.content === 'string' ? msg.content : ''
  if (content && WARNING_TEXT_PATTERNS.some((pattern) => pattern.test(content))) {
    return NOTICE_SEVERITY.WARNING
  }
  return NOTICE_SEVERITY.INFO
}

/**
 * The modifier class for a notice bubble root, e.g. 'message-severity-danger'.
 */
export function noticeSeverityClass(msg) {
  return SEVERITY_CLASS[noticeSeverity(msg)]
}
