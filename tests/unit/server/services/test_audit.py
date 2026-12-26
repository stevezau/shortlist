"""The audit vocabulary — one set of level words, enforced at the writer and in the source."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from shortlist.server.db.models import Event
from shortlist.server.services.audit import LEVELS, add_audit

SERVER = Path(__file__).resolve().parents[4] / "shortlist"


def _words(node: ast.expr) -> list[str]:
    """The strings a `level=` argument can evaluate to; words only compared in a condition are not among them."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.IfExp):
        return _words(node.body) + _words(node.orelse)
    if isinstance(node, ast.BoolOp):
        return [word for value in node.values for word in _words(value)]
    return []


def _unknown_levels(source: str) -> list[tuple[int, str]]:
    """(line, word) for each `level=` argument of any call that can be a word outside the vocabulary."""
    return [
        (node.value.lineno, word)
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.keyword) and node.arg == "level"
        for word in _words(node.value)
        # All-capitals words are logging levels ("DEBUG"), which are not audit levels.
        if not word.isupper() and word not in LEVELS
    ]


class TestTheAuditLevelVocabulary:
    def test_add_audit_refuses_a_level_outside_the_vocabulary(self, seeded_session):
        # The typo this catches is "warn": every reader matches "warning", so a short form is
        # written happily and then never comes back from a filter.
        with pytest.raises(ValueError, match="warning"):
            add_audit(seeded_session, "row.remove", "warn", removed=1)

    def test_add_audit_accepts_each_word_and_writes_it_through(self, seeded_session):
        for level in sorted(LEVELS):
            add_audit(seeded_session, "row.remove", level, removed=1)
        seeded_session.commit()

        written = {e.level for e in seeded_session.query(Event).all()}
        assert written == set(LEVELS)

    def test_no_source_file_writes_a_level_outside_the_vocabulary(self):
        """`Event(...)` can be constructed directly, so the writer's guard is not the whole story.

        This is the check that would have caught the original split: five call sites said "warn"
        while `notifications.py` filtered on "warning", and nothing anywhere disagreed out loud.
        """
        # Migrations are exempt: a migration that rewrites an old value has to be able to name it,
        # and 0054 is exactly that migration.
        offenders = [
            f"{path.relative_to(SERVER.parent)}:{line}: {word!r}"
            for path in SERVER.rglob("*.py")
            if "alembic/versions" not in path.as_posix()
            for line, word in _unknown_levels(path.read_text())
        ]
        assert offenders == [], "audit levels must be one of " + ", ".join(sorted(LEVELS))

    def test_the_scan_reads_every_word_a_level_argument_can_be(self):
        source = """
Event(level="warning" if status == "outcome_unknown" else "warn")
Event(level=chosen or "information")
Event(level="warning" if failed else "info")
"""
        assert _unknown_levels(source) == [(2, "warn"), (3, "information")]


def _builds_the_audit_event(source: str) -> list[int]:
    """Lines that construct the audit model, matched through its import so asyncio's and threading's do not count."""
    tree = ast.parse(source)
    names = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module == "shortlist.server.db.models"
        for alias in node.names
        if alias.name == "Event"
    }
    return [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in names
    ]


def test_only_the_audit_module_builds_an_audit_event():
    """A rule added to `add_audit` reaches every event only while nothing builds one beside it."""
    writers = {
        path.relative_to(SERVER).as_posix()
        for path in SERVER.rglob("*.py")
        if _builds_the_audit_event(path.read_text(encoding="utf-8"))
    }

    assert writers == {"server/services/audit.py"}
