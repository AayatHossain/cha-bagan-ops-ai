"""The agent's limits, from config/agent.yaml. A prompt is not a guardrail: every limit here is enforced by code."""
from dataclasses import dataclass, field

from chabagan.core.errors import ConfigError

LEVELS = ("L0", "L1", "L2", "L3")  # observe · suggest · act with approval · act within guardrails
POLICIES = ("rules", "llm", "fault")  # who chooses the agent's next tool


@dataclass(frozen=True)
class Budgets:
    max_agent_steps: int = 12
    max_tool_calls: int = 30
    max_tokens: int = 60000
    max_wall_clock_seconds: float = 300
    max_identical_plans: int = 2  # the same tool with the same arguments more often than this is a loop
    max_actions_per_hour: int = 3  # actions the platform itself may run in any hour, across every incident


@dataclass(frozen=True)
class AgentSettings:
    policy: str = "rules"
    step_delay_seconds: float = 0.0  # a pause between steps, so a person can watch the agent and stop it
    start_on_incident: bool = False  # the agent starts by itself when an incident opens (it can only read and propose at L1)
    plan_on_confirm: bool = False  # the fix plan is built by itself once a person confirms or corrects the cause
    default_level: str = "L1"
    per_action: dict[str, str] = field(default_factory=dict)  # ladder step -> autonomy level
    kill_switch: bool = False  # the file's switch; the page's switch is stored in the database
    read_tools: tuple[str, ...] = ()
    propose_tools: tuple[str, ...] = ()
    write_tools: tuple[str, ...] = ()
    budgets: Budgets = field(default_factory=Budgets)
    approval_timeout_minutes: float = 10
    injection_patterns: tuple[str, ...] = ()  # text that tries to instruct the agent; flagged, never followed
    breaker_failures: int = 3  # model failures in a row before the circuit breaker opens
    breaker_open_seconds: float = 60  # how long it stays open; the rules answer meanwhile

    def __post_init__(self):
        if self.policy not in POLICIES:
            raise ConfigError(f"agent.policy must be one of {', '.join(POLICIES)}, got {self.policy!r}")
        for step, level in {"default": self.default_level, **self.per_action}.items():
            if level not in LEVELS:
                raise ConfigError(f"autonomy level for {step} must be one of {', '.join(LEVELS)}, got {level!r}")

    @property
    def allowed_tools(self) -> set[str]:
        return {*self.read_tools, *self.propose_tools, *self.write_tools}
