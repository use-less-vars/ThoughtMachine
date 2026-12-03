// @vitest-environment jsdom
/*
 * MessageBubble.respond.test.jsx
 *
 * A `Respond` tool call IS the assistant's answer: its arguments carry a
 * markdown `content` document plus an optional report attachment. It used to be
 * rendered by ToolCallContent as pretty-printed JSON, and when the provider's
 * `arguments` could not be decoded the wire envelope (ensure_ascii-escaped JSON)
 * was printed in the answer slot — so the operator saw escaped markdown source
 * (`\"content\":`, `\n`, `\u2014`) instead of their message.
 *
 * These cases pin four things: the markdown pipeline is used, a STRING
 * `arguments` payload renders identically to an object one (the regression),
 * arguments the backend could not decode degrade to an explicit notice plus a
 * COLLAPSED raw payload (never the envelope as the body), and the report
 * attachment stays a disclosure.
 *
 * The two undecodable shapes, both live data:
 *   - legacy rows whose `arguments` is still a bare string (the wire envelope
 *     from before `decode_tool_arguments` existed);
 *   - new rows whose `arguments` is the backend's explicit error object
 *     `{"arguments_error", "raw_arguments"}` — what `decode_tool_arguments`
 *     (web_ui/backend/message_display.py) substitutes when it cannot repair a
 *     payload into an object.
 */

import React from 'react';
import { describe, it, expect, afterEach } from 'vitest';
import { render, cleanup, fireEvent } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';
import { MessageBubble } from '../MessageBubble';

afterEach(cleanup);

const CONTENT_MARKDOWN = [
  '# Quarterly Report',
  '',
  'Revenue rose — sharply — this quarter.',
  '',
  '| Metric | Value |',
  '| ------ | ----- |',
  '| ARR    | 42    |',
].join('\n');

const ARG_OBJECT = {
  content: CONTENT_MARKDOWN,
  report_title: 'Q4 attachment',
  report_body: '# Attachment\n\nBODY-MARKER-TEXT',
};

/* The healthy shape: the backend parsed `arguments` itself, so the envelope
 * carries a real object. */
function envelopeWithObjectArguments(args) {
  return JSON.stringify({ name: 'Respond', arguments: args });
}

/* The failing shape: the backend kept `arguments` as the raw string it could
 * not parse, then json.dumps re-escaped it. This is what produced the bug. */
function envelopeWithStringArguments(args) {
  return JSON.stringify({ name: 'Respond', arguments: JSON.stringify(args) });
}

/* A provider that stringified its arguments with repr() instead of json.dumps:
 * single quotes, so neither side can parse it as JSON. */
const PY_REPR =
  "{'content': '# Result — 完成\\n\\nNo changes needed.', 'report_title': 'Audit'}";

const ARGUMENTS_ERROR_REASON =
  'tool arguments were not decodable JSON (Expecting property name enclosed in double quotes)';

/* The envelope as it arrives for a legacy row: `arguments` is the raw string. */
function envelopeWithRawArguments(argsString) {
  return JSON.stringify({ name: 'Respond', arguments: argsString });
}

/* The envelope as it arrives for a row the backend could not decode. */
function envelopeWithArgumentsError() {
  return envelopeWithObjectArguments({
    arguments_error: ARGUMENTS_ERROR_REASON,
    raw_arguments: PY_REPR,
  });
}

function renderToolCall(content) {
  return render(<MessageBubble msg={{ role: 'tool_call', content }} index={0} />);
}

function undecodedNotice() {
  return document.querySelector('[data-testid="respond-arguments-undecoded"]');
}

function undecodedRawDetails() {
  return document.querySelector('[data-testid="respond-arguments-raw"]');
}

