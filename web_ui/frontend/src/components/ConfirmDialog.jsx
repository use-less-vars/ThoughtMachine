/*
 * ConfirmDialog.jsx
 *
 * The ONE shared confirmation dialog.  A dumb presentational component: it owns
 * no state, no effect, no keyboard or focus handling and no in-flight guard —
 * every caller decides when the dialog exists and whether a second click may
 * issue a second request.
 *
 * Props:
 *   title                  — heading text or node.  Rendered ONLY when truthy,
 *                            as a real <h3> so it is reachable through
 *                            getByRole('heading', { name }).
 *   titleClassName         — overrides the heading class ('confirm-title').
 *   message                — body text or node (a node, so a caller can embed
 *                            <strong> without losing the text).
 *   confirmLabel           — OK button label (default 'Confirm').
 *   cancelLabel            — cancel button label (default 'Cancel').
 *   destructive            — OK button takes the danger fill instead of accent.
 *   dismissOnOverlayClick  — attach the overlay onClick at all.  Off by default:
 *                            a confirmation must not be dismissable by a stray
 *                            click unless the caller opts in.
 *   className              — extra class on the dialog box.
 *   overlayClassName       — overlay class (default 'confirm-overlay').
 *   onConfirm / onCancel   — the two actions.
 *
 * A click INSIDE the dialog box never reaches the overlay: stopPropagation is
 * unconditional, so opting into overlay dismissal can never swallow a click on
 * the dialog's own buttons.
 */

import React from 'react'

function ConfirmDialog({
  title = null,
  titleClassName = '',
  message = null,
  confirmLabel = 'Confirm',
  cancelLabel = 'Cancel',
  destructive = false,
  dismissOnOverlayClick = false,
  className = '',
  overlayClassName = 'confirm-overlay',
  onConfirm,
  onCancel,
}) {
  return (
    <div
      className={overlayClassName}
      onClick={dismissOnOverlayClick ? onCancel : undefined}
    >
      <div
        className={['confirm-dialog', className].filter(Boolean).join(' ')}
        role="dialog"
        aria-modal="true"
        data-testid="confirm-dialog"
        onClick={(e) => e.stopPropagation()}
      >
        {title ? (
          <h3 className={titleClassName || 'confirm-title'}>{title}</h3>
        ) : null}
        <p className="confirm-message" data-testid="confirm-message">
          {message}
        </p>
        <div className="confirm-actions">
          <button
            type="button"
            className="btn btn-cancel"
            data-testid="confirm-cancel"
            onClick={onCancel}
          >
            {cancelLabel}
          </button>
          <button
            type="button"
            className={destructive ? 'btn btn-danger' : 'btn btn-accent'}
            data-testid="confirm-ok"
            onClick={onConfirm}
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  )
}

export default ConfirmDialog
