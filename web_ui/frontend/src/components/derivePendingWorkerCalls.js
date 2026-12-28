/*
 * derivePendingWorkerCalls.js
 *
 * Named after what it exports, and deliberately NOT after the component that
 * imports it. `WaitingOnWorkers.jsx` (this directory) is the React component;
 * until this rename the pure module beside it was `waitingOnWorkers.js` -- the
 * two basenames differed only in CASE. On a case-insensitive filesystem
 * (Windows, and macOS by default) those are the same file name, and Vite's
 * default extension order tries `.js` before `.jsx`, so ChatPanel.jsx's
 * `import WaitingOnWorkers from './WaitingOnWorkers'` bound THIS module, called
 * it as a component, and React was handed the object it returns -> minified
 * React error #31 on session open. Linux CI could not see it. So: a module in
 * this directory must never again share a case-insensitive basename with a
 * component, and `src/__tests__/caseCollision.test.js` fails the build if two
 * files in one directory do.
 *
 * Pure derivation of the pending Worker tool calls a transcript already holds.
 * No React, no imports: every number the strip shows has to be traceable to a
 * row of the conversation and its own recorded arguments.
 *
 * What counts as "pending": the store (store/useStore.js) folds a
 * `role:'tool_call'` row together with the `role:'tool_result'` row that shares
 * its `tool_call_id`, keeping the call envelope in `content` and the outcome in
 * `result`. A call that has not returned yet is therefore a row with
 * `role === 'tool_call'` and a FALSY `result`.
 *
 * The envelope is `json.dumps({'name': ..., 'arguments': ...})`
 * (web_ui/backend/message_display.py). When the backend cannot decode the
 * provider's arguments it stores `{arguments_error, raw_arguments}` instead of
 * a bare string — such a row's action is UNKNOWN and is skipped, never guessed.
 */

const WORKER_TOOL_NAME = 'worker'
const WAITING_ACTIONS = new Set(['join', 'wait_for_job'])
const RUNNING_ACTIONS = new Set(['query', 'spawn', 'submit_query'])

/* Parse a call row into its `arguments` object, or null when nothing about the
 * call can be trusted (broken envelope, arguments_error, foreign tool). */
function parseWorkerCall(msg) {
  let envelope = msg.content
  if (typeof envelope === 'string') {
    try {
      envelope = JSON.parse(envelope)
    } catch (e) {
      return null
    }
  }
  if (!envelope || typeof envelope !== 'object' || Array.isArray(envelope)) return null
  if (envelope.arguments_error) return null
  const name = typeof envelope.name === 'string' ? envelope.name : ''
  if (name.toLowerCase() !== WORKER_TOOL_NAME) return null
  let args = envelope.arguments
  // Some rows carry the arguments themselves as a JSON string.
  if (typeof args === 'string') {
    try {
      args = JSON.parse(args)
    } catch (e) {
      return null
    }
  }
  if (args === undefined || args === null) args = {}
  if (typeof args !== 'object' || Array.isArray(args)) return null
  return args
}

/* How many workers a wait targets, or null when the call does not say.
 * A bare `join` waits on everything, so its count is genuinely unknown. */
function waitingTargetCount(args) {
  if (Array.isArray(args.query_ids)) return args.query_ids.length
  if (Array.isArray(args.worker_query)) return args.worker_query.length
  if (typeof args.worker_query === 'string' && args.worker_query.length > 0) return 1
  return null
}

export function derivePendingWorkerCalls(messages) {
  const calls = []
  let waitingCalls = 0
  let runningCalls = 0
  let waitingTargets = 0
  let unknownTargets = false

  const list = Array.isArray(messages) ? messages : []
  for (const msg of list) {
    if (!msg || msg.role !== 'tool_call') continue
    // Is the outcome already in? `foldToolPair` (store/useStore.js) writes
    // `result` only when its `firstText(...)` produced something, and
    // `firstText` skips `undefined`, `null` and `''`. So an UNRESOLVED row is
    // one whose `result` is absent or null; ANY other value is an outcome that
    // already landed -- including the falsy `''`/`0`/`false`, which a
    // truthiness test would mistake for "still running" and leave the strip
    // claiming a wait forever.
    if (msg.result !== undefined && msg.result !== null) continue

    const args = parseWorkerCall(msg)
    if (!args) continue

    const action = typeof args.action === 'string' ? args.action : ''
    const toolCallId = typeof msg.tool_call_id === 'string' ? msg.tool_call_id : ''

    if (WAITING_ACTIONS.has(action)) {
      const targetCount = waitingTargetCount(args)
      waitingCalls += 1
      if (targetCount === null) unknownTargets = true
      else waitingTargets += targetCount
      calls.push({ tool_call_id: toolCallId, action, kind: 'waiting', targetCount })
      continue
    }

    if (RUNNING_ACTIONS.has(action)) {
      runningCalls += 1
      calls.push({ tool_call_id: toolCallId, action, kind: 'running', targetCount: 1 })
    }
    // Everything else (list / check / job_status / inspect / pause / reset /
    // stop, or a missing action) says nothing about a pending wait: skipped.
  }

  return {
    waitingTargets: unknownTargets ? null : waitingTargets,
    waitingCalls,
    runningCalls,
    calls,
  }
}

export default derivePendingWorkerCalls
