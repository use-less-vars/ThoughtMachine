/*
 * MessageBubble.jsx
 *
 * Shared message rendering components extracted from ChatPanel.
 * Used by both ChatPanel and WorkerOutputPanel.
 *
 * Supports roles: user, assistant, tool_call, tool_result, reasoning, system.
 * Each role gets a distinct CSS class and alignment.
 *
 * Exports: MessageBubble (default), MessageContent, CopyButton, and the
 * named RespondToolCallContent (exported so a test can reach its failure
 * branches directly).
 */

import React, { useState, memo, useEffect, useRef } from 'react'
import ReactMarkdown from 'react-markdown'
import remarkGfm from 'remark-gfm'
/* The markdown component map: it replaces react-markdown's default `pre` with
 * the copy/download code-block card. Every ReactMarkdown below passes it, so a
 * fenced block reads the same in an assistant answer, a final card, a summary
 * and a Respond report. See components/chat/CodeBlock.jsx. The two icons are
 * shared so the answer-level footer action uses the same glyph set. */
import { markdownComponents, CopyIcon, CheckIcon } from './CodeBlock'
import PermissionsNotice from './PermissionsNotice'
import { copyText } from '../../utils/clipboard'
import { noticeSeverityClass } from './noticeSeverity'

/* ── Copy-to-clipboard button ──
 *
 * Uses onMouseDown + preventDefault so clicking never steals focus
 * from wherever the user is (the query bar, another field, etc.).
 */
function CopyButton({ text, label }) {
  const [copied, setCopied] = useState(false)
  const handleCopy = async () => {
    /* copyText owns the secure-context problem: `navigator.clipboard` does not
     * exist on a plain-http origin, and a bare call there threw into a catch
     * that showed the user nothing. It returns whether the text actually
     * reached the clipboard, and only THAT earns the tick. */
    const ok = await copyText(text)
    if (!ok) return
    setCopied(true)
    setTimeout(() => setCopied(false), 1500)
  }
  return (
    <button className="copy-btn" onMouseDown={(e) => e.preventDefault()} onClick={handleCopy} title="Copy to clipboard">
      {copied ? '✅' : label || '📋'}
    </button>
  )
}

/* ── Answer-level copy action (the footer of a reply) ──
 *
 * The header 📋 copies `thinking + answer`. That is right for a debugging row
 * and wrong for "give me this reply": an operator pasting an answer into a
 * ticket does not want the reasoning block stapled in front of it. So the
 * answer-level action sits where the reading ENDS — under the text — and copies
 * the answer only. The thinking block keeps its own 📋, which is the only place
 * that text can be lifted from, so nothing becomes uncopyable.
 */
function AnswerActions({ text }) {
  const [state, setState] = useState('idle') // idle | copied | failed
  const timer = useRef(null)
  /* A message can unmount mid-feedback (a conversation replace, a collapse). */
  useEffect(() => () => { if (timer.current) clearTimeout(timer.current) }, [])
  const handleCopy = async () => {
    const ok = await copyText(text)
    if (timer.current) clearTimeout(timer.current)
    setState(ok ? 'copied' : 'failed')
    timer.current = setTimeout(() => setState('idle'), 1500)
  }
  const copied = state === 'copied'
  const failed = state === 'failed'
  return (
    <div className="message-actions">
      <button
        type="button"
        className={`message-action${copied ? ' is-copied' : ''}${failed ? ' is-failed' : ''}`}
        onMouseDown={(e) => e.preventDefault()}
        onClick={handleCopy}
        title="Copy this message (the thinking block is not included)"
        aria-label="Copy message text"
      >
        {copied ? <CheckIcon /> : <CopyIcon />}
        <span className="message-action-label">
          {copied ? 'Copied' : failed ? 'Copy failed' : 'Copy'}
        </span>
      </button>
      {/* The label change alone is not announced: the button keeps focus, so a
          polite live region states the outcome for a screen reader. */}
      <span className="message-action-status" role="status" aria-live="polite">
        {copied ? 'Message copied to clipboard'
          : failed ? 'Could not copy the message' : ''}
      </span>
    </div>
  )
}

const TRUNCATE_LENGTH = 500

