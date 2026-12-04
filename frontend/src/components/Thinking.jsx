// Shown while the platform or the agent is working on an answer: a spinner, what it is doing, and moving dots.
export default function Thinking({ children }) {
  return (
    <p className="thinking" role="status" aria-live="polite">
      <span className="thinking-ring" aria-hidden="true" />
      <span>{children}</span>
      <span className="thinking-dots" aria-hidden="true">
        <span>.</span>
        <span>.</span>
        <span>.</span>
      </span>
    </p>
  )
}
