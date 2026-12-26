"""Run the reviewer's fifteen mutations against isolated local source copies.

Run directly with backend/venv/bin/python; pytest imports this without running it.
A setup/collection error never counts as a caught mutation.
"""
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

ROOT = Path(__file__).resolve().parents[2]
CASES = {'answer_rate_limit_removed': ('app/api/routes/sessions.py',
                               '    user_id=Depends(enforce_write_rate_limit),\n):\n    """Record',
                               '    user_id=Depends(get_user_id_from_token),\n):\n    """Record'),
 'bg_owner_check_removed': ('app/services/session_manager.py',
                            'def _claim_generation_attempt(question_id: str, session_id: str, user_id: str) '
                            '-> int | None:\n'
                            '    if _get_session_row(session_id, user_id) is None:\n'
                            '        return None\n',
                            'def _claim_generation_attempt(question_id: str, session_id: str, user_id: str) '
                            '-> int | None:\n'),
 'discard_owner_removed': ('app/services/session_manager.py',
                           '.delete().eq("id", session_id).eq("user_id", user_id)',
                           '.delete().eq("id", session_id)'),
 'embedding_zdr_removed': ('app/services/embeddings.py',
                           'extra_body={"provider": llm.provider_rule(embedding=True)}',
                           'extra_body={"provider": {k: v for k, v in '
                           'llm.provider_rule(embedding=True).items() if k != "zdr"}}'),
 'gen_call_cap_removed': ('app/services/session_manager.py',
                          'with _quiz_reservation(session), '
                          'model_call_budget(MAX_MODEL_CALLS_PER_GENERATION_ATTEMPT):',
                          'with _quiz_reservation(session):'),
 'grade_call_cap_removed': ('app/services/session_manager.py',
                            'with _quiz_reservation(session), '
                            'model_call_budget(MAX_MODEL_CALLS_PER_GRADE_ATTEMPT),',
                            'with _quiz_reservation(session),'),
 'key_shown_ungraded': ('app/services/session_manager.py',
                        '"correct_answer": q["correct_answer"] if q.get("is_correct") is not None and not (q.get("eval_result") or {}).get("failed") else None,',
                        '"correct_answer": q["correct_answer"],'),
 'onboarding_rate_limit_removed': ('app/api/routes/onboarding.py',
                                   'Depends(enforce_write_rate_limit)',
                                   'Depends(get_user_id_from_token)'),
 'prompt_bound_removed': ('app/services/llm.py', '    if tokens > bound:', '    if False:'),
 'q1_call_cap_removed': ('app/services/session_manager.py',
                         'with _quiz_reservation(session_data), '
                         'model_call_budget(MAX_MODEL_CALLS_PER_GENERATION_ATTEMPT):',
                         'with _quiz_reservation(session_data):'),
 'quiz_output_cap_removed': ('app/services/llm.py',
                             '        max_tokens = min(max_tokens, default_tokens)\n',
                             '        pass\n'),
 'reservation_never_closed': ('app/services/session_manager.py',
                              '    item = spend.current()\n    if item is not None and item.ref',
                              '    return\n    if item is not None and item.ref'),
 'start_rate_limit_removed': ('app/api/routes/sessions.py',
                              'request: QuizSessionCreate, user_id=Depends(enforce_write_rate_limit)',
                              'request: QuizSessionCreate, user_id=Depends(get_user_id_from_token)'),
 'unknown_outcome_free': ('app/services/llm.py',
                          '    charged = maximum  # Unknown',
                          '    charged = 0  # Unknown'),
 'xp_rate_limit_removed': ('app/api/routes/xp.py',
                           'Depends(enforce_write_rate_limit)',
                           "Depends(__import__('app.api.routes.documents',fromlist=['x']).get_user_id_from_token)")}

