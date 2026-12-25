"""Exercise env.py with a connection sentinel: refusal must precede connecting."""
from argparse import Namespace
from pathlib import Path
import runpy
from unittest.mock import MagicMock

from alembic import command, context
from alembic.config import Config
import pytest
import sqlalchemy


BACKEND = Path(__file__).resolve().parents[1]


def run_environment(monkeypatch, host, railway_environment=None, operation=command.upgrade):
    monkeypatch.syspath_prepend(str(BACKEND))
    monkeypatch.setenv("DATABASE_URL", f"postgresql://unused:unused@{host}/postgres")
    monkeypatch.delenv("SUPABASE_POOLER_URL", raising=False)
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_NAME", raising=False)
    if railway_environment:
        monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", railway_environment)
    # env.py configures process logging; isolate that side effect from the app suite.
    monkeypatch.setattr("logging.config.fileConfig", lambda *args, **kwargs: None)
    config = Config(str(BACKEND / "alembic.ini"))
    config.cmd_opts = Namespace(cmd=(operation, [], {}))
    monkeypatch.setattr(context, "config", config, raising=False)
    monkeypatch.setattr(context, "is_offline_mode", lambda: False)
    connect = MagicMock(side_effect=RuntimeError("connection attempted"))
    monkeypatch.setattr(sqlalchemy, "engine_from_config", connect)
    return connect, lambda: runpy.run_path(str(BACKEND / "alembic" / "env.py"))


def test_laptop_production_refused_before_connection(monkeypatch, capsys):
    connect, run = run_environment(monkeypatch, "db.mzvpuuadfyspnkospztm.supabase.co")
    with pytest.raises(SystemExit) as error:
        run()
    assert error.value.code == 1
    connect.assert_not_called()
    assert capsys.readouterr().err.strip() == "db.mzvpuuadfyspnkospztm.supabase.co"


@pytest.mark.parametrize("host,railway_environment,operation", [
    ("db.mzvpuuadfyspnkospztm.supabase.co", "production", command.upgrade),
    ("localhost", None, command.upgrade),
    ("db.mzvpuuadfyspnkospztm.supabase.co", None, command.current),
])
def test_allowed_paths_reach_connection(monkeypatch, host, railway_environment, operation):
    connect, run = run_environment(monkeypatch, host, railway_environment, operation)
    with pytest.raises(RuntimeError, match="connection attempted"):
        run()
    connect.assert_called_once()
