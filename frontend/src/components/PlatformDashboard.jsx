import { useEffect, useState } from 'react'
import { fetchPlatformDashboard } from '../platformApi.js'
import { burnRate, count, percent } from '../format.js'
import Status from './Status.jsx'

const REFRESH_MS = 5000
const ALERT_KINDS = { firing: 'critical', pending: 'review', inactive: 'good' }
// The Watchdog fires on purpose: firing means the alert path works.
const WATCHDOG = 'PlatformWatchdog'

// The live dashboard (14B) and the platform watching itself (R13).
export default function PlatformDashboard() {
  const [board, setBoard] = useState(null)
  const [error, setError] = useState('')

  useEffect(() => {
    let cancelled = false
    const load = () =>
      fetchPlatformDashboard()
        .then((next) => {
          if (cancelled) return
          setBoard(next)
          setError('')
        })
        .catch((problem) => !cancelled && setError(problem.message))
    load()
    const timer = setInterval(load, REFRESH_MS)
    return () => {
      cancelled = true
      clearInterval(timer)
    }
  }, [])

  if (error) return <p className="notice notice-error" role="alert">{error}</p>
  if (!board) return <p className="notice">Loading the platform's own readings…</p>
  return (
    <>
      <DegradedBanner degraded={board.degraded} />
      <AlertsCard alerts={board.alerts} />
      <ServicesCard services={board.services} />
      <PlatformCard board={board} />
      <RevertsCard reverts={board.reverts} />
      <p className="footnote">
        {board.platform.name} · instance {board.platform.instance} · refreshed every {REFRESH_MS / 1000} seconds. Thresholds are set in{' '}
        <code>config/telemetry.yaml</code> and <code>config/slo.yaml</code>; the alert rules are in <code>stack/rules/platform.yml</code>.
      </p>
    </>
  )
}

function DegradedBanner({ degraded }) {
  if (degraded.length === 0) {
    return (
      <p className="notice">
        <Status kind="good">Not degraded: every backend, the telemetry export and the alert path answer.</Status>
      </p>
    )
  }
  return (
    <div className="notice notice-error" role="alert">
      <Status kind="critical">
        <strong>Degraded mode</strong>: {degraded.length} part{degraded.length > 1 ? 's are' : ' is'} down. The platform keeps working.
      </Status>
      <ul className="plain-list">
        {degraded.map((item) => (
          <li key={item.component}>
            <strong>{item.component}</strong>: {item.why}. {item.effect}.
          </li>
        ))}
      </ul>
    </div>
  )
}

