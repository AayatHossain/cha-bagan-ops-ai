"""Why a command on an incident was refused. Each kind is a different answer to the caller (Section 12)."""


class CommandRefused(Exception):
    """A refusal the caller can act on. The incident keeps its state."""

    def __init__(self, message: str, detail: str):
        super().__init__(message)
        self.message = message
        self.detail = detail


class InvalidInput(CommandRefused):
    """A field is missing or holds a value that cannot be used."""


class NotFound(CommandRefused):
    """An unknown incident, account, dataset, object or change. Never swapped for a known one."""

    def __init__(self, kind: str, identifier: str, detail: str = ""):
        super().__init__(f"No {kind} named '{identifier}' is known.", detail or f"Check the {kind} identifier.")


class NotPermitted(CommandRefused):
    """The caller's role may not do this."""

    def __init__(self, actor: str, role: str, permission: str, holders: list[str]):
        super().__init__(
            f"{actor} ({role}) may not {permission.replace('_', ' ')}.",
            f"This needs the permission '{permission}', held by: {', '.join(holders) or 'no role'}.",
        )


class TransitionNotAllowed(CommandRefused):
    """The incident's current status does not allow this move or command."""

    def __init__(self, current: str, target: str | None, action: str = "", expected: list[str] | None = None):
        if target:
            message = f"An incident in {current} cannot move to {target}."
        else:
            message = f"Cannot {action} while the incident is {current}."
        detail = f"The incident stays {current}."
        if expected:
            detail += f" This is possible only in: {', '.join(expected)}."
        super().__init__(message, detail)
        self.current = current


class ConcurrentChange(CommandRefused):
    """Someone else changed the incident while this command was being decided."""

    def __init__(self, incident_id: str):
        super().__init__(f"{incident_id} changed while this request was handled.", "Reload the incident and retry.")


class CauseNotConfirmed(CommandRefused):
    """A fix is planned only for a cause a human confirmed: a generated cause must not drive a remediation."""


class ActionNotPending(CommandRefused):
    """The action is not waiting for a decision (already approved, rejected, allowed or refused)."""


class RefusedByGuard(CommandRefused):
    """A guard refused the action outright; an approval cannot override it."""


class ApprovalRequired(CommandRefused):
    """The action waits for a person's approval that has not been given."""


class RecentHumanChange(CommandRefused):
    """The target was changed by a person too recently for the platform to act without approval."""


class VerificationRequired(CommandRefused):
    """An incident closes only after a recorded verification that the indicator recovered."""


class AutonomyTooLow(CommandRefused):
    """The platform asked to act above the autonomy level a person or the configuration allows."""
