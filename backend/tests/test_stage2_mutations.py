"""Explicit review gate: run 21 broken migrations in owned disposable copies.

Run from backend: venv/bin/python tests/test_stage2_mutations.py
Each mutant must fail its named behavior test, not collection or database setup.
Logs and isolated copies remain under the ignored backend/venv directory.
"""
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
MIGRATION = Path("backend/alembic/versions/b7d2e9f1a603_stage2_foundation.py")
OUT = ROOT / "backend/venv/stage2-mutants-deletion"
MODULE = "tests/test_stage2_regressions.py"
DELETION_GUARD = " IF EXISTS(SELECT 1 FROM public.account_deletions WHERE user_id=p_user) THEN\n   RETURN jsonb_build_object('allowed',false,'error','account_deleted');\n END IF;\n"
MUTATIONS = {
    "count-ignores-account-deletion": (
        DELETION_GUARD + " IF p_amount <= 0 OR p_day", " IF p_amount <= 0 OR p_day",
        "test_count_refuses_deleted_account_without_changes"),
    "reserve-ignores-account-deletion": (
        DELETION_GUARD + " IF p_amount <= 0 OR p_ttl", " IF p_amount <= 0 OR p_ttl",
        "test_reserve_refuses_deleted_account_without_changes"),
    "authorize-ignores-account-deletion": (
        DELETION_GUARD + " -- Serialize budget snapshots", " -- Serialize budget snapshots",
        "test_authorize_refuses_deleted_account_without_changes"),
    "sweep-ignores-renewed-expiry": (
        " OR (p_expired_only AND r.expires_at>now())", "",
        "test_sweep_does_not_close_a_reservation_renewed_by_draw"),
    "no-advisory-lock-authorize": (
        " PERFORM pg_advisory_xact_lock(20261225,2);\n v_plan", " v_plan",
        "test_ten_users_share_one_upload_slot"),
    "reserve-no-row-lock": (
        "SELECT * INTO m FROM public.model_months WHERE month=mon FOR UPDATE;",
        "SELECT * INTO m FROM public.model_months WHERE month=mon;",
        "test_reserve_row_lock_keeps_contention_a_refusal_not_an_error"),
    "draw-no-row-lock": (
        "SELECT * INTO r FROM public.spend_reservations WHERE id=p_id FOR UPDATE;\n IF NOT FOUND OR r.status <> 'open' OR r.expires_at",
        "SELECT * INTO r FROM public.spend_reservations WHERE id=p_id;\n IF NOT FOUND OR r.status <> 'open' OR r.expires_at",
        "test_draw_row_lock_keeps_contention_a_refusal_not_an_error"),
    "draw-ignores-expiry": (
        " OR r.expires_at <= now() OR r.spent", " OR r.spent", "test_draw_after_expiry_is_refused"),
    "rate-window-never-resets": (
        "WHERE w.started_at+make_interval(secs=>greatest(w.window_seconds,p_window))<=t OR w.hits<p_limit",
        "WHERE w.hits<p_limit", "test_rate_window_resets"),
    "rate-cleanup-deletes-nothing": (
        "DELETE FROM public.shared_rate_windows WHERE started_at",
        "DELETE FROM public.shared_rate_windows WHERE false AND started_at", "test_rate_cleanup_deletes_only_old_windows"),
    "admin-override-ignored": (
        "IF p_admin='admin' THEN RETURN 'admin'; END IF;", "", "test_admin_override_is_counted"),
    "any-plan-override-accepted": (
        "IF p_admin IS NOT NULL AND p_admin <> 'admin' THEN RAISE EXCEPTION 'only admin override is accepted'; END IF;",
        "", "test_non_admin_plan_override_is_refused"),
    "pro-counted-as-free": (
        "CASE WHEN lower(btrim(plan_type))='pro' THEN 'pro' ELSE 'free' END",
        "'free'::text", "test_pro_plan_is_case_insensitive"),
    "budget-check-removed-from-upload": (
        "WHERE month=mon),0)+p_ingestion_cost>budget THEN",
        "WHERE month=mon),0)+p_ingestion_cost<0 THEN", "test_upload_budget_includes_ingestion_cost"),
    "document-count-not-checked": (
        "IF docs>=cap THEN", "IF false THEN", "test_upload_document_count_is_checked"),
    "daily-upload-cap-not-checked": (
        "IF NOT (result->>'allowed')::boolean THEN RETURN result || jsonb_build_object('error','upload'); END IF;",
        "", "test_daily_upload_limit_is_checked"),
    "document-and-its-grant-counted-twice": (
        "   AND NOT EXISTS(SELECT 1 FROM existing d WHERE d.file_path=g.file_path AND d.user_id=g.user_id)\n",
        "", "test_document_and_its_grant_are_counted_once"),
    "expire-returns-files-of-live-documents": (
        "AND NOT EXISTS(SELECT 1 FROM public.documents d WHERE d.file_path=g.file_path AND d.user_id=g.user_id) RETURNING file_path",
        "RETURNING file_path", "test_upload_expiry_never_returns_a_live_document"),
    "expired-grant-can-be-used": (
        "(status='pending' AND expires_at>now()) OR", "(status='pending') OR", "test_expired_grant_cannot_be_used"),
    "avatars-any-folder-delete": (
        "CREATE POLICY delete_own_avatar ON storage.objects FOR DELETE TO authenticated USING(bucket_id='avatars' AND (storage.foldername(name))[1]=(SELECT auth.uid())::text);",
        "CREATE POLICY delete_own_avatar ON storage.objects FOR DELETE TO authenticated USING(bucket_id='avatars');",
        "test_avatar_delete_stays_inside_owners_folder"),
    "documents-policies-kept": (
        "WHERE schemaname='storage' AND tablename='objects'  LOOP",
        "WHERE schemaname='storage' AND tablename='objects' AND policyname NOT LIKE 'documents%' LOOP",
        "test_all_old_storage_policies_are_removed"),
}


