/*
 * ProviderEditModal.jsx
 *
 * Modal form for adding/editing a single provider profile.
 * Props:
 *   provider  — existing provider object (null for "add new")
 *   onSave    — called with the provider data object
 *   onCancel  — called when modal is dismissed
 */
import React, { useState, useEffect } from 'react';

const MODAL_BACKDROP = {
  position: 'fixed',
  top: 0, left: 0, right: 0, bottom: 0,
  background: 'rgba(0,0,0,0.6)',
  display: 'flex',
  alignItems: 'center',
  justifyContent: 'center',
  zIndex: 1100,
};

const MODAL_STYLE = {
  background: '#313244',
  border: '1px solid #585b70',
  borderRadius: '8px',
  padding: '1.25rem',
  width: '480px',
  maxHeight: '80vh',
  display: 'flex',
  flexDirection: 'column',
  boxShadow: '0 4px 20px rgba(0,0,0,0.4)',
  overflowY: 'auto',
};

const LABEL_STYLE = {
  display: 'block',
  fontSize: '0.8rem',
  color: '#a6adc8',
  marginBottom: '0.25rem',
  fontWeight: 500,
};

const INPUT_STYLE = {
  width: '100%',
  padding: '0.45rem 0.55rem',
  borderRadius: '4px',
  border: '1px solid #585b70',
  background: '#1e1e2e',
  color: '#cdd6f4',
  fontSize: '0.85rem',
  boxSizing: 'border-box',
};

const FIELD_GAP = { marginBottom: '0.75rem' };

// Only protocols that an adapter actually implements are offered. `google` and
// `custom` used to be in this picker while nothing implemented them, so a
// profile saved with one was unusable (`custom` is a *mode*, not a protocol).
// `supportsBaseUrl` mirrors llm_providers.protocol_specs.ProtocolSpec: BOTH
// shipped adapters forward a custom endpoint, so neither needs an "endpoint
// ignored" notice today — the hint is driven by this table, not by a literal.
const PROTOCOLS = [
  { value: 'openai_compatible', label: 'OpenAI Compatible', supportsBaseUrl: true },
  { value: 'anthropic', label: 'Anthropic', supportsBaseUrl: true },
];

const PROTOCOL_VALUES = PROTOCOLS.map((p) => p.value);

const protocolLabel = (value) =>
  (PROTOCOLS.find((p) => p.value === value) || {}).label || value;

