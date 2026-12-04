"""Exclusion rules: which requests are not user-visible (R1).

Each rule is a small specification read from configuration. It can tell
whether a request matches, and it can describe itself in words, so the
platform can always show what it removed and why.
"""
from dataclasses import dataclass, fields

from chabagan.core.errors import ConfigError
from chabagan.core.model import RequestObservation

_FIELD_TYPES = {field.name: field.type for field in fields(RequestObservation)}

# operator name -> (symbol used when describing the rule, comparison)
_OPERATORS = {
    "eq": ("=", lambda actual, expected: actual == expected),
    "gt": (">", lambda actual, expected: actual > expected),
}


@dataclass(frozen=True)
class Condition:
    """One comparison on a request field, for example attempt_number > 1."""

    field: str
    operator: str
    value: object

    def __post_init__(self):
        if self.field not in _FIELD_TYPES:
            raise ConfigError(f"exclusion rule uses unknown request field '{self.field}'")
        if self.operator not in _OPERATORS:
            raise ConfigError(f"exclusion rule uses unknown operator '{self.operator}'")
        field_type = _FIELD_TYPES[self.field]
        if self.operator == "gt" and field_type not in (int, float):
            raise ConfigError(f"'{self.field}_gt' compares a field that is not a number")
        # A wrong type would never match, so the rule would silently remove
        # nothing: 'is_canary: "true"' is a string, not the boolean true.
        if not _has_type(self.value, int if self.operator == "gt" else field_type):
            raise ConfigError(
                f"exclusion value for '{self.field}' must be {_TYPE_WORDS[field_type]}, got {self.value!r}"
            )

    def holds(self, request: RequestObservation) -> bool:
        compare = _OPERATORS[self.operator][1]
        return compare(getattr(request, self.field), self.value)

    def describe(self) -> str:
        symbol = _OPERATORS[self.operator][0]
        value = str(self.value).lower() if isinstance(self.value, bool) else self.value
        return f"{self.field} {symbol} {value}"


_TYPE_WORDS = {bool: "true or false without quotes", int: "a number", float: "a number", str: "text"}


def _has_type(value: object, expected: type) -> bool:
    # bool is a subclass of int in Python, so it is ruled out explicitly.
    if expected is bool:
        return isinstance(value, bool)
    if expected in (int, float):
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    return isinstance(value, expected)


@dataclass(frozen=True)
class ExclusionRule:
    """A request matching every condition is left out of the indicator."""

    id: str
    enabled: bool
    conditions: tuple[Condition, ...]

    def __post_init__(self):
        if not self.conditions:
            raise ConfigError(f"exclusion rule '{self.id}' has no match conditions")

    def matches(self, request: RequestObservation) -> bool:
        return all(condition.holds(request) for condition in self.conditions)

    def describe(self) -> str:
        return " and ".join(condition.describe() for condition in self.conditions)
