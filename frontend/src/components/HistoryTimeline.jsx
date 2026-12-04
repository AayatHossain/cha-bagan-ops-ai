import { localTime } from '../format.js'

// The incident's history: every event, oldest first, with who acted and how the status moved.
export default function HistoryTimeline({ events, utcOffset }) {
  return (
    <div className="card">
      <div className="card-head">
        <h2 className="display card-title">History</h2>
        <p className="muted">
          Every change is an event, written once and never edited. The incident above is rebuilt from these events.
        </p>
      </div>
      <ol className="timeline">
        {events.map((event) => (
          <li key={event.sequence} className={event.role === 'machine' ? 'timeline-item' : 'timeline-item timeline-human'}>
            <div className="timeline-head">
              <code className="record-id">{event.event_type}</code>
              <span className="muted">
                #{event.sequence} · {localTime(event.at, utcOffset)} · {event.actor} ({event.role === 'machine' ? 'the platform' : event.role})
                {event.entity_id !== event.incident_id && <> · about {event.entity_id}</>}
              </span>
              {event.status_after && (
                <span className="timeline-move">
                  {event.status_before ?? 'new'} → {event.status_after}
                </span>
              )}
            </div>
            <p>{event.note}</p>
          </li>
        ))}
      </ol>
    </div>
  )
}