const ROLE_STYLE = {
  user:        { className: 'message-user',             label: 'You' },
  assistant:   { className: 'message-assistant',       label: 'Assistant' },
  tool_call:   { className: 'message-tool-call',       label: 'Tool Call' },
  tool_result: { className: 'message-tool-result',     label: 'Tool Result' },
  summary:     { className: 'message-summary',           label: '📝 Summary' },
  paused_draft: { className: 'message-paused-draft',      label: '⏸ Paused draft' },
  final:       { className: 'message-final',            label: '🎯 Final' },
  question:    { className: 'message-question',          label: '❓ Question' },
  system:      { className: 'message-system-as-user',  label: 'System' },
}

/* ── Truncatable text for long tool results ── */
function TruncatableContent({ text }) {
  const [expanded, setExpanded] = useState(false)
  if (!text || text.length <= TRUNCATE_LENGTH) {
    return <pre className="truncatable-content">{text}</pre>
  }
  return (
    <div>
      <pre className="truncatable-content">
        {expanded ? text : text.slice(0, TRUNCATE_LENGTH) + '…'}
      </pre>
      <button className="truncate-toggle" onClick={() => setExpanded(!expanded)}>
        {expanded ? '▲ Show less' : '▼ Show more'}
      </button>
    </div>
  )
}

/* ── Summary tool result (dark golden, full markdown, no truncation) ── */
function SummaryContent({ content }) {
  return (
    <div className="summary-markdown">
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={markdownComponents}>
        {content}
      </ReactMarkdown>
    </div>
  )
}

/* ── Tool call display ── */
function ToolCallContent({ content }) {
  const MAX_LINES = 5
  let parsed = null
  try {
    parsed = JSON.parse(content)
  } catch (e) {
    return <pre className="tool-call-raw">{content}</pre>
  }
  const { name, arguments: args } = parsed

  /* Pretty-print args and limit to MAX_LINES lines */
  let argsText = ''
  let truncated = false
  if (args) {
    const full = JSON.stringify(args, null, 2)
    const lines = full.split('\n')
    if (lines.length > MAX_LINES) {
      argsText = lines.slice(0, MAX_LINES).join('\n') + '\n...'
      truncated = true
    } else {
      argsText = full
    }
  }

  return (
    <details className="tool-call-details" open>
      <summary className="tool-call-summary">
        🛠️ Tool Call: <strong>{name}</strong>
      </summary>
      <div className="tool-call-body">
        {args ? (
          <pre className="tool-call-args">{argsText}</pre>
        ) : (
          <em>No arguments</em>
        )}
      </div>
    </details>
  )
}

/* ── Tool-argument decoding ──
 *
 * The backend stores a tool call as
 *     json.dumps({"name": ..., "arguments": args_obj})
 * and it is `decode_tool_arguments` (web_ui/backend/message_display.py) that
 * produces `args_obj`: it repairs the single-quoted Python reprs some providers
 * send, and when it cannot produce an object it substitutes an explicit error
 * object `{"arguments_error": <reason>, "raw_arguments": <raw, capped>}` — it
 * never stores a bare string. So once the envelope is parsed, a NEW row's
 * `arguments` is always an object: either the real arguments or that error
 * object, and the renderer handles the error object explicitly.
 *
 * This helper is therefore a defence for OLD persisted rows only, whose
 * `arguments` is still an undecodable string (single-quoted repr, ``None``,
 * etc.). It parses while the value is still a string, with a small bound so a
 * pathological payload cannot spin.
 *
 * Returns { ok, value }. `ok === false` means "not an argument object" — the
 * caller must render the honest undecodable card, never the wire envelope as
 * the answer. Never throws.
 */
const MAX_ARGUMENT_DECODE_DEPTH = 2

function parseToolArguments(value) {
  let current = value
  for (let depth = 0; depth <= MAX_ARGUMENT_DECODE_DEPTH; depth += 1) {
    if (typeof current !== 'string') break
    try {
      current = JSON.parse(current)
    } catch (e) {
      return { ok: false, value: null }
    }
  }
  if (current && typeof current === 'object' && !Array.isArray(current)) {
    return { ok: true, value: current }
  }
  return { ok: false, value: null }
}

