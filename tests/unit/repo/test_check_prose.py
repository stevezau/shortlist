"""scripts/check_prose.py: what it flags and what it leaves alone."""

from pathlib import Path

import pytest

from scripts import check_prose


def _check(tmp_path: Path, name: str, text: str) -> list[str]:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return check_prose.check(path)


@pytest.mark.parametrize("dash", ["\u2014", "\u2013", " -- "])
def test_a_dash_joining_words_is_flagged(tmp_path: Path, dash: str) -> None:
    assert _check(tmp_path, "page.md", f"Rows rebuild nightly{dash}or weekly.\n") == ["1: dash used as punctuation"]


def test_padding_words_are_flagged(tmp_path: Path) -> None:
    assert _check(tmp_path, "page.md", "It genuinely works.\n") == ["1: padding word 'genuinely'"]


@pytest.mark.parametrize("word", ["privacy filter", "Privacy filters", "viewer", "viewers"])
def test_a_word_the_glossary_replaced_is_flagged(tmp_path: Path, word: str) -> None:
    assert _check(tmp_path, "page.md", f"Hidden by the {word}.\n") == [f"1: '{word}' is not in the glossary"]


def test_a_name_in_code_that_only_contains_a_banned_word_is_left_alone(tmp_path: Path) -> None:
    assert _check(tmp_path, "x.tsx", "const n = row.hidden_viewers;\n") == []


def test_markdown_code_is_ignored(tmp_path: Path) -> None:
    text = "Run `a — b` here.\n\n```\nx — y\n```\n"
    assert _check(tmp_path, "page.md", text) == []


def test_ts_comments_are_ignored_but_strings_are_not(tmp_path: Path) -> None:
    text = '// a — comment\n/* block — comment */\nconst label = "Saved — done";\n'
    assert _check(tmp_path, "x.tsx", text) == ["3: dash used as punctuation"]


def test_a_lone_dash_placeholder_is_allowed(tmp_path: Path) -> None:
    text = 'const v = value ?? "\u2014";\nconst cell = <td>\u2014</td>;\nconst s = "\u2014\u2014";\n    \u2014\n'
    assert _check(tmp_path, "x.tsx", text) == []


def test_main_exits_nonzero_on_problems(tmp_path: Path) -> None:
    bad = tmp_path / "bad.md"
    bad.write_text("one — two\n", encoding="utf-8")
    good = tmp_path / "good.md"
    good.write_text("one, two\n", encoding="utf-8")
    assert check_prose.main([str(bad)]) == 1
    assert check_prose.main([str(good)]) == 0
