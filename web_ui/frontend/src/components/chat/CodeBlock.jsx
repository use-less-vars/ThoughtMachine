/*
 * CodeBlock.jsx
 *
 * The card that every FENCED code block in rendered markdown becomes.
 *
 * The gap this closes: a fenced block used to render as the bare default of
 * react-markdown — `<pre><code>…</code></pre>` — so the only way to get a
 * command out of the transcript was to select it by hand, drag the selection
 * out of a scroll container, and hope the wrapping survived. The old render was
 * a plain dark box with no affordance at all. The card now carries a header
 * strip: the fence's language on the left, Copy and Download on the right.
 *
 * Wiring: `markdownComponents` is the `components` map handed to every
 * ReactMarkdown instance in MessageBubble.jsx. It overrides ONLY `pre`.
 *  - `pre` receives the already-rendered `<code>` child, whose className holds
 *    the fence info string (`language-markdown`). Overriding `pre` rather than
 *    `code` matters: `code` also renders INLINE code, and inline code must stay
 *    a bare chip (no header, no buttons — there is no block to copy and a card
 *    around a word would wreck the prose).
 *  - Block detection is therefore structural, not heuristic: everything inside
 *    a `pre` is a block, everything else `code` renders is inline.
 *
 * Copy copies the RAW SOURCE text, never `element.textContent`: the card
 * re-renders the code from the extracted string, so what is copied is exactly
 * what the fence contained (no whitespace reflow, no smart-quote damage).
 *
 * Failures are reported honestly. `copyText` may return false (no clipboard API
 * and the legacy path refused) — the card then shows "Copy failed" for a moment
 * instead of claiming success.
 */

import React, { useCallback, useEffect, useRef, useState } from 'react'
import { copyText } from '../../utils/clipboard'

/* How long "Copied" stays on the button before it flips back. */
const COPY_FEEDBACK_MS = 1500

/* Fence language -> file extension, for the Download button's filename.
 * Only the languages that actually show up in transcripts are mapped; anything
 * else downloads as `.txt` rather than inventing an extension. */
const LANGUAGE_EXTENSIONS = {
  bash: 'sh',
  c: 'c',
  cc: 'cpp',
  console: 'sh',
  cpp: 'cpp',
  cs: 'cs',
  csharp: 'cs',
  css: 'css',
  csv: 'csv',
  diff: 'diff',
  dockerfile: 'Dockerfile',
  go: 'go',
  golang: 'go',
  h: 'h',
  hpp: 'hpp',
  html: 'html',
  ini: 'ini',
  java: 'java',
  javascript: 'js',
  js: 'js',
  json: 'json',
  jsonc: 'json',
  jsx: 'jsx',
  kotlin: 'kt',
  kt: 'kt',
  markdown: 'md',
  md: 'md',
  patch: 'patch',
  php: 'php',
  plaintext: 'txt',
  powershell: 'ps1',
  ps1: 'ps1',
  py: 'py',
  python: 'py',
  rb: 'rb',
  ruby: 'rb',
  rs: 'rs',
  rust: 'rs',
  scss: 'scss',
  sh: 'sh',
  shell: 'sh',
  sql: 'sql',
  swift: 'swift',
  text: 'txt',
  toml: 'toml',
  ts: 'ts',
  tsx: 'tsx',
  txt: 'txt',
  typescript: 'ts',
  xml: 'xml',
  yaml: 'yaml',
  yml: 'yaml',
  zsh: 'sh',
}

/** File extension to use for a fence language (never empty). */
export function languageExtension(language) {
  if (!language) return 'txt'
  const key = String(language).trim().toLowerCase()
  return LANGUAGE_EXTENSIONS[key] || 'txt'
}

/** The language label shown in the header strip. */
export function languageLabel(language) {
  if (!language) return 'text'
  return String(language).trim() || 'text'
}

/**
 * Flatten a React subtree to its text.
 *
 * `pre`'s only child is normally a single `<code>` element whose child is the
 * raw fence string, but a plugin chain can nest elements, so this walks
 * children instead of assuming a string. Anything that is not renderable text
 * (null, booleans, unknown objects) contributes nothing.
 */
export function extractText(node) {
  if (node === null || node === undefined || typeof node === 'boolean') return ''
  if (typeof node === 'string') return node
  if (typeof node === 'number') return String(node)
  if (Array.isArray(node)) return node.map(extractText).join('')
  if (React.isValidElement(node)) {
    return extractText(node.props ? node.props.children : '')
  }
  return ''
}

/* Fence info string -> language token. `className` is what react-markdown puts
 * on the <code> element (`language-py`); some pipelines also append extras, so
 * match the token rather than the whole attribute. */
const LANGUAGE_CLASS = /(?:^|\s)language-([^\s]+)/

export function fenceLanguage(className) {
  if (!className || typeof className !== 'string') return ''
  const match = LANGUAGE_CLASS.exec(className)
  return match ? match[1] : ''
}

