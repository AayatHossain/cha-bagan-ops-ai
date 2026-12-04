import { count, percent } from '../format.js'
import Status from './Status.jsx'

// The same indicator read a second way: from the labelled counters alone, never from the request rows.
export default function MetricPath({ path }) {
  if (!path) {
    return (
      <div className="card">
        <div className="card-head">
          <h2 className="display card-title">Second path: the metric counters</h2>
          <p className="muted">No edge counter names this service, so only the request rows could be read.</p>
        </div>
      </div>
    )
  }
  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">Second path: the metric counters</h2>
        <p className="muted">
          The indicator computed again from the labelled counters only. Each figure is set beside the request rows;
          a difference is flagged.
        </p>
        <Status kind={path.agrees ? 'good' : 'critical'} badge>
          {path.agrees
            ? `Both paths agree: ${percent(path.user_visible_error_rate)} user-visible error rate`
            : 'The two paths disagree'}
        </Status>
      </div>
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Figure</th>
              <th className="number">From the request rows</th>
              <th className="number">From the counters</th>
              <th>Counter series</th>
              <th>Same?</th>
            </tr>
          </thead>
          <tbody>
            {path.figures.map((figure) => (
              <tr key={figure.name}>
                <td>{figure.name}</td>
                <td className="number">{count(figure.from_requests)}</td>
                <td className="number">{count(figure.from_counters)}</td>
                <td>
                  {figure.series_ids.length ? (
                    figure.series_ids.map((id) => (
                      <code key={id} className="record-id">
                        {id}{' '}
                      </code>
                    ))
                  ) : (
                    <span className="muted">none</span>
                  )}
                </td>
                <td>
                  <Status kind={figure.agrees ? 'good' : 'critical'}>{figure.agrees ? 'Yes' : 'No'}</Status>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="card-foot muted">
        How each rule reads the counters:{' '}
        {path.rules.map((rule, index) => (
          <span key={rule.id}>
            {index > 0 && ' · '}
            {rule.id}: <code>{rule.counters ?? 'not mapped'}</code>
          </span>
        ))}
      </p>
      {path.notes.map((note) => (
        <p key={note} className="card-foot muted">
          {note}
        </p>
      ))}
    </div>
  )
}
