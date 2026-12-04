"""Reads config/roles.yaml: the demo accounts and which role holds each permission."""
from pathlib import Path

import yaml

from chabagan.core.errors import ConfigError
from chabagan.core.roles import Account, Roles


def load_roles(path: Path) -> Roles:
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        accounts = tuple(Account(id=item["id"], name=item["name"], role=item["role"]) for item in raw["accounts"])
        grants = tuple((permission, tuple(roles)) for permission, roles in raw["permissions"].items())
    except (OSError, yaml.YAMLError, KeyError, TypeError) as problem:
        raise ConfigError(f"cannot read the roles in {path}: {problem}") from problem
    return Roles(accounts=accounts, grants=grants)
