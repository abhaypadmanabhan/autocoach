"""Run once before deployment, retaining rollback compatibility with newer DBs.

MIGRATION_LOCK_TIMEOUT and MIGRATION_STATEMENT_TIMEOUT accept PostgreSQL duration
strings (defaults 5s and 60s). Zero (unlimited) timeouts are rejected.
"""
import os
from pathlib import Path
import re
import sys

from alembic import command
from alembic.config import Config

BACKEND = Path(__file__).resolve().parents[1]


def timeout(name, default):
    value = os.environ.get(name, default)
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?(?:ms|s|min|h)", value) or float(re.match(r"[0-9.]+", value)[0]) <= 0:
        raise ValueError(f"{name} must be a positive duration with ms, s, min or h units")
    return value


def main():
    config = Config(str(BACKEND / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND / "alembic"))
    config.attributes["skip_unknown_revision"] = True
    config.attributes["migration_timeouts"] = {
        "lock_timeout": timeout("MIGRATION_LOCK_TIMEOUT", "5s"),
        "statement_timeout": timeout("MIGRATION_STATEMENT_TIMEOUT", "60s"),
    }
    command.upgrade(config, "head")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        # Driver errors may contain a URL. Log the class, never credentials.
        print(f"migrations failed: {type(error).__name__}", file=sys.stderr)
        sys.exit(1)
