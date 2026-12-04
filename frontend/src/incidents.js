// Words and badge kinds for incident statuses, shared by the incident components.

export const STATUSES = [
  'DETECTED',
  'ATTRIBUTING',
  'ATTRIBUTED',
  'NEEDS_REVIEW',
  'PLANNING',
  'AWAITING_APPROVAL',
  'EXECUTING',
  'VERIFYING',
  'RESOLVED',
  'ESCALATED',
]

export const SEVERITIES = ['SEV-1', 'SEV-2', 'SEV-3', 'UNATTRIBUTED']

const STATUS_KINDS = {
  NEEDS_REVIEW: 'review',
  AWAITING_APPROVAL: 'review',
  ESCALATED: 'critical',
  RESOLVED: 'good',
}

export const statusKind = (status) => STATUS_KINDS[status] ?? 'neutral'

export const statusLabel = (status) => status.replace('_', ' ').toLowerCase().replace(/^./, (first) => first.toUpperCase())

export const severityKind = (severity) => (severity === 'SEV-1' ? 'critical' : severity ? 'review' : 'neutral')

// Where the cause stands: a proposal stays a proposal until a human confirms it.
export const CAUSE_STATES = {
  none: 'No cause named',
  proposed: 'Proposed by the platform, not yet confirmed',
  confirmed: 'Confirmed by a human',
  corrected: 'Named by a human',
  declined: 'Declined by a human, sent to review',
}
