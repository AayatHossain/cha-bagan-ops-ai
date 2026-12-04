"""A renamed copy of the corrected fixtures: other service names, commits, record ids, people and paths.

The statement warns that judges may rename identifiers and change the seed.
Running the same chain on this copy shows that no name, commit or id is
written into the code: only values and behaviour are checked.
"""
import re
from pathlib import Path

SERVICES = {
    "notification-service": "alert-service",
    "settlement-service": "payout-service",
    "fx-rates-service": "currency-service",
    "fx-rates-cache": "currency-cache",
    "ledger-service": "books-service",
    "kyc-service": "identity-service",
    "payments-api": "orders-api",
    "gateway-edge": "front-door",
}
OTHER = {
    "@kolapata.example": "@renamed.test",
    "infra/mesh": "platform/mesh",
    "infra-mesh": "mesh-config",
    "MET-": "MX-",
    "LOG-": "LX-",
    "SPN-": "SX-",
    "CFG-": "CX-",
}


def renamed_fixtures(source: Path, target: Path) -> dict[str, str]:
    """Write the renamed corrected fixtures under target/corrected and return every renaming applied."""
    folder = source / "corrected"
    texts = {path.name: path.read_text(encoding="utf-8") for path in folder.glob("*.json")}
    commits = sorted({sha for text in texts.values() for sha in re.findall(r'"commit_sha":\s*"(\w+)"', text)})
    mapping = {**SERVICES, **OTHER, **{sha: sha[::-1] for sha in commits}}
    (target / "corrected").mkdir(parents=True, exist_ok=True)
    for name, text in texts.items():
        (target / "corrected" / name).write_text(rename(text, mapping), encoding="utf-8")
    return mapping


def rename(text: str, mapping: dict[str, str]) -> str:
    """Replace every old value with its new one, longest first, in one pass."""
    pattern = re.compile("|".join(re.escape(old) for old in sorted(mapping, key=len, reverse=True)))
    return pattern.sub(lambda match: mapping[match.group(0)], text)
