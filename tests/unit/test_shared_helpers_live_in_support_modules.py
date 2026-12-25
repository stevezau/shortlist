"""No file under tests/ imports a `test_*` module: what two files share lives in a `*_support.py`.

An import from a test module breaks when that module is renamed or split, and running the edited file on its
own does not show it.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

TESTS = Path(__file__).parents[1]


def _test_modules_imported(source: str) -> list[str]:
    """Every `test_*` module the source imports, at any depth: absolute, relative or inside a function."""
    found = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            # `from tests.unit import test_x` names the module in the imported list, not in `module`.
            modules = [node.module or "", *(alias.name for alias in node.names)]
        elif isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        else:
            continue
        found += [name for name in modules if any(part.startswith("test_") for part in name.split("."))]
    return found


@pytest.mark.parametrize(
    "source",
    [
        "from tests.unit.test_rows import make_row",
        "from .test_rows import make_row",
        "from tests.unit import test_rows",
        "import tests.unit.test_rows",
        "def late():\n    from tests.unit.test_rows import make_row",
    ],
)
def test_every_way_of_importing_a_test_module_is_seen(source: str):
    assert _test_modules_imported(source)


def test_no_file_under_tests_imports_a_test_module():
    offenders = {
        str(path.relative_to(TESTS)): modules
        for path in sorted(TESTS.rglob("*.py"))
        if (modules := _test_modules_imported(path.read_text()))
    }

    assert offenders == {}, "move what these share into a *_support.py beside them"