TARGETS = {
    "gen_call_cap_removed": "tests/test_stage2_money_retry.py::test_highest_generation_call_count_is_sixty_even_after_retriggers",
    "q1_call_cap_removed": "tests/test_money_fix1_db.py::test_question_one_budget_blocks_an_overlong_inner_call_loop",
    "grade_call_cap_removed": "tests/test_money_fix1_db.py::test_grading_budget_blocks_an_overlong_inner_call_loop",
    "quiz_output_cap_removed": "tests/test_money_fix1.py::test_quiz_output_cap_is_enforced",
    "prompt_bound_removed": "tests/test_money_fix1.py::test_token_prompt_bound_refuses_without_request",
    "unknown_outcome_free": "tests/test_money_fix1.py::test_refused_and_unknown_calls_have_distinct_settlement",
    "xp_rate_limit_removed": "tests/test_money_fix1.py::test_all_four_real_write_routes_use_shared_dependency",
    "onboarding_rate_limit_removed": "tests/test_money_fix1.py::test_all_four_real_write_routes_use_shared_dependency",
    "start_rate_limit_removed": "tests/test_money_fix1.py::test_all_four_real_write_routes_use_shared_dependency",
    "answer_rate_limit_removed": "tests/test_money_fix1.py::test_all_four_real_write_routes_use_shared_dependency",
    "key_shown_ungraded": "tests/test_stage2_money.py::test_unfinished_fixture_and_real_session_hide_keys",
    "reservation_never_closed": "tests/test_stage2_money_db.py::test_reserved_quiz_generates_and_grades_when_month_is_full",
    "bg_owner_check_removed": "tests/test_money_fix1_db.py::test_stranger_cannot_claim_first_attempt_or_discard_session",
    "discard_owner_removed": "tests/test_money_fix1_db.py::test_stranger_cannot_claim_first_attempt_or_discard_session",
    "embedding_zdr_removed": "tests/test_stage2_money_privacy.py::test_embeddings_private_http_body_and_dimensions",
}

def environment():
    return {**os.environ, "PYTHON_DOTENV_DISABLED": "1", "ENVIRONMENT": "test",
            "QDRANT_URL": "http://localhost:6333", "QDRANT_API_KEY": "dummy", "KIMI_API_KEY": "dummy",
            "OPENAI_API_KEY": "dummy", "SUPABASE_URL": "http://localhost", "SUPABASE_SECRET_KEY": "dummy",
            "SUPABASE_PUBLISHABLE_KEY": "dummy"}


def run(name):
    target = ROOT / "backend/venv/money-fix1-mutants" / name
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(ROOT, target, ignore=shutil.ignore_patterns(
        ".git", ".env*", ".secrets", "venv", "node_modules", "frontend", "__pycache__", ".pytest_cache", ".build"))
    filename, old, new = CASES[name]
    path = target / "backend" / filename
    text = path.read_text()
    if text.count(old) != 1:
        return name, "INVALID ANCHOR"
    path.write_text(text.replace(old, new))
    result = subprocess.run([str(ROOT / "backend/venv/bin/python"), "-m", "pytest", "-x", "-q", "-W", "ignore", "-p", "no:cacheprovider", TARGETS[name]],
        cwd=target / "backend", env=environment(), capture_output=True, text=True, timeout=240)
    (target.parent / (name + ".log")).write_text(result.stdout + result.stderr)
    failure = re.search(r"^FAILED (\S+)", result.stdout, re.M)
    if result.returncode:
        return name, "caught by " + failure[1] if failure and "ERROR collecting" not in result.stdout else "INVALID RUN: " + str(result.returncode)
    return name, "NOT CAUGHT"


if __name__ == "__main__":
    names = sys.argv[1:] or list(CASES)
    targets = list(dict.fromkeys(TARGETS[name] for name in names))
    baseline = subprocess.run([str(ROOT / "backend/venv/bin/python"), "-m", "pytest", "-q", "-W", "ignore", *targets], cwd=ROOT / "backend", env=environment(), capture_output=True, text=True, timeout=240)
    logroot = ROOT / "backend/venv/money-fix1-mutants"
    logroot.mkdir(exist_ok=True)
    (logroot / "baseline.log").write_text(baseline.stdout + baseline.stderr)
    if baseline.returncode:
        print("INVALID BASELINE: mutation targets must pass before testing their mutants")
        print(baseline.stdout[-2000:])
        raise SystemExit(1)
    with ThreadPoolExecutor(max_workers=3) as pool:
        rows = list(pool.map(run, names))
    for name, outcome in rows:
        print(name + ": " + outcome, flush=True)
    caught = sum(outcome.startswith("caught by ") for _, outcome in rows)
    print(f"mutation gate: {caught}/{len(rows)} caught")
    raise SystemExit(0 if caught == len(rows) else 1)
