"""Real PostgreSQL proof for bootstrap, rollback safety and migration failure."""
import importlib.machinery
import importlib.util
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
from urllib.parse import urlsplit

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
import psycopg2
import pytest
from sqlalchemy import create_engine


ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
loader = importlib.machinery.SourceFileLoader("db_check_integration", str(ROOT / "scripts" / "db-check"))
spec = importlib.util.spec_from_loader(loader.name, loader)
db_check = importlib.util.module_from_spec(spec)
loader.exec_module(db_check)
LEGACY_HEAD = "a1c7f4d2e8b9"


@pytest.fixture(scope="module")
def legacy_build(tmp_path_factory):
    """Keep the stage 1 runner's actual chain and frozen shape under test."""
    backend = tmp_path_factory.mktemp("stage1-build") / "backend"
    (backend / "scripts").mkdir(parents=True)
    shutil.copytree(BACKEND / "alembic", backend / "alembic", ignore=shutil.ignore_patterns("__pycache__"))
    config = Config(str(BACKEND / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND / "alembic"))
    allowed = {Path(r.path).name for r in ScriptDirectory.from_config(config).walk_revisions(head=LEGACY_HEAD)}
    for path in (backend / "alembic/versions").glob("*.py"):
        if path.name not in allowed and path.name != "__init__.py":
            path.unlink()
    for name in ("alembic.ini", "production_hosts.txt", "scripts/migrate.py"):
        shutil.copy(BACKEND / name, backend / name)
    return backend


@pytest.fixture(scope="module")
def legacy_database(database, legacy_build):
    # Separate container: historical bootstrap must not restore obsolete grants
    # onto the current schema used by the other integration proofs.
    with db_check.empty_database(storage=False) as url:
        result = runner(url, build=legacy_build)
        assert result.returncode == 0, result.stdout + result.stderr
        yield url


def assert_stage1_shape(actual):
    for key, filename in (("schema", "stage1_public.json"), ("storage", "stage1_storage.json")):
        if actual[key] is None:
            continue
        expected = json.loads((db_check.SCHEMA / filename).read_text())[key]
        # Stage 1's capture predates the added ACL sections; every section that
        # its original proof compared is still compared without normalization.
        assert db_check.diff(expected, {name: actual[key][name] for name in expected}) == []


@pytest.fixture(scope="module")
def database():
    if not shutil.which("docker"):
        pytest.skip("Docker executable is unavailable; local PostgreSQL integration tests require Docker")
    if subprocess.run(["docker", "info"], capture_output=True).returncode:
        pytest.skip("Docker is not running; local PostgreSQL integration tests require Docker")
    with db_check.empty_database() as url:
        result = runner(url)
        assert result.returncode == 0, result.stdout + result.stderr
        yield url


def environment(url):
    env = os.environ.copy()
    env.pop("SUPABASE_POOLER_URL", None)
    env["DATABASE_URL"] = url
    env["PYTHON_DOTENV_DISABLED"] = "1"
    return env


def runner(url, *, build=BACKEND, **overrides):
    env = environment(url)
    env.update(overrides)
    env["PYTHONPATH"] = str(BACKEND)
    return subprocess.run([sys.executable, "scripts/migrate.py"], cwd=build,
                          env=env, text=True, capture_output=True)


def execute(url, sql):
    with psycopg2.connect(url) as connection, connection.cursor() as cursor:
        cursor.execute(sql)
        return cursor.fetchall() if cursor.description else None


def test_bootstrap_matches_live_and_replays_without_change(database):
    result = runner(database)
    assert result.returncode == 0, result.stdout + result.stderr
    before = db_check.fingerprint(database)
    assert before["storage"] is not None
    assert db_check.compare(before) == 0
    assert execute(database, "SELECT version_num FROM public.alembic_version") == [(db_check.HEAD,)]
    for _ in range(2):
        result = runner(database)
        assert result.returncode == 0, result.stdout + result.stderr
        assert db_check.fingerprint(database) == before


def test_database_ahead_of_build_is_skipped_and_untouched(database):
    execute(database, "UPDATE public.alembic_version SET version_num = 'future_revision_not_in_build'")
    try:
        before = db_check.fingerprint(database)
        result = runner(database)
        assert result.returncode == 0, result.stdout + result.stderr
        assert result.stdout.strip() == "database is ahead of this build; migrations skipped"
        assert execute(database, "SELECT version_num FROM public.alembic_version") == [("future_revision_not_in_build",)]
        assert db_check.fingerprint(database) == before
    finally:
        execute(database, f"UPDATE public.alembic_version SET version_num = '{db_check.HEAD}'")


