"""Review regressions: delayed work, shared budgets and each mutation target."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
import runpy
import threading
import time
from uuid import uuid4

import psycopg2
import pytest

from tests.test_stage2_database import ROOT, db, query, rpc, user

MIGRATION = ROOT / "backend/alembic/versions/b7d2e9f1a603_stage2_foundation.py"


@pytest.fixture(scope="module")
def database():
    import shutil
    import subprocess
    if not shutil.which("docker") or subprocess.run(["docker", "info"], capture_output=True).returncode:
        pytest.skip("Docker is not running; Stage 2 regressions need disposable Postgres")
    with db.empty_database() as url:
        db.migrate(url)
        yield url


@pytest.fixture
def clean(database):
    query(database, "TRUNCATE public.users,public.documents,public.user_daily_usage,public.plan_limits,public.usage_counters,public.model_months,public.spend_reservations,public.spend_draws,public.shared_rate_windows,public.upload_consents,public.upload_grants,public.account_deletions CASCADE")
    query(database, runpy.run_path(str(MIGRATION))["SQL"])
    query(database, runpy.run_path(str(MIGRATION))["STORAGE_SQL"])
    return database


def authorize(url, uid, size=1000, consent=True, cost=None):
    gid = str(uuid4())
    args = [uid, gid, f"{uid}/{gid}/f.pdf", size, consent, None]
    if cost is not None:
        args.append(cost)
    return rpc(url, "stage2_upload_authorize", *args)


def document(url, uid, path, size=1000):
    return query(url, "INSERT INTO public.documents(user_id,filename,file_type,file_size,file_path) VALUES (%s,'f.pdf','pdf',%s,%s) RETURNING id::text", (uid, size, path))[0][0]


def reserve(url, uid, ref="ref", amount="1", ttl=7200):
    return rpc(url, "stage2_spend_reserve", uid, "quiz", ref, amount, ttl)


def ready_race(url, count, call):
    connections = [psycopg2.connect(url) for _ in range(count)]
    barrier = threading.Barrier(count)
    def run(n):
        with connections[n] as conn, conn.cursor() as cur:
            barrier.wait(timeout=10)
            return call(cur, n)
    try:
        with ThreadPoolExecutor(count) as pool:
            return list(pool.map(run, range(count)))
    finally:
        for conn in connections:
            conn.close()


def delay_updates(url, table):
    # Widen the real SQL race so removing the lock is consistently observable.
    query(url, f"CREATE OR REPLACE FUNCTION public.stage2_test_delay() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN PERFORM pg_sleep(0.03); RETURN NEW; END $$; CREATE TRIGGER stage2_test_delay BEFORE UPDATE ON public.{table} FOR EACH ROW EXECUTE FUNCTION public.stage2_test_delay()")


def test_expired_ref_can_reserve_again_and_draw_extends_expiry(clean):
    uid = user(clean)
    first = reserve(clean, uid)
    query(clean, "UPDATE public.spend_reservations SET expires_at=now()+interval '1 minute' WHERE id=%s", (first["id"],))
    assert rpc(clean, "stage2_spend_draw", first["id"], "0.01")["allowed"]
    assert query(clean, "SELECT expires_at>now()+interval '119 minutes' FROM public.spend_reservations WHERE id=%s", (first["id"],)) == [(True,)]
    query(clean, "UPDATE public.spend_reservations SET expires_at=now()-interval '1 second' WHERE id=%s", (first["id"],))
    second = reserve(clean, uid)
    assert second["allowed"] and second["id"] != first["id"]
    assert query(clean, "SELECT status FROM public.spend_reservations WHERE id=%s", (first["id"],)) == [("closed",)]


def test_draw_after_expiry_is_refused(clean):
    first = reserve(clean, user(clean))
    query(clean, "UPDATE public.spend_reservations SET expires_at=now()-interval '1 second' WHERE id=%s", (first["id"],))
    assert not rpc(clean, "stage2_spend_draw", first["id"], "0.01")["allowed"]


def test_expiry_charges_open_draws_at_ceiling_and_releases_unused(clean):
    first = reserve(clean, user(clean), amount="1")
    drawn = rpc(clean, "stage2_spend_draw", first["id"], "0.001")
    query(clean, "UPDATE public.spend_reservations SET expires_at=now()-interval '10 days' WHERE id=%s", (first["id"],))
    assert rpc(clean, "stage2_spend_expire") == 1
    assert rpc(clean, "stage2_spend_expire") == 0
    assert query(clean, "SELECT spent::text,reserved::text FROM public.model_months") == [("0.001", "0.001")]
    assert query(clean, "SELECT actual::text,created_at IS NOT NULL FROM public.spend_draws WHERE id=%s", (drawn["draw_id"],)) == [("0.001", True)]


def test_settlement_over_ceiling_records_maximum_once(clean):
    first = reserve(clean, user(clean))
    drawn = rpc(clean, "stage2_spend_draw", first["id"], "0.01")
    result = rpc(clean, "stage2_spend_settle", first["id"], drawn["draw_id"], "0.0101")
    assert result["allowed"] and result["over"]
    assert query(clean, "SELECT spent::text,drawn::text FROM public.spend_reservations WHERE id=%s", (first["id"],)) == [("0.01", "0.00")]
    assert not rpc(clean, "stage2_spend_settle", first["id"], drawn["draw_id"], "0.0101")["allowed"]
    assert rpc(clean, "stage2_spend_close", first["id"])


def test_new_reservation_sweeps_expired_work_first(clean):
    query(clean, "UPDATE public.plan_limits SET value=1 WHERE plan='service' AND key='model_budget_usd_month'")
    first = reserve(clean, user(clean))
    query(clean, "UPDATE public.spend_reservations SET expires_at=now()-interval '1 day' WHERE id=%s", (first["id"],))
    assert reserve(clean, user(clean))["allowed"]


def test_ten_users_share_one_upload_slot(clean):
    users = [user(clean) for _ in range(10)]
    query(clean, "UPDATE public.plan_limits SET value=1000 WHERE key IN ('upload','documents'); UPDATE public.plan_limits SET value=1000 WHERE plan='service' AND key='stored_bytes'")
    query(clean, "CREATE FUNCTION public.stage2_test_insert_delay() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN PERFORM pg_sleep(0.03); RETURN NEW; END $$; CREATE TRIGGER stage2_test_insert_delay BEFORE INSERT ON public.upload_grants FOR EACH ROW EXECUTE FUNCTION public.stage2_test_insert_delay()")
    try:
        for _ in range(4):
            query(clean, "DELETE FROM public.upload_grants")
            def call(cur, n):
                gid = str(uuid4())
                cur.execute("SELECT public.stage2_upload_authorize(%s,%s,%s,1000,true,NULL)", (users[n], gid, f"{users[n]}/{gid}/f.pdf"))
                return cur.fetchone()[0]["allowed"]
            assert sum(ready_race(clean, 10, call)) == 1
    finally:
        query(clean, "DROP TRIGGER stage2_test_insert_delay ON public.upload_grants; DROP FUNCTION public.stage2_test_insert_delay()")


def test_one_account_keeps_its_five_most_recent_quiz_reservations(clean):
    uid, other = user(clean), user(clean)
    query(clean, "UPDATE public.plan_limits SET value=30 WHERE plan='service' AND key='model_budget_usd_month'")
    open_refs = "SELECT ref FROM public.spend_reservations WHERE user_id=%s AND status='open' ORDER BY ref"
    age = "UPDATE public.spend_reservations SET created_at=now()-interval '3 minutes' WHERE user_id=%s"
    assert reserve(clean, other, "theirs", "1")["allowed"]
    ids = [reserve(clean, uid, f"quiz-{n}", "3", ttl=3600 + n)["id"] for n in range(5)]
    query(clean, age, (uid,))
    query(clean, age, (other,))
    # The least recently used one has a call in flight: it is never closed under that call.
    assert rpc(clean, "stage2_spend_draw", ids[0], "0.5")["allowed"]
    query(clean, "UPDATE public.spend_reservations SET expires_at=now()+interval '3600 seconds' WHERE id=%s", (ids[0],))
    assert reserve(clean, uid, "quiz-5", "3", ttl=9000) == {"allowed": False}
    # Once it is idle again, a further start closes it at what it spent; the other four and the stranger's stay.
    draw_id = query(clean, "SELECT id::text FROM public.spend_draws WHERE reservation_id=%s", (ids[0],))[0][0]
    rpc(clean, "stage2_spend_settle", ids[0], draw_id, "0.1")
    query(clean, "UPDATE public.spend_reservations SET expires_at=now()+interval '3600 seconds' WHERE id=%s", (ids[0],))
    assert reserve(clean, uid, "quiz-5", "3", ttl=9000)["allowed"]
    assert query(clean, open_refs, (uid,)) == [("quiz-1",), ("quiz-2",), ("quiz-3",), ("quiz-4",), ("quiz-5",)]
    assert query(clean, open_refs, (other,)) == [("theirs",)]
    assert query(clean, "SELECT reserved, spent FROM public.model_months") == [(Decimal("16.1"), Decimal("0.1"))]
    # Another feature is left alone, and the closed quiz reserves again when it is resumed (closing the next oldest).
    assert rpc(clean, "stage2_spend_reserve", uid, "ingest", "doc", "0.2", 7200)["allowed"]
    query(clean, age, (uid,))
    assert reserve(clean, uid, "quiz-0", "3", ttl=9500)["allowed"]
    assert query(clean, open_refs, (uid,)) == [("doc",), ("quiz-0",), ("quiz-2",), ("quiz-3",), ("quiz-4",), ("quiz-5",)]


def test_a_started_quiz_keeps_its_money_when_the_account_starts_two_more_and_the_month_fills(clean):
    uid, other = user(clean), user(clean)
    query(clean, "UPDATE public.plan_limits SET value=3 WHERE plan='service' AND key='model_budget_usd_month'")
    original = reserve(clean, uid, "started-quiz", "1")
    draw = rpc(clean, "stage2_spend_draw", original["id"], "0.1")
    assert rpc(clean, "stage2_spend_settle", original["id"], draw["draw_id"], "0.1")["allowed"]
    assert reserve(clean, uid, "recent-quiz", "1", ttl=9000)["allowed"]
    query(clean, "UPDATE public.spend_reservations SET created_at=now()-interval '3 minutes' WHERE id=%s", (original["id"],))
    assert reserve(clean, uid, "new-quiz", "1", ttl=10000)["allowed"]
    assert rpc(clean, "stage2_spend_reserve", other, "test", "other-work", "0.9", 7200) == {"allowed": False}
    assert query(clean, "SELECT status, spent FROM public.spend_reservations WHERE id=%s", (original["id"],)) == [("open", Decimal("0.1"))]
    assert reserve(clean, uid, "started-quiz", "1")["id"] == original["id"]
    assert rpc(clean, "stage2_spend_draw", original["id"], "0.5")["allowed"]


def test_starts_made_together_hold_five_quiz_reservations_at_most(clean):
    uid = user(clean)
    query(clean, "UPDATE public.plan_limits SET value=100 WHERE plan='service' AND key='model_budget_usd_month'")
    answers = [reserve(clean, uid, f"quiz-{n}", "3", ttl=3600 + n)["allowed"] for n in range(8)]
    # A reservation under two minutes old is still being started, so the sixth to eighth are refused.
    assert answers == [True] * 5 + [False] * 3
    open_refs = "SELECT ref FROM public.spend_reservations WHERE user_id=%s AND status='open' ORDER BY ref"
    assert query(clean, open_refs, (uid,)) == [(f"quiz-{n}",) for n in range(5)]
    assert query(clean, "SELECT reserved, stopped_at FROM public.model_months") == [(15, None)]


def test_the_cap_of_five_counts_reservations_still_open_from_last_month(clean):
    uid = user(clean)
    query(clean, "UPDATE public.plan_limits SET value=100 WHERE plan='service' AND key='model_budget_usd_month'")
    for n in range(5):
        held = reserve(clean, uid, f"previous-{n}", "1", ttl=3600 + n)
        if n:
            assert rpc(clean, "stage2_spend_draw", held["id"], "0.1")["allowed"]
    # The state just after midnight UTC on the first: last month's reservations are still inside their lease.
    query(clean, """INSERT INTO public.model_months(month,budget,reserved)
        SELECT (month-interval '1 month')::date,budget,reserved FROM public.model_months;
        UPDATE public.spend_reservations SET month=(month-interval '1 month')::date, created_at=now()-interval '3 minutes',
          expires_at=now()+interval '1 hour'+(right(ref,1)||' seconds')::interval;
        UPDATE public.model_months SET reserved=0 WHERE month=date_trunc('month',now() AT TIME ZONE 'UTC')::date""")
    # The idle one from last month is closed in its own month; the four busy ones cannot be, so only one start fits.
    assert reserve(clean, uid, "current-0", "1")["allowed"]
    assert reserve(clean, uid, "current-1", "1") == {"allowed": False}
    counts = "SELECT count(*) FROM public.spend_reservations WHERE user_id=%s AND feature='quiz' AND status='open'"
    assert query(clean, counts, (uid,)) == [(5,)]
    assert query(clean, "SELECT reserved FROM public.model_months ORDER BY month") == [(4,), (1,)]


def test_starts_with_calls_in_flight_hold_five_quiz_reservations_at_most(clean):
    uid = user(clean)
    query(clean, "UPDATE public.plan_limits SET value=100 WHERE plan='service' AND key='model_budget_usd_month'")
    for n in range(5):
        held = reserve(clean, uid, f"busy-{n}", "3")
        assert held["allowed"]
        assert query(clean, "SELECT public.stage2_spend_draw(%s,1)", (held["id"],))[0][0]["allowed"]
    assert reserve(clean, uid, "busy-5", "3") == {"allowed": False}
    assert query(clean, "SELECT count(*), sum(reserved) FROM public.spend_reservations WHERE user_id=%s AND status='open'", (uid,)) == [(5, 15)]
    assert query(clean, "SELECT reserved, stopped_at FROM public.model_months") == [(15, None)]
    assert reserve(clean, user(clean), "other-student", "3")["allowed"]


def test_reserve_row_lock_keeps_contention_a_refusal_not_an_error(clean):
    query(clean, "UPDATE public.plan_limits SET value=0.01 WHERE plan='service' AND key='model_budget_usd_month'")
    uid = user(clean)
    delay_updates(clean, "model_months")
    # Seed the month before the race; an INSERT conflict must not hide the lock bug.
    seed = reserve(clean, uid, "seed", "0.001")
    rpc(clean, "stage2_spend_close", seed["id"])
    try:
        def call(cur, n):
            cur.execute("SELECT public.stage2_spend_reserve(%s,'test',%s,0.004,7200)", (uid, str(n)))
            return cur.fetchone()[0]["allowed"]
        assert sum(ready_race(clean, 10, call)) == 2
    finally:
        query(clean, "DROP TRIGGER stage2_test_delay ON public.model_months; DROP FUNCTION public.stage2_test_delay()")


def test_draw_row_lock_keeps_contention_a_refusal_not_an_error(clean):
    first = reserve(clean, user(clean), amount="0.004")
    delay_updates(clean, "spend_reservations")
    try:
        def call(cur, n):
            cur.execute("SELECT public.stage2_spend_draw(%s,0.001)", (first["id"],))
            return cur.fetchone()[0]["allowed"]
        assert sum(ready_race(clean, 5, call)) == 4
    finally:
        query(clean, "DROP TRIGGER stage2_test_delay ON public.spend_reservations; DROP FUNCTION public.stage2_test_delay()")


def test_expired_grant_cannot_be_used(clean):
    uid = user(clean)
    grant = authorize(clean, uid)
    query(clean, "UPDATE public.upload_grants SET expires_at=now()-interval '1 second' WHERE id=%s", (grant["id"],))
    assert not rpc(clean, "stage2_upload_complete", uid, grant["id"], grant["file_path"], None)["allowed"]


def test_upload_expiry_never_returns_a_live_document(clean):
    uid = user(clean)
    grant = authorize(clean, uid)
    document(clean, uid, grant["file_path"])
    query(clean, "UPDATE public.upload_grants SET expires_at=now()-interval '1 second' WHERE id=%s", (grant["id"],))
    assert grant["file_path"] not in rpc(clean, "stage2_upload_expire")
    assert query(clean, "SELECT status FROM public.upload_grants WHERE id=%s", (grant["id"],)) == [("pending",)]


def test_rate_window_resets(clean):
    key = str(uuid4())
    assert rpc(clean, "stage2_rate_check", key, 1, 60)["allowed"]
    assert not rpc(clean, "stage2_rate_check", key, 1, 60)["allowed"]
    query(clean, "UPDATE public.shared_rate_windows SET started_at=now()-interval '61 seconds' WHERE key=%s", (key,))
    assert rpc(clean, "stage2_rate_check", key, 1, 60)["allowed"]


def test_rate_cleanup_deletes_only_old_windows(clean):
    rpc(clean, "stage2_rate_check", "old", 1, 60)
    rpc(clean, "stage2_rate_check", "live", 1, 60)
    query(clean, "UPDATE public.shared_rate_windows SET started_at=now()-interval '61 seconds' WHERE key='old'")
    assert rpc(clean, "stage2_rate_cleanup") == 1
    assert query(clean, "SELECT key FROM public.shared_rate_windows") == [("live",)]


def test_admin_override_is_counted(clean):
    uid = user(clean)
    assert rpc(clean, "stage2_plan", uid, "admin") == "admin"
    result = rpc(clean, "stage2_count", uid, "quiz", 200, date.today().isoformat(), "admin")
    assert result == {"allowed": True, "count": 200, "limit": 200}


def test_non_admin_plan_override_is_refused(clean):
    with pytest.raises(psycopg2.errors.RaiseException):
        rpc(clean, "stage2_plan", user(clean), "service")


def test_pro_plan_is_case_insensitive(clean):
    uid = user(clean)
    query(clean, "INSERT INTO public.users(id,plan_type) VALUES (%s,' PrO ')", (uid,))
    assert rpc(clean, "stage2_plan", uid, None) == "pro"
    assert rpc(clean, "stage2_count", uid, "quiz", 50, date.today().isoformat(), None)["allowed"]


def test_upload_document_count_is_checked(clean):
    uid = user(clean)
    document(clean, uid, "a")
    document(clean, uid, "b")
    assert authorize(clean, uid)["error"] == "documents"


def test_daily_upload_limit_is_checked(clean):
    uid = user(clean)
    query(clean, "UPDATE public.plan_limits SET value=100 WHERE key='documents' AND plan='free'")
    for _ in range(5):
        assert authorize(clean, uid)["allowed"]
    assert authorize(clean, uid)["error"] == "upload"


def test_upload_budget_includes_ingestion_cost(clean):
    query(clean, "UPDATE public.plan_limits SET value=1.10 WHERE plan='service' AND key='model_budget_usd_month'")
    assert reserve(clean, user(clean), amount="1.055")["allowed"]
    assert authorize(clean, user(clean), cost="0.05")["error"] == "spend_cap_reached"


def test_document_and_its_grant_are_counted_once(clean):
    uid = user(clean)
    query(clean, "UPDATE public.plan_limits SET value=2000 WHERE plan='free' AND key='stored_bytes'")
    grant = authorize(clean, uid)
    document(clean, uid, grant["file_path"])
    assert authorize(clean, uid)["allowed"]


def test_refused_files_free_the_document_slot_but_stay_counted_for_the_day(clean):
    uid, other = user(clean), user(clean)
    grants = [authorize(clean, uid), authorize(clean, uid)]
    assert rpc(clean, "stage2_upload_complete", uid, grants[0]["id"], grants[0]["file_path"], None)["allowed"]
    assert authorize(clean, uid)["error"] == "documents"
    assert not rpc(clean, "stage2_upload_reject", other, grants[0]["id"])["allowed"]
    for grant in grants:  # one used and never linked, one still pending
        assert rpc(clean, "stage2_upload_reject", uid, grant["id"])["allowed"]
        assert not rpc(clean, "stage2_upload_reject", uid, grant["id"])["allowed"]
    assert not rpc(clean, "stage2_upload_complete", uid, grants[1]["id"], grants[1]["file_path"], None)["allowed"]
    kept = authorize(clean, uid)
    assert kept["allowed"]
    assert query(clean, "SELECT used FROM public.usage_counters WHERE user_id=%s AND key='upload'", (uid,)) == [(3,)]
    linked = document(clean, uid, kept["file_path"])
    assert rpc(clean, "stage2_upload_complete", uid, kept["id"], kept["file_path"], linked)["allowed"]
    assert not rpc(clean, "stage2_upload_reject", uid, kept["id"])["allowed"]


def test_cancel_pending_grant_refunds_original_day_once(clean):
    uid, other = user(clean), user(clean)
    grant = authorize(clean, uid)
    assert not rpc(clean, "stage2_upload_cancel", other, grant["id"])["allowed"]
    assert rpc(clean, "stage2_upload_cancel", uid, grant["id"])["allowed"]
    assert not rpc(clean, "stage2_upload_cancel", uid, grant["id"])["allowed"]
    assert query(clean, "SELECT used FROM public.usage_counters WHERE user_id=%s AND key='upload'", (uid,)) == [(0,)]
    used = authorize(clean, uid)
    assert rpc(clean, "stage2_upload_complete", uid, used["id"], used["file_path"], None)["allowed"]
    assert not rpc(clean, "stage2_upload_cancel", uid, used["id"])["allowed"]


def test_used_grant_links_after_completion_and_delete_frees_room(clean):
    uid = user(clean)
    for _ in range(2):
        grant = authorize(clean, uid)
        assert rpc(clean, "stage2_upload_complete", uid, grant["id"], grant["file_path"], None)["allowed"]
        did = document(clean, uid, grant["file_path"])
        linked = rpc(clean, "stage2_upload_complete", uid, grant["id"], grant["file_path"], did)
        assert linked["allowed"] and linked["document_id"] == did
    query(clean, "DELETE FROM public.documents WHERE user_id=%s", (uid,))
    assert authorize(clean, uid)["allowed"]


def test_delete_unlinked_used_document_also_frees_room(clean):
    uid = user(clean)
    for _ in range(2):
        grant = authorize(clean, uid)
        rpc(clean, "stage2_upload_complete", uid, grant["id"], grant["file_path"], None)
        document(clean, uid, grant["file_path"])
    query(clean, "DELETE FROM public.documents WHERE user_id=%s", (uid,))
    assert authorize(clean, uid)["allowed"]


def test_document_registration_during_authorize_uses_one_snapshot(clean):
    uid = user(clean)
    document(clean, uid, "seed")
    grant = authorize(clean, uid)
    rpc(clean, "stage2_upload_complete", uid, grant["id"], grant["file_path"], None)
    blocker, contender = psycopg2.connect(clean), psycopg2.connect(clean, application_name="stage2-snapshot")
    def attempt():
        with contender, contender.cursor() as cur:
            gid = str(uuid4())
            cur.execute("SELECT public.stage2_upload_authorize(%s,%s,%s,1000,true,NULL)", (uid, gid, f"{uid}/{gid}/f.pdf"))
            return cur.fetchone()[0]
    try:
        with blocker.cursor() as cur:
            cur.execute("LOCK TABLE public.upload_grants IN ACCESS EXCLUSIVE MODE")
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(attempt)
            deadline = time.monotonic() + 10
            while not query(clean, "SELECT 1 FROM pg_stat_activity WHERE application_name='stage2-snapshot' AND wait_event_type='Lock'"):
                if time.monotonic() > deadline:
                    raise AssertionError("authorizer did not reach the grant read")
                time.sleep(0.005)
            document(clean, uid, grant["file_path"])
            blocker.commit()
            assert future.result(timeout=10)["error"] == "documents"
    finally:
        blocker.close()
        contender.close()


def test_avatar_insert_and_update_allow_only_fixed_name(clean):
    uid = user(clean)
    query(clean, "INSERT INTO storage.objects(bucket_id,name) VALUES ('avatars',%s)", (f"{uid}/avatar.png",), role="authenticated", user=uid)
    for name in (f"{uid}/second.png", f"{uid}/nested/avatar.png"):
        with pytest.raises(psycopg2.errors.InsufficientPrivilege):
            query(clean, "INSERT INTO storage.objects(bucket_id,name) VALUES ('avatars',%s)", (name,), role="authenticated", user=uid)
    with pytest.raises(psycopg2.errors.InsufficientPrivilege):
        query(clean, "UPDATE storage.objects SET name=%s WHERE name=%s", (f"{uid}/second.png", f"{uid}/avatar.png"), role="authenticated", user=uid)


def test_avatar_delete_stays_inside_owners_folder(clean):
    a, b = user(clean), user(clean)
    for uid in (a, b):
        query(clean, "INSERT INTO storage.objects(bucket_id,name) VALUES ('avatars',%s)", (f"{uid}/avatar.png",))
    query(clean, "DELETE FROM storage.objects WHERE name=%s", (f"{b}/avatar.png",), role="authenticated", user=a)
    assert query(clean, "SELECT count(*) FROM storage.objects WHERE name=%s", (f"{b}/avatar.png",)) == [(1,)]
    query(clean, "DELETE FROM storage.objects WHERE name=%s", (f"{a}/avatar.png",), role="authenticated", user=a)
    assert query(clean, "SELECT count(*) FROM storage.objects WHERE name=%s", (f"{a}/avatar.png",)) == [(0,)]


def test_avatar_rows_can_be_listed_only_by_their_owner(clean):
    a, b = user(clean), user(clean)
    for uid in (a, b):
        query(clean, "INSERT INTO storage.objects(bucket_id,name) VALUES ('avatars',%s)", (f"{uid}/avatar.png",))
    listing = "SELECT name FROM storage.objects WHERE bucket_id='avatars' ORDER BY name"
    assert query(clean, listing, role="authenticated", user=a) == [(f"{a}/avatar.png",)]
    assert query(clean, listing, role="anon") == []


def test_all_old_storage_policies_are_removed(clean):
    uid = user(clean)
    query(clean, "CREATE POLICY owner_writes_any_bucket ON storage.objects FOR INSERT TO authenticated WITH CHECK ((storage.foldername(name))[1]=(SELECT auth.uid())::text)")
    query(clean, runpy.run_path(str(MIGRATION))["STORAGE_SQL"])
    assert query(clean, "SELECT policyname FROM pg_policies WHERE schemaname='storage' AND tablename='objects' ORDER BY policyname") == [("delete_own_avatar",), ("read_own_avatar",), ("update_own_avatar",), ("upload_own_avatar",)]
    with pytest.raises(psycopg2.errors.InsufficientPrivilege):
        query(clean, "INSERT INTO storage.objects(bucket_id,name) VALUES ('documents',%s)", (f"{uid}/evil.pdf",), role="authenticated", user=uid)


def test_null_consent_does_not_create_consent(clean):
    uid = user(clean)
    assert authorize(clean, uid, consent=None)["error"] == "consent_required"
    assert query(clean, "SELECT count(*) FROM public.upload_consents WHERE user_id=%s", (uid,)) == [(0,)]


def test_plan_identity_uses_auth_email_and_forget_removes_draws(clean):
    uid = user(clean)
    query(clean, "UPDATE auth.users SET email='real@example.test' WHERE id=%s", (uid,))
    query(clean, "INSERT INTO public.users(id,email,plan_type) VALUES (%s,'forged@example.test','Pro')", (uid,))
    assert rpc(clean, "stage2_identity", uid) == {"plan": "pro", "email": "real@example.test", "email_confirmed": False}
    grant = reserve(clean, uid)
    rpc(clean, "stage2_spend_draw", grant["id"], "0.01")
    assert rpc(clean, "stage2_spend_forget", uid) == 0
    assert query(clean, "SELECT count(*) FROM public.spend_reservations WHERE user_id=%s", (uid,)) == [(0,)]
    assert query(clean, "SELECT count(*) FROM public.spend_draws") == [(0,)]
    assert query(clean, "SELECT spent=0.01 AND reserved=0.01 FROM public.model_months") == [(True,)]


@pytest.mark.parametrize("has_grant", [False, True])
def test_auth_admin_can_delete_user_with_document(clean, has_grant):
    uid = user(clean)
    path = "legacy/document.pdf"
    if has_grant:
        grant = authorize(clean, uid)
        path = grant["file_path"]
    did = document(clean, uid, path)
    if has_grant:
        rpc(clean, "stage2_upload_complete", uid, grant["id"], path, did)
    assert query(clean, "SELECT has_table_privilege('supabase_auth_admin','public.upload_grants','UPDATE')") == [(False,)]
    admin_url = clean.replace("postgres:db-check-local@", "supabase_admin:db-check-local@", 1)
    query(admin_url, "DELETE FROM auth.users WHERE id=%s", (uid,), role="supabase_auth_admin")
    assert query(clean, "SELECT count(*) FROM auth.users WHERE id=%s", (uid,)) == [(0,)]
    assert query(clean, "SELECT count(*) FROM public.documents WHERE user_id=%s", (uid,)) == [(0,)]
    assert query(clean, "SELECT count(*) FROM public.upload_grants WHERE user_id=%s", (uid,)) == [(0,)]
    assert query(clean, "SELECT has_function_privilege('authenticated','public.stage2_upload_document_deleted()','EXECUTE')") == [(False,)]


def wait_for_lock(url, application, future):
    deadline = time.monotonic() + 10
    while not query(url, "SELECT 1 FROM pg_stat_activity WHERE application_name=%s AND wait_event_type='Lock'", (application,)):
        if future.done():
            raise AssertionError(f"operation finished before its lock checkpoint: {future.result()}")
        if time.monotonic() > deadline:
            raise AssertionError("operation did not reach its lock checkpoint")
        time.sleep(0.005)


def test_forget_preserves_reservation_committed_during_cleanup(clean):
    uid = user(clean)
    first = reserve(clean, uid, ref="old", amount="0.05")
    starter = psycopg2.connect(clean)
    forgetter = psycopg2.connect(clean, application_name="stage2-forget-race")
    def forget():
        with forgetter, forgetter.cursor() as cur:
            cur.execute("SELECT public.stage2_spend_forget(%s)", (uid,))
            return cur.fetchone()[0]
    try:
        with starter.cursor() as cur:
            cur.execute("SELECT public.stage2_spend_reserve(%s,'quiz','new',0.05,7200)", (uid,))
            new = cur.fetchone()[0]
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(forget)
            try:
                wait_for_lock(clean, "stage2-forget-race", future)
                starter.commit()
                assert future.result(timeout=10) == 1
            finally:
                starter.rollback()
        assert query(clean, "SELECT id::text,status FROM public.spend_reservations WHERE user_id=%s", (uid,)) == [(new["id"], "open")]
        assert query(clean, "SELECT reserved=0.05 AND spent=0 FROM public.model_months") == [(True,)]
        assert rpc(clean, "stage2_spend_forget", uid) == 0
        assert rpc(clean, "stage2_spend_forget", uid) == 0
        assert query(clean, "SELECT count(*) FROM public.spend_reservations WHERE user_id=%s", (uid,)) == [(0,)]
        assert query(clean, "SELECT reserved=0 AND spent=0 FROM public.model_months") == [(True,)]
    finally:
        starter.close()
        forgetter.close()


def test_draw_keeps_a_longer_existing_expiry(clean):
    item = reserve(clean, user(clean), ttl=86400)
    expiry = query(clean, "SELECT expires_at FROM public.spend_reservations WHERE id=%s", (item["id"],))[0][0]
    assert rpc(clean, "stage2_spend_draw", item["id"], "0.01")["allowed"]
    assert query(clean, "SELECT expires_at>=%s FROM public.spend_reservations WHERE id=%s", (expiry, item["id"])) == [(True,)]


def test_sweep_does_not_close_a_reservation_renewed_by_draw(clean):
    item = reserve(clean, user(clean))
    drawer, blocker = psycopg2.connect(clean), psycopg2.connect(clean)
    sweeper = psycopg2.connect(clean, application_name="stage2-renew-sweep")
    def sweep():
        with sweeper, sweeper.cursor() as cur:
            cur.execute("SELECT public.stage2_spend_expire()")
            return cur.fetchone()[0]
    try:
        # Drawer starts before expiry. A later sweep sees expiry and waits on
        # the month; the still-valid older draw transaction renews in between.
        with drawer.cursor() as cur:
            cur.execute("SELECT now()")
            draw_time = cur.fetchone()[0]
        query(clean, "UPDATE public.spend_reservations SET expires_at=clock_timestamp() WHERE id=%s", (item["id"],))
        assert query(clean, "SELECT expires_at>%s AND expires_at<clock_timestamp() FROM public.spend_reservations WHERE id=%s", (draw_time, item["id"])) == [(True,)]
        with blocker.cursor() as cur:
            cur.execute("SELECT month FROM public.model_months FOR UPDATE")
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(sweep)
            try:
                wait_for_lock(clean, "stage2-renew-sweep", future)
                with drawer.cursor() as cur:
                    cur.execute("SELECT public.stage2_spend_draw(%s,0.01)", (item["id"],))
                    assert cur.fetchone()[0]["allowed"]
                drawer.commit()
                blocker.commit()
                assert future.result(timeout=10) == 0
            finally:
                blocker.rollback()
                drawer.rollback()
        assert query(clean, "SELECT status,spent=0 AND drawn=0.01 AND expires_at>now() FROM public.spend_reservations WHERE id=%s", (item["id"],)) == [("open", True)]
    finally:
        drawer.close()
        blocker.close()
        sweeper.close()


def test_identity_reports_email_confirmation(clean):
    uid = user(clean)
    query(clean, "UPDATE auth.users SET email='owner@example.test' WHERE id=%s", (uid,))
    assert rpc(clean, "stage2_identity", uid)["email_confirmed"] is False
    query(clean, "UPDATE auth.users SET email_confirmed_at=now() WHERE id=%s", (uid,))
    assert rpc(clean, "stage2_identity", uid)["email_confirmed"] is True


def deletion_snapshot(url):
    tables = ("account_deletions", "user_daily_usage", "usage_counters", "model_months", "spend_reservations", "spend_draws", "upload_consents", "upload_grants", "documents")
    return {name: query(url, f"SELECT coalesce(jsonb_agg(to_jsonb(t) ORDER BY to_jsonb(t)::text),'[]'::jsonb) FROM public.{name} t")[0][0] for name in tables}


def mark_account_deleted(url, uid, completed):
    query(url, "INSERT INTO public.account_deletions(user_id,completed_at) VALUES (%s,CASE WHEN %s THEN now() ELSE NULL END)", (uid, completed))


@pytest.mark.parametrize("completed", [False, True])
def test_count_refuses_deleted_account_without_changes(clean, completed):
    uid = user(clean)
    query(clean, "INSERT INTO public.user_daily_usage(user_id,date,quizzes_used) VALUES (%s,current_date,2)", (uid,))
    mark_account_deleted(clean, uid, completed)
    before = deletion_snapshot(clean)
    for key in ("quiz", "review", "upload", "search"):
        result = rpc(clean, "stage2_count", uid, key, 1, date.today().isoformat(), "admin")
        assert result == {"allowed": False, "error": "account_deleted"}
        assert deletion_snapshot(clean) == before


@pytest.mark.parametrize("completed", [False, True])
def test_reserve_refuses_deleted_account_without_changes(clean, completed):
    other = reserve(clean, user(clean), ref="expired", amount="1")
    rpc(clean, "stage2_spend_draw", other["id"], "0.01")
    query(clean, "UPDATE public.spend_reservations SET expires_at=now()-interval '1 day' WHERE id=%s", (other["id"],))
    uid = user(clean)
    mark_account_deleted(clean, uid, completed)
    before = deletion_snapshot(clean)
    assert reserve(clean, uid, amount="0.05") == {"allowed": False, "error": "account_deleted"}
    # Even unrelated expiry reconciliation must not run for a deleted caller.
    assert deletion_snapshot(clean) == before


@pytest.mark.parametrize("completed", [False, True])
def test_authorize_refuses_deleted_account_without_changes(clean, completed):
    uid = user(clean)
    mark_account_deleted(clean, uid, completed)
    before = deletion_snapshot(clean)
    assert authorize(clean, uid, consent=True) == {"allowed": False, "error": "account_deleted"}
    assert deletion_snapshot(clean) == before


def test_authorize_preserves_count_error_when_deletion_arrives_while_waiting(clean):
    uid = user(clean)
    blocker = psycopg2.connect(clean)
    authorizer = psycopg2.connect(clean, application_name="stage2-late-deletion")
    def attempt():
        with authorizer, authorizer.cursor() as cur:
            gid = str(uuid4())
            cur.execute("SELECT public.stage2_upload_authorize(%s,%s,%s,1000,true,NULL)", (uid, gid, f"{uid}/{gid}/f.pdf"))
            return cur.fetchone()[0]
    try:
        with blocker.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(20261225,2)")
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(attempt)
            try:
                wait_for_lock(clean, "stage2-late-deletion", future)
                mark_account_deleted(clean, uid, completed=False)
                blocker.commit()
                assert future.result(timeout=10) == {"allowed": False, "error": "account_deleted"}
            finally:
                blocker.rollback()
        assert query(clean, "SELECT count(*) FROM public.upload_grants WHERE user_id=%s", (uid,)) == [(0,)]
        assert query(clean, "SELECT count(*) FROM public.usage_counters WHERE user_id=%s", (uid,)) == [(0,)]
    finally:
        blocker.close()
        authorizer.close()


def _exact(url):
    got = query(url, """SELECT m.month,m.spent = coalesce((SELECT sum(r.spent) FROM public.spend_reservations r WHERE r.month=m.month),0),
      m.reserved = coalesce((SELECT sum(CASE WHEN r.status='open' THEN r.reserved ELSE r.spent END)
      FROM public.spend_reservations r WHERE r.month=m.month),0),0<=m.spent AND m.spent<=m.reserved AND m.reserved<=m.budget
      FROM public.model_months m ORDER BY month""")
    assert all(all(row[1:]) for row in got), got


def _rollover(url):
    query(url, """INSERT INTO public.model_months(month,budget,reserved,spent)
      SELECT (month-interval '1 month')::date,budget,reserved,spent FROM public.model_months;
      UPDATE public.spend_reservations SET month=(month-interval '1 month')::date;
      DELETE FROM public.model_months WHERE month=date_trunc('month',now() AT TIME ZONE 'UTC')::date""")


def test_a_refused_start_does_not_close_one_of_the_five_started_quizzes(clean):
    uid = user(clean)
    query(clean, "UPDATE public.plan_limits SET value=5 WHERE plan='service' AND key='model_budget_usd_month'")
    original = reserve(clean, uid, "started-0", "1", ttl=3600)
    draw = rpc(clean, "stage2_spend_draw", original["id"], "0.1")
    rpc(clean, "stage2_spend_settle", original["id"], draw["draw_id"], "0.1")
    query(clean, "UPDATE public.spend_reservations SET expires_at=now()+interval '117 minutes',created_at=now()-interval '3 minutes' WHERE id=%s", (original["id"],))
    for n in range(1, 5):
        assert reserve(clean, uid, f"started-{n}", "1", ttl=7200 + n)["allowed"]
    # Closing started-0 would free 0.9, which is not room for 1: the start is refused and nothing is closed.
    assert reserve(clean, uid, "refused-sixth", "1") == {"allowed": False}
    assert query(clean, "SELECT status FROM public.spend_reservations WHERE id=%s", (original["id"],)) == [("open",)]
    assert rpc(clean, "stage2_spend_draw", original["id"], "0.1")["allowed"]
    _exact(clean)


def test_two_starts_at_the_turn_of_the_month_do_not_deadlock_around_expiry(clean):
    uid = user(clean)
    old = reserve(clean, uid, "old", "1")
    _rollover(clean)
    blocker = psycopg2.connect(clean)
    early = psycopg2.connect(clean, application_name="rollover-early")
    late = psycopg2.connect(clean, application_name="rollover-late")
    try:
        query(clean, "UPDATE public.spend_reservations SET expires_at=clock_timestamp()+interval '400 milliseconds' WHERE id=%s", (old["id"],))
        with blocker.cursor() as c:
            c.execute("SELECT 1 FROM public.model_months FOR UPDATE")
        with early.cursor() as c:
            c.execute("SELECT now()")  # this transaction's clock stops just before the old hold expires
        query(clean, "SELECT pg_sleep(0.5)")

        def start(conn, ref):
            try:
                with conn, conn.cursor() as c:
                    c.execute("SET LOCAL statement_timeout='6s'")
                    c.execute("SELECT public.stage2_spend_reserve(%s,'quiz',%s,1,7200)", (uid, ref))
                    return c.fetchone()[0]
            except psycopg2.Error as error:
                return {"sqlstate": error.pgcode}
        with ThreadPoolExecutor(2) as pool:
            later = pool.submit(start, late, "late")
            wait_for_lock(clean, "rollover-late", later)
            earlier = pool.submit(start, early, "early")
            deadline = time.monotonic() + 8
            while not earlier.done():
                if query(clean, "SELECT 1 FROM pg_stat_activity WHERE application_name='rollover-early' AND wait_event_type='Lock'"):
                    break
                assert time.monotonic() < deadline
                time.sleep(0.005)
            blocker.commit()
            results = [earlier.result(10), later.result(10)]
        assert not any("sqlstate" in result for result in results), results
        _exact(clean)
    finally:
        blocker.close(); early.close(); late.close()


def test_a_start_and_another_accounts_forget_at_the_turn_of_the_month_do_not_deadlock(clean):
    a, b = user(clean), user(clean)
    query(clean, "UPDATE public.plan_limits SET value=100 WHERE plan='service' AND key='model_budget_usd_month'")
    a_old = reserve(clean, a, "a-old", "1")
    b_old = reserve(clean, b, "b-old", "1")
    _rollover(clean)
    for n in range(4):
        assert reserve(clean, a, f"a-current-{n}", "1")["allowed"]
    assert reserve(clean, b, "b-current", "1")["allowed"]
    query(clean, "UPDATE public.spend_reservations SET created_at=now()-interval '3 minutes',expires_at=now()+interval '1 hour' WHERE id=%s", (a_old["id"],))
    # The forget owns last month's row while it waits for this reservation, then needs this month's row.
    # The start closes a-old (last month) to make room, and needs this month's row too.
    blocker = psycopg2.connect(clean)
    forgetter = psycopg2.connect(clean, application_name="rollover-forget-b")
    starter = psycopg2.connect(clean, application_name="rollover-start-a")

    def run(conn, statement, args):
        try:
            with conn, conn.cursor() as cur:
                cur.execute("SET LOCAL statement_timeout='6s'")
                cur.execute(statement, args)
                return {"result": cur.fetchone()[0]}
        except psycopg2.Error as error:
            return {"sqlstate": error.pgcode}
    try:
        with blocker.cursor() as cur:
            cur.execute("SELECT id FROM public.spend_reservations WHERE id=%s FOR UPDATE", (b_old["id"],))
        with ThreadPoolExecutor(2) as pool:
            forget = pool.submit(run, forgetter, "SELECT public.stage2_spend_forget(%s)", (b,))
            wait_for_lock(clean, "rollover-forget-b", forget)
            start = pool.submit(run, starter, "SELECT public.stage2_spend_reserve(%s,'quiz','a-replacement',1,7200)", (a,))
            wait_for_lock(clean, "rollover-start-a", start)
            blocker.commit()
            results = [forget.result(10), start.result(10)]
        assert not any("sqlstate" in result for result in results), results
        assert results[1]["result"]["allowed"]
        _exact(clean)
    finally:
        blocker.close(); forgetter.close(); starter.close()
