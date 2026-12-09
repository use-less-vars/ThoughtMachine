// @vitest-environment jsdom
/*
 * CodeBlock.test.jsx
 *
 * The fenced-code-block card: header strip (language + Copy + Download), the
 * copy contract, the download contract, and the two ways this can rot silently:
 *
 *   1. INLINE code growing buttons. `code` renders both fenced blocks and
 *      one-word chips, so the card must be attached to `pre` (structural), never
 *      to `code` (heuristic). If someone later "simplifies" that into a `code`
 *      override, the inline test fails.
 *   2. A copy button that lies. `navigator.clipboard` does not exist on a
 *      plain-http origin (the normal way this GUI is opened on a LAN), so a
 *      bare `await navigator.clipboard.writeText(...)` throws inside a catch and
 *      the user sees nothing. The failure test pins the honest label.
 */

import React from 'react';
import { describe, it, expect, afterEach, vi } from 'vitest';
import { render, cleanup, fireEvent, screen, waitFor, act } from '@testing-library/react';
import '@testing-library/jest-dom/vitest';

import {
  CodeBlock,
  PreBlock,
  fenceLanguage,
  languageExtension,
  markdownComponents,
} from '../CodeBlock';
import { MessageBubble } from '../MessageBubble';

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.restoreAllMocks();
  delete navigator.clipboard;
  delete document.execCommand;
  delete window.URL.createObjectURL;
  delete window.URL.revokeObjectURL;
});

/** Install a clipboard whose writeText behaves as told. */
function stubClipboard(impl = () => Promise.resolve()) {
  const writeText = vi.fn(impl);
  Object.defineProperty(navigator, 'clipboard', {
    value: { writeText },
    configurable: true,
    writable: true,
  });
  return writeText;
}

function copyButton() {
  return screen.getByRole('button', { name: /copy code to clipboard/i });
}

function downloadButton() {
  return screen.getByRole('button', { name: /download code/i });
}

/* The exact text of a realistic fence: indentation and blank lines included,
 * because "copy gives you something you can paste" is the whole point. */
const SAMPLE = [
  'def build() -> None:',
  '    """Build the frontend."""',
  '',
  '    print("npm run build")',
].join('\n');

describe('fence language helpers', () => {
  it('maps fence languages to file extensions', () => {
    expect(languageExtension('markdown')).toBe('md');
    expect(languageExtension('bash')).toBe('sh');
    expect(languageExtension('python')).toBe('py');
    expect(languageExtension('tsx')).toBe('tsx');
  });

  it('falls back to .txt for an unknown or missing language', () => {
    expect(languageExtension('brainfuck')).toBe('txt');
    expect(languageExtension('')).toBe('txt');
    expect(languageExtension(null)).toBe('txt');
  });

  it('reads the language token out of the fence className', () => {
    expect(fenceLanguage('language-markdown')).toBe('markdown');
    expect(fenceLanguage('foo language-py bar')).toBe('py');
    expect(fenceLanguage('')).toBe('');
    expect(fenceLanguage(undefined)).toBe('');
  });
});