export function CopyIcon() {
  return (
    <svg
      className="code-block-icon"
      width="13"
      height="13"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <rect x="9" y="9" width="11" height="11" rx="2" />
      <path d="M5 15V5a2 2 0 0 1 2-2h8" />
    </svg>
  )
}

export function CheckIcon() {
  return (
    <svg
      className="code-block-icon"
      width="13"
      height="13"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2.5"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <path d="m4 12.5 5 5L20 6.5" />
    </svg>
  )
}

function DownloadIcon() {
  return (
    <svg
      className="code-block-icon"
      width="13"
      height="13"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      focusable="false"
    >
      <path d="M12 3v12" />
      <path d="m7 11 5 5 5-5" />
      <path d="M4 21h16" />
    </svg>
  )
}

/**
 * One fenced code block, as a card.
 *
 * Props: `code` (raw source text) and `language` (fence info string, may be '').
 */
export function CodeBlock({ code, language }) {
  /* 'idle' | 'copied' | 'failed' */
  const [copyState, setCopyState] = useState('idle')
  const timer = useRef(null)

  /* A copy that resolves after unmount must not call setState. */
  useEffect(
    () => () => {
      if (timer.current) clearTimeout(timer.current)
    },
    []
  )

  const announce = useCallback((next) => {
    if (timer.current) clearTimeout(timer.current)
    setCopyState(next)
    timer.current = setTimeout(() => setCopyState('idle'), COPY_FEEDBACK_MS)
  }, [])

  const handleCopy = useCallback(async () => {
    const ok = await copyText(code)
    announce(ok ? 'copied' : 'failed')
  }, [announce, code])

  const handleDownload = useCallback(() => {
    /* jsdom (and a few embedded webviews) ship no createObjectURL: refuse
     * quietly rather than throwing inside a click handler. */
    if (typeof URL === 'undefined' || typeof URL.createObjectURL !== 'function') return
    const filename = `snippet.${languageExtension(language)}`
    const blob = new Blob([code], { type: 'text/plain;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = filename
    link.rel = 'noopener'
    link.style.display = 'none'
    document.body.appendChild(link)
    try {
      link.click()
    } finally {
      document.body.removeChild(link)
      URL.revokeObjectURL(url)
    }
  }, [code, language])

  const copied = copyState === 'copied'
  const failed = copyState === 'failed'
  /* onMouseDown/preventDefault on both buttons keeps the caret where the user
   * left it (the query bar), matching CopyButton's behaviour. */
  const keepFocus = (e) => e.preventDefault()

  return (
    <div className="code-block">
      <div className="code-block-header">
        <span className="code-block-language">{languageLabel(language)}</span>
        <div className="code-block-actions">
          <button
            type="button"
            className={`code-block-btn${copied ? ' is-copied' : ''}${failed ? ' is-failed' : ''}`}
            onMouseDown={keepFocus}
            onClick={handleCopy}
            title="Copy code to clipboard"
            aria-label="Copy code to clipboard"
          >
            {copied ? <CheckIcon /> : <CopyIcon />}
            <span className="code-block-btn-label">
              {copied ? 'Copied' : failed ? 'Copy failed' : 'Copy'}
            </span>
          </button>
          <button
            type="button"
            className="code-block-btn"
            onMouseDown={keepFocus}
            onClick={handleDownload}
            title={`Download as snippet.${languageExtension(language)}`}
            aria-label="Download code"
          >
            <DownloadIcon />
            <span className="code-block-btn-label">Download</span>
          </button>
        </div>
      </div>
      <pre className="code-block-pre">
        <code className={language ? `language-${language}` : undefined}>{code}</code>
      </pre>
      {/* Transient confirmation for screen readers: the visible label change
       * alone is not announced because the button keeps focus. */}
      <span className="code-block-status" role="status" aria-live="polite">
        {copied ? 'Code copied to clipboard' : failed ? 'Could not copy the code' : ''}
      </span>
    </div>
  )
}

/**
 * react-markdown `pre` replacement.
 *
 * The child is the rendered `<code>` element; its className carries the fence
 * info string and its children are the raw source. Anything unparseable falls
 * back to a plain `<pre>` with the original children, so a surprise AST shape
 * degrades to today's rendering instead of an empty card.
 */
export function PreBlock({ children }) {
  const nodes = React.Children.toArray(children)
  const single = nodes.length === 1 ? nodes[0] : null
  const codeElement = React.isValidElement(single) ? single : null
  const code = extractText(codeElement ? codeElement.props.children : children)
  const language = codeElement ? fenceLanguage(codeElement.props.className) : ''
  if (!code) {
    return <pre className="code-block-pre">{children}</pre>
  }
  return <CodeBlock code={code} language={language} />
}

/* Handed to <ReactMarkdown components={...}>. Deliberately ONLY `pre`: see the
 * file header for why inline `code` must keep its default rendering. */
export const markdownComponents = { pre: PreBlock }

export default CodeBlock
