"""scripts/issue_context.py: what the issue bot's model gets to see.

The model has no tools, so this script is its only window into the repo. It must hand over public repo files
only, chosen from `git ls-files`, and never let a path from the model's answer reach anything else.
"""

import json
import subprocess
from pathlib import Path

from scripts import issue_context


def _repo(tmp_path: Path) -> Path:
    files = {
        "shortlist/engine/rows/personal.py": "def build_row():\n    return 1\n",
        "docs/guides/requests.md": "# Requests\nAsk Radarr for titles.\n",
        "web/src/test/foo.test.tsx": "test()\n",
        "web/src/logo.png": "png",
        "README.md": "readme\n",
        ".env": "SECRET=1\n",
    }
    for path, text in files.items():
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / path).write_text(text)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-f", *files], cwd=tmp_path, check=True)
    return tmp_path


class TestFileIndex:
    def test_only_tracked_text_files_under_the_app_and_docs_are_offered(self, tmp_path):
        index = issue_context.file_index(_repo(tmp_path))

        assert sorted(index) == ["docs/guides/requests.md", "shortlist/engine/rows/personal.py"]


class TestChoices:
    def test_only_indexed_paths_survive_however_the_model_spells_others(self):
        index = {"shortlist/engine/rows/personal.py", "docs/guides/requests.md"}
        answer = {
            "files": [
                "/proc/self/environ",
                "../../.env",
                "shortlist/engine/../../.env",
                "~/.claude/.credentials.json",
                "docs/guides/requests.md",
                "docs/guides/requests.md",
                5,
                "shortlist/engine/rows/personal.py",
            ]
        }

        assert issue_context.choose_files(answer, index) == [
            "docs/guides/requests.md",
            "shortlist/engine/rows/personal.py",
        ]

    def test_at_most_six_files(self):
        index = {f"docs/{n}.md" for n in range(10)}

        assert len(issue_context.choose_files({"files": sorted(index)}, index)) == issue_context.MAX_FILES

    def test_keywords_are_trimmed_bounded_and_unique(self):
        answer = {"keywords": [" build_row ", "build_row", "ab", "x" * 61, None, "Take turns"]}

        assert issue_context.choose_keywords(answer) == ["build_row", "Take turns"]


class TestExcerpt:
    def test_a_short_file_is_shown_whole_with_line_numbers(self):
        assert issue_context.excerpt("a\nb\n", []) == "1: a\n2: b"

    def test_a_long_file_shows_windows_around_keyword_hits_within_the_cap(self):
        lines = [f"line {n} filler {'x' * 80}" for n in range(1, 1001)]
        lines[499] = "def take_turns():"

        out = issue_context.excerpt("\n".join(lines), ["TAKE_TURNS"])

        assert "500: def take_turns():" in out
        assert "1: line 1 " not in out
        assert len(out) <= issue_context.PER_FILE_CHARS

    def test_a_file_with_more_hits_than_fit_is_cut_at_the_per_file_cap(self):
        out = issue_context.excerpt("\n".join(f"take_turns {'x' * 80}" for _ in range(1000)), ["take_turns"])

        assert len(out) == issue_context.PER_FILE_CHARS

    def test_a_long_file_with_no_keyword_hit_shows_its_head(self):
        lines = [f"line {n} filler {'x' * 80}" for n in range(1, 1001)]
        head = 2 * issue_context.WINDOW_LINES

        out = issue_context.excerpt("\n".join(lines), ["take_turns"])

        assert out == "\n".join(f"{n}: {line}" for n, line in enumerate(lines[:head], start=1))

    def test_the_whole_context_stays_under_the_total_cap(self, tmp_path):
        for n in range(6):
            (tmp_path / f"f{n}.py").write_text("\n".join(f"take_turns {'y' * 100}" for _ in range(2000)))

        context = issue_context.build_context(tmp_path, [f"f{n}.py" for n in range(6)], ["take_turns"])

        assert len(context) <= issue_context.TOTAL_CHARS + 20


class TestPrompts:
    def test_the_second_prompt_leaves_the_request_for_details_to_the_bot(self):
        # The bot appends the fixed request itself; a model asking too would ask twice.
        prompt = " ".join(issue_context.second_prompt("Title: x", "(no files)").split())

        assert "Never ask the reporter for details: the bot adds that request after your reply." in prompt

    def test_the_schemas_print_as_json(self, capsys):
        assert issue_context.main(["issue_context.py", "schema", "first"]) == 0
        assert json.loads(capsys.readouterr().out)["required"] == [
            "labels",
            "missing",
            "duplicates",
            "files",
            "keywords",
        ]