describe('CodeBlock card', () => {
  it('renders the language label plus Copy and Download', () => {
    render(<CodeBlock code={SAMPLE} language="python" />);

    expect(screen.getByText('python')).toBeInTheDocument();
    expect(copyButton()).toBeInTheDocument();
    expect(downloadButton()).toBeInTheDocument();
    // The code itself is still plain, selectable text inside a <pre>.
    const pre = document.querySelector('pre.code-block-pre');
    expect(pre).not.toBeNull();
    expect(pre.textContent).toBe(SAMPLE);
    expect(pre.querySelector('code')).toHaveClass('language-python');
  });

  it('labels a fence with no info string "text"', () => {
    render(<CodeBlock code="bare" language="" />);
    expect(screen.getByText('text')).toBeInTheDocument();
  });

  it('copies the raw source, not the rendered textContent', async () => {
    const writeText = stubClipboard();
    render(<CodeBlock code={SAMPLE} language="python" />);

    fireEvent.click(copyButton());

    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
    // Byte-identical: the indentation and the blank line survive.
    expect(writeText).toHaveBeenCalledWith(SAMPLE);
  });

  it('flips to Copied, announces it, and returns to Copy', async () => {
    stubClipboard();
    vi.useFakeTimers();
    render(<CodeBlock code="echo hi" language="bash" />);

    await act(async () => {
      fireEvent.click(copyButton());
    });

    expect(copyButton()).toHaveTextContent('Copied');
    expect(copyButton()).toHaveClass('is-copied');
    // The live region is what a screen-reader user hears; the button keeps
    // focus, so the visible label change alone is never announced.
    expect(screen.getByRole('status')).toHaveTextContent('Code copied to clipboard');

    act(() => {
      vi.advanceTimersByTime(1500);
    });

    expect(copyButton()).toHaveTextContent('Copy');
    expect(copyButton()).not.toHaveClass('is-copied');
    expect(screen.getByRole('status')).toBeEmptyDOMElement();
  });

  it('says Copy failed rather than claiming success when no clipboard path works', async () => {
    // No Clipboard API (plain-http origin) ...
    delete navigator.clipboard;
    // ... and the legacy selection path refuses (no execCommand in jsdom).
    document.execCommand = undefined;
    render(<CodeBlock code="echo hi" language="bash" />);

    await act(async () => {
      fireEvent.click(copyButton());
    });

    expect(copyButton()).toHaveTextContent('Copy failed');
    expect(copyButton()).toHaveClass('is-failed');
    expect(screen.getByRole('status')).toHaveTextContent('Could not copy the code');
  });

  it('falls back to the selection dance when the Clipboard API is absent', async () => {
    delete navigator.clipboard;
    const execCommand = vi.fn(() => true);
    document.execCommand = execCommand;
    render(<CodeBlock code="echo hi" language="bash" />);

    await act(async () => {
      fireEvent.click(copyButton());
    });

    expect(execCommand).toHaveBeenCalledWith('copy');
    expect(copyButton()).toHaveTextContent('Copied');
    // The temporary textarea must not survive the copy.
    expect(document.querySelectorAll('textarea')).toHaveLength(0);
  });

  it('downloads the block as snippet.<ext> and revokes the object url', async () => {
    let captured = null;
    const createObjectURL = vi.fn((blob) => {
      captured = blob;
      return 'blob:mock/1';
    });
    const revokeObjectURL = vi.fn();
    window.URL.createObjectURL = createObjectURL;
    window.URL.revokeObjectURL = revokeObjectURL;
    const clicked = [];
    vi.spyOn(window.HTMLAnchorElement.prototype, 'click').mockImplementation(function () {
      clicked.push({ download: this.download, href: this.href });
    });

    render(<CodeBlock code={SAMPLE} language="python" />);
    fireEvent.click(downloadButton());

    expect(createObjectURL).toHaveBeenCalledTimes(1);
    expect(clicked).toEqual([{ download: 'snippet.py', href: 'blob:mock/1' }]);
    expect(revokeObjectURL).toHaveBeenCalledWith('blob:mock/1');
    expect(captured.type).toBe('text/plain;charset=utf-8');
    // jsdom's Blob has no .text(): content is pinned by size against a blob of
    // the same string (a dropped/altered byte changes the length).
    expect(captured.size).toBe(new Blob([SAMPLE]).size);
    // The anchor is removed again; nothing is left in the document body.
    expect(document.querySelectorAll('a[download]')).toHaveLength(0);
  });

  it('names an unlabelled block snippet.txt', () => {
    const createObjectURL = vi.fn(() => 'blob:mock/2');
    window.URL.createObjectURL = createObjectURL;
    window.URL.revokeObjectURL = vi.fn();
    const clicked = [];
    vi.spyOn(window.HTMLAnchorElement.prototype, 'click').mockImplementation(function () {
      clicked.push(this.download);
    });

    render(<CodeBlock code="bare" language="" />);
    fireEvent.click(downloadButton());

    expect(clicked).toEqual(['snippet.txt']);
  });

  it('does not throw when the environment has no object-url support', () => {
    // jsdom ships no createObjectURL: the download is a quiet no-op, never a
    // throw inside the click handler.
    render(<CodeBlock code="bare" language="" />);
    expect(() => fireEvent.click(downloadButton())).not.toThrow();
  });
});

describe('PreBlock (the react-markdown `pre` replacement)', () => {
  it('is the only override handed to ReactMarkdown', () => {
    // A `code` override is exactly the mistake the inline test below guards.
    expect(Object.keys(markdownComponents)).toEqual(['pre']);
  });

  it('degrades to a plain <pre> when the block has no text (an empty fence)', () => {
    render(
      <PreBlock>
        <code className="language-js" />
      </PreBlock>
    );

    // An empty fence gets no card: a Copy button that copies nothing is worse
    // than no button at all.
    expect(document.querySelector('.code-block')).toBeNull();
    expect(document.querySelector('pre')).not.toBeNull();
    expect(screen.queryByRole('button')).toBeNull();
  });
});

describe('fenced blocks inside a real message', () => {
  it('renders one card per fence and leaves inline code alone', () => {
    const content = [
      'Run `npm test` first, then:',
      '',
      '```bash',
      'npm run build',
      '```',
    ].join('\n');

    render(<MessageBubble msg={{ role: 'assistant', content }} index={0} />);

    // Exactly one card for the one fence...
    expect(document.querySelectorAll('.code-block')).toHaveLength(1);
    expect(screen.getByText('bash')).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: /copy code to clipboard/i })).toHaveLength(1);

    // ...and the inline chip has no card, no header and no buttons.
    const inline = document.querySelector('p code');
    expect(inline).not.toBeNull();
    expect(inline.textContent).toBe('npm test');
    expect(inline.closest('.code-block')).toBeNull();
    expect(inline.querySelector('button')).toBeNull();
  });

  it('copies the fence source out of an assistant message', async () => {
    const writeText = stubClipboard();
    const content = ['Build it:', '', '```bash', 'npm run build', '```'].join('\n');
    render(<MessageBubble msg={{ role: 'assistant', content }} index={0} />);

    fireEvent.click(copyButton());

    await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
    // mdast keeps the fence body verbatim (at most one trailing newline).
    expect(writeText.mock.calls[0][0]).toMatch(/^npm run build\n?$/);
  });

  it('renders a card in a final (answer) card too', () => {
    const answer = ['Done:', '', '```python', 'print("ok")', '```'].join('\n');
    render(
      <MessageBubble msg={{ role: 'assistant', content: answer, is_final: true }} index={0} />
    );

    expect(document.querySelector('.final-markdown .code-block')).not.toBeNull();
    expect(screen.getAllByRole('button', { name: /download code/i })).toHaveLength(1);
  });
});