/* ── Respond tool call ──
 *
 * `Respond` is not an ordinary tool: its arguments ARE the assistant's answer
 * (a markdown `content` document plus an optional report attachment). Rendering
 * it as tool JSON showed the operator escaped markdown source instead of the
 * message they were meant to read, so this ONE tool goes through the same
 * markdown pipeline (ReactMarkdown + remark-gfm) and the same CSS class
 * (`assistant-markdown`) as ordinary assistant text. Every other tool keeps
 * ToolCallContent untouched.
 */
const RESPOND_TOOL_NAME = 'respond'

function toolCallName(content) {
  try {
    const parsed = JSON.parse(content)
    return parsed && typeof parsed.name === 'string' ? parsed.name : null
  } catch (e) {
    return null
  }
}

function isRespondToolCall(content) {
  const name = toolCallName(content)
  return name !== null && name.trim().toLowerCase() === RESPOND_TOOL_NAME
}

/* ── Undecodable tool arguments ──
 *
 * Two shapes land here, and they must look the same:
 *   (i)  OLD persisted rows, whose envelope's `arguments` is still a string
 *        parseToolArguments cannot parse  ->  argsResult.ok === false;
 *   (ii) NEW rows, whose `arguments` decodes to the backend's
 *        {"arguments_error", "raw_arguments"} error object.
 *
 * The failure mode this exists to kill: printing the wire envelope
 * (ensure_ascii-escaped JSON) in the answer slot, so the operator reads literal
 * \u2014 and Python `', '` separators instead of the message they were sent.
 * Here the primary slot carries only the reason; the payload stays reachable
 * but collapsed, and is never fed to ReactMarkdown.
 */
function UndecodableArguments({ reason, raw }) {
  const detail = typeof reason === 'string' ? reason.trim() : ''
  const notice = `Tool call arguments could not be decoded${detail ? ` (${detail})` : ''}. Raw payload:`
  return (
    <div className="respond-tool-call">
      <div data-testid="respond-arguments-undecoded">{notice}</div>
      {/* Collapsed (no `open`) — mirrors the raw-JSON disclosure below: the
          payload stays one click away, it is never the answer. */}
      <details className="tool-call-details respond-raw" data-testid="respond-arguments-raw">
        <summary className="tool-call-summary">🛠️ Raw tool call payload</summary>
        <div className="tool-call-body">
          <pre className="tool-call-args">{raw}</pre>
        </div>
      </details>
    </div>
  )
}

function RespondToolCallContent({ content }) {
  /* Controlled disclosure: the report body is NOT mounted while collapsed, so
   * a long report costs nothing until the operator asks for it. */
  const [reportOpen, setReportOpen] = useState(false)

  const envelope = (() => {
    try {
      return JSON.parse(content)
    } catch (e) {
      return null
    }
  })()
  const argsResult = parseToolArguments(envelope ? envelope.arguments : undefined)

  /* Undecodable arguments: old rows (args still a string) and new rows (the
   * backend's {"arguments_error", "raw_arguments"} object). One honest card;
   * the envelope must never become the answer. */
  const hasArgumentsError = argsResult.ok
    && typeof argsResult.value.arguments_error === 'string'
  if (!argsResult.ok || hasArgumentsError) {
    const reason = hasArgumentsError ? argsResult.value.arguments_error : ''
    const raw = hasArgumentsError && typeof argsResult.value.raw_arguments === 'string'
      ? argsResult.value.raw_arguments
      : (envelope && typeof envelope.arguments === 'string' ? envelope.arguments : content)
    return <UndecodableArguments reason={reason} raw={raw} />
  }

  const args = argsResult.value
  const body = typeof args.content === 'string' ? args.content : ''
  const reportTitle = typeof args.report_title === 'string' ? args.report_title : ''
  const reportBody = typeof args.report_body === 'string' ? args.report_body : ''

  return (
    <div className="respond-tool-call">
      {body ? (
        <div className="assistant-markdown">
          <ReactMarkdown remarkPlugins={[remarkGfm]} components={markdownComponents}>{body}</ReactMarkdown>
        </div>
      ) : null}

      {/* Report attachment: a chip labelled with its title; the body only
          appears once expanded. There is no report download route in the
          backend, so this is a disclosure, not a download button. */}
      {reportBody ? (
        <details
          className="respond-attachment"
          open={reportOpen}
          onToggle={(e) => setReportOpen(e.currentTarget.open)}
        >
          <summary className="respond-attachment-chip">
            📎 {reportTitle || 'Report attachment'}
          </summary>
          {reportOpen ? (
            <div className="assistant-markdown respond-attachment-body">
              <ReactMarkdown remarkPlugins={[remarkGfm]} components={markdownComponents}>{reportBody}</ReactMarkdown>
            </div>
          ) : null}
        </details>
      ) : null}

      {/* The raw JSON stays reachable for debugging, collapsed by default. */}
      <details className="tool-call-details respond-raw">
        <summary className="tool-call-summary">
          🛠️ Tool Call: <strong>{toolCallName(content)}</strong> (raw)
        </summary>
        <div className="tool-call-body">
          <pre className="tool-call-args">{JSON.stringify(args, null, 2)}</pre>
        </div>
      </details>
    </div>
  )
}

