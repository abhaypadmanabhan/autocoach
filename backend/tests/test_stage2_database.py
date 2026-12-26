"""Stage 2 gates run against the same disposable Supabase Postgres as db-check."""
from concurrent.futures import ThreadPoolExecutor
from importlib.machinery import SourceFileLoader
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
from uuid import uuid4

import psycopg2
from psycopg2 import sql
import pytest

ROOT = Path(__file__).resolve().parents[2]
loader = SourceFileLoader("stage2_db_check", str(ROOT / "scripts/db-check"))
spec = spec_from_loader(loader.name, loader)
db = module_from_spec(spec)
loader.exec_module(db)


@pytest.fixture(scope="module")
def database():
    import shutil
    import subprocess
    if not shutil.which("docker") or subprocess.run(["docker", "info"], capture_output=True).returncode:
        pytest.skip("Docker is not running; Stage 2 needs disposable Supabase Postgres")
    with db.empty_database() as url:
        db.migrate(url)
        yield url


def query(url, statement, params=(), role=None, user=None):
    with psycopg2.connect(url) as conn, conn.cursor() as cur:
        if role:
            cur.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
        if user:
            cur.execute("SELECT set_config('request.jwt.claim.sub', %s, true)", (str(user),))
        cur.execute(statement, params or None)
        return cur.fetchall() if cur.description else []


def rpc(url, name, *args):
    placeholders = sql.SQL(",").join(sql.Placeholder() for _ in args)
    return query(url, sql.SQL("SELECT public.{}({})").format(sql.Identifier(name), placeholders), args)[0][0]


def user(url):
    uid = str(uuid4())
    query(url, "INSERT INTO auth.users(id) VALUES (%s)", (uid,))
    return uid


def parallel(fn, count=10):
    with ThreadPoolExecutor(max_workers=10) as pool:
        return list(pool.map(fn, range(count)))


def test_clients_cannot_read_keys_change_plans_or_write_storage(database):
    assert query(database, "SELECT tablename,policyname FROM pg_policies WHERE schemaname='public' ORDER BY tablename,policyname") == [
        ("user_daily_usage", "usage_select_own"), ("users", "users_select_own")]
    a, b = user(database), user(database)
    for uid in (a, b):
        query(database, "INSERT INTO public.users(id) VALUES (%s)", (uid,))
        query(database, "INSERT INTO public.user_daily_usage(user_id,date) VALUES (%s,current_date)", (uid,))
    tables = query(database, "SELECT tablename FROM pg_tables WHERE schemaname='public'")
    for (table,) in tables:
        if table not in {"users", "user_daily_usage"}:
            with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                query(database, sql.SQL("SELECT * FROM public.{}").format(sql.Identifier(table)), role="authenticated", user=a)
        with pytest.raises(psycopg2.errors.InsufficientPrivilege):
            query(database, sql.SQL("SELECT * FROM public.{}").format(sql.Identifier(table)), role="anon")
    assert query(database, "SELECT id::text FROM public.users", role="authenticated", user=a) == [(a,)]
    assert query(database, "SELECT user_id::text FROM public.user_daily_usage", role="authenticated", user=a) == [(a,)]
    for statement in ("UPDATE public.users SET plan_type='pro'", "UPDATE public.user_daily_usage SET extra_quizzes=50", "INSERT INTO public.user_daily_usage(user_id,date) VALUES (auth.uid(),current_date)"):
        with pytest.raises(psycopg2.errors.InsufficientPrivilege):
            query(database, statement, role="authenticated", user=a)
    functions = query(database, "SELECT p.oid::regprocedure::text,p.proname,oidvectortypes(p.proargtypes) FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='public' AND p.proname LIKE 'stage2_%'")
    assert functions
    for function, name, types in functions:
        assert query(database, "SELECT has_function_privilege('authenticated',%s,'EXECUTE'), has_function_privilege('anon',%s,'EXECUTE'), has_function_privilege('service_role',%s,'EXECUTE')", (function, function, function)) == [(False, False, True)]
        arguments = ",".join(f"NULL::{kind.strip()}" for kind in types.split(",")) if types else ""
        for role in ("authenticated", "anon"):
            with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                query(database, sql.SQL("SELECT public.{}({})").format(sql.Identifier(name), sql.SQL(arguments)), role=role, user=a)
    with pytest.raises(psycopg2.errors.InsufficientPrivilege):
        query(database, "SELECT public.stage2_count(auth.uid(),'quiz',1,current_date,NULL)", role="authenticated", user=a)
    for bucket, path, allowed in (("documents", f"{a}/file.pdf", False), ("avatars", f"{b}/avatar.png", False), ("avatars", f"{a}/avatar.png", True)):
        if allowed:
            query(database, "INSERT INTO storage.objects(bucket_id,name) VALUES (%s,%s)", (bucket, path), role="authenticated", user=a)
        else:
            with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                query(database, "INSERT INTO storage.objects(bucket_id,name) VALUES (%s,%s)", (bucket, path), role="authenticated", user=a)
    with pytest.raises(psycopg2.errors.InsufficientPrivilege):
        query(database, "UPDATE storage.objects SET name=%s WHERE bucket_id='avatars' AND name=%s", (f"{b}/avatar.png", f"{a}/avatar.png"), role="authenticated", user=a)