def run_case(item):
    name, (before, after, test) = item
    tree = OUT / name
    if tree.exists():
        shutil.rmtree(tree)
    tree.mkdir(parents=True)
    ignore = shutil.ignore_patterns("venv", "__pycache__", ".env*", ".secrets", "*.log", "results")
    shutil.copytree(ROOT / "backend", tree / "backend", ignore=ignore, symlinks=True)
    shutil.copytree(ROOT / "scripts", tree / "scripts", ignore=ignore, symlinks=True)
    source = tree / MIGRATION
    code = source.read_text()
    if code.count(before) != 1:
        return name, False, f"ERROR: mutation anchor matched {code.count(before)} times"
    source.write_text(code.replace(before, after))
    (tree / "backend/venv").symlink_to(ROOT / "backend/venv", target_is_directory=True)
    env = {**os.environ, "PYTHON_DOTENV_DISABLED": "1", "PYTHONPATH": str(tree / "backend")}
    try:
        result = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-W", "ignore", f"{MODULE}::{test}"],
                                cwd=tree / "backend", env=env, capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        return name, False, "ERROR: test timed out"
    (OUT / f"{name}.log").write_text(result.stdout + result.stderr)
    caught = result.returncode == 1 and f"FAILED {MODULE}::{test}" in result.stdout
    return name, caught, f"caught by {test}" if caught else f"SURVIVED OR SETUP ERROR (exit {result.returncode}); see {name}.log"


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(4) as pool:
        results = list(pool.map(run_case, MUTATIONS.items()))
    for name, caught, message in results:
        print(f"{name}: {message}", flush=True)
    total = sum(caught for _, caught, _ in results)
    print(f"mutation gate: {total}/{len(MUTATIONS)} caught")
    return 0 if total == len(MUTATIONS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
