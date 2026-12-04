const RUNNABLE_STATES = ['allowed', 'approved']
const RUNNABLE_STATUSES = ['PLANNING', 'AWAITING_APPROVAL']

// Run one allowed or approved action through the outbox, and show its audit record (R5).
export default function ActionRuns({ incident, action, state, busy, onSend }) {
  const runs = incident.executions.filter((run) => run.action_id === action.id)
  const replays = incident.replays.filter((replay) => runs.some((run) => run.idempotency_key === replay.idempotency_key))
  const canRun = RUNNABLE_STATES.includes(state) && RUNNABLE_STATUSES.includes(incident.status)
  const queued = incident.status === 'EXECUTING' && runs.length === 0 && incident.history.some((event) => event.entity_id === action.id && event.status_after === 'EXECUTING')

  const run = (key) => onSend('actions', { plan_id: incident.plan.id, action_id: action.id, idempotency_key: key })
  return (
    <>
      {canRun && (
        <div className="actions">
          <button className="button" disabled={busy} onClick={() => run(crypto.randomUUID())}>
            Run this action
          </button>
        </div>
      )}
      {queued && <p className="muted">Queued: the worker applies it within a few seconds.</p>}
      {runs.map((record) => (
        <div key={record.idempotency_key} className="run">
          <p>
            <strong>Ran: {record.outcome.replaceAll('_', ' ')}</strong>, asked by {record.requested_by}
            {record.approved_by ? `, approved by ${record.approved_by}` : ''}. {record.detail}
          </p>
          {Object.keys(record.before).length > 0 && (
            <ul className="plain-list">
              {Object.entries(record.before).map(([field, before]) => (
                <li key={field}>
                  <code>{field}</code>: {before} → {record.after[field]}
                </li>
              ))}
            </ul>
          )}
          <p className="muted">
            Key <code>{record.idempotency_key}</code> · evidence {record.evidence.join(', ')}
            {replays.length > 0 && ` · sent again ${replays.length} time(s); nothing was applied twice`}
          </p>
          <button className="button button-quiet" disabled={busy} onClick={() => run(record.idempotency_key)}>
            Send the same request again
          </button>
        </div>
      ))}
    </>
  )
}
