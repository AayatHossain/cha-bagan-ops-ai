"""Who may do what (statement Section 2). Accounts and permissions come from config/roles.yaml.

Every event records the account and role that acted, so the history shows
what the machine proposed, what a human confirmed and what was refused.
"""
from dataclasses import dataclass

from chabagan.core.errors import ConfigError
from chabagan.core.incidents.errors import NotFound, NotPermitted

MACHINE = "machine"  # the role of the platform's own account

# Every permission a command can ask for.
REPLAY = "replay"
CONFIRM_CAUSE = "confirm_cause"
CORRECT_CAUSE = "correct_cause"
DECLINE_CAUSE = "decline_cause"
CHANGE_SEVERITY = "change_severity"
PROPOSE_PLAN = "propose_plan"
APPROVE_ACTION = "approve_action"
REJECT_ACTION = "reject_action"
ESCALATE = "escalate"
RESUME = "resume"
EXECUTE_ACTION = "execute_action"
VERIFY = "verify"
CLOSE = "close_incident"
REOPEN = "reopen"
SET_AUTONOMY = "set_autonomy"
RUN_AGENT = "run_agent"
TAKE_OVER = "take_over"
KILL_SWITCH = "kill_switch"
EDIT_PLAN = "edit_plan"
PERMISSIONS = (
    REPLAY, CONFIRM_CAUSE, CORRECT_CAUSE, DECLINE_CAUSE, CHANGE_SEVERITY, PROPOSE_PLAN, APPROVE_ACTION, REJECT_ACTION,
    ESCALATE, RESUME, EXECUTE_ACTION, VERIFY, CLOSE, REOPEN, SET_AUTONOMY, RUN_AGENT, TAKE_OVER, KILL_SWITCH,
    EDIT_PLAN,
)


@dataclass(frozen=True)
class Account:
    id: str
    name: str
    role: str

    @property
    def is_machine(self) -> bool:
        return self.role == MACHINE


@dataclass(frozen=True)
class Roles:
    accounts: tuple[Account, ...]
    grants: tuple[tuple[str, tuple[str, ...]], ...]  # (permission, roles holding it)

    def __post_init__(self):
        machines = [account for account in self.accounts if account.is_machine]
        if len(machines) != 1:
            raise ConfigError("roles.yaml needs exactly one account with role 'machine': the platform itself")
        unknown = {permission for permission, _ in self.grants} - set(PERMISSIONS)
        if unknown:
            raise ConfigError(f"unknown permission(s) in roles.yaml: {', '.join(sorted(unknown))}")
        ids = [account.id for account in self.accounts]
        if len(ids) != len(set(ids)):
            raise ConfigError("account ids in roles.yaml must be unique")

    @property
    def platform(self) -> Account:
        """The account the platform acts under."""
        return next(account for account in self.accounts if account.is_machine)

    def account(self, account_id: str) -> Account:
        found = next((account for account in self.accounts if account.id == account_id), None)
        if found is None:
            raise NotFound("account", account_id, "Use one of the demo accounts listed by GET /api/accounts.")
        return found

    def holders(self, permission: str) -> list[str]:
        return list(dict(self.grants).get(permission, ()))

    def require(self, account: Account, permission: str) -> None:
        holders = self.holders(permission)
        if account.role not in holders:
            raise NotPermitted(account.id, account.role, permission, holders)
