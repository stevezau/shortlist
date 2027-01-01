"""When a title was really watched is asked of `WatchedTitle.true_viewed_at`, never written out again.

Copied watch history is stamped in `viewed_at` with the day of the copy, and the real date is in `source_viewed_at`.
This stops a second copy of the rule that joins them. It cannot see a sort by `viewed_at` alone: a site that needs the
real date has its own test (`test_offering.py`).
"""

from __future__ import annotations

import ast
import itertools
from pathlib import Path

ROOT = Path(__file__).parents[3]
CODE = ROOT / "shortlist"
#: Where the property is defined, and migrations, which must not depend on the models.
_ALLOWED = (CODE / "server" / "db" / "models.py", CODE / "server" / "db" / "alembic")


def _name(node: ast.AST) -> str:
    return node.attr if isinstance(node, ast.Attribute) else node.id if isinstance(node, ast.Name) else ""


def _written_out(node: ast.AST) -> bool:
    if isinstance(node, ast.Call) and _name(node.func) == "coalesce":
        operands = node.args
    elif isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
        operands = node.values
    else:
        return False
    names = [_name(operand) for operand in operands]
    return ("source_viewed_at", "viewed_at") in itertools.pairwise(names)


def test_the_true_watch_date_is_not_written_out_again():
    sources = [path for path in CODE.rglob("*.py") if not any(path.is_relative_to(ok) for ok in _ALLOWED)]
    assert len(sources) > 100

    found = [
        f"{path.relative_to(ROOT)}:{node.lineno}"
        for path in sources
        for node in ast.walk(ast.parse(path.read_text()))
        if _written_out(node)
    ]

    assert found == [], "use `WatchedTitle.true_viewed_at`"
