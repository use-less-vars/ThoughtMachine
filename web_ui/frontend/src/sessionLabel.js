// The one rule for naming a session that has no name: its real id, 8 chars.
// Never an invented word ('Untitled', 'Session').
export function shortSessionId(id) {
  return id ? String(id).slice(0, 8) : ''
}
