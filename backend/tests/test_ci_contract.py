"""Keep backend CI prerequisites and storage3 tests on supported interfaces."""

import ast
from pathlib import Path
import re

import yaml


ROOT = Path(__file__).resolve().parents[2]


def test_backend_sets_up_pinned_node_before_pytest():
    workflow = yaml.safe_load((ROOT / ".github/workflows/ci.yml").read_text())
    steps = workflow["jobs"]["backend"]["steps"]
    first_pytest = next(
        index for index, step in enumerate(steps)
        if re.search(r"\bpytest\b", step.get("run", ""))
    )
    assert any(
        step.get("uses", "").startswith("actions/setup-node@")
        and (
            re.fullmatch(r"[0-9]+", str(step.get("with", {}).get("node-version", "")))
            or (
                step.get("with", {}).get("node-version-file") == "frontend/.nvmrc"
                and re.fullmatch(r"[0-9]+", (ROOT / "frontend/.nvmrc").read_text().strip())
            )
        )
        for step in steps[:first_pytest]
    ), "Backend CI must set up a pinned Node major before running pytest"


def test_backend_tests_do_not_import_private_storage3_modules():
    private_imports = []
    for path in sorted((ROOT / "backend/tests").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                module = node.module or ""
                names = [module, *(f"{module}.{alias.name}" for alias in node.names)]
            else:
                continue
            if any(name.startswith("storage3._") for name in names):
                private_imports.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert not private_imports, f"Private storage3 imports: {private_imports}"
