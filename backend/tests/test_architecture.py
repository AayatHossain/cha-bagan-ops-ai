"""The domain core may import only the standard library and itself (statement Section 19)."""
import ast
import sys
from pathlib import Path

CORE_DIR = Path(__file__).resolve().parents[1] / "chabagan" / "core"


def test_core_imports_only_the_standard_library_and_itself():
    violations = []
    for path in CORE_DIR.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0:
                modules = [node.module]
            else:
                continue
            for module in modules:
                allowed = module.split(".")[0] in sys.stdlib_module_names or module.startswith("chabagan.core")
                if not allowed:
                    violations.append(f"{path.name} imports {module}")

    assert not violations, "the core must not depend on adapters or third-party libraries: " + "; ".join(violations)
