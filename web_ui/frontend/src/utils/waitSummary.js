/*
 * waitSummary.js
 *
 * The single value -> text boundary for the waiting-on-workers strip.
 *
 * `derivePendingWorkerCalls` (components/derivePendingWorkerCalls.js) returns an OBJECT:
 *
 *   { waitingTargets, waitingCalls, runningCalls, calls }
 *
 * React refuses an object as a child -- "Objects are not valid as a React child
 * (found: object with keys {waitingTargets, waitingCalls, runningCalls, calls})",
 * minified error #31. So the strip must never hand the derived summary, or any
 * of its fields, to a render slot: `formatWaitSummary` is the one place a
 * derived value becomes a sentence, and it ALWAYS returns a string -- for every
 * input, including hostile ones -- and never throws.
 *
 * It also never fabricates a count. A field that is not a finite positive number
 * counts as zero, an unusable target count reads as "unknown" (the bare
 * "Waiting on workers" wording) instead of an invented number, and a value that
 * carries no counts at all produces '' (render nothing) rather than something
 * object-shaped.
 */

const HOURGLASS = '\u23f3'
const GEAR = '\u2699'
const ELLIPSIS = '\u2026'

/* A nested array may only be walked this deep, so a self-referential array
 * yields '' instead of blowing the stack. */
const MAX_DEPTH = 4

/* A count is only a count when it is a finite number of at least one whole
 * call. NaN, Infinity, negatives, strings, booleans and objects contribute
 * nothing: the strip says less rather than something untrue. */
function count(value) {
  if (typeof value !== 'number') return 0
  if (!Number.isFinite(value) || value <= 0) return 0
  return Math.floor(value)
}

/* How many workers a wait targets, or null when the summary does not say.
 * `null`/`undefined` mean "unknown" (a bare `join` waits on everything); any
 * other non-number, a negative or a non-finite value is equally unknown. */
function targetCount(value) {
  if (value === null || value === undefined) return null
  if (typeof value !== 'number') return null
  if (!Number.isFinite(value) || value < 0) return null
  return Math.floor(value)
}

function formatObject(value) {
  let waitingCalls = 0
  let runningCalls = 0
  let waitingTargets = null
  try {
    waitingCalls = count(value.waitingCalls)
    runningCalls = count(value.runningCalls)
    waitingTargets = targetCount(value.waitingTargets)
  } catch (e) {
    // A throwing getter / proxy says nothing provable: render no summary.
    return ''
  }

  if (waitingCalls > 0) {
    let sentence
    if (waitingTargets === null) sentence = `${HOURGLASS} Waiting on workers${ELLIPSIS}`
    else if (waitingTargets === 1) sentence = `${HOURGLASS} Waiting on 1 worker${ELLIPSIS}`
    else sentence = `${HOURGLASS} Waiting on ${waitingTargets} workers${ELLIPSIS}`
    if (runningCalls > 0) sentence += ` (+${runningCalls} running)`
    return sentence
  }

  if (runningCalls > 0) {
    return runningCalls === 1
      ? `${GEAR} Worker running${ELLIPSIS}`
      : `${GEAR} ${runningCalls} workers running${ELLIPSIS}`
  }

  return ''
}

function format(value, depth) {
  if (value === null || value === undefined) return ''
  const kind = typeof value
  if (kind === 'string') return value
  if (kind === 'number') return Number.isFinite(value) ? String(value) : ''
  if (kind === 'boolean' || kind === 'function' || kind === 'symbol') return ''
  if (Array.isArray(value)) {
    if (depth >= MAX_DEPTH) return ''
    const parts = []
    for (const entry of value) {
      const part = format(entry, depth + 1)
      if (part !== '') parts.push(part)
    }
    return parts.join(', ')
  }
  if (kind !== 'object') return ''
  return formatObject(value)
}

/* value -> the sentence to show. Total: always a string, never throws. */
export function formatWaitSummary(value) {
  return format(value, 0)
}