def test_all_public_objects_deny_client_privileges(database):
    """A later migration cannot quietly restore a client grant on any object."""
    tables = query(database, "SELECT c.oid,c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind IN ('r','p','v','m','f')")
    for role in ("anon", "authenticated"):
        for oid, name in tables:
            for privilege in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE", "REFERENCES", "TRIGGER", "MAINTAIN"):
                expected = role == "authenticated" and name in {"users", "user_daily_usage"} and privilege == "SELECT"
                assert query(database, "SELECT has_table_privilege(%s,%s,%s)", (role, oid, privilege)) == [(expected,)], (role, name, privilege)
            for privilege in ("SELECT", "INSERT", "UPDATE", "REFERENCES"):
                expected = role == "authenticated" and name in {"users", "user_daily_usage"} and privilege == "SELECT"
                assert query(database, "SELECT has_any_column_privilege(%s,%s,%s)", (role, oid, privilege)) == [(expected,)], (role, name, privilege)
        sequences = query(database, "SELECT c.oid,c.relname FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace WHERE n.nspname='public' AND c.relkind='S'")
        for oid, name in sequences:
            assert query(database, "SELECT has_sequence_privilege(%s,%s,'SELECT,UPDATE,USAGE')", (role, oid)) == [(False,)], (role, name)
        functions = query(database, "SELECT p.oid,p.proname FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace WHERE n.nspname='public' AND p.prokind IN ('f','p')")
        for oid, name in functions:
            assert query(database, "SELECT has_function_privilege(%s,%s,'EXECUTE')", (role, oid)) == [(False,)], (role, name)


def test_future_objects_have_no_client_grants_and_fingerprint_detects_drift(database):
    query(database, "CREATE TABLE public.stage2_future (id int); CREATE FUNCTION public.stage2_future() RETURNS int LANGUAGE sql AS 'SELECT 1'; CREATE SEQUENCE public.stage2_future_seq")
    try:
        for role in ("anon", "authenticated"):
            with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                query(database, "SELECT * FROM public.stage2_future", role=role)
            with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                query(database, "SELECT public.stage2_future()", role=role)
            with pytest.raises(psycopg2.errors.InsufficientPrivilege):
                query(database, "SELECT nextval('public.stage2_future_seq')", role=role)
        before = db.fingerprint(database)["schema"]
        query(database, "GRANT EXECUTE ON FUNCTION public.stage2_future() TO authenticated; ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT EXECUTE ON FUNCTIONS TO authenticated")
        changes = db.diff(before, db.fingerprint(database)["schema"])
        assert any(line.startswith("function_grants: stage2_future.") for line in changes)
        assert any(line.startswith("default_privileges:") for line in changes)
    finally:
        query(database, "ALTER DEFAULT PRIVILEGES IN SCHEMA public REVOKE EXECUTE ON FUNCTIONS FROM authenticated; DROP FUNCTION public.stage2_future(); DROP TABLE public.stage2_future; DROP SEQUENCE public.stage2_future_seq")


