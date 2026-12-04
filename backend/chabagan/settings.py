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

    @classmethod
    def from_env(cls) -> "Settings":
        return cls(
            database_path=_path("CHABAGAN_DATABASE", "data/platform.db"),
            slo_config_path=_path("CHABAGAN_SLO_CONFIG", "config/slo.yaml"),
            fixtures_dir=_path("CHABAGAN_FIXTURES", "fixtures"),
        )


def _path(variable: str, default: str) -> Path:
    return Path(os.environ.get(variable) or PROJECT_ROOT / default)