/* ── Assistant message with optional reasoning block ──
 *
 * Streaming fast path: while a message is still being received (msg.is_streaming)
 * its text changes on every animation frame, and ReactMarkdown re-parses +
 * re-renders the whole document each time — that is the dominant cost of a live
 * turn. So during streaming we render plain pre-wrapped text and only switch to
 * ReactMarkdown once the message is final (markdown formatting of a half-written
 * document is wrong anyway: an unterminated ** or ``` flickers between states).
 */
function AssistantContent({ msg }) {
  const isStreaming = msg.is_streaming === true
  /* The thinking block defaults to open. A user can collapse it, and that
   * choice must survive the rest of the stream -- but NOT leak onto a
   * different message: ChatPanel keys bubbles by array index
   * (`messages.map((msg, i) => <MessageBubble key={i} .../>)`), so a load-more
   * prepend or a whole-list `conversation_changed` replace re-uses the same
   * component instance for a DIFFERENT message. Messages carry no id, so
   * identity is derived from content: while streaming, the reasoning text is
   * append-only, so a live continuation of the collapsed text is a prefix of
   * the new text. Anything that is not a prefix-extension is a different
   * message, and the block re-opens. */
  const [collapsedText, setCollapsedText] = useState(null)
  const reasoningText = msg.reasoning_content || ''
  const reasoningOpen = collapsedText === null || !reasoningText.startsWith(collapsedText)
  return (
    <>
      {msg.reasoning_content && (
        <details
          className="reasoning-block"
          open={reasoningOpen}
          onToggle={(e) => setCollapsedText(e.currentTarget.open ? null : reasoningText)}
        >
          <summary className="reasoning-summary">
            💭 Thinking
            <CopyButton text={msg.reasoning_content} label="📋" />
          </summary>
          <div className="reasoning-content">
            {isStreaming ? (
              <div style={{ whiteSpace: 'pre-wrap' }}>{msg.reasoning_content}</div>
            ) : (
              <ReactMarkdown remarkPlugins={[remarkGfm]} components={markdownComponents}>
                {msg.reasoning_content}
              </ReactMarkdown>
            )}
          </div>
        </details>
      )}
      <div className="assistant-markdown">
        {isStreaming ? (
          <div style={{ whiteSpace: 'pre-wrap' }}>{msg.content}</div>
        ) : (
          <ReactMarkdown remarkPlugins={[remarkGfm]} components={markdownComponents}>
            {msg.content}
          </ReactMarkdown>
        )}
      </div>
    </>
  )
}