def test_migration_is_idempotent(database):
    import runpy
    migration = runpy.run_path(str(ROOT / "backend/alembic/versions/b7d2e9f1a603_stage2_foundation.py"))
    before = db.fingerprint(database)
    for _ in range(2):
        query(database, migration["SQL"])
        query(database, migration["STORAGE_SQL"])
        assert db.fingerprint(database) == before


@pytest.mark.parametrize("key,extra,expected", [("quiz", 0, 5), ("quiz", 2, 7), ("review", 0, 5), ("upload", 0, 5)])
def test_counter_last_unit_is_atomic(database, key, extra, expected):
    uid = user(database)
    query(database, "INSERT INTO public.user_daily_usage(user_id,date,extra_quizzes) VALUES (%s,'2026-12-25',%s)", (uid, extra))
    results = parallel(lambda _: rpc(database, "stage2_count", uid, key, 1, "2026-12-25", None))
    assert sum(r["allowed"] for r in results) == expected
    if key == "quiz":
        assert query(database, "SELECT quizzes_used FROM public.user_daily_usage WHERE user_id=%s AND date='2026-12-25'", (uid,)) == [(expected,)]
    rpc(database, "stage2_give_back", uid, key, 100, "2026-12-25")
    assert rpc(database, "stage2_count", uid, key, 1, "2026-12-25", None)["count"] == 1


def test_money_parallel_reserves_draws_settles_and_alerts(database):
    uid = user(database)
    query(database, "UPDATE public.plan_limits SET value=0.01 WHERE plan='service' AND key='model_budget_usd_month'")
    results = parallel(lambda n: rpc(database, "stage2_spend_reserve", uid, "quiz", str(n), "0.004", 7200))
    accepted = [r for r in results if r["allowed"]]
    assert len(accepted) == 2
    assert sum(r.get("alert50", False) for r in results) == 1
    assert sum(r.get("alert80", False) for r in results) == 1
    rid = accepted[0]["id"]
    assert query(database, "SELECT stopped_at IS NOT NULL FROM public.model_months") == [(True,)]
    draws = parallel(lambda _: rpc(database, "stage2_spend_draw", rid, "0.001"), 5)
    assert sum(d["allowed"] for d in draws) == 4
    accepted_draws = [d for d in draws if d["allowed"]]
    assert not rpc(database, "stage2_spend_settle", rid, accepted_draws[0]["draw_id"], "0.002")["allowed"]
    assert rpc(database, "stage2_spend_close", rid) is False
    settlements = parallel(lambda n: rpc(database, "stage2_spend_settle", rid, accepted_draws[n % 4]["draw_id"], "0.0005"), 5)
    assert sum(r["allowed"] for r in settlements) == 4
    assert rpc(database, "stage2_spend_settle", rid, next(d["draw_id"] for d in draws if d["allowed"]), "0.001")["allowed"] is False
    rpc(database, "stage2_spend_close", rid)
    assert rpc(database, "stage2_spend_reserve", uid, "quiz", "after-close", "0.002", 7200)["allowed"]
    assert query(database, "SELECT spent <= reserved AND reserved <= budget FROM public.model_months") == [(True,)]
    query(database, "UPDATE public.plan_limits SET value=15 WHERE plan='service' AND key='model_budget_usd_month'")


def test_money_expiry_keeps_outstanding_draws_encumbered(database):
    uid = user(database)
    grant = rpc(database, "stage2_spend_reserve", uid, "test", "expiry", "0.001", 7200)
    rid = grant["id"]
    draw = rpc(database, "stage2_spend_draw", rid, "0.001")
    query(database, "UPDATE public.spend_reservations SET expires_at=now()-interval '1 second' WHERE id=%s", (rid,))
    rpc(database, "stage2_spend_expire")
    assert query(database, "SELECT status FROM public.spend_reservations WHERE id=%s", (rid,)) == [("open",)]
    assert rpc(database, "stage2_spend_settle", rid, draw["draw_id"], "0")["allowed"]
    assert rpc(database, "stage2_spend_expire") >= 1
    assert query(database, "SELECT status FROM public.spend_reservations WHERE id=%s", (rid,)) == [("closed",)]


