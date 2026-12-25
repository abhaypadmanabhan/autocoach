"""Bootstrapped schemas must not run historical downgrade DDL."""
from pathlib import Path
import os
import runpy
import shutil
import subprocess
import sys
from unittest.mock import MagicMock, call

from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest


BACKEND = Path(__file__).resolve().parents[1]
config = Config(str(BACKEND / "alembic.ini"))
config.set_main_option("script_location", str(BACKEND / "alembic"))
# These guards describe only the fixed bootstrap history. Do not copy either guard
# into new migrations: later revisions must execute normally on bootstrapped databases.
HISTORICAL = [revision for revision in ScriptDirectory.from_config(config).walk_revisions(
                  base="000000000001", head="a1c7f4d2e8b9")
              if revision.revision != "000000000001"]


@pytest.mark.parametrize("revision", HISTORICAL, ids=lambda revision: revision.revision)
def test_historical_downgrades_refuse_bootstrap_before_ddl(monkeypatch, revision):
    operations = MagicMock()
    operations.get_bind.return_value.info = {"autocoach_live_baseline": True}
    monkeypatch.setattr(revision.module, "op", operations)
    with pytest.raises(RuntimeError, match="live baseline is retained"):
        revision.module.downgrade()
    assert operations.method_calls == [call.get_bind()]



def test_future_revision_is_outside_both_historical_guard_contracts(tmp_path, monkeypatch):
    directory = tmp_path / "alembic"
    shutil.copytree(BACKEND / "alembic" / "versions", directory / "versions",
                    ignore=shutil.ignore_patterns("__pycache__"))
    future_id = "ffff00000001"
    (directory / "versions" / "future.py").write_text(
        "from alembic import op\nrevision='ffff00000001'\ndown_revision='a1c7f4d2e8b9'\n"
        "def upgrade():\n    op.execute('ALTER TABLE documents ADD COLUMN future text')\n"
        "def downgrade():\n    op.execute('ALTER TABLE documents DROP COLUMN future')\n"
    )
    script = ScriptDirectory(str(directory))
    monkeypatch.setattr(ScriptDirectory, "from_config", lambda configuration: script)
    selected = runpy.run_path(__file__)["HISTORICAL"]
    assert future_id not in {revision.revision for revision in selected}
    assert len(selected) == 16
    # An ordinary future migration executes both directions on a marked database.
    operations = MagicMock()
    operations.get_bind.return_value.info = {"autocoach_live_baseline": True}
    future = script.get_revision(future_id).module
    monkeypatch.setattr(future, "op", operations)
    future.upgrade()
    future.downgrade()
    assert operations.method_calls == [
        call.execute("ALTER TABLE documents ADD COLUMN future text"),
        call.execute("ALTER TABLE documents DROP COLUMN future"),
    ]


@pytest.mark.parametrize("operation,revisions,statement", [
    ("downgrade", "a1c7f4d2e8b9:c4e8b2a1f9d3", "ALTER TABLE public.user_onboarding DROP COLUMN IF EXISTS updated_at;"),
    ("upgrade", "c4e8b2a1f9d3:a1c7f4d2e8b9", "ALTER TABLE public.user_onboarding ADD COLUMN IF NOT EXISTS updated_at"),
])
def test_historical_sql_generation_without_connection(operation, revisions, statement):
    environment = os.environ.copy()
    for name in ("SUPABASE_POOLER_URL", "PGHOST", "PGUSER"):
        environment.pop(name, None)
    environment["DATABASE_URL"] = "postgresql://unused:unused@localhost/postgres"
    result = subprocess.run([sys.executable, "-m", "alembic", operation, revisions, "--sql"],
                            cwd=BACKEND, env=environment, text=True, capture_output=True, timeout=10)
    assert result.returncode == 0, result.stderr
    assert statement in result.stdout
