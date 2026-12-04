"""Errors raised by the domain core."""


class ConfigError(ValueError):
    """The SLO configuration is missing a value or holds an invalid one."""
