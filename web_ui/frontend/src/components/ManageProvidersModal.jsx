/*
 * ManageProvidersModal.jsx
 *
 * Modal that lists all provider profiles.
 *
 * Two modes, one component:
 *   - full management (default, used by the Global dialog): Add / Edit / Delete
 *     via save_provider / delete_provider commands.
 *   - readOnly (used by a session's ConfigPanel): NO create/edit/delete. Rows
 *     are selectable for THIS session (onSelectProvider) and every non-active
 *     row offers "Set as default" (onSetDefault), which changes the store-wide
 *     default agent provider.
 *
 * Props:
 *   providers        — array of provider objects (from backend)
 *   sendCommand      — WS sendCommand function (only used in full mode)
 *   onClose          — called when modal is dismissed
 *   onProviderSaved  — called after a save/delete was dispatched (full mode)
 *   readOnly         — when true, disables all mutating provider actions
 *   activeProviderId — id of the provider this session currently uses
 *   defaultProviderId— id of the store-wide default provider, when known
 *   onSelectProvider — (provider) => void, read-only row selection
 *   onSetDefault     — async (providerId) => boolean; falsy = action failed
 */
import React, { useState, useCallback } from 'react';
import ProviderEditModal from './ProviderEditModal';

const MODAL_BACKDROP = {
  position: 'fixed',
  top: 0, left: 0, right: 0, bottom: 0,
  background: 'rgba(0,0,0,0.6)',
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'center',
  zIndex: 1050,
};

const MODAL_STYLE = {
  background: '#313244',
  border: '1px solid #585b70',
  borderRadius: '8px',
  padding: '1.25rem',
  width: '600px',
  maxHeight: '75vh',
  display: 'flex',
  flexDirection: 'column',
  boxShadow: '0 4px 20px rgba(0,0,0,0.4)',
};

const TABLE_HEADER_STYLE = {
  textAlign: 'left',
  padding: '0.5rem 0.6rem',
  fontSize: '0.8rem',
  color: '#a6adc8',
  borderBottom: '1px solid #585b70',
  fontWeight: 600,
  whiteSpace: 'nowrap',
};

const TABLE_CELL_STYLE = {
  padding: '0.45rem 0.6rem',
  fontSize: '0.82rem',
  color: '#cdd6f4',
  borderBottom: '1px solid #45475a',
  verticalAlign: 'middle',
};

const BADGE_STYLE = {
  marginLeft: '0.4rem',
  padding: '0.1rem 0.4rem',
  borderRadius: '3px',
  fontSize: '0.7rem',
  fontWeight: 600,
  whiteSpace: 'nowrap',
};