def test_storage_parallel_grants_owner_path_replay_and_expiry(database):
    uid, other = user(database), user(database)
    query(database, "INSERT INTO public.documents(user_id,filename,file_type,file_size,file_path) VALUES (%s,'old.pdf','pdf',%s,'old')", (uid, 240 * 1048576))
    query(database, "UPDATE public.plan_limits SET value=10 WHERE plan='free' AND key='documents'")
    def authorize(n):
        gid = str(uuid4())
        return rpc(database, "stage2_upload_authorize", uid, gid, f"{uid}/{gid}/file.pdf", 8 * 1048576, True, None)
    results = parallel(authorize, 2)
    assert sum(r["allowed"] for r in results) == 1
    grant = next(r for r in results if r["allowed"])
    assert not rpc(database, "stage2_upload_complete", other, grant["id"], grant["file_path"], None)["allowed"]
    assert not rpc(database, "stage2_upload_complete", uid, grant["id"], "wrong.pdf", None)["allowed"]
    assert rpc(database, "stage2_upload_complete", uid, grant["id"], grant["file_path"], None)["allowed"]
    assert not rpc(database, "stage2_upload_complete", uid, grant["id"], grant["file_path"], None)["allowed"]
    # A used grant without a document still reserves bytes until cleanup.
    assert not authorize(3)["allowed"]
    query(database, "UPDATE public.upload_grants SET expires_at=now()-interval '1 second' WHERE user_id=%s", (uid,))
    assert grant["file_path"] in rpc(database, "stage2_upload_expire")
    assert authorize(4)["allowed"]
    query(database, "UPDATE public.plan_limits SET value=2 WHERE plan='free' AND key='documents'")


def test_upload_consent_limits_refund_and_chunk_budgets(database):
    uid = user(database)
    def authorize(consent=False):
        gid = str(uuid4())
        return rpc(database, "stage2_upload_authorize", uid, gid, f"{uid}/{gid}/file.pdf", 1024, consent, None)
    assert authorize()["error"] == "consent_required"
    query(database, "UPDATE public.plan_limits SET value=0 WHERE plan='service' AND key='stored_bytes'")
    assert authorize(True)["scope"] == "service"
    assert query(database, "SELECT used FROM public.usage_counters WHERE user_id=%s AND key='upload'", (uid,)) == [(0,)]
    assert query(database, "SELECT count(*) FROM public.upload_consents WHERE user_id=%s", (uid,)) == [(1,)]
    query(database, "UPDATE public.plan_limits SET value=838860800 WHERE plan='service' AND key='stored_bytes'")
    assert authorize()["allowed"]
    query(database, "INSERT INTO public.documents(user_id,filename,file_type,file_size,file_path,chunk_count) VALUES (%s,'old.pdf','pdf',1,%s,10000)", (uid, str(uuid4())))
    assert rpc(database, "stage2_chunks_room", uid, 1, None)["scope"] == "user"
    query(database, "UPDATE public.plan_limits SET value=0 WHERE plan='service' AND key='stored_chunks'")
    assert not rpc(database, "stage2_chunks_room", user(database), 1, None)["allowed"]
    query(database, "UPDATE public.plan_limits SET value=100000 WHERE plan='service' AND key='stored_chunks'")


def test_shared_rate_limit_and_old_usage_statements(database):
    key = str(uuid4())
    results = parallel(lambda _: rpc(database, "stage2_rate_check", key, 30, 60), 40)
    assert sum(r["allowed"] for r in results) == 30
    uid = user(database)
    query(database, "INSERT INTO public.user_daily_usage(user_id,date) VALUES (%s,current_date) ON CONFLICT (user_id,date) DO NOTHING", (uid,), role="service_role")
    assert query(database, "SELECT quizzes_used FROM public.user_daily_usage WHERE user_id=%s AND date=current_date", (uid,), role="service_role") == [(0,)]
    query(database, "UPDATE public.user_daily_usage SET quizzes_used=1 WHERE user_id=%s AND date=current_date AND quizzes_used=0", (uid,), role="service_role")
    assert query(database, "SELECT quizzes_used FROM public.user_daily_usage WHERE user_id=%s", (uid,), role="service_role") == [(1,)]
