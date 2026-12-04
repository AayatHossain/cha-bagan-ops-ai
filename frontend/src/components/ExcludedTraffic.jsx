import { count, percent, times } from '../format.js'
import Status from './Status.jsx'

// Statement Section 17, corrections 4 and 9: what the indicator leaves out is still reported.
export default function ExcludedTraffic({ traffic, allowedErrorRate }) {
  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">Health of excluded traffic</h2>
        <p className="muted">
          Canary and rate-limited requests do not count against the SLO, but they are still real users failing. Retries
          do not count either, but they add load. Each is reported here so it is not hidden by the exclusion.
        </p>
      </div>
      <div className="panels">
        <CanaryPanel canary={traffic.canary} allowedErrorRate={allowedErrorRate} />
        <SheddingPanel shedding={traffic.shedding} />
        <RetryPanel retries={traffic.retries} />
      </div>
    </div>
  )
}

function CanaryPanel({ canary, allowedErrorRate }) {
  if (canary.requests === 0) {
    return (
      <Panel title="Canary health" value="None">
        <p className="muted">No canary traffic in this window.</p>
      </Panel>
    )
  }
  const failing = canary.error_rate > allowedErrorRate
  return (
    <Panel title="Canary health" value={percent(canary.error_rate)}>
      <p className="muted">
        canary error rate: {count(canary.errors)} of {count(canary.requests)} canary requests failed
      </p>
      <Status kind={failing ? 'critical' : 'good'}>
        {failing ? 'Canary failing' : 'Canary healthy'}: the objective allows {percent(allowedErrorRate)}
      </Status>
    </Panel>
  )
}

function SheddingPanel({ shedding }) {
  return (
    <Panel title="Shed rate" value={percent(shedding.shed_rate, 1)}>
      <p className="muted">
        {count(shedding.shed)} of {count(shedding.requests)} requests rejected by the mesh&rsquo;s local rate limiter
      </p>
    </Panel>
  )
}

// The amplification factor, with the counters it came from.
function RetryPanel({ retries }) {
  const userRequests = retries.attempts - retries.retries
  const perFailedRequest = retries.attempts_per_failed_request
  return (
    <Panel title="Retry load" value={times(retries.load_amplification)}>
      <p className="muted">
        load amplification: {count(retries.attempts)} attempts sent for {count(userRequests)} user requests
      </p>
      <dl className="facts">
        <Fact label="Failed attempt rate">
          {percent(retries.failed_attempt_rate, 1)} ({count(retries.failed_attempts)} of {count(retries.attempts)})
        </Fact>
        <Fact label="Attempts per failed request">{perFailedRequest === null ? 'n/a' : perFailedRequest.toFixed(1)}</Fact>
        <Fact label="Attempts sent">{count(retries.attempts)}</Fact>
        <Fact label="Retries">{count(retries.retries)}</Fact>
      </dl>
      <CounterEvidence counters={retries.counters} />
    </Panel>
  )
}

// The figures above are counted from the request rows; the mesh's own counters are shown beside them.
function CounterEvidence({ counters }) {
  if (counters.length === 0) {
    return <p className="muted">Counted from the request rows. This dataset holds no mesh retry counters to compare with.</p>
  }
  const allAgree = counters.every((counter) => counter.agrees)
  return (
    <>
      <dl className="facts">
        {counters.map((counter) => (
          <Fact
            key={counter.name}
            label={
              <>
                <code>{counter.name}</code> ({counter.series_ids.join(', ')})
              </>
            }
          >
            {count(counter.value)}
          </Fact>
        ))}
      </dl>
      <Status kind={allAgree ? 'good' : 'critical'}>
        {allAgree ? 'The mesh counters match the request rows' : 'The mesh counters differ from the request rows'}
      </Status>
    </>
  )
}

function Panel({ title, value, children }) {
  return (
    <section className="panel">
      <h3 className="panel-title">{title}</h3>
      <p className="display panel-value">{value}</p>
      {children}
    </section>
  )
}

function Fact({ label, children }) {
  return (
    <div className="fact">
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  )
}
