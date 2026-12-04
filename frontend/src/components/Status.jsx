// A status is always an icon plus a label, never colour alone.

const ICONS = { critical: '▲', good: '✓', neutral: '–', review: '?' }

export default function Status({ kind, badge = false, children }) {
  return (
    <span className={badge ? `status status-badge status-badge-${kind}` : 'status'}>
      <span className={`status-icon status-${kind}`} aria-hidden="true">
        {ICONS[kind]}
      </span>
      {children}
    </span>
  )
}