/* ── System-notice wrapper ──
 *
 * A system notice is stored as an ordinary message whose text the backend
 * prefixes with a bracketed tag (agent/core/message.py). TWO families are
 * live on this branch, and they differ in a way the renderer has to respect:
 *
 *   * '[System Notice: <text>]' -- SYSTEM_NOTICE_PREFIX, built by
 *     make_system_notice() (pause nudge, stop notice, permission notices).
 *     The CURRENT family, and it CLOSES its own bracket, so tag and matching
 *     closer are both stripped.
 *   * '[SYSTEM NOTIFICATION] <text>' -- SYSTEM_NOTIFICATION_PREFIX, the
 *     legacy family. Prefix only, no closer: the body is the operator-visible
 *     text verbatim, so its own brackets (e.g. 'see [docs]') are NEVER
 *     trimmed.
 *
 * Either tag is transport metadata, not part of what the operator wrote, so
 * both are hidden in the transcript: the bubble shows the inner text and
 * keeps the raw string in `title`.
 *
 * Only applied to messages already rendering as system -- a real user message
 * that happens to start with a tag keeps its text verbatim.
 */
const SYSTEM_NOTICE_WRAPPERS = [
  { tag: '[System Notice:', stripsClosingBracket: true },
  { tag: '[SYSTEM NOTIFICATION]', stripsClosingBracket: false },
]

function stripSystemNoticeWrapper(text) {
  if (typeof text !== 'string') return text == null ? '' : String(text)
  const lower = text.toLowerCase()
  for (const wrapper of SYSTEM_NOTICE_WRAPPERS) {
    if (!lower.startsWith(wrapper.tag.toLowerCase())) continue
    /* Drop the tag and the separator that follows it. */
    let inner = text.slice(wrapper.tag.length).replace(/^[\]\s:]+/, '')
    /* Only the modern family closes its bracket; a legacy body keeps its own. */
    if (wrapper.stripsClosingBracket) inner = inner.replace(/\s*\]\s*$/, '')
    return inner.trim() ? inner : text
  }
  return text
}

/* Muted system-notice paragraph; exposes the unstripped text on hover.
 *
 * ONE notice carries a payload instead of a sentence: a permissions change
 * (metadata.kind === 'permissions_changed') embeds the effective grant map as
 * compact JSON, which is model-facing and reads as machine noise to the
 * operator. That kind — and ONLY that kind, never "the text contains a brace"
 * — is handed to PermissionsNotice, which re-renders the map as chips. Every
 * other notice keeps this paragraph verbatim. */
function SystemNoticeText({ content, metadata }) {
  const text = stripSystemNoticeWrapper(content)
  if (metadata && metadata.kind === 'permissions_changed') {
    return <PermissionsNotice text={text} metadata={metadata} />
  }
  return (
    <p className="system-text" title={text === content ? undefined : content}>
      {text}
    </p>
  )
}

/* ── Attached images on a user message or a tool result ──
 *
 * The transcript NEVER carries image bytes: the server keeps metadata only
 * ({id, media_type, width, height}) and serves the bytes itself from
 * ``GET /api/session/{session_id}/image/{image_id}``.  Cookie auth is
 * SameSite=Strict, so a plain <img src> authenticates — no bearer token, no
 * fetch+blob dance.
 *
 * Two sources, in that order:
 *   1. ``localImagePreviews`` — the browser's own copy of a just-pasted picture,
 *      re-attached by utils/pastedImagePreviews on EVERY echo of the row, so a
 *      picture paints instantly (and keeps painting after re-renders).
 *   2. the durable route above — works after a reload, in another tab, and once
 *      the preview registry has evicted the picture.
 *
 * The placeholder is a LAST resort: it appears only when neither source can be
 * shown (no preview AND no durable url) or when the durable image actually
 * failed to load.
 *
 * An entry in ``images`` is EITHER that metadata object (a user message) OR the
 * bare image id string (a tool result); both address the durable route above.
 */

/** Durable byte URL for one server image id. */
function durableImageSrc(sessionId, imageId) {
  if (!sessionId || imageId === undefined || imageId === null || imageId === '') return null
  return `/api/session/${encodeURIComponent(sessionId)}/image/${encodeURIComponent(imageId)}`
}