def test_baseline_statements_are_idempotent(legacy_database):
    database = legacy_database
    before = db_check.fingerprint(database)
    config = Config(str(BACKEND / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND / "alembic"))
    baseline = ScriptDirectory.from_config(config).get_revision("000000000001").module
    engine = create_engine(database)
    try:
        with engine.begin() as connection:
            with Operations.context(MigrationContext.configure(connection)):
                baseline.upgrade()
                baseline.upgrade()
    finally:
        engine.dispose()
    assert db_check.fingerprint(database) == before


def test_bootstrap_can_resume_from_a_historical_revision(legacy_database, legacy_build):
    database = legacy_database
    before = db_check.fingerprint(database)
    execute(database, "UPDATE public.alembic_version SET version_num = '361a250772af'")
    try:
        result = runner(database, build=legacy_build)
        assert result.returncode == 0, result.stdout + result.stderr
        assert execute(database, "SELECT version_num FROM public.alembic_version") == [(LEGACY_HEAD,)]
        assert db_check.fingerprint(database) == before
    finally:
        execute(database, f"UPDATE public.alembic_version SET version_num = '{LEGACY_HEAD}'")


def test_stage1_bootstrap_matches_frozen_shape_and_replays(legacy_database, legacy_build):
    before = db_check.fingerprint(legacy_database)
    assert_stage1_shape(before)
    assert execute(legacy_database, "SELECT version_num FROM public.alembic_version") == [(LEGACY_HEAD,)]
    for _ in range(2):
        result = runner(legacy_database, build=legacy_build)
        assert result.returncode == 0, result.stderr
        assert db_check.fingerprint(legacy_database) == before


def test_new_head_can_resume_from_a_historical_revision(database):
    before = db_check.fingerprint(database)
    execute(database, "UPDATE public.alembic_version SET version_num = '361a250772af'")
    result = runner(database)
    assert result.returncode == 0, result.stderr
    assert execute(database, "SELECT version_num FROM public.alembic_version") == [(db_check.HEAD,)]
    assert db_check.fingerprint(database) == before


def test_compare_reads_without_changing_database_or_printing_url(database):
    before = db_check.fingerprint(database)
    env = environment(database)
    env["DB_CHECK_TEST_URL"] = database
    result = subprocess.run([str(ROOT / "scripts" / "db-check"), "compare", "--url-env", "DB_CHECK_TEST_URL"],
                            env=env, text=True, capture_output=True, cwd=ROOT)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.splitlines()[-1] == "schema diff: no differences"
    assert database not in result.stdout + result.stderr
    assert db_check.fingerprint(database) == before


