"""The schema gate must detect drift, never normalize it away."""
from copy import deepcopy
import importlib.machinery
import importlib.util
import json
from pathlib import Path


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
    actual["policies"] = [p for p in actual["policies"] if p["name"] != "no_access"]
    actual["grants"].append({"table": "documents", "grantee": "PUBLIC", "privileges": ["SELECT"]})
    assert db_check.diff(expected, actual) == [
        "columns: documents.file_size changed", "grants: documents.PUBLIC added",
        "policies: alembic_version.no_access removed",
    ]


def test_identical_fingerprint_has_no_differences():
    expected = json.loads((db_check.SCHEMA / "live_public.json").read_text())["schema"]
    assert db_check.diff(expected, deepcopy(expected)) == []
