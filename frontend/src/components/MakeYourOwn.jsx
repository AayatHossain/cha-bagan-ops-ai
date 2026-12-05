import { useEffect, useState } from 'react'
import { createProblem, fetchProblemOptions } from '../api.js'
import Thinking from './Thinking.jsx'

// The judge types a configuration change; the backend builds the telemetry it would cause, and the flow below runs on it.
// The form only describes what happened: whether it is the cause, and whether a fix may run, is left to the platform.
export default function MakeYourOwn({ baseDatasetId, onCreated }) {
  const [options, setOptions] = useState(null)
  const [form, setForm] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')

  useEffect(() => {
    if (!baseDatasetId) return
    fetchProblemOptions(baseDatasetId)
      .then((found) => {
        setOptions(found)
        setForm(found.starting_values)
      })
      .catch((problem) => setError(problem.message))
  }, [baseDatasetId])

  const set = (name, toValue = (event) => event.target.value) => (event) => setForm({ ...form, [name]: toValue(event) })
  const number = (event) => Number(event.target.value)

  async function submit(event) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      const made = await createProblem({ ...form, base_dataset: baseDatasetId })
      onCreated(made.id)
    } catch (failure) {
      setError(failure.message)
      setBusy(false)
    }
  }

  return (
    <details className="card make-your-own">
      <summary>
        <strong>Make your own problem</strong>
        <span className="muted"> · type a change, and the platform builds its telemetry and works it</span>
      </summary>
      {!form && !error && <p className="muted section">Loading the form…</p>}
      {form && (
        <form className="form" onSubmit={submit}>
          <p className="muted">
            Someone changed the connection limit that {options.caller} uses to call another service. Describe the change.
          </p>
          <div className="form-row">
            <label>
              Service whose limit changed
              <select value={form.upstream} onChange={set('upstream')}>
                {options.upstreams.map((service) => (
                  <option key={service}>{service}</option>
                ))}
              </select>
            </label>
            <label>
              maxConnections before
              <input type="number" min="1" value={form.old_value} onChange={set('old_value', number)} required />
            </label>
            <label>
              maxConnections after
              <input type="number" min="1" value={form.new_value} onChange={set('new_value', number)} required />
            </label>
            <label>
              Requests failing after it (%)
              <input type="number" min="0" max="100" step="0.1" value={form.failing_percent} onChange={set('failing_percent', number)} required />
            </label>
          </div>
          <div className="form-row">
            <label>
              Who made the change
              <input value={form.author} onChange={set('author')} placeholder="name@company.example, or a bot" required />
            </label>
            <label>
              How many minutes ago
              <input type="number" min="0" value={form.minutes_ago} onChange={set('minutes_ago', number)} required />
            </label>
            <label>
              Seed
              <input type="number" value={form.seed} onChange={set('seed', number)} required />
            </label>
          </div>
          <label>
            Commit message <span className="muted">(start it with EMERGENCY- to declare an emergency)</span>
            <input value={form.message} onChange={set('message')} required />
          </label>
          <label className="checkbox">
            <input type="checkbox" checked={form.self_heal} onChange={set('self_heal', (event) => event.target.checked)} />
            A self-healing GitOps controller (Argo CD) owns this setting
          </label>
          <div className="actions">
            <button className="button" disabled={busy}>
              {busy ? 'Building…' : 'Build the telemetry and open it'}
            </button>
          </div>
          {busy && <Thinking>Writing the requests, counters, proxy logs, traces and change history</Thinking>}
        </form>
      )}
      {error && (
        <p className="notice notice-error" role="alert">
          {error}
        </p>
      )}
    </details>
  )
}
