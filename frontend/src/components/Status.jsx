// A status is always an icon plus a label, never colour alone.

const ICONS = { critical: '▲', good: '✓', neutral: '–', review: '?' }

export default function Status({ kind, badge = false, children }) {
  return (
    // The key changes with the state, so a badge that changes ("held" to "approved") is drawn anew and pops in again.
    <span key={`${kind}:${textOf(children)}`} className={badge ? `status status-badge status-badge-${kind}` : 'status'}>
      <span className={`status-icon status-${kind}`} aria-hidden="true">
        {ICONS[kind]}
      </span>
      {children}
    </span>
  )
}

function textOf(children) {
  return [children].flat().filter((part) => typeof part === 'string' || typeof part === 'number').join('')
}
