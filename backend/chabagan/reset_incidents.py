"""Start the demo again: remove every incident, its history and its notifications.

    python -m chabagan.reset_incidents

The replayed telemetry, the model's answer cache and the count of paid model
calls are kept, so replaying again costs no new model calls.
"""
from chabagan.adapters.sqlite_audit import SqliteAuditStore
from chabagan.adapters.sqlite_notifier import SqliteNotifier
from chabagan.settings import Settings


def main() -> None:
    settings = Settings.from_env()
    SqliteAuditStore(settings.database_path).clear_for_demo()
    SqliteNotifier(settings.database_path).clear_for_demo()
    print(f"Removed every incident from {settings.database_path}. Replay a scenario to open new ones.")


if __name__ == "__main__":
    main()
