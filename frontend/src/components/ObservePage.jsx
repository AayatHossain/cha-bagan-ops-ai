import { ALWAYS_LISTED } from '../readings.js'
import CounterData from './CounterData.jsx'
import CounterSlos from './CounterSlos.jsx'
import LiveTelemetry from './LiveTelemetry.jsx'
import ObserveSummary from './ObserveSummary.jsx'
import OtherServices from './OtherServices.jsx'
import ServiceView from './ServiceView.jsx'

// The Observe stage for one dataset: request rows for Part I, counters for Part II.
export default function ObservePage({ report, brief = false }) {
  if (ALWAYS_LISTED.includes(report.dataset.reading)) {
    return (
      <>
        <CounterSlos dataset={report.dataset} utcOffset={report.display_utc_offset} />
        {!brief && <LiveTelemetry dataset={report.dataset} />}
        {!brief && <CounterData dataset={report.dataset} utcOffset={report.display_utc_offset} />}
      </>
    )
  }
  if (brief) return <ObserveSummary report={report} />
  return (
    <>
      {report.services.map((service) => (
        <ServiceView key={service.service} service={service} missingHistory={report.missing_history} />
      ))}
      <OtherServices services={report.other_services} />
    </>
  )
}
