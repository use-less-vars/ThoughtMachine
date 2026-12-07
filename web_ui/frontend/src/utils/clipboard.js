/*
 * clipboard.js
 *
 * ONE clipboard-write path for the whole UI (message copy buttons, reasoning
 * copy buttons, fenced-code-block copy buttons).
 *
 * Why this is not just `navigator.clipboard.writeText(text)`:
 * the async Clipboard API only exists in a SECURE CONTEXT (https, or a
 * loopback origin such as http://localhost / http://127.0.0.1). The GUI is
 * routinely opened over plain http on a LAN or tailnet address
 * (http://192.168.1.20:8000, http://box.local:8000), where `navigator.clipboard`
 * is simply `undefined`. A bare call there throws a TypeError inside an async
 * handler, which a caller that only guards the promise sees as "nothing
 * happened": the button looks dead. That is the failure this module exists to
 * close, so it must ALSO work when the API is missing entirely -- and in jsdom,
 * where `navigator.clipboard` is absent unless a test installs it.
 *
 * Strategy: try the modern API first (it is the only path that works without
 * touching DOM selection state), fall back to the hidden-textarea +
 * `document.execCommand('copy')` selection dance, and report which happened so
 * a caller can show honest feedback instead of a lie. Never throws.
 */

/** True when the async Clipboard API is usable in this context. */
export function clipboardApiAvailable() {
  return (
    typeof navigator !== 'undefined' &&
    !!navigator.clipboard &&
    typeof navigator.clipboard.writeText === 'function'
  )
}

/* Pre-Clipboard-API fallback: put the text in an off-screen textarea, select
 * it, and let the browser's copy command take the selection.
 *
 * The textarea is `position: fixed` + off-screen rather than `display: none` or
 * `visibility: hidden`: a hidden element cannot hold a selection in some
 * engines, and an element with `display: none` cannot be selected at all. It is
 * readonly so iOS does not raise the keyboard. Removal happens in `finally` so
 * a throw mid-way cannot leave the node parked in <body>. */
function legacyCopy(value) {
  if (typeof document === 'undefined' || !document.body) return false
  const area = document.createElement('textarea')
  area.value = value
  area.setAttribute('readonly', '')
  area.style.position = 'fixed'
  area.style.top = '0'
  area.style.left = '-9999px'
  area.style.opacity = '0'
  document.body.appendChild(area)
  try {
    area.select()
    /* Safari/older WebKit needs an explicit range for long values. */
    if (typeof area.setSelectionRange === 'function') {
      area.setSelectionRange(0, area.value.length)
    }
    if (typeof document.execCommand !== 'function') return false
    return document.execCommand('copy') === true
  } catch (e) {
    return false
  } finally {
    document.body.removeChild(area)
  }
}

/**
 * Copy `text` to the clipboard.
 *
 * @returns {Promise<boolean>} true when the text reached the clipboard by one
 *   of the two paths, false when both are unavailable/refused. Callers must
 *   branch on the result: showing "Copied" for a failed write is worse than
 *   showing nothing.
 */
export async function copyText(text) {
  const value = text === null || text === undefined ? '' : String(text)
  if (clipboardApiAvailable()) {
    try {
      await navigator.clipboard.writeText(value)
      return true
    } catch (e) {
      /* Permission denied, document not focused, or a browser that exposes the
       * object but refuses the write outside a user gesture: fall through to
       * the selection path rather than reporting failure to the user. */
    }
  }
  return legacyCopy(value)
}

export default copyText
