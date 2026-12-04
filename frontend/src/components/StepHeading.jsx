// A numbered step of the walkthrough: what this part of the page answers.
export default function StepHeading({ number, title, children }) {
  return (
    <div className="step-heading">
      <span className="step-number" aria-hidden="true">
        {number}
      </span>
      <div>
        <h2 className="display step-title">{title}</h2>
        {children && <p className="muted">{children}</p>}
      </div>
    </div>
  )
}
