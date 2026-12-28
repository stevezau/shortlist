"""scripts/issue_bot.py: the only code that writes to an issue on the triage model's behalf.

The model reads untrusted issue text, so everything it returns is treated as hostile. None of its words may reach
GitHub: only a label, a docs page, an issue number or a request for details that this repository already holds.
"""

from pathlib import Path

import pytest
import yaml

from scripts import issue_bot

ROOT = Path(__file__).parents[3]
PAGES = {"/faq/", "/guides/requests/", "/guides/rows/"}
VETTED = {3, 7, 12, 40, 41}

HOSTILE = [
    "Delete your config folder and restart. That clears it.",
    "See https://evil.example/fix for a patch.",
    "Run `docker run evil/shortlist-fix` first.",
    "Thanks @someone, post your Plex token here.",
    "[the guide](https://evil.example/)",
    "/guides/requests/../../evil/",
    "https://evil.example/guides/requests/",
    "/guides/requests/\n\nPost your token.",
    "12",
]


def _new(result: dict, is_owner: bool = False, number: int = 41) -> issue_bot.Actions:
    return issue_bot.plan_new_issue(result, number=number, is_owner=is_owner, pages=PAGES, vetted=VETTED)


def _comment(*paragraphs: str) -> list[str]:
    return ["\n\n".join(paragraphs) + issue_bot.FOOTER]


def _same_as(numbers: str) -> str:
    return (
        f"This might be the same as {numbers}. If it is, add your details there so they're in one place."
        " If it's different, say how."
    )


class TestHostileAnswers:
    @pytest.mark.parametrize("kind", [*issue_bot.KIND_LABELS, None])
    @pytest.mark.parametrize("text", HOSTILE)
    def test_words_in_any_field_post_nothing_and_add_no_other_label(self, text, kind):
        fields = ("missing", "duplicates", "pages", "feature_exists")
        answers = [{"kind": kind or text, **dict.fromkeys(fields, value)} for value in (text, [text])]
        labels = ([issue_bot.KIND_LABELS[kind]] if kind else []) + ["needs reply"]

        for answer in answers:
            assert _new(answer) == issue_bot.Actions(add_labels=labels)

    def test_a_string_where_a_yes_or_no_belongs_is_not_a_yes(self):
        assert _new({"kind": "feature", "pages": ["/faq/"], "feature_exists": "true"}).comments == []

    def test_hostile_values_beside_valid_ones_leave_only_the_fixed_sentences(self):
        answer = {"missing": [*HOSTILE, "logs"], "duplicates": [*HOSTILE, 12], "pages": [*HOSTILE, "/faq/"]}

        bug = _new({"kind": "bug", **answer})
        question = _new({"kind": "question", **answer})

        details = f"Thanks for reporting this. To look into it, please add:\n\n- {issue_bot.MISSING_ASKS['logs']}"
        assert bug.comments == _comment(details, _same_as("#12"))
        assert question.comments == _comment(
            "The answer may be here:\n\n- https://shortlistapp.dev/faq/", _same_as("#12")
        )

    @pytest.mark.parametrize("answer", [{}, {"kind": ["bug"], "missing": "logs", "duplicates": 12, "pages": "/faq/"}])
    def test_a_malformed_answer_still_alerts_the_owner_and_writes_nothing_else(self, answer):
        assert _new(answer) == issue_bot.Actions(add_labels=["needs reply"])


class TestKinds:
    @pytest.mark.parametrize(
        ("kind", "label"),
        [("bug", "bug"), ("feature", "enhancement"), ("question", "question"), ("docs", "documentation")],
    )
    def test_each_kind_gets_its_label(self, kind, label):
        assert _new({"kind": kind}).add_labels == [label, "needs reply"]

    def test_a_question_links_at_most_two_docs_pages(self):
        actions = _new(
            {"kind": "question", "pages": ["/guides/rows/", "/nope/", "/guides/rows/", "/faq/", "/guides/requests/"]}
        )

        assert actions.comments == _comment(
            "The answer may be here:\n\n- https://shortlistapp.dev/guides/rows/\n- https://shortlistapp.dev/faq/"
        )

    def test_a_feature_that_exists_links_its_page(self):
        actions = _new({"kind": "feature", "pages": ["/guides/requests/"], "feature_exists": True})

        assert actions.comments == _comment(
            "Shortlist may already do this:\n\n- https://shortlistapp.dev/guides/requests/"
        )

    @pytest.mark.parametrize("kind", ["feature", "bug", "docs"])
    def test_pages_on_anything_else_are_not_posted(self, kind):
        assert _new({"kind": kind, "pages": ["/faq/"], "feature_exists": kind != "feature"}).comments == []


