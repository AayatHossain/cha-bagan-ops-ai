import { useState } from 'react'
import { editPlan } from '../api.js'

// A person changes the values an action will set. The edit is a correction: kept in the history, checked by the gate again.
export default function PlanEditForm({ incident, action, actor, onChanged }) {
  const [open, setOpen] = useState(false)
  const [values, setValues] = useState(Object.fromEntries(action.edits.map((edit) => [edit.field, edit.new_value])))
  const [reason, setReason] = useState('')
  const [error, setError] = useState('')

  if (!open) {
    return (
      <button type="button" className="link" onClick={() => setOpen(true)}>
        Edit values
      </button>
    )
  }

  async function save(event) {
    event.preventDefault()
    const changes = Object.fromEntries(action.edits.filter((edit) => values[edit.field] !== edit.new_value).map((edit) => [edit.field, values[edit.field]]))
    try {
      await editPlan(incident.id, incident.plan.id, { actor, action_id: action.id, changes, reason })
      setOpen(false)
      onChanged()
    } catch (failure) {
      setError(failure.message)
    }
  }

  return (
    <form className="form" onSubmit={save}>
      {action.edits.map((edit) => (
        <label key={edit.field}>
          {edit.field} (now {edit.current_value})
          <input value={values[edit.field]} onChange={(event) => setValues({ ...values, [edit.field]: event.target.value })} />
        </label>
      ))}
      <label>
        Why
        <input value={reason} onChange={(event) => setReason(event.target.value)} required />
      </label>
      <div className="actions">
        <button className="button button-quiet">Save as a new plan version</button>
        <button type="button" className="link" onClick={() => setOpen(false)}>
          Cancel
        </button>
      </div>
      {error && (
        <p className="notice notice-error" role="alert">
          {error}
        </p>
      )}
    </form>
  )
}