function MessageImages({ msg, sessionId }) {
  const images = Array.isArray(msg.images) ? msg.images : []
  const previews = Array.isArray(msg.localImagePreviews) ? msg.localImagePreviews : []
  /* Load failures are tracked by the URL that failed, so a later render with a
   * different source (a preview for a durable url that 404'd, or a new message
   * re-using this bubble instance) is not poisoned by an older failure. */
  const [failedSrc, setFailedSrc] = useState({})
  if (images.length === 0) {
    /* Tombstoned images (session.image_retention): the retention pass empties
     * ``images`` and leaves an ``images_tombstoned`` count on the message, so a
     * bare ``return null`` here would hide an attachment the transcript still
     * talks about.  Say so in the SAME sentence the provider adapters send the
     * model (``agent/core/image_store.py``: ``IMAGE_UNAVAILABLE_PLACEHOLDER``).
     * JSX cannot import a Python constant, so
     * ``tests/test_image_tombstone_placeholder_parity.py`` holds the two
     * literals equal; change both or neither. */
    if ((Number(msg.images_tombstoned) || 0) > 0) {
      return (
        <div className="message-images">
          <span
            className="message-image-tombstoned"
            data-testid="message-image-tombstoned"
          >
            [screenshot — no longer available]
          </span>
        </div>
      )
    }
    return null
  }
  const markFailed = (src) =>
    setFailedSrc((prev) => (prev[src] ? prev : { ...prev, [src]: true }))
  return (
    <div className="message-images">
      {images.map((img, i) => {
        const mediaType = (img && img.media_type) || 'image'
        const imageId = (img && typeof img === 'object') ? img.id : img
        const key = imageId || i
        const src = previews[i] || durableImageSrc(sessionId, imageId) || null
        if (!src || failedSrc[src]) {
          return (
            <div
              className="message-image-placeholder"
              key={key}
              data-testid="message-image-placeholder"
              title={`${mediaType} — image unavailable`}
            >
              <span className="message-image-placeholder-label">Image</span>
            </div>
          )
        }
        return (
          <img
            className="message-image-thumb"
            key={key}
            src={src}
            alt={`Attached image ${i + 1}`}
            title={mediaType}
            data-testid="message-image-thumb"
            onError={() => markFailed(src)}
          />
        )
      })}
    </div>
  )
}

/* ── Route content based on role ── */
const FINAL_TEXT_FIELDS = ['answer', 'result', 'message', 'text']

/* undefined = not an envelope; null = envelope with no printable answer */
function unwrapToolCallEnvelope(text) {
  const t = text.trim()
  if (t[0] !== '{' || t[t.length - 1] !== '}') return undefined
  let parsed
  try { parsed = JSON.parse(t) } catch (_) { return undefined }
  if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return undefined
  const keys = Object.keys(parsed)
  if (keys.length !== 2 || typeof parsed.name !== 'string'
      || !parsed.arguments || typeof parsed.arguments !== 'object') return undefined
  const inner = parsed.arguments.content
  return typeof inner === 'string' && inner.trim() !== '' ? inner : null
}

/* Text a terminal (answer / question) card may print.
 *
 * A 'tool_call' row's `content` is the raw {"name":…,"arguments":…} envelope
 * that the args renderer parses — it is never an answer.  A row that is still a
 * tool_call row but carries is_final (legacy/merged data) therefore has to
 * borrow the real text from a payload field; when there is none it must render
 * as the normal call card rather than dump the envelope. */
function finalCardText(msg) {
  if (!msg) return null
  const candidates = msg.role === 'tool_call'
    ? FINAL_TEXT_FIELDS.map((key) => msg[key])
    : [msg.content, ...FINAL_TEXT_FIELDS.map((key) => msg[key])]
  for (const value of candidates) {
    if (value === undefined || value === null || String(value).trim() === '') continue
    const text = String(value)
    const unwrapped = unwrapToolCallEnvelope(text)
    if (unwrapped === undefined) return text
    if (unwrapped !== null) return unwrapped
    return null
  }
  return null
}

