"""Run all 21 reviewer breaks after commit, without executing the review script.

Usage: venv/bin/python tests/test_money_fix2_mutations.py /absolute/path/mutate2.py
The input is parsed as literal mutation metadata; no reviewer code is executed.
"""
import ast
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import shutil
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.test_money_fix1_mutations import ROOT, environment

TARGETS = {
    "1_budget_69_calls": "tests/test_money_fix1_db.py::test_five_largest_starts_leave_room_for_another_student_and_upload",
    "1_trim_removed": "tests/test_stage2_regressions.py::test_one_account_keeps_its_five_most_recent_quiz_reservations",
    "1_grace_removed": "tests/test_money_fix1_db.py::test_five_largest_starts_leave_room_for_another_student_and_upload",
    "1_trim_in_flight": "tests/test_stage2_regressions.py::test_one_account_keeps_its_five_most_recent_quiz_reservations",
    "2_paid_failure_refunded": "tests/test_money_fix1_db.py::test_twelve_paid_failures_are_counted_and_stop_after_five",
    "3_fault_uses_attempt": "tests/test_money_fix1_db.py::test_database_draw_fault_is_retryable_without_attempt",
    "3_full_month_ends_quiz": "tests/test_money_fix1_db.py::test_expired_quiz_waits_for_room_and_resumes",
    "3_blank_rows_listed": "tests/test_money_fix1_db.py::test_database_draw_fault_is_retryable_without_attempt",
    "4_mastery_penalty": "tests/test_money_fix2.py::test_ungraded_mastery_row_is_unchanged_and_both_reads_include_final_key",
    "4_ungraded_flag_dropped": "tests/test_money_fix1_db.py::test_terminal_ungraded_answer_is_compatible_on_both_reads",
    "4_key_shown_when_ungraded": "tests/test_money_fix2.py::test_ungraded_mastery_row_is_unchanged_and_both_reads_include_final_key",
    "5_alerts_dropped": "tests/test_money_fix1.py::test_alert_filter_keeps_fixed_messages_and_safe_templates",
    "5_formatted_text_sent": "tests/test_money_fix1.py::test_alert_filter_keeps_fixed_messages_and_safe_templates",
    "7_late_fill_refused": "tests/test_money_fix1_db.py::test_newest_stale_attempt_can_deliver_valid_question",
    "7_old_attempt_overwrites": "tests/test_money_fix2.py::test_old_generation_attempt_cannot_replace_new_attempt",
    "8_only_exact_words": "tests/test_money_fix1.py::test_every_nonlocal_environment_requires_router",
    "8_railway_check_removed": "tests/test_money_fix1.py::test_local_environment_is_refused_on_railway",
    "9_chars_over_three": "tests/test_money_fix1.py::test_token_estimate_covers_digits_punctuation_and_unicode",
    "9_overage_silent": "tests/test_money_fix1.py::test_cost_overage_reports_only_fixed_alert_and_two_numbers",
    "10_refusals_charged": "tests/test_money_fix1.py::test_refused_and_unknown_calls_have_distinct_settlement",
    "11_value_logged": "tests/test_money_fix1.py::test_invalid_answer_logs_no_submitted_value",
}


def read_cases(path):
    constants, cases = {}, {}
    for node in ast.parse(path.read_text()).body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1 or not isinstance(node.targets[0], ast.Name):
            continue
        name = node.targets[0].id
        if isinstance(node.value, ast.Constant) and isinstance(node.value.value, str):
            constants[name] = node.value.value
        elif name == "C":
            for key, value in zip(node.value.keys, node.value.values):
                filename, old, new = value.elts
                cases[ast.literal_eval(key)] = (constants[filename.id], ast.literal_eval(old), ast.literal_eval(new))
    assert set(cases) == set(TARGETS), "all 21 reviewer breaks must be accounted for"
    # The foundation added its five-hold cap inside the existing age predicate.
    filename, _, _ = cases["1_grace_removed"]
    cases["1_grace_removed"] = (filename, "created_at<now()-interval '2 minutes' OR place>4", "true OR place>4")
    # Paid and unsettled work now have separate checks; break the paid check.
    filename, _, _ = cases["2_paid_failure_refunded"]
    cases["2_paid_failure_refunded"] = (filename, 'if float(row.get("spent") or 0) > 0:\n                return True',
                                      'if float(row.get("spent") or 0) > 0:\n                return False')
    # Round 2 ruling 11 explicitly requires the formerly forbidden key exposure.
    filename, _, _ = cases["4_key_shown_when_ungraded"]
    cases["4_key_shown_when_ungraded"] = (filename, '            ungraded=ungraded,\n            correct_answer=question["correct_answer"],',
                                         '            ungraded=ungraded,\n            correct_answer=question["correct_answer"],')
    return cases


HARMLESS = {
    "1_trim_in_flight": "stage2_spend_close itself refuses an unsettled draw; in-flight reservation invariant still passes",
    "4_key_shown_when_ungraded": "current required behavior under round 2 ruling 11; both final reads must expose the key",
}


def run(name, mutation):
    root = ROOT / "backend/venv/money-fix2-mutants"
    target = root / name
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(ROOT, target, ignore=shutil.ignore_patterns(
        ".git", ".env*", ".secrets", "venv", "node_modules", "frontend", "mobile", "__pycache__", ".pytest_cache", ".build"))
    filename, old, new = mutation
    path = target / "backend" / filename
    source = path.read_text()
    if source.count(old) != 1:
        return name, "INVALID ANCHOR"
    path.write_text(source.replace(old, new))
    result = subprocess.run([str(ROOT / "backend/venv/bin/python"), "-m", "pytest", "-x", "-q", "-W", "ignore", "-p", "no:cacheprovider", TARGETS[name]],
        cwd=target / "backend", env=environment(), capture_output=True, text=True, timeout=240)
    (root / (name + ".log")).write_text(result.stdout + result.stderr)
    failure = re.search(r"^FAILED (\S+)", result.stdout, re.M)
    if result.returncode:
        return name, "caught by " + failure[1] if failure and "ERROR collecting" not in result.stdout else "INVALID RUN"
    return name, "harmless: " + HARMLESS[name] if name in HARMLESS else "NOT CAUGHT"


if __name__ == "__main__":
    cases = read_cases(Path(sys.argv[1]))
    logroot = ROOT / "backend/venv/money-fix2-mutants"
    logroot.mkdir(exist_ok=True)
    baseline = subprocess.run([str(ROOT / "backend/venv/bin/python"), "-m", "pytest", "-q", "-W", "ignore", *dict.fromkeys(TARGETS.values())],
        cwd=ROOT / "backend", env=environment(), capture_output=True, text=True, timeout=240)
    (logroot / "baseline.log").write_text(baseline.stdout + baseline.stderr)
    if baseline.returncode:
        print("INVALID BASELINE: all mutation targets must pass first")
        raise SystemExit(1)
    with ThreadPoolExecutor(max_workers=3) as pool:
        rows = list(pool.map(lambda name: run(name, cases[name]), cases))
    for name, outcome in rows:
        print(f"{name}: {outcome}", flush=True)
    caught = sum(outcome.startswith("caught by ") for _, outcome in rows)
    harmless = sum(outcome.startswith("harmless: ") for _, outcome in rows)
    print(f"mutation gate: {caught} caught, {harmless} harmless, {len(rows)-caught-harmless} unresolved; {len(rows)}/21 examined")
    raise SystemExit(0 if caught + harmless == 21 else 1)
