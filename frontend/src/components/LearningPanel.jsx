import { useEffect, useState } from 'react'
import { percent } from '../format.js'
import Status from './Status.jsx'

async function readJson(path) {
  const response = await fetch(path)
  const body = await response.json().catch(() => null)
  if (!response.ok) throw new Error(body?.message ?? `The backend answered ${response.status}.`)
  return body
}

// R14 on one incident: what an earlier correction changes here, and the post-incident review written from its history.
export default function LearningPanel({ incident }) {
  const [learned, setLearned] = useState(null)
  const [review, setReview] = useState('')
  const [error, setError] = useState('')
  const [copied, setCopied] = useState(false)
  const lastEvent = incident.history.length

  useEffect(() => {
    const id = encodeURIComponent(incident.id)
    Promise.all([readJson(`/api/incidents/${id}/learned`), readJson(`/api/incidents/${id}/review`)])
      .then(([found, written]) => {
        setLearned(found)
        setReview(written.markdown)
      })
      .catch((problem) => setError(problem.message))
  }, [incident.id, lastEvent])

  async function copy() {
    await navigator.clipboard.writeText(review)
    setCopied(true)
  }

  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">Learning</h2>
        <p className="muted">Corrections people made on earlier incidents, and the review written from this incident's history.</p>
      </div>
      {error && <p className="notice notice-error">{error}</p>}
      {learned && (
        <div className="section">
          <p className="badges">
            <strong>Earlier corrections</strong>
            <Status kind={learned.changed ? 'review' : 'neutral'} badge>
              {learned.changed ? learned.outcome.replaceAll('_', ' ') : 'nothing changes here'}
            </Status>
          </p>
          {learned.note && <p>{learned.note}</p>}
        </div>
      )}
      {review && (
        <div className="section">
          <div className="actions">
            <p className="section-label">Post-incident review</p>
            <button type="button" className="button button-quiet" onClick={copy}>
              {copied ? 'Copied' : 'Copy as Markdown'}
            </button>
          </div>
          <pre className="result">{review}</pre>
        </div>
      )}
    </div>
  )
}

// R14 across the platform: how often the attribution is right, against the expectations file.
export function CalibrationTable() {
  const [report, setReport] = useState(null)
  const [error, setError] = useState('')

  useEffect(() => {
    readJson('/api/learning/calibration').then(setReport).catch((problem) => setError(problem.message))
  }, [])

  if (error) return <p className="notice notice-error">{error}</p>
  if (!report) return <p className="muted">Measuring calibration on every stored scenario…</p>
  const rate = (value) => (value === null ? 'not measured' : percent(value, 0))
  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">Calibration</h2>
        <p>
          Attribution precision {rate(report.attribution_precision)} · correct abstention {rate(report.correct_abstention_rate)} ·
          evidence-path validity {rate(report.evidence_path_validity)}
        </p>
        {report.not_measured.length > 0 && <p className="muted">Not measured yet: {report.not_measured.join(', ')}</p>}
      </div>
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Dataset</th>
              <th>Expected</th>
              <th>Answered</th>
              <th>Right</th>
            </tr>
          </thead>
          <tbody>
            {report.scores.map((score) => (
              <tr key={score.dataset_id}>
                <td>{score.dataset_id}</td>
                <td>{score.expected}</td>
                <td>
                  {score.answered}
                  {score.note && <span className="muted"> ({score.note})</span>}
                </td>
                <td>{score.correct ? 'yes' : 'no'}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}
