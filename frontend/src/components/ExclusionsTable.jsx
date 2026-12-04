import { count, percent } from '../format.js'

// What each exclusion rule removed, and the error rate if that rule were switched off.
export default function ExclusionsTable({ indicator }) {
  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">Exclusions applied</h2>
        <p className="muted">Requests left out of the indicator because users never saw them as failures of the service.</p>
      </div>
      <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Rule</th>
            <th>Matches</th>
            <th className="number">Requests removed</th>
            <th className="number">Of which failed</th>
            <th className="number">Share of all requests</th>
            <th className="number">Error rate without this rule</th>
          </tr>
        </thead>
        <tbody>
          {indicator.exclusions.map((rule) => (
            <tr key={rule.id}>
              <td>{rule.id}</td>
              <td>
                <code>{rule.match}</code>
              </td>
              <td className="number">
                {rule.enabled ? count(rule.matched) : `0 (rule is off; would remove ${count(rule.matched)})`}
              </td>
              <td className="number">{count(rule.matched_errors)}</td>
              <td className="number">{percent(rule.matched / (indicator.total_requests || 1), 1)}</td>
              <td className="number">{rule.enabled ? percent(rule.error_rate_without) : 'n/a'}</td>
            </tr>
          ))}
        </tbody>
        <tfoot>
          <tr>
            <td colSpan="5">With no exclusions at all (the dashboard number)</td>
            <td className="number">{percent(indicator.raw_error_rate)}</td>
          </tr>
          <tr>
            <td colSpan="5">With the enabled rules applied (the user-visible error rate)</td>
            <td className="number">{percent(indicator.user_visible_error_rate)}</td>
          </tr>
        </tfoot>
      </table>
      </div>
    </div>
  )
}
