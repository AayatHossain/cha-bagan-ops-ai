import { useState } from 'react'
import { postIncident } from '../api.js'
import { useCompact } from '../compact.js'
import ActionRuns from './ActionRuns.jsx'
import PlanEditForm from './PlanEditForm.jsx'
import Status from './Status.jsx'

const OUTCOME_KINDS = { allowed: 'good', approved: 'good', held: 'review', refused: 'critical', rejected: 'critical' }
const CAN_PLAN = ['ATTRIBUTED', 'PLANNING']
const CAN_ESCALATE = ['PLANNING', 'AWAITING_APPROVAL', 'EXECUTING', 'VERIFYING']

// R4: the fix plan from the recovery ladder, every guard's answer, and the human decisions on it.
export default function IncidentPlan({ incident, actor, onChanged }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  async function send(action, body) {
    setBusy(true)
    setError('')
    try {
      await postIncident(incident.id, action, { actor, ...body })
      onChanged()
      return true
    } catch (failure) {
      setError(failure.message)
      return false
    } finally {
      setBusy(false)
    }
  }

  const plan = incident.plan
  const confirmed = ['confirmed', 'corrected'].includes(incident.cause_state)
  const canPlan = CAN_PLAN.includes(incident.status) && confirmed
  const canEscalate = CAN_ESCALATE.includes(incident.status)
  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">Fix plan</h2>
        {plan ? (
          <p className="muted">{plan.reading_taken}</p>
        ) : (
          <p className="muted">
            {confirmed
              ? 'No plan yet. The platform builds one from the recovery ladder and checks each action with the safety gate.'
              : 'A fix is planned only for a cause a human confirmed. Confirm or correct the cause first.'}
          </p>
        )}
      </div>
      {incident.escalation && <Escalation incident={incident} busy={busy} onSend={send} />}
      {plan?.correction && (
        <p className="section">
          Edited by a person from {plan.correction.edited_from}:{' '}
          {plan.correction.changes.map((change) => `${change.field} ${change.planned} → ${change.edited}`).join(', ')}. Reason:{' '}
          {plan.correction.reason}
        </p>
      )}
      {plan?.notes.map((note) => (
        <p key={note} className="section">
          {note}
        </p>
      ))}
      {plan?.actions.map((action) => (
        <PlanAction key={action.id} incident={incident} action={action} actor={actor} busy={busy} onSend={send} onChanged={onChanged} />
      ))}
      {(canPlan || canEscalate) && (
        <div className="section actions">
          {canPlan && (
            <button className="button" disabled={busy} onClick={() => send('plans', {})}>
              {plan ? 'Plan again' : 'Plan the fix'}
            </button>
          )}
          {canEscalate && (
            <ReasonButton
              label="Escalate to a human"
              busy={busy}
              onSend={(reason) => send('approvals', { decision: 'escalate', reason })}
            />
          )}
        </div>
      )}
      {error && (
        <p className="notice notice-error" role="alert">
          {error}
        </p>
      )}
    </div>
  )
}

function PlanAction({ incident, action, actor, busy, onSend, onChanged }) {
  const compact = useCompact()
  const state = incident.action_states[action.id]?.state ?? action.gate.outcome
  const stopping = action.gate.results.filter((result) => result.outcome !== 'pass')
  const pending = state === 'held' && incident.status === 'AWAITING_APPROVAL'
  return (
    <div className="section">
      <p className="section-label">
        {action.level}. {action.step_title} · <code className="record-id">{action.id}</code>
      </p>
      <p className="badges">
        <strong>{action.title}</strong>
        <Status kind={OUTCOME_KINDS[state] ?? 'neutral'} badge>
          {state}
        </Status>
      </p>
      {compact ? (
        <p className="muted">
          {action.idempotency} · {action.reversible ? 'can be undone' : 'cannot be undone'} · blast radius {action.blast_radius}
        </p>
      ) : (
        <p className="muted">
          {action.why} {action.idempotency}; {action.reversible ? 'reversible' : 'not reversible'}: {action.reversibility} Blast
          radius: {action.blast_radius} ({action.blast_radius_detail}).
        </p>
      )}
      {stopping.length > 0 && (
        <ul className="plain-list">
          {stopping.map((result) => (
            <li key={result.guard}>
              <strong>{result.guard}</strong> ({result.outcome}): {result.reason}
              {result.evidence.length > 0 && <span className="muted"> Evidence: {result.evidence.join(', ')}.</span>}
            </li>
          ))}
        </ul>
      )}
      {incident.action_states[action.id]?.by && (
        <p className="muted">
          {state} by {incident.action_states[action.id].by}
          {incident.action_states[action.id].reason ? `: ${incident.action_states[action.id].reason}` : ''}
        </p>
      )}
      {action.edits.length > 0 && ['PLANNING', 'AWAITING_APPROVAL'].includes(incident.status) && (
        <PlanEditForm incident={incident} action={action} actor={actor} onChanged={onChanged} />
      )}
      <ActionRuns incident={incident} action={action} state={state} busy={busy} onSend={onSend} />
      {pending && (
        <div className="actions">
          <button className="button" disabled={busy} onClick={() => approveAndRun(incident, action, onSend)}>
            Approve and run
          </button>
          <ReasonButton label="Reject" busy={busy} onSend={(reason) => onSend('approvals', { decision: 'reject', action_id: action.id, reason })} />
        </div>
      )}
    </div>
  )
}

// One click for a person's two acts: the approval is recorded first, then the run is asked for under a new key.
async function approveAndRun(incident, action, onSend) {
  const approved = await onSend('approvals', { decision: 'approve', action_id: action.id })
  if (approved) await onSend('actions', { plan_id: incident.plan.id, action_id: action.id, idempotency_key: crypto.randomUUID() })
}

function Escalation({ incident, busy, onSend }) {
  const escalation = incident.escalation
  return (
    <div className="section">
      <p className="section-label">Escalated by {escalation.by}</p>
      <p>{escalation.reason}</p>
      {escalation.evidence.length > 0 && <p className="muted">Evidence: {escalation.evidence.join(', ')}</p>}
      {incident.status === 'ESCALATED' && (
        <div className="actions">
          <ReasonButton label="Take ownership and resume planning" busy={busy} onSend={(reason) => onSend('resume', { reason })} />
        </div>
      )}
    </div>
  )
}

// A button that first asks for a reason, then sends it.
function ReasonButton({ label, busy, onSend }) {
  const [open, setOpen] = useState(false)
  const [reason, setReason] = useState('')
  if (!open) {
    return (
      <button className="button button-quiet" disabled={busy} onClick={() => setOpen(true)}>
        {label}
      </button>
    )
  }
  async function submit(event) {
    event.preventDefault()
    if (await onSend(reason)) setOpen(false)
  }
  return (
    <form className="actions" onSubmit={submit}>
      <input className="reason-input" placeholder="Why?" value={reason} onChange={(event) => setReason(event.target.value)} required />
      <button className="button button-quiet" disabled={busy}>
        {label}
      </button>
      <button type="button" className="link" onClick={() => setOpen(false)}>
        Cancel
      </button>
    </form>
  )
}