function ProviderEditModal({ provider, onSave, onCancel }) {
  const isNew = !provider;
  const [id, setId] = useState('');
  const [label, setLabel] = useState('');
  const [providerType, setProviderType] = useState('openai_compatible');
  const [baseUrl, setBaseUrl] = useState('');
  const [apiKey, setApiKey] = useState('');
  // Credentials are WRITE-ONLY: the backend never returns the stored key (it
  // only reports key_set / key_hint), so nothing here can ever hold one.
  const [hasStoredKey, setHasStoredKey] = useState(false);
  const [savedKeyHint, setSavedKeyHint] = useState('');
  const [defaultModel, setDefaultModel] = useState('');
  const [modelsText, setModelsText] = useState('');
  const [timeout, setTimeout_] = useState(120);
  const [error, setError] = useState('');
  const [showApiKey, setShowApiKey] = useState(false);

  // A stored value the picker does not implement -- typically a legacy ALIAS
  // such as `openai` / `local`, which the protocol layer still resolves -- is
  // kept as the CURRENT value and shown as its own option. Editing an
  // unrelated field (rotating the key, renaming, changing the model) must not
  // be blocked by a protocol decision the operator did not ask for. Only a
  // not-implemented value the operator PICKS afresh is refused below, and the
  // backend stays the authority on what a stored token resolves to.
  const storedProtocol = provider ? (provider.protocol || provider.provider_type || '') : '';
  const keepsStoredProtocol = !!storedProtocol
    && !PROTOCOL_VALUES.includes(storedProtocol)
    && providerType === storedProtocol;

  useEffect(() => {
    if (provider) {
      setId(provider.id || '');
      setLabel(provider.label || '');
      // `protocol` is the backend's resolved protocol; `provider_type` may
      // still be a legacy alias (e.g. `openai`). The stored value is kept
      // AS-IS (never silently rewritten): an implemented protocol shows up as
      // that protocol, anything else shows up as its own "stored" option so
      // an unrelated edit can still be saved.
      setProviderType(provider.protocol || provider.provider_type || '');
      setBaseUrl(provider.base_url || '');
      // Never read a key back out of the profile: the field starts empty and
      // only the operator's typing in THIS session can populate it. The hint
      // is the backend's own last-four-chars marker, shown as text.
      setApiKey('');
      setHasStoredKey(Boolean(provider.key_set));
      setSavedKeyHint(provider.key_hint || '');
      setDefaultModel(provider.default_model || '');
      setModelsText((provider.models || []).join('\n'));
      setTimeout_(provider.timeout ?? 120);
    } else {
      setId('');
      setLabel('');
      setProviderType('openai_compatible');
      setBaseUrl('');
      setApiKey('');
      setHasStoredKey(false);
      setSavedKeyHint('');
      setDefaultModel('');
      setModelsText('');
      setTimeout_(120);
    }
    setError('');
  }, [provider]);

  const handleSubmit = () => {
    // Validate
    if (!id.trim()) {
      setError('Provider ID is required');
      return;
    }
    if (!label.trim()) {
      setError('Label is required');
      return;
    }
    if (!PROTOCOL_VALUES.includes(providerType) && !keepsStoredProtocol) {
      setError(
        providerType
          ? `Protocol "${providerType}" is not implemented — choose one of: ${PROTOCOLS.map((p) => p.label).join(', ')}`
          : 'A protocol is required'
      );
      return;
    }
    if (!baseUrl.trim()) {
      setError('Base URL is required');
      return;
    }
    try {
      const parsed = new URL(baseUrl.trim());
      if (!/^https?:$/.test(parsed.protocol)) throw new Error('scheme');
    } catch {
      setError('Base URL must be an absolute http(s) URL');
      return;
    }
    const timeoutSeconds = parseInt(timeout, 10);
    if (!Number.isFinite(timeoutSeconds) || timeoutSeconds < 1 || timeoutSeconds > 600) {
      setError('Timeout must be a whole number of seconds between 1 and 600');
      return;
    }

    const models = modelsText
      .split('\n')
      .map((m) => m.trim())
      .filter((m) => m.length > 0);

    const payload = {
      id: id.trim(),
      label: label.trim(),
      provider_type: providerType,
      base_url: baseUrl.trim(),
      default_model: defaultModel.trim(),
      models,
      timeout: parseInt(timeout, 10) || 120,
    };
    // Send the key ONLY when the operator typed one in this session. A blank
    // field means "keep the stored key", and the honest way to say that is to
    // leave api_key out of the request entirely.
    if (apiKey.trim() !== '') payload.api_key = apiKey;

    onSave(payload);
  };

  return (
    <div style={MODAL_BACKDROP} onClick={onCancel}>
      <div style={MODAL_STYLE} onClick={(e) => e.stopPropagation()}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '1rem' }}>
          <strong style={{ fontSize: '0.95rem' }}>{isNew ? 'Add Provider' : 'Edit Provider'}</strong>
          <button onClick={onCancel} style={{
            background: 'none', border: 'none', color: '#a6adc8', cursor: 'pointer', fontSize: '1.2rem'
          }}>✕</button>
        </div>

        {error && (
          <div style={{
            background: '#f38ba8', color: '#1e1e2e', padding: '0.4rem 0.6rem',
            borderRadius: '4px', fontSize: '0.8rem', marginBottom: '0.75rem'
          }}>{error}</div>
        )}

        {/* ID (only editable for new providers) */}
        <div style={FIELD_GAP}>
          <label style={LABEL_STYLE}>ID</label>
          <input
            style={{ ...INPUT_STYLE, opacity: isNew ? 1 : 0.6 }}
            value={id}
            onChange={(e) => setId(e.target.value)}
            placeholder="e.g., openai, my-custom-vllm"
            disabled={!isNew}
          />
        </div>

        {/* Label */}
        <div style={FIELD_GAP}>
          <label style={LABEL_STYLE}>Label</label>
          <input
            style={INPUT_STYLE}
            value={label}
            onChange={(e) => setLabel(e.target.value)}
            placeholder="e.g., OpenAI GPT-4, My Local vLLM"
          />
        </div>

        {/* Protocol — only what the adapters implement. */}
        <div style={FIELD_GAP}>
          <label style={LABEL_STYLE}>Protocol</label>
          <select
            style={INPUT_STYLE}
            value={providerType}
            onChange={(e) => setProviderType(e.target.value)}
            aria-label="Protocol"
          >
            {!providerType && (
              <option value="">— select a protocol —</option>
            )}
            {keepsStoredProtocol && (
              <option value={storedProtocol}>{storedProtocol} (stored)</option>
            )}
            {PROTOCOLS.map((p) => (
              <option key={p.value} value={p.value}>{p.label}</option>
            ))}
          </select>
          <div style={{ fontSize: '0.7rem', color: '#6c7086', marginTop: '0.2rem' }}>
            {providerType && (PROTOCOLS.find((p) => p.value === providerType) || {}).supportsBaseUrl === false
              ? `${protocolLabel(providerType)} ignores Base URL — the endpoint is fixed by the protocol.`
              : 'The Base URL below is used for this protocol.'}
          </div>
        </div>

        {/* Base URL */}
        <div style={FIELD_GAP}>
          <label style={LABEL_STYLE}>Base URL</label>
          <input
            style={INPUT_STYLE}
            value={baseUrl}
            onChange={(e) => setBaseUrl(e.target.value)}
            placeholder="https://api.openai.com/v1"
          />
        </div>

        {/* API Key — write-only. A stored key is never rendered and never
            round-tripped: only the operator's typing reaches the request. */}
        <div style={FIELD_GAP}>
          <label style={LABEL_STYLE}>API Key</label>
          {hasStoredKey && (
            <div
              data-testid="provider-key-hint"
              style={{ fontSize: '0.75rem', color: '#a6e3a1', marginBottom: '0.25rem' }}
            >
              {savedKeyHint ? `Saved key: ${savedKeyHint}` : 'Saved key: stored'}
            </div>
          )}
          <div style={{ display: 'flex', gap: '0.25rem' }}>
            <input
              type={showApiKey ? 'text' : 'password'}
              style={{ ...INPUT_STYLE, flex: 1 }}
              value={apiKey}
              onChange={(e) => setApiKey(e.target.value)}
              placeholder={hasStoredKey ? 'Leave blank to keep the saved key' : 'sk-...'}
              aria-label="API Key"
            />
            {/* The reveal toggle only ever applies to text typed in this
                session — there is no stored key to pretend to reveal. */}
            {apiKey !== '' && (<button
              type="button"
              onClick={() => setShowApiKey((s) => !s)}
              title={showApiKey ? 'Hide API key' : 'Show API key'}
              style={{
                background: '#45475a',
                border: '1px solid #585b70',
                borderRadius: '4px',
                color: '#a6adc8',
                cursor: 'pointer',
                fontSize: '0.9rem',
                padding: '0.45rem 0.6rem',
                lineHeight: 1,
              }}
            >
              {showApiKey ? (
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                  <path d="M17.94 17.94A10.07 10.07 0 0 1 12 20c-7 0-11-8-11-8a18.45 18.45 0 0 1 5.06-5.94"/>
                  <path d="M9.9 4.24A9.12 9.12 0 0 1 12 4c7 0 11 8 11 8a18.5 18.5 0 0 1-2.16 3.19"/>
                  <line x1="1" y1="1" x2="23" y2="23"/>
                </svg>
              ) : (
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                  <path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/>
                  <circle cx="12" cy="12" r="3"/>
                </svg>
              )}
            </button>)}
          </div>
        </div>

        {/* Default Model */}
        <div style={FIELD_GAP}>
          <label style={LABEL_STYLE}>Default Model</label>
          <input
            style={INPUT_STYLE}
            value={defaultModel}
            onChange={(e) => setDefaultModel(e.target.value)}
            placeholder="gpt-4o"
          />
        </div>

        {/* Models */}
        <div style={FIELD_GAP}>
          <label style={LABEL_STYLE}>Models <span style={{ color: '#6c7086', fontSize: '0.7rem' }}>(one per line)</span></label>
          <textarea
            rows={4}
            style={{ ...INPUT_STYLE, fontFamily: 'monospace', resize: 'vertical' }}
            value={modelsText}
            onChange={(e) => setModelsText(e.target.value)}
            placeholder="gpt-4o&#10;gpt-4o-mini"
          />
        </div>

        {/* Timeout */}
        <div style={FIELD_GAP}>
          <label style={LABEL_STYLE}>Timeout (seconds)</label>
          <input
            type="number"
            min="1"
            max="600"
            style={INPUT_STYLE}
            value={timeout}
            onChange={(e) => setTimeout_(parseInt(e.target.value, 10) || 120)}
          />
        </div>

        {/* Buttons */}
        <div style={{ display: 'flex', gap: '0.5rem', justifyContent: 'flex-end', marginTop: '0.5rem' }}>
          <button
            onClick={onCancel}
            style={{
              background: '#45475a',
              color: '#cdd6f4',
              border: 'none',
              borderRadius: '4px',
              padding: '0.45rem 1rem',
              cursor: 'pointer',
              fontSize: '0.85rem',
            }}
          >Cancel</button>
          <button
            onClick={handleSubmit}
            style={{
              background: '#89b4fa',
              color: '#1e1e2e',
              border: 'none',
              borderRadius: '4px',
              padding: '0.45rem 1rem',
              cursor: 'pointer',
              fontWeight: 600,
              fontSize: '0.85rem',
            }}
          >{isNew ? 'Add Provider' : 'Save Changes'}</button>
        </div>
      </div>
    </div>
  );
}

export default React.memo(ProviderEditModal);