function MessageContent({ msg, sessionId }) {
  /* Summary results: dark golden, full markdown, no truncation */
  if (msg.is_summary) {
    return <SummaryContent content={msg.content} />
  }

  /* Final results render as full markdown (blueish, no truncation).
   * A row with no real text of its own (a 'tool_call' row still carrying
   * is_final) must NOT print `content` — that is the raw call envelope — so it
   * falls through to the role switch and renders as the tool card. */
  if (msg.is_final) {
    const finalText = finalCardText(msg)
    if (finalText !== null) {
      return (
        <div className="final-markdown">
          <ReactMarkdown remarkPlugins={[remarkGfm]} components={markdownComponents}>
            {finalText}
          </ReactMarkdown>
        </div>
      )
    }
  }
  switch (msg.role) {
    case 'assistant':
      return <AssistantContent msg={msg} />
    case 'tool_call':
      return (
        <>
          {isRespondToolCall(msg.content)
            ? <RespondToolCallContent content={msg.content} />
            : <ToolCallContent content={msg.content} />}
          {/* Paired result: the call and its outcome share ONE bubble now, so
              the outcome is rendered below the args.  Unpaired results never
              reach this path — they keep role 'tool_result'. */}
          {msg.result !== undefined && msg.result !== null && String(msg.result) !== ''
            ? <TruncatableContent text={String(msg.result)} />
            : null}
          {/* A tool result that carries images is folded INTO this bubble by
              mergeToolMessages (same tool_call_id), so its image ids arrive on
              THIS row — they must render here too, not only on the standalone
              'tool_result' row below.  MessageImages renders nothing when the
              row has no images. */}
          <MessageImages msg={msg} sessionId={sessionId} />
        </>
      )
    case 'tool_result':
      return (
        <>
          <TruncatableContent text={msg.content} />
          <MessageImages msg={msg} sessionId={sessionId} />
        </>
      )
    case 'system':
      return <SystemNoticeText content={msg.content} metadata={msg.metadata} />
    case 'paused_draft':
      /* A resumable partial: the user watched this text stream in, but the
         answer was never finished, so it must read as PROVISIONAL (the muted
         italic treatment lives on .message-paused-draft in styles.css) and
         never as a final assistant message. */
      return <p className="message-text">{msg.content}</p>
    default:
      /* System notification messages with role 'user' render as system style.
       * How LOUD they read is not decided here: MessageBubble puts every notice
       * on the severity scale (chat/noticeSeverity.js) and the colours live in
       * .message-severity-* in styles.css. */
      if (msg.is_system_notification) {
        return <SystemNoticeText content={msg.content} metadata={msg.metadata} />
      }
      return (
        <>
          <p className="message-text">{msg.content}</p>
          <MessageImages msg={msg} sessionId={sessionId} />
        </>
      )
  }
}

