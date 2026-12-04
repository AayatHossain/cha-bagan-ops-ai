"""Where the platform finds its files. Each path can be overridden by an environment variable."""
import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]


@dataclass(frozen=True)
class Settings:
    database_path: Path
    slo_config_path: Path
    fixtures_dir: Path
    agent_config_path: Path | None = None  # None: the rules reasoner, with no model
    roles_config_path: Path | None = None  # None: the shipped config/roles.yaml
    safety_config_path: Path | None = None  # None: the shipped config/safety.yaml
    telemetry_config_path: Path | None = None  # None: the shipped config/telemetry.yaml (stored fixtures unless it says live)
    remediation_config_path: Path | None = None  # None: the shipped config/remediation.yaml (the simulated cluster unless it says git)
    llm_api_key: str | None = None
    inline_worker: bool = False  # the API runs the outbox worker inside itself

    @classmethod
    def from_env(cls) -> "Settings":
        _load_env_file(PROJECT_ROOT / ".env")
        return cls(
            database_path=_path("CHABAGAN_DATABASE", "data/platform.db"),
            slo_config_path=_path("CHABAGAN_SLO_CONFIG", "config/slo.yaml"),
            fixtures_dir=_path("CHABAGAN_FIXTURES", "fixtures"),
            agent_config_path=_path("CHABAGAN_AGENT_CONFIG", "config/agent.yaml"),
            roles_config_path=_path("CHABAGAN_ROLES_CONFIG", "config/roles.yaml"),
            safety_config_path=_path("CHABAGAN_SAFETY_CONFIG", "config/safety.yaml"),
            telemetry_config_path=_path("CHABAGAN_TELEMETRY_CONFIG", "config/telemetry.yaml"),
            remediation_config_path=_path("CHABAGAN_REMEDIATION_CONFIG", "config/remediation.yaml"),
            llm_api_key=os.environ.get("LLM_API_KEY") or os.environ.get("OPENAI_API_KEY") or None,
            inline_worker=os.environ.get("CHABAGAN_INLINE_WORKER", "1") != "0",
        )


def shipped_config(name: str) -> Path:
    """A configuration file as shipped in the repository."""
    return PROJECT_ROOT / "config" / name


def _path(variable: str, default: str) -> Path:
    return Path(os.environ.get(variable) or PROJECT_ROOT / default)


def _load_env_file(path: Path) -> None:
    """Read KEY=VALUE lines from the project's .env file. A variable already set in the shell wins."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        name, separator, value = line.partition("=")
        if separator and not name.strip().startswith("#"):
            os.environ.setdefault(name.strip(), value.split(" #")[0].strip().strip("'\""))
