import { count, number } from '../format.js'

// R1: a service with no user-visible indicator is reported on its internal metrics instead.
export default function OtherServices({ services }) {
  if (services.length === 0) return null
  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">Other services</h2>
        <p className="muted">
          A user-visible indicator needs a service on the user-facing request path, request data and an objective. A
          service without one is reported here on the internal metrics this dataset holds for it.
        </p>
      </div>
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Service</th>
              <th>Owner</th>
              <th>Request path</th>
              <th>User-visible indicator</th>
              <th>Internal metrics in this dataset</th>
            </tr>
          </thead>
          <tbody>
            {services.map((service) => (
              <tr key={service.service}>
                <td>{service.service}</td>
                <td>{service.owner}</td>
                <td>{service.edge_path ? 'On the user path' : 'Off the user path'}</td>
                <td>{indicatorNote(service)}</td>
                <td>
                  <MetricList metrics={service.internal_metrics} />
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  )
}

function indicatorNote(service) {
  if (!service.edge_path) return 'None: requests to it do not reach users'
  if (service.requests === 0) return 'None: no request observations in this dataset'
  return `None: ${count(service.requests)} requests stored, but no objective in config/slo.yaml`
}

function MetricList({ metrics }) {
  if (metrics.length === 0) return <span className="muted">None in this dataset</span>
  return (
    <ul className="metric-list">
      {metrics.map((metric) => (
        <li key={metric.id} title={JSON.stringify(metric.labels)}>
          <code>
            {metric.name}
            {distinguishingLabels(metric, metrics)}
          </code>{' '}
          = {number(metric.value)} <span className="muted">({metric.id})</span>
        </li>
      ))}
    </ul>
  )
}

// The labels that tell apart metrics sharing a name, written the Prometheus way: {status="429"}.
function distinguishingLabels(metric, metrics) {
  const sameName = metrics.filter((other) => other.name === metric.name)
  const differing = Object.keys(metric.labels).filter((key) =>
    sameName.some((other) => other.labels[key] !== metric.labels[key]),
  )
  return differing.length ? `{${differing.map((key) => `${key}="${metric.labels[key]}"`).join(', ')}}` : ''
}