function ManageProvidersModal({
  providers,
  sendCommand,
  onClose,
  onProviderSaved,
  readOnly = false,
  activeProviderId = '',
  defaultProviderId = '',
  onSelectProvider,
  onSetDefault,
  invalidProfiles = [],
}) {
  const [editProvider, setEditProvider] = useState(null);  // null = list view, object = editing
  const [confirmDeleteId, setConfirmDeleteId] = useState(null);
  const [actionError, setActionError] = useState('');
  const [pendingDefaultId, setPendingDefaultId] = useState(null);

  const list = Array.isArray(providers) ? providers : [];

  const handleAdd = useCallback(() => {
    setEditProvider({});  // empty object triggers "new" mode
  }, []);

  const handleEdit = useCallback((provider) => {
    setEditProvider(provider);
  }, []);

  const handleSave = useCallback((providerData) => {
    sendCommand('save_provider', { provider: providerData });
    setEditProvider(null);
    onProviderSaved?.();
  }, [sendCommand, onProviderSaved]);

  const handleCancelEdit = useCallback(() => {
    setEditProvider(null);
  }, []);

  const handleDeleteClick = useCallback((providerId) => {
    setConfirmDeleteId(providerId);
  }, []);

  const handleConfirmDelete = useCallback(() => {
    if (confirmDeleteId) {
      sendCommand('delete_provider', { provider_id: confirmDeleteId });
      setConfirmDeleteId(null);
      onProviderSaved?.();
    }
  }, [confirmDeleteId, sendCommand, onProviderSaved]);

  const handleCancelDelete = useCallback(() => {
    setConfirmDeleteId(null);
  }, []);

  // ── Read-only mode: row selection for the current session ──
  const handleSelect = useCallback((provider) => {
    if (!readOnly) return;
    setActionError('');
    onSelectProvider?.(provider);
  }, [readOnly, onSelectProvider]);

  // ── Set store-wide default ──
  const handleSetDefault = useCallback(async (provider) => {
    if (!onSetDefault || !provider) return;
    setActionError('');
    setPendingDefaultId(provider.id);
    try {
      const ok = await onSetDefault(provider.id);
      if (!ok) {
        setActionError(`Could not set ${provider.label || provider.id} as the default provider.`);
      }
    } catch (err) {
      setActionError(`Could not set ${provider.label || provider.id} as the default provider: ${err?.message || err}`);
    } finally {
      setPendingDefaultId(null);
    }
  }, [onSetDefault]);

  // ── If editing, show the edit modal instead ──
  if (!readOnly && editProvider !== null) {
    return (
      <ProviderEditModal
        provider={editProvider.id ? editProvider : null}
        onSave={handleSave}
        onCancel={handleCancelEdit}
      />
    );
  }

  // ── Confirm delete overlay ──
  if (!readOnly && confirmDeleteId) {
    const p = list.find((pr) => pr.id === confirmDeleteId);
    return (
      <div style={MODAL_BACKDROP} onClick={handleCancelDelete}>
        <div style={{ ...MODAL_STYLE, width: '400px' }} onClick={(e) => e.stopPropagation()}>
          <div style={{ marginBottom: '1rem', fontSize: '0.95rem', fontWeight: 600 }}>
            Delete Provider
          </div>
          <p style={{ fontSize: '0.85rem', color: '#cdd6f4', marginBottom: '0.5rem' }}>
            Are you sure you want to delete <strong>{p?.label || confirmDeleteId}</strong>?
          </p>
          <p style={{ fontSize: '0.8rem', color: '#f9e2af', marginBottom: '1rem' }}>
            This action cannot be undone.
          </p>
          <div style={{ display: 'flex', gap: '0.5rem', justifyContent: 'flex-end' }}>
            <button
              onClick={handleCancelDelete}
              style={{
                background: '#45475a', color: '#cdd6f4', border: 'none',
                borderRadius: '4px', padding: '0.45rem 1rem', cursor: 'pointer', fontSize: '0.85rem',
              }}
            >Cancel</button>
            <button
              onClick={handleConfirmDelete}
              style={{
                background: '#f38ba8', color: '#1e1e2e', border: 'none',
                borderRadius: '4px', padding: '0.45rem 1rem', cursor: 'pointer', fontWeight: 600, fontSize: '0.85rem',
              }}
            >Delete</button>
          </div>
        </div>
      </div>
    );
  }

  // ── Provider list view ──
  return (
    <div style={MODAL_BACKDROP} onClick={onClose}>
      <div style={MODAL_STYLE} onClick={(e) => e.stopPropagation()}>
        {/* Header */}
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '0.75rem' }}>
          <strong style={{ fontSize: '0.95rem' }}>{readOnly ? 'Select Provider' : 'Manage Providers'}</strong>
          <button onClick={onClose} style={{
            background: 'none', border: 'none', color: '#a6adc8', cursor: 'pointer', fontSize: '1.2rem'
          }}>✕</button>
        </div>

        {readOnly && (
          <div style={{ margin: '0 0 0.6rem' }}>
            <p style={{ fontSize: '0.78rem', color: '#a6adc8', margin: 0 }}>
              Pick the provider this session uses. Adding, editing and deleting
              providers is not done here.
            </p>
            <a
              href="#/workspaces"
              data-testid="manage-providers-goto-workspaces"
              style={{ fontSize: '0.78rem', color: '#89b4fa' }}
            >Go to the Workspaces page to add or edit providers</a>
          </div>
        )}

        {/* Quarantined profiles: entries the backend could NOT load, so they
            are absent from the table below. Surfaced here rather than hidden,
            because a silently incomplete provider store looks like a normal
            one. */}
        {invalidProfiles.length > 0 && (
          <div
            role="status"
            data-testid="invalid-profiles-warning"
            style={{
              background: 'rgba(249,226,175,0.12)',
              border: '1px solid rgba(249,226,175,0.5)',
              color: '#f9e2af',
              borderRadius: '4px',
              padding: '0.45rem 0.6rem',
              fontSize: '0.78rem',
              marginBottom: '0.6rem',
            }}
          >
            <strong style={{ display: 'block', marginBottom: '0.2rem' }}>
              {invalidProfiles.length} provider{invalidProfiles.length === 1 ? '' : 's'} could not be loaded
            </strong>
            <ul style={{ margin: 0, paddingLeft: '1rem' }}>
              {invalidProfiles.map((entry) => (
                <li key={entry.id} data-testid={`invalid-profile-${entry.id}`}>
                  <span style={{ fontFamily: 'monospace' }}>{entry.id}</span>
                  {' — '}
                  {entry.reason || 'invalid entry'}
                </li>
              ))}
            </ul>
            <div style={{ marginTop: '0.2rem', color: '#a6adc8' }}>
              They are skipped until fixed; saving the store drops them.
            </div>
          </div>
        )}

        {/* Action error (never swallowed) */}
        {actionError && (
          <div
            role="alert"
            style={{
              background: 'rgba(243,139,168,0.12)',
              border: '1px solid rgba(243,139,168,0.5)',
              color: '#f38ba8',
              borderRadius: '4px',
              padding: '0.4rem 0.6rem',
              fontSize: '0.78rem',
              marginBottom: '0.6rem',
            }}
          >{actionError}</div>
        )}

        {/* Table */}
        <div style={{ flex: 1, overflowY: 'auto', marginBottom: '0.75rem' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse' }}>
            <thead>
              <tr>
                <th style={TABLE_HEADER_STYLE}>Label</th>
                <th style={TABLE_HEADER_STYLE}>ID</th>
                <th style={TABLE_HEADER_STYLE}>Type</th>
                <th style={TABLE_HEADER_STYLE}>Base URL</th>
                <th style={TABLE_HEADER_STYLE}>Default Model</th>
                <th style={{ ...TABLE_HEADER_STYLE, width: '100px', textAlign: 'center' }}>
                  {readOnly ? 'Select' : 'Actions'}
                </th>
              </tr>
            </thead>
            <tbody>
              {list.length === 0 ? (
                <tr>
                  <td colSpan={6} style={{ ...TABLE_CELL_STYLE, textAlign: 'center', color: '#6c7086', fontStyle: 'italic' }}>
                    {readOnly
                      ? 'No providers configured yet.'
                      : 'No providers configured yet. Click "Add Provider" to get started.'}
                  </td>
                </tr>
              ) : (
                list.map((p) => {
                  const isActive = !!activeProviderId && p.id === activeProviderId;
                  const isDefault = !!defaultProviderId && p.id === defaultProviderId;
                  return (
                    <tr
                      key={p.id}
                      data-testid={`provider-row-${p.id}`}
                      onClick={readOnly ? () => handleSelect(p) : undefined}
                      style={readOnly ? {
                        cursor: 'pointer',
                        background: isActive ? 'rgba(137,180,250,0.12)' : 'transparent',
                      } : undefined}
                    >
                      <td style={TABLE_CELL_STYLE}>
                        {p.label}
                        {isActive && (
                          <span
                            data-testid="provider-active-badge"
                            style={{ ...BADGE_STYLE, background: '#89b4fa', color: '#1e1e2e' }}
                          >Active</span>
                        )}
                        {isDefault && !isActive && (
                          <span
                            data-testid="provider-default-badge"
                            style={{ ...BADGE_STYLE, background: '#a6e3a1', color: '#1e1e2e' }}
                          >Default</span>
                        )}
                      </td>
                      <td style={{ ...TABLE_CELL_STYLE, fontFamily: 'monospace', fontSize: '0.78rem' }}>{p.id}</td>
                      {/* The protocol is what actually talks to the endpoint;
                          provider_type is only the legacy fallback. */}
                      <td style={TABLE_CELL_STYLE}>{p.protocol || p.provider_type}</td>
                      <td style={{ ...TABLE_CELL_STYLE, maxWidth: '180px', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
                        {p.base_url}
                      </td>
                      <td style={TABLE_CELL_STYLE}>{p.default_model || '—'}</td>
                      <td style={{ ...TABLE_CELL_STYLE, textAlign: 'center' }}>
                        <div style={{ display: 'flex', gap: '0.3rem', justifyContent: 'center' }}>
                          {!readOnly && (
                            <>
                              <button
                                onClick={() => handleEdit(p)}
                                style={{
                                  background: '#89b4fa', color: '#1e1e2e', border: 'none',
                                  borderRadius: '3px', padding: '0.25rem 0.5rem', cursor: 'pointer',
                                  fontSize: '0.75rem', fontWeight: 600,
                                }}
                                title="Edit provider"
                              >Edit</button>
                              <button
                                onClick={() => handleDeleteClick(p.id)}
                                style={{
                                  background: '#45475a', color: '#f38ba8', border: '1px solid #f38ba8',
                                  borderRadius: '3px', padding: '0.25rem 0.5rem', cursor: 'pointer',
                                  fontSize: '0.75rem',
                                }}
                                title="Delete provider"
                              >Delete</button>
                            </>
                          )}
                          {onSetDefault && !isActive && !isDefault && (
                            <button
                              onClick={(e) => { e.stopPropagation(); handleSetDefault(p); }}
                              disabled={pendingDefaultId === p.id}
                              data-testid={`set-default-${p.id}`}
                              style={{
                                background: '#45475a', color: '#a6e3a1', border: '1px solid #a6e3a1',
                                borderRadius: '3px', padding: '0.25rem 0.5rem',
                                cursor: pendingDefaultId === p.id ? 'default' : 'pointer',
                                fontSize: '0.75rem', whiteSpace: 'nowrap',
                                opacity: pendingDefaultId === p.id ? 0.6 : 1,
                              }}
                              title="Make this the default provider for new sessions"
                            >Set as default</button>
                          )}
                          {readOnly && isActive && (
                            <span style={{ fontSize: '0.72rem', color: '#a6adc8' }}>in use</span>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })
              )}
            </tbody>
          </table>
        </div>

        {/* Footer */}
        <div style={{ display: 'flex', gap: '0.5rem', justifyContent: 'flex-end' }}>
          <button
            onClick={onClose}
            style={{
              background: '#45475a', color: '#cdd6f4', border: 'none',
              borderRadius: '4px', padding: '0.45rem 1rem', cursor: 'pointer', fontSize: '0.85rem',
            }}
          >Close</button>
          {!readOnly && (
            <button
              onClick={handleAdd}
              style={{
                background: '#a6e3a1', color: '#1e1e2e', border: 'none',
                borderRadius: '4px', padding: '0.45rem 1rem', cursor: 'pointer', fontWeight: 600, fontSize: '0.85rem',
              }}
            >+ Add Provider</button>
          )}
        </div>
      </div>
    </div>
  );
}

export default React.memo(ManageProvidersModal);