/* ── Single bubble ── */
const MessageBubble = React.memo(
  function MessageBubble({ msg, index, sessionId }) {
  /* ── System notifications are stored as 'user' role with is_system_notification flag ── */
  /* A row only reads as the answer/question card when its body can too: a
   * tool_call row with no real text renders the plain call card (see
   * finalCardText), so its header must not claim "Question"/"Final" either. */
  const isFinalCard = msg.is_final && !msg.is_system_notification
    && (msg.role !== 'tool_call' || finalCardText(msg) !== null)
  const effectiveRole = isFinalCard
    ? (msg.response_type === 'question' ? 'question' : 'final')
    : (msg.is_summary ? 'summary' : (msg.is_system_notification ? 'system' : msg.role))
  /* Backend-marked notices (metadata.system_notice) get their own enclosed
   * bubble; ordinary system text keeps the historic message-system-as-user one.
   * Neither enclosure is coloured any more — see severityClass below. */
  const isSystemNotice = !!(msg.metadata && msg.metadata.system_notice === true)
  const style = isSystemNotice
    ? { className: 'message-system-notice', label: 'System notice' }
    : (ROLE_STYLE[effectiveRole] || ROLE_STYLE.system)
  /* Client-only notices (status acks, worker state changes) are NOT part of
   * the stored conversation — they disappear on the next server-driven
   * replace. They get an extra modifier class so the transcript can tell them
   * apart from the enclosed, persisted system notices above. */
  const isEphemeral = msg.client_only === true
  /* ── Notice severity ──
   * ONE alarming colour, reserved for security (kind 'permissions_changed');
   * warnings are grey, info a quieter grey, an unknown kind is info. The scale
   * itself lives in chat/noticeSeverity.js; only notices take part. */
  const isNotice = effectiveRole === 'system' || isSystemNotice
  const severityClass = isNotice ? ` ${noticeSeverityClass(msg)}` : ''

  /* ── Where the copy action lives ──
   * An answer gets the footer action, copying the DISPLAYED answer only. Its
   * header 📋 is suppressed rather than duplicated: two copy buttons that copy
   * different text from the same bubble is a trap. Every other row (tool call,
   * tool result, summary) keeps the header button — it has no footer. */
  const isAnswerRole = effectiveRole === 'assistant'
    || effectiveRole === 'final' || effectiveRole === 'question'
  const answerText = (() => {
    if (!isAnswerRole) return ''
    if (effectiveRole === 'final' || effectiveRole === 'question') {
      /* The card prints finalCardText(), not necessarily msg.content: a merged
       * row keeps the payload in `answer`. Copy what is on screen. */
      const shown = finalCardText(msg)
      return typeof shown === 'string' ? shown : ''
    }
    return typeof msg.content === 'string' ? msg.content : ''
  })()
  const showAnswerActions = answerText.trim() !== ''
  const headerCopyText = msg.reasoning_content
    ? `${msg.reasoning_content}\n\n---\n\n${msg.content}`
    : msg.content
  return (
    <div className={`message ${style.className}${severityClass}${isEphemeral ? ' message-ephemeral' : ''}`} key={index}>
      <div className="message-sender">
        {style.label}
        {showAnswerActions ? null : <CopyButton text={headerCopyText} label="📋" />}
      </div>
      <MessageContent msg={msg} sessionId={sessionId} />
      {showAnswerActions ? <AnswerActions text={answerText} /> : null}
    </div>
  )
  },
  (prev, next) =>
    prev.index === next.index &&
    // The session id is the prefix of every durable image url.
    prev.sessionId === next.sessionId &&
    prev.msg.content === next.msg.content &&
    prev.msg.role === next.msg.role &&
    prev.msg.reasoning_content === next.msg.reasoning_content &&
    prev.msg.is_system_notification === next.msg.is_system_notification &&
    prev.msg.is_final === next.msg.is_final &&
    prev.msg.is_summary === next.msg.is_summary &&
    prev.msg.response_type === next.msg.response_type &&
    prev.msg.is_streaming === next.msg.is_streaming &&
    prev.msg.client_only === next.msg.client_only &&
    // Merged tool bubbles: content is intentionally UNCHANGED when a result
    // lands on an existing call bubble (content is first-insert authoritative),
    // so the fields that DO change on merge must be compared here or the
    // bubble would never re-render and the result would stay invisible.
    prev.msg.result === next.msg.result &&
    prev.msg.success === next.msg.success &&
    prev.msg.error === next.msg.error &&
    prev.msg.status === next.msg.status &&
    // Attached images: both the server metadata list and the local thumbnail
    // array arrive AFTER the first render of a message (images with the
    // conversation replace, previews once the paste registry matches them), so
    // an un-compared field would leave the bubble permanently image-less.
    prev.msg.images === next.msg.images &&
    prev.msg.localImagePreviews === next.msg.localImagePreviews &&
    // Metadata is compared through the PRIMITIVES it contributes to the DOM,
    // never by object identity: callers rebuild the message object (metadata
    // included) on every store update, so `prev.msg.metadata ===
    // next.msg.metadata` would be false on almost every render and the memo
    // would re-render every bubble in the transcript. Only two rendered values
    // read metadata -- the bubble family (metadata.system_notice, i.e.
    // isSystemNotice above) and the severity rung (metadata.kind, via
    // noticeSeverityClass) -- so exactly those two resolved values are
    // compared. A metadata-only change (a notice re-tagged, or a kind that
    // escalates info -> warning/danger) must re-render, or the bubble keeps
    // its old class forever.
    !!(prev.msg.metadata && prev.msg.metadata.system_notice === true)
      === !!(next.msg.metadata && next.msg.metadata.system_notice === true) &&
    noticeSeverityClass(prev.msg) === noticeSeverityClass(next.msg)
)

export {
  MessageBubble,
  MessageContent,
  CopyButton,
  RespondToolCallContent,
  stripSystemNoticeWrapper,
}
export default MessageBubble