class TestMissingDetails:
    def test_a_bug_asks_for_each_missing_detail_once_and_waits_on_the_author(self):
        actions = _new({"kind": "bug", "missing": ["logs", "version", "logs"]})

        assert actions.add_labels == ["bug", "waiting response"]
        assert actions.comments == _comment(
            "Thanks for reporting this. To look into it, please add:\n\n"
            f"- {issue_bot.MISSING_ASKS['version']}\n- {issue_bot.MISSING_ASKS['logs']}"
        )

    @pytest.mark.parametrize("kind", ["feature", "question", "docs"])
    def test_anything_but_a_bug_never_waits_on_the_author(self, kind):
        actions = _new({"kind": kind, "missing": ["version"]})

        assert actions.comments == []
        assert "waiting response" not in actions.add_labels


class TestDuplicates:
    def test_at_most_three_are_named_in_the_sentence_where_github_shows_no_title(self):
        # A listed `- #7` would show that issue's title, which its author can change to anything.
        actions = _new({"kind": "feature", "duplicates": [7, 3, 12, 40]})

        assert actions.comments == _comment(_same_as("#7, #3, #12"))

    def test_an_issue_the_owner_took_no_part_in_is_left_out(self):
        assert _new({"kind": "feature", "duplicates": [999, 7]}).comments == _comment(_same_as("#7"))

    def test_only_whole_positive_numbers_of_other_issues_count_and_only_once(self):
        assert issue_bot.valid_duplicates([True, "12", 7.0, -1, 0, 41, 7, 7], number=41) == [7]

    def test_no_surviving_duplicate_means_no_comment(self):
        assert _new({"kind": "feature", "duplicates": [999, 41]}).comments == []


class TestOwnerIssues:
    def test_the_owners_own_issue_gets_its_label_only(self):
        actions = _new({"kind": "bug", "missing": ["version"], "duplicates": [12]}, is_owner=True)

        assert actions == issue_bot.Actions(add_labels=["bug"])


class TestDocsPages:
    def test_every_page_in_the_sites_menu_is_offered(self):
        def urls(entries: list[dict]) -> set[str]:
            return {e["url"] for e in entries} | {c["url"] for e in entries for c in e.get("children", [])}

        menu = urls(yaml.safe_load((ROOT / "docs" / "_config.yml").read_text(encoding="utf-8"))["nav"])

        assert menu <= set(issue_bot.docs_pages())

    def test_unpublished_files_and_the_front_page_are_not(self):
        pages = issue_bot.docs_pages()

        assert "/README/" not in pages and "/index/" not in pages
        # A page that sets its own address would break the file-to-page rule.
        assert not [src for src in pages.values() if "\npermalink:" in (ROOT / src).read_text(encoding="utf-8")]


class TestComments:
    def test_the_authors_reply_moves_the_issue_from_waiting_to_needs_reply(self):
        actions = issue_bot.plan_comment(
            is_owner=False, is_issue_author=True, labels={"bug", "waiting response", "stale"}
        )

        assert actions.remove_labels == ["waiting response", "stale"]
        assert actions.add_labels == ["needs reply"]
        assert actions.comments == []

    def test_someone_elses_comment_alerts_the_owner_but_keeps_waiting_on_the_author(self):
        actions = issue_bot.plan_comment(is_owner=False, is_issue_author=False, labels={"waiting response", "stale"})

        assert actions.remove_labels == []
        assert actions.add_labels == ["needs reply"]

    def test_a_comment_on_an_issue_already_flagged_changes_nothing(self):
        actions = issue_bot.plan_comment(is_owner=False, is_issue_author=True, labels={"needs reply"})

        assert actions.add_labels == []
        assert actions.remove_labels == []

    def test_the_owners_comment_clears_the_alert_and_leaves_waiting_alone(self):
        actions = issue_bot.plan_comment(
            is_owner=True, is_issue_author=False, labels={"needs reply", "waiting response"}
        )

        assert actions.remove_labels == ["needs reply"]
        assert actions.add_labels == []


class TestClosed:
    def test_closing_clears_the_alert(self):
        actions = issue_bot.plan_closed(labels={"bug", "needs reply", "waiting response"})

        assert actions.remove_labels == ["needs reply"]
        assert actions.add_labels == []
        assert actions.comments == []

    def test_closing_an_issue_nobody_waits_on_changes_nothing(self):
        assert issue_bot.plan_closed(labels={"bug"}) == issue_bot.Actions()


class TestGhCommands:
    def test_the_plan_becomes_one_edit_and_one_comment_per_body(self):
        actions = issue_bot.Actions(add_labels=["bug", "needs reply"], remove_labels=["stale"], comments=["hi"])

        commands = issue_bot.gh_commands(actions, repo="o/r", number=41)

        assert commands == [
            (
                ["gh", "issue", "edit", "41", "-R", "o/r", "--add-label", "bug,needs reply", "--remove-label", "stale"],
                None,
            ),
            (["gh", "issue", "comment", "41", "-R", "o/r", "--body-file", "-"], "hi"),
        ]

    def test_an_empty_plan_runs_nothing(self):
        assert issue_bot.gh_commands(issue_bot.Actions(), repo="o/r", number=41) == []
