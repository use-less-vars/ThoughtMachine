/*
 * QueryBar.jsx
 *
 * Text input + a Run/Pause toggle plus separate Stop/Resume controls.
 *
 * Button logic:
 *   status      Button                 Command sent
 *   ───────────────────────────────────────────────────────────────────────
 *   RUNNING     ⏸ Pause                pause_session
 *   PAUSING     ⏸ Pausing… (disabled)  —
 *   pauseIntent ▶ ⏸ Pausing… (disabled)  —  (pause sent, no answer yet)
 *     'pending'
 *   is_running  ⏸ Pause                pause_session
 *     (tabIsRunning)                     (controller busy, even if the state
 *                                        word says IDLE — that is the only
 *                                        interrupt the operator has)
 *   otherwise   ▶ Run                  start_session (fresh session) /
 *                                      continue_session(query) (loaded session)
 *   not connecting  ⏹ Stop             stop_session
 *     and (not IDLE or busy)
 *   PAUSED, no  ▶ Resume               resume_session
 *     pending pause and not busy
 *
 * The Run button is disabled while the session is connecting and, when IDLE,
 * until the query is non-empty OR at least one image is attached. Enter
 * (without Shift) triggers the same toggle from IDLE / WAITING_FOR_USER /
 * PAUSED.
 *
 * Pasted images (clipboard paste only, this slice):
 *   * a paste carrying image files is intercepted (Ctrl+V of text still works,
 *     untouched), validated against the same limits the backend enforces
 *     (web_ui/backend/image_ingest.py) so the user gets the rejection before a
 *     round trip, and shown as removable chips;
 *   * submitting sends the images as a TOP-LEVEL `images` list on the command
 *     envelope — never inside `config`, which is extra='forbid' — as
 *     `{data_url, media_type, width, height}`;
 *   * an image-only submit is legal: the server substitutes
 *     '[Image attached]' for the empty text.
 *
 * Props:
 *   sendCommand(command, payload) -> 'sent' | 'queued' | 'blocked'
 *   queryOutcome — the latest query_accepted/query_rejected frame SessionTab
 *     received: {client_msg_id, outcome: 'accepted'|'rejected', reason}; this
 *     is the ack channel (the composer correlates it by client_msg_id).
 *   status, isRunning, config, mode, sessionId, sessionReady, workspaceId
 *   connectionState — the tab's own channel ('connecting' | 'open' | 'down').
 *     Purely informational: a state-scoped strip above the send notice. It
 *     never disables the composer — a send on a closed channel is queued by
 *     SessionTab, and that (send-scoped) outcome has its own notice.
 *
 * `workspaceId` is the workspace this tab belongs to (the loaded session's own
 * workspace, else the route's). A fresh session has no id yet, so it is the
 * only thing that can tell the server where a FIRST-turn pasted image belongs;
 * without it such an image stays cache-only and is gone after a reload
 * (backend: `_resolve_ingest_workspace_id` in web_ui/backend/server.py).
 */

import React, { useState, useRef, useEffect } from 'react'
import useStore from '../store/useStore'
import { registerPastedImagePreviews } from '../utils/pastedImagePreviews'

/* Mirror of web_ui/backend/image_ingest.py. Kept in sync deliberately: the
 * frontend rejects locally with the same numbers the backend would reject
 * remotely, so the operator never loses a paste to a server round trip. */
const MAX_IMAGES = 4
const MAX_IMAGE_BYTES = 6 * 1024 * 1024           // per image, DECODED bytes
const MAX_TOTAL_IMAGE_BYTES = 10 * 1024 * 1024    // per turn, DECODED bytes
const ALLOWED_MEDIA_TYPES = ['image/png', 'image/jpeg', 'image/webp']
/* Same placeholder the server stores when a turn carries images but no text. */
const IMAGE_ONLY_QUERY_PLACEHOLDER = '[Image attached]'

/* ── Send confirmation ──────
 *
 * The composer cannot know on its own whether a query left the client, reached
 * the server, or was refused — so it never throws text away by itself. The
 * server echoes `client_msg_id` back in query_accepted / query_rejected; a send
 * that gets no answer at all within ACK_TIMEOUT_MS is reported as unconfirmed
 * and, like every other unhappy path, KEEPS the draft.
 */
