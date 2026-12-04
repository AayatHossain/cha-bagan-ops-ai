import { CalibrationTable } from './LearningPanel.jsx'
import { useCallback, useEffect, useState } from 'react'
import { fetchIncidents, replayDataset } from '../api.js'
import { localTime } from '../format.js'
import { SEVERITIES, STATUSES, severityKind, statusKind, statusLabel } from '../incidents.js'
import IncidentPage from './IncidentPage.jsx'
import Status from './Status.jsx'

const REFRESH_MS = 5000

// The incident list: replay the chosen scenario, filter, and open an incident.
export default function IncidentsView({ datasetId, actor, incidentId, onOpen, utcOffset }) {
  if (incidentId) {
    return <IncidentPage incidentId={incidentId} actor={actor} onBack={() => onOpen(null)} utcOffset={utcOffset} />
  }
  return <IncidentList datasetId={datasetId} actor={actor} onOpen={onOpen} utcOffset={utcOffset} />
}

function IncidentList({ datasetId, actor, onOpen, utcOffset }) {
  const [filters, setFilters] = useState({ status: '', severity: '', service: '' })
  const [incidents, setIncidents] = useState(null)
  const [decisions, setDecisions] = useState(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  const load = useCallback(
    () =>
      fetchIncidents(filters)
        .then((list) => {
          setIncidents(list)
          setError('')
        })
        .catch((problem) => setError(problem.message)),
    [filters],
  )

  useEffect(() => {
    load()
    const timer = setInterval(load, REFRESH_MS)
    return () => clearInterval(timer)
  }, [load])

  const replay = () => {
    setBusy(true)
    replayDataset(datasetId, actor)
      .then((result) => {
        setDecisions(result)
        setError('')
        return load()
      })
      .catch((problem) => setError(problem.message))
      .finally(() => setBusy(false))
  }

  const services = [...new Set((incidents ?? []).map((incident) => incident.service))]

  return (
    <section className="service">
      <div className="hero">
        <div className="hero-text">
          <p className="eyebrow">Replay, detect, decide</p>
          <h1 className="display incident-title">Incidents</h1>
          <p className="lead">
            Replaying a scenario feeds its stored telemetry through Observe and Attribute. The platform decides by itself
            whether it is an incident, and every step it takes is written to the incident's history.
          </p>
          <p className="actions">
            <button type="button" className="button" onClick={replay} disabled={busy || !datasetId}>
              {busy ? 'Replaying…' : `Replay ${datasetId}`}
            </button>
            <span className="muted">recorded as {actor}</span>
          </p>
        </div>
      </div>

      {error && (
        <p className="notice notice-error" role="alert">
          {error}
        </p>
      )}
      {decisions && <ReplayResult decisions={decisions} onOpen={onOpen} />}

      <div className="card">
        <div className="card-head">
          <h2 className="display card-title">All incidents</h2>
          <div className="filters">
            <Filter label="Status" value={filters.status} options={STATUSES} onChange={(status) => setFilters({ ...filters, status })} />
            <Filter
              label="Severity"
              value={filters.severity}
              options={SEVERITIES}
              onChange={(severity) => setFilters({ ...filters, severity })}
            />
            <Filter
              label="Service"
              value={filters.service}
              options={filters.service ? [...new Set([...services, filters.service])] : services}
              onChange={(service) => setFilters({ ...filters, service })}
            />
          </div>
        </div>
        {incidents && incidents.length === 0 && <p className="card-foot muted">No incident matches. Replay a scenario above.</p>}
        {incidents && incidents.length > 0 && (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Incident</th>
                  <th>What failed</th>
                  <th>Status</th>
                  <th>Severity</th>
                  <th>Telemetry</th>
                  <th>Opened</th>
                </tr>
              </thead>
              <tbody>
                {incidents.map((incident) => (
                  <tr key={incident.id}>
                    <td>
                      <button type="button" className="link" onClick={() => onOpen(incident.id)}>
                        {incident.id}
                      </button>
                    </td>
                    <td>{incident.title}</td>
                    <td>
                      <Status kind={statusKind(incident.status)} badge>
                        {statusLabel(incident.status)}
                      </Status>
                    </td>
                    <td>
                      <Status kind={severityKind(incident.severity)}>{incident.severity ?? 'Not set'}</Status>
                    </td>
                    <td>
                      <code>{incident.dataset_id}</code>
                    </td>
                    <td className="muted">{localTime(incident.opened_at, utcOffset)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
      <CalibrationTable />
    </section>
  )
}

function ReplayResult({ decisions, onOpen }) {
  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">What the replay decided</h2>
      </div>
      <ul className="plain-list card-foot">
        {decisions.map((decision) => (
          <li key={decision.service}>
            <strong>{decision.service}:</strong>{' '}
            {!decision.opened && <>no incident. {decision.reason}</>}
            {decision.opened && (
              <>
                {decision.already_open ? 'already covered by ' : `opened (${decision.notify}) `}
                <button type="button" className="link" onClick={() => onOpen(decision.incident_id)}>
                  {decision.incident_id}
                </button>
                {decision.recurrence_of && <> as a recurrence of {decision.recurrence_of}</>}. {decision.reason}
              </>
            )}
          </li>
        ))}
      </ul>
    </div>
  )
}

function Filter({ label, value, options, onChange }) {
  return (
    <label className="picker filter">
      <span>{label}</span>
      <select value={value} onChange={(event) => onChange(event.target.value)}>
        <option value="">Any</option>
        {options.map((option) => (
          <option key={option} value={option}>
            {option}
          </option>
        ))}
      </select>
    </label>
  )
}
