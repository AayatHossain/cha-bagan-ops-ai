// One headline figure with a short explanation under it.
export default function Panel({ title, value, children }) {
  return (
    <div className="panel">
      <p className="panel-title">{title}</p>
      <p className="panel-value display">{value}</p>
      <p className="muted">{children}</p>
    </div>
  )
}
