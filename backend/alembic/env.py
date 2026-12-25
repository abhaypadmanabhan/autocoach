"""Alembic configuration shared by the CLI and the pre-deploy runner."""
import os
from pathlib import Path
import sys
from logging.config import fileConfig

from sqlalchemy import engine_from_config, pool, text
from sqlalchemy.engine import make_url

from alembic import context
from alembic.script import ScriptDirectory
from app.db.base import Base
import app.db.models  # noqa: F401

config = context.config
# Explicit process settings only. Migration tooling must never load a laptop's .env.
db_url = os.environ.get("SUPABASE_POOLER_URL") or os.environ.get("DATABASE_URL")
if db_url:
    config.set_main_option("sqlalchemy.url", db_url.replace("%", "%%"))


def guard_production() -> None:
    host = (make_url(config.get_main_option("sqlalchemy.url")).host or "").lower()
    command = getattr(getattr(config, "cmd_opts", None), "cmd", None)
    read_only = bool(command and command[0].__name__ in {"current", "history", "show"})
    identifiers = [line.strip().lower() for line in
                   (Path(__file__).resolve().parents[1] / "production_hosts.txt").read_text().splitlines()
                   if line.strip() and not line.lstrip().startswith("#")]
    if (not read_only and os.environ.get("RAILWAY_ENVIRONMENT_NAME") != "production"
            and any(identifier in host for identifier in identifiers)):
        print(host, file=sys.stderr)
        raise SystemExit(1)


guard_production()
if config.config_file_name is not None:
    fileConfig(config.config_file_name)
target_metadata = Base.metadata


def include_object(object, name, type_, reflected, compare_to):
    return not (type_ == "table" and object.schema == "auth")


def run_migrations_offline() -> None:
    context.configure(
        url=config.get_main_option("sqlalchemy.url"), target_metadata=target_metadata,
        literal_binds=True, dialect_opts={"paramstyle": "named"},
        include_object=include_object, include_schemas=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.", poolclass=pool.NullPool,
    )
    try:
        with connectable.begin() as connection:
            timeouts = config.attributes.get("migration_timeouts")
            if timeouts:
                connection.execute(text(
                    "SELECT set_config('lock_timeout', :lock_timeout, true), "
                    "set_config('statement_timeout', :statement_timeout, true)"
                ), timeouts)
            context.configure(
                connection=connection, target_metadata=target_metadata,
                include_object=include_object, include_schemas=True,
            )
            if config.attributes.get("skip_unknown_revision"):
                known = {revision.revision for revision in ScriptDirectory.from_config(config).walk_revisions()}
                if any(revision not in known for revision in context.get_context().get_current_heads()):
                    print("database is ahead of this build; migrations skipped")
                    return
            # Persisted by the root so stopping at a historical revision can resume safely.
            connection.info["autocoach_live_baseline"] = connection.execute(text(
                "SELECT obj_description(to_regclass('public.alembic_version'), 'pg_class')"
            )).scalar() == "autocoach:live-baseline-20261224"
            with context.begin_transaction():
                context.run_migrations()
    finally:
        connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
