import BurnLadder from './BurnLadder.jsx'
import ExcludedTraffic from './ExcludedTraffic.jsx'
import ExclusionsTable from './ExclusionsTable.jsx'
import Hero from './Hero.jsx'
import MetricPath from './MetricPath.jsx'
import StatTiles from './StatTiles.jsx'
import Status from './Status.jsx'

// Everything the Observe stage says about one service.
export default function ServiceView({ service, missingHistory }) {
  if (!service.has_data) return <NoData service={service} />
  return (
    <section className="service">
      <Hero service={service} missingHistory={missingHistory} />
      <StatTiles service={service} />
      <ExclusionsTable indicator={service.indicator} />
      <MetricPath path={service.metric_path} />
      <ExcludedTraffic traffic={service.excluded_traffic} allowedErrorRate={service.error_budget.allowed_error_rate} />
      <BurnLadder burn={service.burn} missingHistory={missingHistory} />
    </section>
  )
}

// No stored requests means nothing can be said about the service. That is not the same as healthy.
function NoData({ service }) {
  return (
    <section className="service">
      <div className="hero">
        <div className="hero-text">
          <p className="eyebrow">
            Observe · {service.service} measured at {service.measured_at}
          </p>
          <Status kind="neutral" badge>
            No data
          </Status>
          <h1 className="display hero-title">No data.</h1>
          <p className="lead">
            No request observations are stored for {service.service} in this dataset, so its indicator and burn rate
            cannot be computed. If the data uses another name for this service, the table below shows which service
            holds the requests; set that name in <code>config/slo.yaml</code>.
          </p>
        </div>
      </div>
    </section>
  )
}
