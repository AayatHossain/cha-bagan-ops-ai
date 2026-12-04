import { useState } from 'react'
import { postIncident } from '../api.js'

const LEVELS = ['L0', 'L1', 'L2', 'L3']
const MEANING = { L0: 'observe', L1: 'suggest', L2: 'act after approval', L3: 'act within guardrails' }

// The autonomy level of each ladder step on this incident. Only a person changes it, with a reason.
export default function AutonomyLevels({ incident, actor, onChanged }) {
  const [step, setStep] = useState(Object.keys(incident.autonomy)[0])
  const [level, setLevel] = useState('L2')
  const [reason, setReason] = useState('')
  const [error, setError] = useState('')

  async function save(event) {
    event.preventDefault()
    setError('')
    try {
      await postIncident(incident.id, 'autonomy', { actor, step, level, reason })
      setReason('')
      onChanged()
    } catch (failure) {
      setError(failure.message)
    }
  }

  return (
    <form className="form" onSubmit={save}>
      <p className="section-label">Autonomy levels on this incident</p>
      <p className="muted">
        {Object.entries(incident.autonomy)
          .map(([name, value]) => `${name.replaceAll('_', ' ')} ${value} (${MEANING[value]})`)
          .join(' · ')}
      </p>
      <div className="form-row">
        <label>
          Step
          <select value={step} onChange={(event) => setStep(event.target.value)}>
            {Object.keys(incident.autonomy).map((name) => (
              <option key={name}>{name}</option>
            ))}
          </select>
        </label>
        <label>
          Level
          <select value={level} onChange={(event) => setLevel(event.target.value)}>
            {LEVELS.map((name) => (
              <option key={name}>{name}</option>
            ))}
          </select>
        </label>
        <label>
          Why
          <input value={reason} onChange={(event) => setReason(event.target.value)} required />
        </label>
      </div>
      <div className="actions">
        <button className="button button-quiet">Change the level</button>
      </div>
      {error && (
        <p className="notice notice-error" role="alert">
          {error}
        </p>
      )}
    </form>
  )
}
