"""The schema gate must detect drift, never normalize it away."""
from copy import deepcopy
import importlib.machinery
import importlib.util
import json
from pathlib import Path
import signal
import subprocess

import pytest


PATH = Path(__file__).resolve().parents[2] / "scripts" / "db-check"
loader = importlib.machinery.SourceFileLoader("db_check", str(PATH))
spec = importlib.util.spec_from_loader(loader.name, loader)
db_check = importlib.util.module_from_spec(spec)
loader.exec_module(db_check)


def test_diff_names_column_policy_and_grant_drift():
    expected = json.loads((db_check.SCHEMA / "live_public.json").read_text())["schema"]
    actual = deepcopy(expected)
    column = next(item for item in actual["columns"] if item["table"] == "documents" and item["column"] == "file_size")
    column["type"] = "bigint"
    actual["policies"] = [p for p in actual["policies"] if p["name"] != "users_select_own"]
    actual["grants"].append({"table": "documents", "grantee": "PUBLIC", "privileges": ["SELECT"]})
    assert db_check.diff(expected, actual) == [
        "columns: documents.file_size changed", "grants: documents.PUBLIC added",
        "policies: users.users_select_own removed",
    ]


def test_identical_fingerprint_has_no_differences():
    expected = json.loads((db_check.SCHEMA / "live_public.json").read_text())["schema"]
    assert db_check.diff(expected, deepcopy(expected)) == []


def test_diff_names_function_grants_and_default_privileges():
    expected = {
        "function_grants": [{"name": "stage2_count", "args": "p_user uuid", "grantee": "PUBLIC", "privileges": []}],
        "default_privileges": [{"owner": "postgres", "schema": "public", "kind": "f", "grantee": "authenticated", "privileges": []}],
    }
    actual = deepcopy(expected)
    actual["function_grants"][0]["privileges"] = ["EXECUTE"]
    actual["default_privileges"][0]["privileges"] = ["EXECUTE"]
    assert db_check.diff(expected, actual) == [
        "default_privileges: postgres.public.f.authenticated changed",
        "function_grants: stage2_count.p_user uuid.PUBLIC changed",
    ]


@pytest.mark.parametrize("missing_container", [False, True])
def test_sigterm_during_docker_start_always_attempts_cleanup(monkeypatch, missing_container):
    calls = []
    monkeypatch.setattr(db_check.shutil, "which", lambda name: "/fixture/docker")
    def run(arguments, **kwargs):
        calls.append(arguments)
        if arguments[:2] == ["docker", "run"]:
            signal.raise_signal(signal.SIGTERM)
        if arguments[:2] == ["docker", "rm"] and missing_container:
            return subprocess.CompletedProcess(arguments, 1, stdout="", stderr="No such container: fixture")
        return subprocess.CompletedProcess(arguments, 0, stdout="", stderr="")
    monkeypatch.setattr(db_check.subprocess, "run", run)
    with pytest.raises(SystemExit) as error:
        with db_check.empty_database():
            pytest.fail("interrupted startup must not yield a database")
    assert error.value.code == 128 + signal.SIGTERM
    launch = next(arguments for arguments in calls if arguments[:2] == ["docker", "run"])
    name = launch[launch.index("--name") + 1]
    assert ["docker", "rm", "--force", "--volumes", name] in calls
