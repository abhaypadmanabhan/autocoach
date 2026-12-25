"""Exercise env.py with a connection sentinel: refusal must precede connecting."""
from argparse import Namespace
from pathlib import Path
import os
import runpy
import subprocess
import sys
import tomllib
from urllib.parse import quote
from unittest.mock import MagicMock

from alembic import command, context
from alembic.config import Config
import pytest
import sqlalchemy


BACKEND = Path(__file__).resolve().parents[1]


def run_environment(monkeypatch, host, railway_environment=None, operation=command.upgrade, pooler_url=None, predeploy=False, pg_env=None):
    monkeypatch.syspath_prepend(str(BACKEND))
    for name in ("PGHOST", "PGUSER"):
        monkeypatch.delenv(name, raising=False)
    for name, value in (pg_env or {}).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("DATABASE_URL", f"postgresql://unused:unused@{host}/postgres")
    monkeypatch.delenv("SUPABASE_POOLER_URL", raising=False)
    if pooler_url:
        monkeypatch.setenv("SUPABASE_POOLER_URL", pooler_url)
    monkeypatch.setenv("PYTHON_DOTENV_DISABLED", "1")
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_NAME", raising=False)
    if railway_environment:
        monkeypatch.setenv("RAILWAY_ENVIRONMENT_NAME", railway_environment)
    # env.py configures process logging; isolate that side effect from the app suite.
    monkeypatch.setattr("logging.config.fileConfig", lambda *args, **kwargs: None)
    config = Config(str(BACKEND / "alembic.ini"))
    config.attributes["predeploy"] = predeploy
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
    connect, run = run_environment(monkeypatch, host, railway_environment, operation,
                                   predeploy=railway_environment == "production")
    with pytest.raises(RuntimeError, match="connection attempted"):
        run()
    connect.assert_called_once()


PRODUCTION_REF = "mzvpuuadfyspnkospztm"
POOLER_HOST = "aws-0-test.pooler.supabase.com"
POOLER_USER = "recognisable_migration_user." + PRODUCTION_REF
POOLER_PASSWORD = "RecognisableFakePassword@NeverPrint"
POOLER_URL = f"postgresql://{POOLER_USER}:{quote(POOLER_PASSWORD, safe='')}@{POOLER_HOST}:5432/postgres"


@pytest.mark.parametrize("railway_environment", [None, "staging"])
def test_production_pooler_refused_before_connection_without_identity_output(monkeypatch, capsys, railway_environment):
    connect, run = run_environment(monkeypatch, "localhost", railway_environment,
                                   pooler_url=POOLER_URL)
    with pytest.raises(SystemExit) as error:
        run()
    assert error.value.code == 1
    connect.assert_not_called()
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err == f"{POOLER_HOST} production project\n"
    for private_value in (POOLER_USER, PRODUCTION_REF, POOLER_PASSWORD, quote(POOLER_PASSWORD, safe="")):
        assert private_value not in output.out + output.err


@pytest.mark.parametrize("username,railway_environment", [
    (POOLER_USER, "production"),
    ("postgres.other_project_ref", None),
])
def test_pooler_production_on_railway_and_other_project_on_same_host_are_allowed(monkeypatch, username, railway_environment):
    url = f"postgresql://{username}:unused@{POOLER_HOST}:5432/postgres"
    connect, run = run_environment(monkeypatch, "localhost", railway_environment, pooler_url=url,
                                   predeploy=railway_environment == "production")
    with pytest.raises(RuntimeError, match="connection attempted"):
        run()
    connect.assert_called_once()


