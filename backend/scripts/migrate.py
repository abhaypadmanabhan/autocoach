"""Run once before deployment, retaining rollback compatibility with newer DBs.

MIGRATION_LOCK_TIMEOUT and MIGRATION_STATEMENT_TIMEOUT accept PostgreSQL duration
strings (defaults 5s and 60s). Zero (unlimited) timeouts are rejected.
"""
import argparse
import os
from pathlib import Path
import re
import sys
from urllib.parse import unquote

from alembic import command
from alembic.config import Config
from sqlalchemy.engine import make_url

BACKEND = Path(__file__).resolve().parents[1]


def production_target(url: str) -> tuple[str, str | None]:
    """Return a safe host label and production match source, never credentials."""
    identifiers = [line.strip().lower() for line in
                   (BACKEND / "production_hosts.txt").read_text().splitlines()
                   if line.strip() and not line.lstrip().startswith("#")]
    if url.count("@") > 1:
        # Delimiters in a pasted password make every parsed URL field unsafe to print.
        values = (unquote(url), os.environ.get("PGHOST", ""), os.environ.get("PGUSER", ""))
        match = any(identifier in value.lower() for value in values for identifier in identifiers)
        return "unreadable host", "unreadable" if match else None
    target = make_url(url)
    query = target.normalized_query
    hosts = (*query.get("host", ()), target.host or "", os.environ.get("PGHOST", ""))
    # A pasted password with an unescaped @ can be parsed as part of the host.
    safe_hosts = [host.rsplit("@", 1)[-1].lower() for host in hosts]
    host = next((host for host in safe_hosts if host), "localhost")
    usernames = (target.username or "", *query.get("user", ()), os.environ.get("PGUSER", ""))
    # Inspect libpq's alternate inputs too, even when one overrides another.
    for source, values in (("username", usernames), ("host", safe_hosts),
                           ("options", query.get("options", ()))):
        if any(identifier in value.lower() for value in values for identifier in identifiers):
            return host, source
    return host, None


def timeout(name, default):
    value = os.environ.get(name, default)
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?(?:ms|s|min|h)", value) or float(re.match(r"[0-9.]+", value)[0]) <= 0:
        raise ValueError(f"{name} must be a positive duration with ms, s, min or h units")
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--predeploy", action="store_true",
                        help="explicitly permit production migrations in Railway's production environment")
    arguments = parser.parse_args(argv)
    config = Config(str(BACKEND / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND / "alembic"))
    config.attributes["skip_unknown_revision"] = True
    config.attributes["predeploy"] = arguments.predeploy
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
