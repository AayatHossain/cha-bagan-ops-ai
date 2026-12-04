import { useCallback, useEffect, useState } from 'react'

// R11: fix through Git. A field-level pull request, run as a Saga: safety chain, PR, a person's approval and CI,
// merge, sync, verify. Every step that changes something has an undo, run newest first if the fix fails.
export default function GitFixPanel({ datasetId, commit, actor }) {
  const [analysis, setAnalysis] = useState(null)
  const [run, setRun] = useState(null)
  const [reason, setReason] = useState('')
  const [at, setAt] = useState('')
  const [error, setError] = useState('')

  const load = useCallback(() => {
    if (!datasetId || !commit) return
    call('GET', `/api/git-fix/analysis?dataset=${encodeURIComponent(datasetId)}&commit=${encodeURIComponent(commit)}`)
      .then(setAnalysis)
      .catch((problem) => setError(problem.message))
  }, [datasetId, commit])

  useEffect(load, [load])

  async function act(path, body) {
    setError('')
    try {
      setRun(await call('POST', path, { dataset: datasetId, actor, ...body }))
    } catch (problem) {
      setError(problem.message)
    }
  }

  if (!analysis) return error ? <p className="notice notice-error">{error}</p> : null
  const { plan } = analysis
  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">Fix through Git</h2>
        <p className="muted">
          Only the fields {plan.cause_commit} set are put back on <code>{plan.target}</code>; later changes stay. The GitOps controller
          applies the merge itself, so it does not fight the fix. Autonomy L1: a named person approves.
        </p>
      </div>
      <div className="section">
        <p className="section-label">The change</p>
        <ul className="plain-list">
          {plan.edits.map((edit) => (
            <li key={edit.field}>
              <code>{edit.field}</code>: {edit.live_value} → {edit.restore_value}
            </li>
          ))}
          {plan.kept.map((kept) => (
            <li key={kept.commit + kept.field}>
              Kept: {kept.commit} sets <code>{kept.field}</code> = {kept.value}
              {kept.emergency ? ` (EMERGENCY${kept.change_record ? `, ${kept.change_record}` : ''})` : ''}
            </li>
          ))}
        </ul>
        {plan.plain_revert_risk && <p className="muted">{plan.plain_revert_risk}</p>}
        {analysis.plain_revert_conflicts.length > 0 && (
          <p className="muted">A plain `git revert` conflicts on: {analysis.plain_revert_conflicts.join(', ')}.</p>
        )}
        <p className="muted">{analysis.sync.why}</p>
        {analysis.direct_fix.map((prediction) => (
          <p key={prediction.controller} className="muted">
            A direct fix instead: {prediction.how}
            {prediction.by ? ` (by ${prediction.by})` : ''}.
          </p>
        ))}
      </div>
      <div className="section actions">
        {!run && (
          <button className="button" onClick={() => act('/api/git-fix/runs', { commit })}>
            Open the pull request
          </button>
        )}
        {run && (
          <>
            <input className="reason-input" placeholder="Reason" value={reason} onChange={(event) => setReason(event.target.value)} />
            <button className="button" onClick={() => act(`/api/git-fix/runs/${run.id}/approve`, { reason })}>
              Approve
            </button>
            <input className="reason-input" placeholder="Pretend it is (ISO time)" value={at} onChange={(event) => setAt(event.target.value)} />
            <button className="button button-quiet" onClick={() => act(`/api/git-fix/runs/${run.id}/resume`, { at: at || null })}>
              Check again
            </button>
            <button className="button button-quiet" disabled={!reason} onClick={() => act(`/api/git-fix/runs/${run.id}/fail`, { reason })}>
              The fix failed: undo it
            </button>
          </>
        )}
      </div>
      {run && (
        <div className="section">
          <p className="section-label">
            Saga {run.id}: {run.status}
          </p>
          <ul className="plain-list">
            {run.steps.map((step) => (
              <li key={step.name}>
                <strong>{step.name.replaceAll('_', ' ')}</strong> ({step.status}){step.detail ? `: ${step.detail}` : ''}
              </li>
            ))}
          </ul>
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

async function call(method, path, body) {
  const response = await fetch(path, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  })
  const answer = await response.json().catch(() => null)
  if (!response.ok) throw new Error(answer?.message ? `${answer.message} ${answer.detail ?? ''}` : `The backend answered ${response.status}.`)
  return answer
}