const ACK_TIMEOUT_MS = 10000

/* A resume is fire-and-forget too: 'resuming' is cleared only by a state frame,
 * so a silent server would leave the bar claiming to resume forever. Bound the
 * wait the same way the send ack is bounded. */
const RESUME_TIMEOUT_MS = 10000

const BLOCKED_MESSAGE =
  'This session is no longer available on the server -- your message was not sent. Start a new session, then send it again.'
const QUEUED_MESSAGE = 'Queued -- will send when the connection returns'
const NO_CONFIRMATION_MESSAGE = 'No confirmation from the server'
const RESUME_NO_CONFIRMATION_MESSAGE = 'No confirmation from the server that the resume took effect -- the turn may still be paused. Send Resume again or Stop.'
/* State-scoped channel notice. Distinct from the send-scoped notice below:
 * this one answers "is my channel up?" before any send is attempted, the
 * other answers "what happened to the message I just sent?". Both may be
 * visible at once. 'open' (and any unknown value) says nothing. */
const CONNECTION_NOTICES = {
  connecting: 'Connecting to the session channel\u2026',
  down: 'Session channel disconnected \u2014 reconnecting. Your message will be queued and sent when the connection returns.',
}

const REJECTION_MESSAGES = {
  no_active_session:
    'Session is not connected on the server -- your message was not sent. Retry when the session is back.',
  continue_failed:
    'The server could not continue this session -- your message was not sent.',
}

function rejectionMessage(reason) {
  return REJECTION_MESSAGES[reason]
    || `The server rejected your message (${reason || 'no reason given'}) -- it was not sent.`
}

/* Per-send correlation id: unique per tab is enough, the server echoes it
 * verbatim and never interprets it. */
function makeClientMsgId() {
  return `q-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`
}

function formatBytes(bytes) {
  if (!bytes) return '0 B'
  if (bytes >= 1024 * 1024) return `${Math.round((bytes / (1024 * 1024)) * 10) / 10} MB`
  return `${Math.round(bytes / 1024)} KB`
}

function readFileAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    if (typeof FileReader === 'undefined') {
      reject(new Error('FileReader unavailable'))
      return
    }
    const reader = new FileReader()
    reader.onload = () => resolve(String(reader.result || ''))
    reader.onerror = () => reject(reader.error || new Error('read failed'))
    reader.readAsDataURL(file)
  })
}

/* Best-effort intrinsic size for the chip/metadata. Resolves only on a real
 * decode; an environment that never loads the data URL simply leaves 0x0,
 * which the backend coerces to "unknown" (_coerce_dimension). */
function probeImageDimensions(dataUrl) {
  return new Promise((resolve) => {
    if (typeof Image === 'undefined') {
      resolve({ width: 0, height: 0 })
      return
    }
    try {
      const img = new Image()
      img.onload = () => resolve({
        width: img.naturalWidth || img.width || 0,
        height: img.naturalHeight || img.height || 0,
      })
      img.onerror = () => resolve({ width: 0, height: 0 })
      img.src = dataUrl
    } catch (err) {
      resolve({ width: 0, height: 0 })
    }
  })
}

