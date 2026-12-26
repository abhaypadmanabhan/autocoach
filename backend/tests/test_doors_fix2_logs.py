"""One static privacy gate over every service owned by the doors lane."""
import ast
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1] / "app/services"
FILES = ("account_data", "answer_evaluator", "chunking", "concepts", "daily_cleanup",
         "extraction_child", "file_validation", "ingestion", "prompt_material",
         "question_checks", "quiz_generator", "retrieval", "safe_files", "text_extraction", "work_stops")


def unsafe_logs(source):
    tree = ast.parse(source)
    private = {n.name for n in ast.walk(tree) if isinstance(n, ast.ExceptHandler) and n.name}
    # Names assigned the model reply (and common names for parsed replies).
    private.update({"response_text", "ai_response", "raw_response", "llm_response"})
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(node.value, ast.Call):
            name = ast.unparse(node.value.func).split(".")[-1]
            if name in {"call_kimi", "call_openai", "_call_quiz_llm"}:
                targets = node.targets if isinstance(node, ast.Assign) else [node.target]
                private.update(n.id for target in targets for n in ast.walk(target) if isinstance(n, ast.Name))
    def exposes(node):
        # Exception class names and counts are safe, exception str/repr is not.
        if isinstance(node, ast.Attribute) and node.attr == "__name__" and isinstance(node.value, ast.Call) and ast.unparse(node.value.func) == "type":
            return False
        if isinstance(node, ast.Call) and ast.unparse(node.func) in {"len", "type"}:
            return False
        if isinstance(node, ast.Name) and node.id in private:
            return True
        return any(exposes(child) for child in ast.iter_child_nodes(node))
    return [node.lineno for node in ast.walk(tree) if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute) and ast.unparse(node.func.value) in {"logger", "logging"}
            and (node.func.attr == "exception" or any(exposes(arg) for arg in node.args)
                 or any(k.arg == "exc_info" and not (isinstance(k.value, ast.Constant) and not k.value.value)
                        or exposes(k.value) for k in node.keywords))]


def test_r12_service_logs_never_format_exceptions_or_model_replies():
    violations = {name: unsafe_logs((ROOT / f"{name}.py").read_text()) for name in FILES}
    assert not {name: lines for name, lines in violations.items() if lines}


@pytest.mark.parametrize("file,line", [("quiz_generator", 290), ("quiz_generator", 581), ("quiz_generator", 589),
    ("quiz_generator", 744), ("answer_evaluator", 263), ("answer_evaluator", 417),
    ("concepts", 339), ("retrieval", 64), ("ingestion", 187)])
def test_r12_each_reviewed_exception_log_mutation_is_caught(file, line):
    source = (ROOT / f"{file}.py").read_text()
    tree = ast.parse(source)
    # Find by the original position before the fix; all nine descriptions are stable.
    descriptions = {("quiz_generator", 290): "solver call raised", ("quiz_generator", 581): "Failed to parse JSON response",
        ("quiz_generator", 589): "Failed to generate quiz questions", ("quiz_generator", 744): "semantic dedup check failed",
        ("answer_evaluator", 263): "Grading passages unavailable", ("answer_evaluator", 417): "Failed to parse evaluation JSON",
        ("concepts", 339): "Failed to link parent", ("retrieval", 64): "Retrieval failed", ("ingestion", 187): "Ingestion failed"}
    call = next(n for n in ast.walk(tree) if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                and ast.unparse(n.func.value) == "logger" and descriptions[file, line] in ast.unparse(n))
    class Leak(ast.NodeTransformer):
        def visit_Attribute(self, node):
            if node.attr == "__name__" and isinstance(node.value, ast.Call) and ast.unparse(node.value.func) == "type":
                return node.value.args[0]
            return self.generic_visit(node)
    Leak().visit(call)
    assert unsafe_logs(ast.unparse(tree)), (file, line)


@pytest.mark.parametrize("expression", ["response_text", "str(e)", "f'{e}'", "'reply: %s' % ai_response", "response_text[:100]"])
def test_r12_detector_refuses_private_log_forms(expression):
    assert unsafe_logs(f"try:\n pass\nexcept Exception as e:\n logger.error({expression})")
