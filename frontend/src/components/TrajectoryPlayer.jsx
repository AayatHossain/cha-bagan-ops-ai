import { useEffect, useState } from 'react'
import Status from './Status.jsx'

const OUTCOME_KINDS = { ok: 'good', rejected: 'critical', failed: 'review' }

// Replays one agent run step by step: what it saw, what it chose and why, each guardrail's decision, and the result.
export default function TrajectoryPlayer({ run }) {
  const [index, setIndex] = useState(Math.max(0, run.steps.length - 1))
  const [playing, setPlaying] = useState(false)

  useEffect(() => {
    if (!playing) return undefined
    const timer = setInterval(() => setIndex((current) => {
      if (current >= run.steps.length - 1) {
        setPlaying(false)
        return current
      }
      return current + 1
    }), 1000)
    return () => clearInterval(timer)
  }, [playing, run.steps.length])

  if (run.steps.length === 0) return <p className="section muted">{run.id}: no steps yet.</p>
  const step = run.steps[Math.min(index, run.steps.length - 1)]
  return (
    <div className="section">
      <p className="section-label">
        Trajectory of {run.id}: step {step.number} of {run.steps.length}
      </p>
      <div className="actions">
        <button className="button button-quiet" disabled={index === 0} onClick={() => setIndex(index - 1)}>
          Previous
        </button>
        <button className="button button-quiet" disabled={index >= run.steps.length - 1} onClick={() => setIndex(index + 1)}>
          Next
        </button>
        <button className="button button-quiet" onClick={() => { setIndex(0); setPlaying(true) }}>
          Play from the start
        </button>
      </div>
      <div className="run">
        <p className="badges">
          <strong>{step.tool ?? 'no tool'}</strong>
          <Status kind={OUTCOME_KINDS[step.outcome] ?? 'neutral'} badge>
            {step.outcome}
          </Status>
          <span className="muted">
            {step.duration_ms} ms · {step.tokens} tokens · input <code>{step.input_digest}</code>
          </span>
        </p>
        {step.reasoning && <p>Why: {step.reasoning}</p>}
        <p className="muted">
          Arguments: <code>{JSON.stringify(step.arguments)}</code>
        </p>
        <ul className="plain-list">
          {step.guardrails.map((check) => (
            <li key={check.layer + check.reason}>
              Guardrail <strong>{check.layer}</strong>: {check.passed ? 'passed' : `refused (${check.reason})`}
            </li>
          ))}
        </ul>
        <pre className="result">{JSON.stringify(step.result, null, 2).slice(0, 1500)}</pre>
      </div>
    </div>
  )
}