function QueryBar({ sendCommand, status, isRunning, config, mode, sessionId, sessionReady, workspaceId = null, queryOutcome = null, connectionState = 'open', turnNumber = 1 }) {
  /* Draft persistence: the typed-but-unsent prompt lives in the Zustand store
   * (sessionQueryDrafts) while sessionId is known, so it survives this pane
   * being unmounted (route change / keep-mounted deck eviction) and remounted.
   * localQuery is the fallback for a fresh tab that has no session id yet.
   * SIBLING slice of sessionDrafts, which holds ConfigPanel's config OBJECT. */
  const storeQueryDraft = useStore((s) => (sessionId ? s.sessionQueryDrafts[sessionId] : undefined))
  const setSessionQueryDraft = useStore((s) => s.setSessionQueryDraft)
  const clearSessionQueryDraft = useStore((s) => s.clearSessionQueryDraft)
  /* UI truth: `pauseIntent` is 'pending' while a pause_session has been sent
   * and no outcome has come back, `tabIsRunning` is the backend's is_running
   * (controller busy) — the state string alone lies while a worker dispatch
   * blocks the agent. */
  const pauseIntent = useStore((s) => (sessionId ? s.pauseIntent[sessionId] : null))
  const tabIsRunning = useStore((s) => (sessionId ? s.tabIsRunning[sessionId] : undefined))
  const setPauseIntent = useStore((s) => s.setPauseIntent)
  const [localQuery, setLocalQuery] = useState('')
  const query = sessionId ? (storeQueryDraft ?? '') : localQuery
  const setQuery = (next) => {
    if (!sessionId) {
      setLocalQuery(next)
      return
    }
    // Empty means "no draft": drop the key rather than store an empty string,
    // so a cleared composer leaves nothing behind in the store.
    if (next) setSessionQueryDraft(sessionId, next)
    else clearSessionQueryDraft(sessionId)
  }
  /* Mirror of `query` for the ack effect: that effect must fire on the FRAME,
   * never per keystroke, so it reads the live text through a ref rather than
   * taking `query` as a dependency. */
  const queryRef = useRef(query)
  queryRef.current = query
  const textareaRef = useRef(null)
  /* Attached images: {id, dataUrl, mediaType, size, width, height}. The ref
   * mirrors the state so a paste that awaits FileReader still sees the list as
   * it is NOW, not as it was when the handler was created. */
  const [images, setImages] = useState([])
  const imagesRef = useRef([])
  const nextImageIdRef = useRef(1)
  const [imageError, setImageError] = useState(null)
  /* The send awaiting confirmation: {client_msg_id, text, imageIds}. A ref, not
   * state — it is written once per send and must never re-render the textarea. */
  const pendingSendRef = useRef(null)
  const ackTimerRef = useRef(null)
  /* Inline report under the bar (queued / rejected / blocked / unconfirmed).
   * null = there is nothing to say. */
  const [sendNotice, setSendNotice] = useState(null)
  useEffect(() => () => clearTimeout(ackTimerRef.current), [])

  const isIdle = status === 'IDLE'
  const isBusy = status === 'RUNNING'
  const isPaused = status === 'PAUSED'
  const isPausing = status === 'PAUSING'
  const isWaiting = status === 'WAITING_FOR_USER'
  const isConnecting = !sessionReady && !sessionId // fresh tab waiting for session_loaded
  const pausePending = pauseIntent === 'pending'
  /* The mirror of 'pending' for the other direction: a resume_session has been
   * sent and no state frame has answered it yet. */
  const resumePending = pauseIntent === 'resuming'
  const busy = tabIsRunning === true

  const setImageList = (next) => {
    imagesRef.current = next
    setImages(next)
  }

  /* The envelope's images list. data_url is the ONLY place base64 travels, and
   * it dies at the backend boundary (image_ingest decodes it once). */
  const buildImageEnvelope = () => imagesRef.current.map((img) => ({
    data_url: img.dataUrl,
    media_type: img.mediaType,
    width: img.width || 0,
    height: img.height || 0,
  }))

  const clearDraft = () => {
    setQuery('')
    setImageList([])
    setImageError(null)
    if (textareaRef.current) {
      textareaRef.current.style.height = 'auto'
    }
  }

  const clearAckTimer = () => {
    if (ackTimerRef.current) {
      clearTimeout(ackTimerRef.current)
      ackTimerRef.current = null
    }
  }

  /* Put a query on the wire and decide what the DRAFT does next.
   *
   * Nothing is cleared here. The send is stamped with a client_msg_id and held
   * pending; only the matching query_accepted (see the effect below) may clear
   * it, and only while the composer still holds exactly what was sent. Every
   * other outcome — blocked by SessionTab, still queued, refused, or silent —
   * leaves the text where the user can retry it. */
  const dispatchQuery = (command, payload) => {
    const clientMsgId = makeClientMsgId()
    const sentText = queryRef.current
    const sentImageIds = imagesRef.current.map((img) => img.id)
    const outcome = sendCommand(command, { ...payload, client_msg_id: clientMsgId })
    clearAckTimer()
    if (outcome === 'blocked') {
      // Never left the client (stale session): no pending send, draft intact.
      pendingSendRef.current = null
      setSendNotice({ kind: 'blocked', text: BLOCKED_MESSAGE })
      return
    }
    pendingSendRef.current = { client_msg_id: clientMsgId, text: sentText, imageIds: sentImageIds }
    // Safety net: a socket that dies mid-send must not take the text with it.
    ackTimerRef.current = setTimeout(() => {
      ackTimerRef.current = null
      if (pendingSendRef.current?.client_msg_id !== clientMsgId) return
      setSendNotice({ kind: 'timeout', text: NO_CONFIRMATION_MESSAGE })
    }, ACK_TIMEOUT_MS)
    setSendNotice(outcome === 'queued' ? { kind: 'queued', text: QUEUED_MESSAGE } : null)
  }

  /* The ack channel from SessionTab. A late ack for an EARLIER send must never
   * wipe text typed since, so acceptance clears the draft only when the text
   * and the attached images are still the ones that were sent; otherwise the
   * marker is simply dropped and the newer draft stays. */
  useEffect(() => {
    if (!queryOutcome || !queryOutcome.client_msg_id) return
    const pending = pendingSendRef.current
    if (!pending || pending.client_msg_id !== queryOutcome.client_msg_id) return
    pendingSendRef.current = null
    clearAckTimer()
    if (queryOutcome.outcome === 'accepted') {
      const unchanged = queryRef.current === pending.text
        && imagesRef.current.length === pending.imageIds.length
        && imagesRef.current.every((img, i) => img.id === pending.imageIds[i])
      if (unchanged) clearDraft()
      setSendNotice(null)
      return
    }
    setSendNotice({ kind: 'rejected', text: rejectionMessage(queryOutcome.reason) })
  }, [queryOutcome])

  /* The resume path has no answer channel of its own either: pauseIntent
   * 'resuming' is cleared only by a state frame, so a server that says nothing
   * leaves the bar claiming to resume indefinitely and the Resume control
   * withdrawn. While a resume is pending, arm a timer; if it fires and the
   * store still holds 'resuming' for this session (no frame has settled it),
   * drop the intent and report the silence. The cleanup cancels the timer as
   * soon as a frame settles the resume, so a normal resume never reaches it.
   * The draft is NOT cleared: a timeout is a report, not a reason to lose text. */
  useEffect(() => {
    if (!resumePending || !sessionId) return undefined
    const timer = setTimeout(() => {
      // Re-read the store at fire time: only clear the intent this timer was
      // armed for, never one a state frame has already settled.
      if (useStore.getState().pauseIntent[sessionId] !== 'resuming') return
      setPauseIntent(sessionId, null)
      setSendNotice({ kind: 'timeout', text: RESUME_NO_CONFIRMATION_MESSAGE })
    }, RESUME_TIMEOUT_MS)
    return () => clearTimeout(timer)
  }, [resumePending, sessionId])

  const addImageFile = async (file) => {
    const mediaType = String(file.type || '').toLowerCase()
    if (!ALLOWED_MEDIA_TYPES.includes(mediaType)) {
      setImageError(`⚠ Unsupported image type: ${mediaType || 'unknown'}. Paste a PNG, JPEG or WebP image.`)
      return
    }
    const size = Number(file.size) || 0
    if (size > MAX_IMAGE_BYTES) {
      setImageError(`⚠ Image is too large (${formatBytes(size)}). The limit is ${formatBytes(MAX_IMAGE_BYTES)} per image.`)
      return
    }
    if (imagesRef.current.length >= MAX_IMAGES) {
      setImageError(`⚠ You can attach at most ${MAX_IMAGES} images per message.`)
      return
    }
    const attachedBytes = imagesRef.current.reduce((sum, img) => sum + (img.size || 0), 0)
    if (attachedBytes + size > MAX_TOTAL_IMAGE_BYTES) {
      setImageError(`⚠ Attached images would exceed the ${formatBytes(MAX_TOTAL_IMAGE_BYTES)} total limit. Remove one first.`)
      return
    }
    let dataUrl
    try {
      dataUrl = await readFileAsDataUrl(file)
    } catch (err) {
      setImageError('⚠ The pasted image could not be read.')
      return
    }
    if (typeof dataUrl !== 'string' || !dataUrl.startsWith('data:')) {
      setImageError('⚠ The pasted image could not be read.')
      return
    }
    /* Re-check after the await: a second paste may have landed meanwhile. */
    if (imagesRef.current.length >= MAX_IMAGES) {
      setImageError(`⚠ You can attach at most ${MAX_IMAGES} images per message.`)
      return
    }
    const entry = {
      id: `paste-${nextImageIdRef.current}`,
      dataUrl,
      mediaType,
      size,
      width: 0,
      height: 0,
    }
    nextImageIdRef.current += 1
    setImageList([...imagesRef.current, entry])
    probeImageDimensions(dataUrl).then(({ width, height }) => {
      if (!width && !height) return
      setImageList(imagesRef.current.map((img) => (
        img.id === entry.id ? { ...img, width, height } : img
      )))
    })
  }

  const handlePaste = (e) => {
    const clipboard = e.clipboardData
    if (!clipboard) return
    const items = Array.from(clipboard.items || [])
    const files = items
      .filter((item) => item && item.kind === 'file')
      .map((item) => (typeof item.getAsFile === 'function' ? item.getAsFile() : null))
      .filter(Boolean)
    if (files.length === 0) return // plain-text paste: default behaviour is untouched
    e.preventDefault()
    setImageError(null)
    for (const file of files) {
      addImageFile(file)
    }
  }

  const handleRemoveImage = (id) => {
    setImageList(imagesRef.current.filter((img) => img.id !== id))
    setImageError(null)
  }

  const handleRun = () => {
    const trimmedQuery = query.trim()
    const hasImages = imagesRef.current.length > 0
    if (!trimmedQuery && !hasImages) return
    /* Hand the browser's own copy of the bytes to the preview registry: the
     * server echo carries metadata only, so this is the only way the sent
     * message can render thumbnails. Keyed by the text the server will store. */
    registerPastedImagePreviews(imagesRef.current, trimmedQuery || IMAGE_ONLY_QUERY_PLACEHOLDER)
    const imagesEnvelope = hasImages ? { images: buildImageEnvelope() } : {}
    console.log(`[DEBUG QueryBar handleRun] sessionId=${sessionId}, status=${status}, isRunning=${isRunning}, query="${trimmedQuery.substring(0, 50)}", images=${imagesRef.current.length}`)
    if (sessionId) {
      // Loaded session — continue with existing context, passing config
      dispatchQuery('continue_session', {
        query: trimmedQuery,
        session_id: sessionId,
        config: { ...(config ?? {}), mode },
        ...imagesEnvelope
      })
    } else {
      // Fresh start — create new agent session
      dispatchQuery('start_session', {
        query: trimmedQuery,
        config: { ...(config ?? {}), mode },
        /* A brand-new session cannot be named by id, so name the workspace it
         * is being started in: the server validates the id against the
         * registry before writing any pasted image into it. */
        ...(workspaceId ? { workspace_id: workspaceId } : {}),
        ...imagesEnvelope
      })
    }
    // The draft is NOT cleared here: it is cleared by the arriving
    // query_accepted for this send (see the ack effect above).
  }

  const handleToggle = () => {
    if (isBusy) {
      sendCommand('pause_session', {})
      // The command is fire-and-forget: record that delivery is unknown until
      // the server's pause status_message (or a settled state) answers.
      if (sessionId) setPauseIntent(sessionId, 'pending')
    } else if (isPaused) {
      const trimmedQuery = query.trim()
      const hasImages = imagesRef.current.length > 0
      /* An empty draft has nothing to continue WITH: the backend refuses an
       * empty query ('Query cannot be empty.'), so a paused Run with no text
       * and no attached image resumes the turn instead of sending a blank
       * message. resume_session takes no query, so nothing is lost. */
      if (!trimmedQuery && !hasImages) {
        handleResume()
        return
      }
      if (hasImages) {
        registerPastedImagePreviews(imagesRef.current, trimmedQuery || IMAGE_ONLY_QUERY_PLACEHOLDER)
      }
      dispatchQuery('continue_session', {
        query: trimmedQuery,
        ...(hasImages ? { images: buildImageEnvelope() } : {}),
      })
      // No clearDraft() here either — the ack owns it (see dispatchQuery).
    } else {
      handleRun()
    }
  }

  const handleStop = () => {
    sendCommand('stop_session', {})
    // Stop also cancels a resume that is still waiting for its state frame, so
    // the operator is not left watching a resume notice that never settles.
    if (resumePending && sessionId) setPauseIntent(sessionId, null)
  }

  const handleResume = () => {
    const outcome = sendCommand('resume_session', {})
    // A resume that never left the client (stale session) must not claim to be
    // in flight. Otherwise it is fire-and-forget like pause_session: record
    // the intent until a state frame answers it.
    if (outcome === 'blocked') return
    if (sessionId) setPauseIntent(sessionId, 'resuming')
  }

  const handleKeyDown = (e) => {
    if (e.key === 'Enter' && !e.shiftKey && (isIdle || isWaiting || isPaused) && !busy && !pausePending) {
      e.preventDefault()
      handleToggle()
    }
  }

  // Debounced auto-resize using requestAnimationFrame to avoid layout thrashing
  const resizeRafRef = useRef(null)
  const handleResize = (e) => {
    if (resizeRafRef.current) return  // coalesce multiple events into one frame
    resizeRafRef.current = requestAnimationFrame(() => {
      resizeRafRef.current = null
      const el = textareaRef.current
      if (!el) return
      el.style.height = 'auto'
      el.style.height = Math.min(el.scrollHeight, 200) + 'px'
    })
  }

  return (
    <>
      <div className="query-bar">
        {images.length > 0 && (
          <div className="query-image-strip" data-testid="query-image-strip">
            {images.map((img, i) => (
              <div className="query-image-chip" key={img.id}>
                <img
                  className="query-image-thumb"
                  src={img.dataUrl}
                  alt={`Attached image ${i + 1}`}
                  title={img.mediaType}
                  data-testid="query-image-thumb"
                />
                <button
                  type="button"
                  className="query-image-remove"
                  aria-label={`Remove attached image ${i + 1}`}
                  title="Remove image"
                  onClick={() => handleRemoveImage(img.id)}
                >
                  ×
                </button>
              </div>
            ))}
          </div>
        )}
        <textarea
          ref={textareaRef}
          className="query-input"
          placeholder="Enter your query…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={handleKeyDown}
          onPaste={handlePaste}
          onInput={handleResize}
          disabled={false}  /* Always writable — buttons control what's allowed */
          rows={1}
        />
        <div className="query-buttons">
          {/* Toggle Run/Pause — always visible. Stop/Resume are separate controls.
              The bar must always offer some way to interrupt the machine, so
              "controller is busy" shows Pause and never shows nothing: a busy
              but not-yet-RUNNING session (blocked in a worker dispatch) shows
              Pause, which is the truthful control and the only escape. */}
          {pausePending || isPausing ? (
              <button className="btn btn-pause" disabled>
                ⏸ Pausing…
              </button>
          ) : isBusy || busy ? (
            <button className="btn btn-pause" onClick={handleToggle}>
              ⏸ Pause
            </button>
          ) : (
            <button
              className="btn btn-run"
              onClick={handleToggle}
              disabled={(isConnecting) || (!query.trim() && images.length === 0 && isIdle)}
            >
              {isConnecting ? 'Connecting…' : '▶ Run'}
            </button>
          )}
          {/* Stop — disabled while idle/connecting. Resume — offered only when
              the session is really paused, not while a pause is unanswered or
              the controller is still busy. */}
          <button className="btn btn-stop" onClick={handleStop} disabled={isConnecting || (isIdle && !busy)}>
            ⏹ Stop
          </button>
          {isPaused && !pausePending && !resumePending && !busy && (
            <button className="btn btn-resume" onClick={handleResume}>
              ▶ Resume
            </button>
          )}
        </div>
      </div>
      {resumePending && (
        <div className="query-send-notice query-resume-notice" role="status" data-testid="query-resume-notice">
          ⏸ resuming turn {turnNumber} · draft held
        </div>
      )}
      {CONNECTION_NOTICES[connectionState] && (
        <div className="composer-connection-notice" role="status" data-testid="composer-connection-notice">
          {CONNECTION_NOTICES[connectionState]}
        </div>
      )}
      {sendNotice && (
        <div className="query-send-notice" role="status" data-testid="query-send-notice">
          {sendNotice.text}
        </div>
      )}
      {imageError && (
        <div className="query-image-error" role="alert" data-testid="query-image-error">
          {imageError}
        </div>
      )}
    </>
  )
}

export default React.memo(QueryBar)