describe('MessageBubble — Respond tool call renders as an assistant message', () => {
  it('renders object arguments through the markdown pipeline', () => {
    renderToolCall(envelopeWithObjectArguments(ARG_OBJECT));

    const block = document.querySelector('.assistant-markdown');
    expect(block).not.toBeNull();

    const heading = block.querySelector('h1');
    expect(heading).not.toBeNull();
    expect(heading.textContent).toBe('Quarterly Report');

    // A table cell only exists if remark-gfm ran over real markdown.
    const cell = block.querySelector('td');
    expect(cell).not.toBeNull();
    expect(cell.textContent).toBe('ARR');

    // The regression: JSON-escaped source must never reach the rendered message.
    expect(block.textContent).not.toContain('\\"content\\":');
    expect(block.textContent).not.toContain('\\n');
  });

  it('renders a STRING arguments payload identically to an object one', () => {
    const { unmount } = renderToolCall(envelopeWithObjectArguments(ARG_OBJECT));
    const fromObject = document.querySelector('.assistant-markdown').innerHTML;
    unmount();

    renderToolCall(envelopeWithStringArguments(ARG_OBJECT));
    const fromString = document.querySelector('.assistant-markdown').innerHTML;

    // Same DOM, byte for byte: the double-encoded payload is decoded, not shown.
    expect(fromString).toBe(fromObject);
    expect(document.querySelector('.assistant-markdown h1').textContent).toBe('Quarterly Report');
    expect(document.body.textContent).not.toContain('\\"content\\":');
  });

  it('degrades malformed arguments to a notice plus a collapsed raw payload (and never throws)', () => {
    // Truncated JSON — exactly what a bad round trip leaves behind.
    const content = JSON.stringify({ name: 'Respond', arguments: '{"content": "# Broken' });

    expect(() => renderToolCall(content)).not.toThrow();

    // The primary slot says what happened, in one line, with no reason to
    // quote (a legacy row carries no `arguments_error`).
    const notice = undecodedNotice();
    expect(notice).not.toBeNull();
    expect(notice.textContent).toBe('Tool call arguments could not be decoded. Raw payload:');
    expect(notice.textContent).not.toContain('name');

    // The payload is present, but only inside a COLLAPSED disclosure.
    const raw = undecodedRawDetails();
    expect(raw).not.toBeNull();
    expect(raw.tagName).toBe('DETAILS');
    expect(raw.hasAttribute('open')).toBe(false);
    expect(raw.querySelector('pre').textContent).toBe('{"content": "# Broken');

    // Nothing was invented in place of the unparseable payload, and the wire
    // envelope is no longer the body of the answer.
    expect(document.querySelector('.assistant-markdown')).toBeNull();
    expect(document.body.textContent).not.toContain(content);
  });

  it('degrades an undecodable single-quoted repr the same way', () => {
    const content = envelopeWithRawArguments(PY_REPR);
    renderToolCall(content);

    const notice = undecodedNotice();
    expect(notice.textContent).toBe('Tool call arguments could not be decoded. Raw payload:');

    const raw = undecodedRawDetails();
    expect(raw.tagName).toBe('DETAILS');
    expect(raw.hasAttribute('open')).toBe(false);
    expect(raw.querySelector('pre').textContent).toBe(PY_REPR);
    // The payload lives in the disclosure, not in the primary slot.
    expect(notice.contains(raw)).toBe(false);

    expect(document.querySelector('.assistant-markdown')).toBeNull();
    expect(document.body.textContent).not.toContain('"name"');
    expect(document.body.textContent).not.toContain('\\u2014');
    expect(document.body.textContent).not.toContain(content);
  });

  it('surfaces arguments_error and collapses raw_arguments for the error-object shape', () => {
    renderToolCall(envelopeWithArgumentsError());

    const notice = undecodedNotice();
    expect(notice.textContent).toBe(
      `Tool call arguments could not be decoded (${ARGUMENTS_ERROR_REASON}). Raw payload:`,
    );
    expect(notice.textContent).toContain(ARGUMENTS_ERROR_REASON);
    expect(notice.textContent).not.toContain('No changes needed');

    const raw = undecodedRawDetails();
    expect(raw.tagName).toBe('DETAILS');
    expect(raw.hasAttribute('open')).toBe(false);
    expect(raw.querySelector('pre').textContent).toBe(PY_REPR);

    expect(document.querySelector('.assistant-markdown')).toBeNull();
    expect(document.body.textContent).not.toContain('"arguments_error"');
  });

  it('leaves non-Respond tool calls on the untouched JSON display', () => {
    renderToolCall(JSON.stringify({ name: 'Bash', arguments: { command: 'ls' } }));

    expect(document.querySelector('.tool-call-args').textContent).toContain('"command": "ls"');
    expect(document.querySelector('.assistant-markdown')).toBeNull();
  });
});

describe('MessageBubble — Respond report attachment', () => {
  it('shows the report as a collapsed chip and keeps the body out of the DOM until expanded', () => {
    renderToolCall(envelopeWithStringArguments(ARG_OBJECT));

    const attachment = document.querySelector('details.respond-attachment');
    expect(attachment).not.toBeNull();
    expect(attachment.open).toBe(false);
    expect(attachment.querySelector('summary').textContent).toContain('Q4 attachment');

    // The body is not mounted at all while collapsed — it is an attachment,
    // not inline text.
    expect(document.querySelector('.respond-attachment-body')).toBeNull();
    expect(attachment.textContent).not.toContain('BODY-MARKER-TEXT');
  });

  it('renders the report body as markdown once expanded', () => {
    renderToolCall(envelopeWithStringArguments(ARG_OBJECT));

    const attachment = document.querySelector('details.respond-attachment');
    // React 18 attaches `toggle` directly to the <details> node and jsdom
    // dispatches none of its own, so fire it at the element.
    attachment.open = true;
    fireEvent(attachment, new Event('toggle'));

    const body = document.querySelector('.respond-attachment-body');
    expect(body).not.toBeNull();
    expect(body.querySelector('h1').textContent).toBe('Attachment');
    expect(body.textContent).toContain('BODY-MARKER-TEXT');
  });

  it('keeps the raw JSON available but collapsed by default', () => {
    renderToolCall(envelopeWithStringArguments(ARG_OBJECT));

    const raw = document.querySelector('details.respond-raw');
    expect(raw).not.toBeNull();
    expect(raw.open).toBe(false);
    expect(raw.textContent).toContain('Respond');
  });
});