function AlertsCard({ alerts }) {
  const rules = alerts.rules.filter((rule) => rule.name !== WATCHDOG)
  const watchdog = alerts.rules.find((rule) => rule.name === WATCHDOG)
  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">Alerts</h2>
        <p className="muted">
          As Prometheus evaluates them now. {alerts.reachable ? '' : `Unknown: ${alerts.detail}.`}{' '}
          {watchdog && (
            <Status kind={watchdog.state === 'firing' ? 'good' : 'critical'}>
              Watchdog {watchdog.state === 'firing' ? 'firing: the alert path works' : 'not firing: the alert path is broken'}
            </Status>
          )}
        </p>
      </div>
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Alert</th>
              <th>State</th>
              <th>Condition</th>
              <th>Window</th>
              <th>Clears when</th>
            </tr>
          </thead>
          <tbody>
            {rules.map((rule) => (
              <tr key={rule.name}>
                <td>
                  <strong>{rule.name}</strong>
                  {rule.active.map((alert) => (
                    <div key={JSON.stringify(alert.labels)} className="muted">
                      {alert.summary} (since {alert.active_at?.slice(11, 19)} UTC)
                    </div>
                  ))}
                </td>
                <td>
                  <Status kind={ALERT_KINDS[rule.state] ?? 'neutral'} badge>
                    {rule.state === 'inactive' ? 'ok' : rule.state}
                  </Status>
                </td>
                <td className="muted">{rule.condition}</td>
                <td className="muted">{rule.window}</td>
                <td className="muted">{rule.recovery}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function ServicesCard({ services }) {
  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">Services watched</h2>
        <p className="muted">
          Each service's latest measurement: the window after its latest verified fix, otherwise the replayed telemetry that opened its
          incident. The figures come from the same evaluators as the Observe stage.
        </p>
      </div>
      {services.length === 0 ? (
        <p className="card-foot muted">Nothing is watched yet. Replay a dataset on the Incidents page to start.</p>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Service</th>
                <th>Measured on</th>
                <th className="number">Requests/s</th>
                <th className="number">Error rate</th>
                <th>Burn rate by window</th>
                <th className="number">Budget left</th>
                <th>Excluded, by rule</th>
              </tr>
            </thead>
            <tbody>
              {services.map((service) => (
                <tr key={service.service + (service.sli ?? '')}>
                  <td>
                    <strong>{service.service}</strong>
                    {service.sli && <div className="muted">{service.sli}</div>}
                    <div>
                      <Status kind={service.page_firing ? 'critical' : 'good'}>{service.page_firing ? 'pages' : 'under the page threshold'}</Status>
                    </div>
                  </td>
                  <td>
                    <code>{service.dataset_id}</code>
                    <div className="muted">
                      {service.measured} · {service.incident_id} {service.incident_status}
                    </div>
                  </td>
                  <td className="number">{service.request_rate.toFixed(1)}</td>
                  <td className="number">{percent(service.error_rate)}</td>
                  <td>
                    <ul className="metric-list">
                      {service.tiers.map((tier) => (
                        <li key={tier.tier}>
                          <Status kind={tier.fires ? 'critical' : 'neutral'}>
                            tier {tier.tier} ({tier.action}, ≥ {tier.factor}×): {tier.long_window} {burnRate(tier.long_burn)} · {tier.short_window}{' '}
                            {burnRate(tier.short_burn)}
                          </Status>
                        </li>
                      ))}
                    </ul>
                  </td>
                  <td className="number">{percent(service.budget_remaining)}</td>
                  <td>
                    {service.kind === 'counters' ? (
                      <span className="muted">no exclusion rules on counters</span>
                    ) : (
                      <ul className="metric-list">
                        {service.excluded.map((item) => (
                          <li key={item.rule}>
                            {item.rule}: {count(item.requests)}
                          </li>
                        ))}
                      </ul>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}

function PlatformCard({ board }) {
  const { worker, queue, actions, own_traffic: traffic, own_slo: slo } = board
  const seconds = (value) => (value === null ? 'n/a' : `${(value * 1000).toFixed(0)} ms`)
  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">The platform itself</h2>
        <p className="muted">
          Latency: {traffic.route}, {traffic.method}; the last {traffic.window_seconds} seconds, {count(traffic.requests)} requests, peak{' '}
          {traffic.peak_concurrency} at once.
        </p>
      </div>
      <div className="panels">
        <Figure title="Worker" value={worker.healthy ? 'healthy' : 'stalled'} kind={worker.healthy ? 'good' : 'critical'}>
          last heartbeat {worker.heartbeat_age_seconds.toFixed(0)}s ago (alert past {worker.stall_threshold_seconds}s)
        </Figure>
        <Figure title="Action queue" value={count(queue.depth)} kind={queue.too_old ? 'critical' : 'good'}>
          oldest waiting {queue.oldest_age_seconds.toFixed(0)}s (alert past {queue.age_threshold_seconds}s)
        </Figure>
        <Figure title="Actions run" value={`${count(actions.succeeded)} ok`} kind={actions.failed ? 'review' : 'good'}>
          {count(actions.failed)} failed
        </Figure>
        <Figure title="Own request rate" value={`${traffic.request_rate_per_second.toFixed(2)}/s`} kind="neutral">
          {percent(traffic.error_ratio)} answered with a 5xx
        </Figure>
        <Figure title="Own latency" value={`p95 ${seconds(traffic.p95_seconds)}`} kind="neutral">
          p50 {seconds(traffic.p50_seconds)}
        </Figure>
        <Figure title="Own SLO" value={slo.availability.met && slo.latency.met ? 'met' : 'missed'} kind={slo.availability.met && slo.latency.met ? 'good' : 'critical'}>
          availability {percent(slo.availability.measured)} of {percent(slo.availability.objective)}; {percent(slo.latency.measured)} within{' '}
          {slo.latency.threshold_seconds}s of {percent(slo.latency.objective)}
        </Figure>
      </div>
    </div>
  )
}

function Figure({ title, value, kind, children }) {
  return (
    <div className="panel">
      <p className="panel-title">{title}</p>
      <p className="panel-value display">
        <Status kind={kind}>{value}</Status>
      </p>
      <p className="muted">{children}</p>
    </div>
  )
}

function RevertsCard({ reverts }) {
  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">Platform actions put back by a controller</h2>
        <p className="muted">
          A value the platform applied, then overwritten by a self-healing controller. {reverts.seen} such write{reverts.seen === 1 ? '' : 's'}{' '}
          seen so far.
        </p>
      </div>
      {reverts.current.length === 0 ? (
        <p className="card-foot">
          <Status kind="good">No platform action is overwritten now.</Status>
        </p>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Incident</th>
                <th>Object and field</th>
                <th>Platform set</th>
                <th>Live now</th>
                <th>Put back by</th>
              </tr>
            </thead>
            <tbody>
              {reverts.current.map((revert) => (
                <tr key={revert.target + revert.field}>
                  <td>
                    <Status kind="critical">{revert.incident_id}</Status>
                  </td>
                  <td>
                    <code>{revert.target}</code> <code>{revert.field}</code>
                  </td>
                  <td>{revert.applied_value}</td>
                  <td>{revert.live_value}</td>
                  <td>
                    {revert.controller} <span className="muted">at {revert.reverted_at.slice(11, 19)} UTC</span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  )
}