def probe_runner(url, tmp_path, body, **overrides):
    # A pending revision lives in a disposable test checkout, never this build's chain.
    backend = tmp_path / "backend"
    (backend / "scripts").mkdir(parents=True)
    shutil.copytree(BACKEND / "alembic", backend / "alembic", ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("alembic.ini", "production_hosts.txt"):
        shutil.copy(BACKEND / name, backend / name)
    shutil.copy(BACKEND / "scripts" / "migrate.py", backend / "scripts" / "migrate.py")
    (backend / "alembic" / "versions" / "zz_probe.py").write_text(
        "from alembic import op\nrevision='test_probe'\ndown_revision='" + db_check.HEAD +
        "'\ndef upgrade():\n" + "\n".join("    " + line for line in body.splitlines()) +
        "\ndef downgrade():\n    pass\n"
    )
    env = environment(url)
    env.update(overrides)
    env["PYTHONPATH"] = str(BACKEND)
    return subprocess.run([sys.executable, "scripts/migrate.py"], cwd=backend,
                          env=env, text=True, capture_output=True)


def test_runner_returns_nonzero_for_migration_error(database, tmp_path):
    before = db_check.fingerprint(database)
    result = probe_runner(database, tmp_path,
                          'op.execute("SELECT * FROM missing_migration_failure_fixture")')
    assert result.returncode != 0
    assert "migrations failed: ProgrammingError" in result.stderr
    assert execute(database, "SELECT version_num FROM public.alembic_version") == [(db_check.HEAD,)]
    assert db_check.fingerprint(database) == before


@pytest.mark.parametrize("lock,statement,sql", [
    ("2s", "50ms", "SELECT pg_sleep(0.2)"),
    ("20ms", "2s", "ALTER TABLE public.documents ADD COLUMN timeout_probe text"),
])
def test_runner_enforces_session_timeouts(database, tmp_path, lock, statement, sql):
    blocker = psycopg2.connect(database)
    try:
        if lock == "20ms":
            with blocker.cursor() as cursor:
                cursor.execute("LOCK TABLE public.documents IN ACCESS EXCLUSIVE MODE")
        body = (
            f'assert op.get_bind().exec_driver_sql("SHOW lock_timeout").scalar() == "{lock}"\n'
            f'assert op.get_bind().exec_driver_sql("SHOW statement_timeout").scalar() == "{statement}"\n'
            f'op.execute({sql!r})'
        )
        result = probe_runner(database, tmp_path, body,
                              MIGRATION_LOCK_TIMEOUT=lock, MIGRATION_STATEMENT_TIMEOUT=statement)
        assert result.returncode != 0
        assert "migrations failed: OperationalError" in result.stderr, result.stdout + result.stderr
    finally:
        blocker.rollback()
        blocker.close()
    assert execute(database, "SELECT version_num FROM public.alembic_version") == [(db_check.HEAD,)]


@pytest.mark.parametrize("name,value", [
    ("MIGRATION_LOCK_TIMEOUT", "0s"), ("MIGRATION_STATEMENT_TIMEOUT", "garbage"),
])
def test_runner_rejects_unbounded_or_invalid_timeout_before_connecting(name, value):
    result = runner("postgresql://unused:unused@127.0.0.1:1/postgres", **{name: value})
    assert result.returncode != 0
    assert result.stderr.strip() == "migrations failed: ValueError"


def test_runner_applies_both_timeouts_to_the_migration_session(monkeypatch):
    path = BACKEND / "scripts" / "migrate.py"
    spec = importlib.util.spec_from_file_location("migrate_runner", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv("MIGRATION_LOCK_TIMEOUT", "2s")
    monkeypatch.setenv("MIGRATION_STATEMENT_TIMEOUT", "9s")
    def upgrade(config, head):
        assert head == "head"
        assert config.attributes["skip_unknown_revision"] is True
        assert config.attributes["migration_timeouts"] == {"lock_timeout": "2s", "statement_timeout": "9s"}
    monkeypatch.setattr(command, "upgrade", upgrade)
    assert module.main([]) == 0


def test_storage_bootstrap_and_comparison_when_storage_is_available(legacy_database, legacy_build):
    with db_check.empty_database(storage=False) as database:
        result = runner(database, build=legacy_build)
        assert result.returncode == 0, result.stderr
        _assert_storage_bootstrap(database)


def _assert_storage_bootstrap(database):
    # The Postgres image omits the Storage service's migrations. Supply its minimal
    # catalog in this disposable database to exercise the Supabase-only branch.
    # The image reserves storage for supabase_admin; the app's postgres role
    # cannot create fixtures there. Use the disposable container's Unix socket
    # as its administrator, then make the fixture tables belong to the migrator.
    ids = subprocess.check_output(["docker", "ps", "--filter", "name=autocoach-db-check-",
                                   "--format", "{{.ID}}"], text=True).split()
    containers = json.loads(subprocess.check_output(["docker", "inspect", *ids], text=True))
    matches = [c["Id"] for c in containers if any(
        int(mapping["HostPort"]) == urlsplit(database).port
        for mapping in c["NetworkSettings"]["Ports"].get("5432/tcp", [])
    )]
    assert len(matches) == 1
    fixture_sql = """
        CREATE SCHEMA IF NOT EXISTS storage;
        CREATE TABLE storage.buckets (
            id text PRIMARY KEY, name text NOT NULL, public boolean NOT NULL DEFAULT false,
            file_size_limit bigint, allowed_mime_types text[]
        );
        CREATE TABLE storage.objects (id uuid PRIMARY KEY, bucket_id text, name text);
        CREATE FUNCTION storage.foldername(name text) RETURNS text[] LANGUAGE sql IMMUTABLE
            AS $$ SELECT (string_to_array(name, '/'))[1:array_length(string_to_array(name, '/'), 1)-1] $$;
        ALTER TABLE storage.buckets OWNER TO postgres;
        ALTER TABLE storage.objects OWNER TO postgres;
    """
    subprocess.run(["docker", "exec", "--interactive", matches[0], "psql",
                    "--username", "supabase_admin", "--dbname", "postgres", "--set", "ON_ERROR_STOP=1"],
                   input=fixture_sql, text=True, capture_output=True, check=True)
    public_before = db_check.fingerprint(database)["schema"]
    config = Config(str(BACKEND / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND / "alembic"))
    baseline = ScriptDirectory.from_config(config).get_revision("000000000001").module
    engine = create_engine(database)
    try:
        with engine.begin() as connection:
            with Operations.context(MigrationContext.configure(connection)):
                baseline.upgrade()
                baseline.upgrade()
    finally:
        engine.dispose()
    after = db_check.fingerprint(database)
    assert after["schema"] == public_before
    assert after["storage"] is not None
    assert_stage1_shape(after)



def test_real_container_is_removed_when_sigterm_arrives_during_launch(database, monkeypatch):
    real_run = subprocess.run
    launched = []
    def interrupted_run(arguments, **kwargs):
        result = real_run(arguments, **kwargs)
        if arguments[:2] == ["docker", "run"]:
            assert result.returncode == 0
            launched.append(arguments[arguments.index("--name") + 1])
            # The daemon has created the actual container, but empty_database
            # has not received docker run's result yet: the reported leak window.
            signal.raise_signal(signal.SIGTERM)
        return result
    monkeypatch.setattr(db_check.subprocess, "run", interrupted_run)
    try:
        with pytest.raises(SystemExit) as error:
            with db_check.empty_database():
                pytest.fail("interrupted startup must not yield a database")
        assert error.value.code == 128 + signal.SIGTERM
        assert len(launched) == 1
        state = real_run(["docker", "container", "inspect", launched[0]], capture_output=True)
        assert state.returncode != 0, "SIGTERM during launch left the real container running"
    finally:
        for name in launched:
            real_run(["docker", "rm", "--force", "--volumes", name], capture_output=True)


def test_marked_database_refuses_real_downgrade_without_schema_or_revision_change(legacy_database):
    database = legacy_database
    before = db_check.fingerprint(database)
    try:
        result = subprocess.run([sys.executable, "-m", "alembic", "downgrade", "-1"],
                                cwd=BACKEND, env=environment(database), text=True, capture_output=True)
        assert result.returncode != 0
        assert "live baseline is retained" in result.stderr
        assert execute(database, "SELECT version_num FROM public.alembic_version") == [(LEGACY_HEAD,)]
        assert db_check.fingerprint(database) == before
    finally:
        # Restore the disposable fixture even when running this regression on the old code.
        execute(database, "ALTER TABLE public.user_onboarding ADD COLUMN IF NOT EXISTS "
                          "updated_at timestamptz NOT NULL DEFAULT now()")
        execute(database, f"UPDATE public.alembic_version SET version_num = '{LEGACY_HEAD}'")


def test_unmarked_database_retains_legacy_downgrade_and_upgrade_behavior(legacy_database, legacy_build):
    database = legacy_database
    before = db_check.fingerprint(database)
    execute(database, "COMMENT ON TABLE public.alembic_version IS NULL")
    try:
        result = subprocess.run([sys.executable, "-m", "alembic", "downgrade", "-1"],
                                cwd=BACKEND, env=environment(database), text=True, capture_output=True)
        assert result.returncode == 0, result.stderr
        assert execute(database, "SELECT version_num FROM public.alembic_version") == [("c4e8b2a1f9d3",)]
        assert not any(column["table"] == "user_onboarding" and column["column"] == "updated_at"
                       for column in db_check.fingerprint(database)["schema"]["columns"])
        result = runner(database, build=legacy_build)
        assert result.returncode == 0, result.stderr
        assert db_check.fingerprint(database) == before
    finally:
        execute(database, "ALTER TABLE public.user_onboarding ADD COLUMN IF NOT EXISTS "
                          "updated_at timestamptz NOT NULL DEFAULT now()")
        execute(database, f"UPDATE public.alembic_version SET version_num = '{LEGACY_HEAD}'")
        execute(database, "COMMENT ON TABLE public.alembic_version IS 'autocoach:live-baseline-20261224'")


def test_new_head_downgrade_keeps_security_boundary(database):
    before = db_check.fingerprint(database)
    result = subprocess.run([sys.executable, "-m", "alembic", "downgrade", "-1"],
                            cwd=BACKEND, env=environment(database), text=True, capture_output=True)
    assert result.returncode != 0
    assert "redeploy the previous service-role build" in result.stderr
    assert execute(database, "SELECT version_num FROM public.alembic_version") == [(db_check.HEAD,)]
    assert db_check.fingerprint(database) == before


def test_stage2_table_lock_timeout_rolls_back_cleanly(legacy_database):
    import time
    before = db_check.fingerprint(legacy_database)
    blocker = psycopg2.connect(legacy_database)
    try:
        with blocker.cursor() as cursor:
            cursor.execute("LOCK TABLE public.questions IN ACCESS SHARE MODE")
        started = time.monotonic()
        result = runner(legacy_database, MIGRATION_LOCK_TIMEOUT="5s", MIGRATION_STATEMENT_TIMEOUT="60s")
        elapsed = time.monotonic() - started
        assert result.returncode != 0
        assert "migrations failed: OperationalError" in result.stderr
        assert 4.5 <= elapsed < 15
        assert execute(legacy_database, "SELECT version_num FROM public.alembic_version") == [(LEGACY_HEAD,)]
        assert db_check.fingerprint(legacy_database) == before
    finally:
        blocker.rollback()
        blocker.close()