def test_predeploy_runner_uses_pooler_guard_and_redacted_refusal():
    # A reserved invalid hostname keeps even the old, broken build away from any hosted DB.
    host = "aws-0-test.pooler.invalid"
    env = os.environ.copy()
    env.pop("RAILWAY_ENVIRONMENT_NAME", None)
    env["DATABASE_URL"] = "postgresql://unused:unused@localhost/postgres"
    env["SUPABASE_POOLER_URL"] = POOLER_URL.replace(POOLER_HOST, host)
    result = subprocess.run([sys.executable, "scripts/migrate.py"], cwd=BACKEND,
                            env=env, text=True, capture_output=True, timeout=10)
    assert result.returncode == 1
    assert result.stdout == ""
    assert result.stderr == f"{host} production project\n"
    for private_value in (POOLER_USER, PRODUCTION_REF, POOLER_PASSWORD, quote(POOLER_PASSWORD, safe="")):
        assert private_value not in result.stdout + result.stderr


@pytest.mark.parametrize("railway_environment,predeploy", [
    ("production", False), (None, True), ("staging", True),
])
def test_production_requires_both_predeploy_intent_and_production_environment(monkeypatch, railway_environment, predeploy):
    connect, run = run_environment(monkeypatch, "localhost", railway_environment,
                                   pooler_url=POOLER_URL, predeploy=predeploy)
    with pytest.raises(SystemExit) as error:
        run()
    assert error.value.code == 1
    connect.assert_not_called()


@pytest.mark.parametrize("password", ["Aa1@Bb2/Cc3", "Aa1@Bb2?Cc3", "SecretPartOne@SecretPartTwo"])
def test_unescaped_at_password_fragment_never_reaches_refusal(monkeypatch, capsys, password):
    url = f"postgresql://{POOLER_USER}:{password}@{POOLER_HOST}:5432/postgres"
    connect, run = run_environment(monkeypatch, "localhost", pooler_url=url)
    with pytest.raises(SystemExit):
        run()
    connect.assert_not_called()
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err == "unreadable host\n"
    assert password.lower() not in output.err.lower()
    assert POOLER_USER not in output.err


@pytest.mark.parametrize("url,pg_env", [
    (f"postgresql://postgres:unused@/postgres?host=db.{PRODUCTION_REF}.invalid", {}),
    (f"postgresql://{POOLER_HOST}/postgres?user=postgres.{PRODUCTION_REF}&password=unused", {}),
    (f"postgresql://postgres:unused@{POOLER_HOST}/postgres?options=reference%3D{PRODUCTION_REF}", {}),
    ("postgresql:///postgres", {"PGHOST": POOLER_HOST, "PGUSER": "postgres." + PRODUCTION_REF}),
    ("postgresql:///postgres", {"PGHOST": "db." + PRODUCTION_REF + ".invalid"}),
])
def test_libpq_query_and_environment_targets_cannot_bypass_guard(monkeypatch, url, pg_env):
    connect, run = run_environment(monkeypatch, "localhost", pooler_url=url, pg_env=pg_env)
    with pytest.raises(SystemExit):
        run()
    connect.assert_not_called()


def test_railway_predeploy_command_requires_explicit_intent():
    configuration = tomllib.loads((BACKEND.parent / "railway.toml").read_text())
    assert configuration["deploy"]["preDeployCommand"] == ["python scripts/migrate.py --predeploy"]


def test_predeploy_runner_argument_sets_intent_only_when_given(monkeypatch):
    from scripts import migrate
    for arguments, expected in (([], False), (["--predeploy"], True)):
        def upgrade(config, head):
            assert config.attributes.get("predeploy", False) is expected
        monkeypatch.setattr(command, "upgrade", upgrade)
        assert migrate.main(arguments) == 0



def test_unreadable_url_matches_production_identifier_anywhere_without_parsing_it(monkeypatch, capsys):
    url = f"postgresql://unused:Aa1@Bb2/{PRODUCTION_REF}@{POOLER_HOST}/postgres"
    connect, run = run_environment(monkeypatch, "localhost", pooler_url=url)
    with pytest.raises(SystemExit):
        run()
    connect.assert_not_called()
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err == "unreadable host\n"
