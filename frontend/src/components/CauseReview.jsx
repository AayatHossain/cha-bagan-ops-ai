import { useState } from 'react'
import { postIncident } from '../api.js'
import Thinking from './Thinking.jsx'

const EMPTY_CAUSE = { object_kind: '', object_name: '', field: '', previous_value: '', current_value: '', change_event: '' }
const CAUSE_INPUTS = [
  ['object_kind', 'Object kind'],
  ['object_name', 'Object name'],
  ['field', 'Field'],
  ['previous_value', 'Previous value'],
  ['current_value', 'Current value'],
  ['change_event', 'Change event'],
]

// The operator's answer to the cause: confirm it, correct it, decline it, or ask the platform to try again.
export default function CauseReview({ incident, actor, onChanged }) {
  const [form, setForm] = useState(null) // null, 'correct' or 'decline'
  const [busy, setBusy] = useState(null) // what is being sent: 'retry' reads the evidence again
  const [error, setError] = useState('')
  const inReview = incident.status === 'NEEDS_REVIEW'
  const canAnswer = inReview || incident.status === 'ATTRIBUTED'

  async function send(body) {
    setBusy(body.decision ?? 'answer')
    setError('')
    try {
      await postIncident(incident.id, 'attribution', { actor, ...body })
      setForm(null)
      onChanged()
    } catch (failure) {
      setError(failure.message)
    } finally {
      setBusy(null)
    }
  }

  return (
    <>
      {incident.cause_review && <LastAnswer review={incident.cause_review} />}
      {canAnswer && (
        <div className="section">
          <div className="actions">
            {incident.cause_state === 'proposed' && (
              <button className="button" disabled={Boolean(busy)} onClick={() => send(causeBody(incident.cause, incident.cause.fields[0]))}>
                Confirm cause
              </button>
            )}
            <button className="button button-quiet" disabled={Boolean(busy)} onClick={() => setForm('correct')}>
              {inReview ? 'Name the cause' : 'Correct the cause'}
            </button>
            {incident.cause && !inReview && (
              <button className="button button-quiet" disabled={Boolean(busy)} onClick={() => setForm('decline')}>
                Decline and ask for review
              </button>
            )}
            {inReview && (
              <button className="button button-quiet" disabled={Boolean(busy)} onClick={() => send({ decision: 'retry' })}>
                Ask the platform to try again
              </button>
            )}
          </div>
          {error && (
            <p className="notice notice-error" role="alert">
              {error}
            </p>
          )}
        </div>
      )}
      {busy === 'retry' && <Thinking>The evidence is being read again</Thinking>}
      {form === 'correct' && <CorrectForm incident={incident} busy={Boolean(busy)} onSend={send} onCancel={() => setForm(null)} />}
      {form === 'decline' && <DeclineForm busy={Boolean(busy)} onSend={send} onCancel={() => setForm(null)} />}
    </>
  )
}

function LastAnswer({ review }) {
  const verb = { confirmed: 'Confirmed', corrected: 'Named', declined: 'Declined' }[review.decision] ?? 'Answered'
  return (
    <div className="section">
      <p className="section-label">
        {verb} by {review.actor} ({review.role.replaceAll('_', ' ')})
      </p>
      {review.reason && <p>Reason: {review.reason}</p>}
      {review.ruled_out.length > 0 && (
        <ul className="plain-list">
          {review.ruled_out.map((item) => (
            <li key={item}>Ruled out: {item}</li>
          ))}
        </ul>
      )}
      {review.evidence.length > 0 && <p className="muted">Evidence cited: {review.evidence.join(', ')}</p>}
    </div>
  )
}

function CorrectForm({ incident, busy, onSend, onCancel }) {
  const choices = causeChoices(incident)
  const [cause, setCause] = useState(choices[0]?.body ?? EMPTY_CAUSE)
  const [ruledOut, setRuledOut] = useState('')
  const [evidence, setEvidence] = useState('')
  const [reason, setReason] = useState('')

  function submit(event) {
    event.preventDefault()
    onSend({ ...cause, ruled_out: lines(ruledOut), evidence: words(evidence), reason: reason || null })
  }

  return (
    <form className="form" onSubmit={submit}>
      {choices.length > 0 && (
        <label>
          Start from a change the platform found
          <select onChange={(event) => setCause(choices[event.target.value].body)}>
            {choices.map((choice, index) => (
              <option key={choice.label} value={index}>
                {choice.label}
              </option>
            ))}
          </select>
        </label>
      )}
      <div className="form-row">
        {CAUSE_INPUTS.map(([name, label]) => (
          <label key={name}>
            {label}
            <input value={cause[name]} onChange={(event) => setCause({ ...cause, [name]: event.target.value })} required />
          </label>
        ))}
      </div>
      <label>
        Ruled out (one alternative per line, with its reason)
        <textarea rows={3} value={ruledOut} onChange={(event) => setRuledOut(event.target.value)} />
      </label>
      <label>
        Evidence ids (optional, separated by spaces or commas)
        <input value={evidence} onChange={(event) => setEvidence(event.target.value)} />
      </label>
      <label>
        Why
        <textarea rows={2} value={reason} onChange={(event) => setReason(event.target.value)} />
      </label>
      <div className="actions">
        <button className="button" disabled={Boolean(busy)}>
          Save the cause
        </button>
        <button type="button" className="button button-quiet" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  )
}

function DeclineForm({ busy, onSend, onCancel }) {
  const [reason, setReason] = useState('')
  return (
    <form className="form" onSubmit={(event) => (event.preventDefault(), onSend({ decision: 'decline', reason }))}>
      <label>
        Why is the cause wrong, or what is missing?
        <textarea rows={2} value={reason} onChange={(event) => setReason(event.target.value)} required />
      </label>
      <div className="actions">
        <button className="button" disabled={Boolean(busy)}>
          Decline and ask for review
        </button>
        <button type="button" className="button button-quiet" onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  )
}

// Every field of the current cause and of the lead finding's candidates, to start a correction from.
function causeChoices(incident) {
  const lead = incident.lead !== null ? incident.findings[incident.lead] : null
  const causes = [incident.cause, lead?.cause, ...(lead?.candidates ?? [])].filter(Boolean)
  const choices = causes.flatMap((cause) =>
    cause.fields.map((field) => ({
      label: `${cause.change_event}: ${cause.object} ${field.field} ${field.previous_value} → ${field.current_value}`,
      body: causeBody(cause, field),
    })),
  )
  return choices.filter((choice, index) => choices.findIndex((other) => other.label === choice.label) === index)
}

function causeBody(cause, field) {
  return {
    object_kind: cause.object_kind,
    object_name: cause.object_name,
    field: field.field,
    previous_value: field.previous_value,
    current_value: field.current_value,
    change_event: cause.change_event,
  }
}

const lines = (text) => text.split('\n').map((line) => line.trim()).filter(Boolean)
const words = (text) => text.split(/[\s,]+/).filter(Boolean)
