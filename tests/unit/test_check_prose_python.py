"""scripts/check_prose.py on the text the server and engine show people, and on the word list writing.md names."""

import importlib.util
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("check_prose", REPO / "scripts" / "check_prose.py")
check_prose = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check_prose)

DASH = "\u2014"
DASH_PROBLEM = "dash used as punctuation"


def _check(tmp_path: Path, name: str, text: str) -> list[str]:
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return check_prose.check(path)


def _banned_words() -> list[str]:
    """The words in writing.md's "No padding words" rule, so the rule and the check cannot drift apart."""
    rule = (REPO / ".claude" / "rules" / "writing.md").read_text(encoding="utf-8")
    listed = re.search(r"\*\*No padding words\*\*:(.*?)\n- ", rule, re.DOTALL).group(1)
    return [word.strip() for word in " ".join(listed.split()).rstrip(".").split(",")]


@pytest.mark.parametrize("word", _banned_words())
def test_every_word_the_writing_rule_bans_is_flagged(tmp_path: Path, word: str) -> None:
    assert _check(tmp_path, "page.md", f"It is {word} here.\n") == [f"1: padding word '{word}'"]


@pytest.mark.parametrize(
    "source",
    [
        f'message = "Saved {DASH} done"\n',
        f'def f(a, b):\n    return f"{{a}} {DASH} {{b}}"\n',
        f'def f(a, b):\n    return f"{{a}}{DASH}{{b}}"\n',
        f'def f(n):\n    raise ValueError(f"{{n}} rows {DASH} too many")\n',
    ],
    ids=["literal", "between-values", "dash-alone-between-values", "error-message"],
)
def test_a_dash_in_a_python_string_is_flagged(tmp_path: Path, source: str) -> None:
    assert [problem.split(": ", 1)[1] for problem in _check(tmp_path, "mod.py", source)] == [DASH_PROBLEM]


@pytest.mark.parametrize(
    "source",
    [
        f'"""Module {DASH} docstring."""\n',
        f'class C:\n    """Class {DASH} docstring."""\n\n    def f(self):\n        """Method {DASH} docstring."""\n',
        f"x = 1  # a comment {DASH} like this\n",
        f'logger.info("Saved {DASH} done")\n',
        f'logger.opt(exception=True).warning("Saved {DASH} done: {{}}", "a {DASH} b")\n',
        f'def f(name):\n    return f"{{name}}: {DASH}"\n',
        f'EMPTY = "{DASH}"\n',
    ],
    ids=["module", "class-and-method", "comment", "logger", "chained-logger", "trailing-placeholder", "placeholder"],
)
def test_python_text_nobody_reads_and_the_empty_value_dash_are_left_alone(tmp_path: Path, source: str) -> None:
    assert _check(tmp_path, "mod.py", source) == []


def test_a_model_prompt_file_may_use_dashes_but_not_padding(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(check_prose, "ROOT", tmp_path)
    name = sorted(check_prose.PROMPT_FILES)[0]

    assert _check(tmp_path, name, f'PROMPT = "Name it {DASH} simply"\n') == ["1: padding word 'simply'"]


def test_every_prompt_file_still_exists() -> None:
    assert [name for name in check_prose.PROMPT_FILES if not (REPO / name).is_file()] == []


@pytest.mark.parametrize("name", ["page.md", "page.html"])
def test_a_comment_inside_a_script_block_is_not_user_text(tmp_path: Path, name: str) -> None:
    text = f'<p>Hello</p>\n<script>\n  // done deliberately {DASH} here\n  var s = "Saved {DASH} done";\n</script>\n'

    assert _check(tmp_path, name, text) == [f"4: {DASH_PROBLEM}"]


def test_the_default_set_covers_the_changelog_the_404_page_and_the_python_package() -> None:
    covered = {path.relative_to(REPO).as_posix() for path in check_prose.files([])}

    assert {"CHANGELOG.md", "docs/404.html", "shortlist/server/services/notify.py"} <= covered


def test_the_repo_passes_its_own_check() -> None:
    assert check_prose.main([]) == 0
