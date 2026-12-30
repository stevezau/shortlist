"""The AI's changes to the owner's own email template."""

from __future__ import annotations

import pytest

from shortlist.engine.curator.base import KEY_REFUSED, NO_ANSWER
from shortlist.server.services.email import template as email_template
from shortlist.server.services.email.message import Design
from shortlist.server.services.email.template_ai import TemplateAIError, change
from shortlist.server.services.email.template_starter import starter

CURRENT = "<body><p>{{ headline }}</p></body>\n"
CHANGED = "<body><h1>{{ headline }}</h1></body>\n"
BROKEN = "<body>\n<p>{{ headlin }}</p></body>\n"


class _Curator:
    name = "anthropic"
    can_complete = True

    def __init__(self, *answers: str | Exception):
        self.answers = list(answers)
        self.calls: list[tuple[str, str, int | None]] = []

    def complete(self, system: str, user: str, *, max_tokens: int | None = None) -> str:
        self.calls.append((system, user, max_tokens))
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _answer(template: str = CHANGED, said: str = "Made the heading bigger.") -> str:
    return f"{said}\n\n```html\n{template}```\n"


def _failure(curator: _Curator, template: str = CURRENT) -> str:
    with pytest.raises(TemplateAIError) as caught:
        change(curator, template, "Bigger heading")
    return str(caught.value)


class TestChange:
    def test_a_good_answer_is_returned_after_one_call(self):
        curator = _Curator(_answer())

        changed = change(curator, CURRENT, "Bigger heading")

        assert (changed.template, changed.said) == (CHANGED, "Made the heading bigger.")
        assert len(curator.calls) == 1

    def test_the_user_message_is_the_request_and_the_template_and_nothing_else(self):
        curator = _Curator(_answer())

        change(curator, CURRENT, "  Bigger heading  ")

        assert curator.calls[0][1] == (
            f"<request>\nBigger heading\n</request>\n\n<current_template>\n{CURRENT}\n</current_template>"
        )

    def test_the_reply_has_room_for_the_whole_template_and_more(self):
        template = starter(Design())
        curator = _Curator(_answer())

        change(curator, template, "Bigger heading")

        assert curator.calls[0][2] == len(template) // 2 + 8_000

    def test_no_model_to_ask_makes_no_call(self):
        curator = _Curator()
        curator.can_complete = False

        assert "Connect an AI provider" in _failure(curator)
        assert curator.calls == []


class TestAnswerShapes:
    @pytest.mark.parametrize(
        "answer",
        [
            f"Done.\n```\n{CHANGED}```",
            f"Done.\n```html the new one\n{CHANGED}```  ",
            f"Done.\r\n```html\r\n{CHANGED.strip()}\r\n```\r\n",
            f"```html\n{CHANGED}```\nDone.",
        ],
    )
    def test_the_block_is_the_template(self, answer):
        changed = change(_Curator(answer), CURRENT, "Bigger heading")

        assert (changed.template, changed.said) == (CHANGED, "Done.")

    @pytest.mark.parametrize(
        ("prose", "said"),
        [
            ("", "Changed your template."),
            ("---", "Changed your template."),
            (
                "## **Moved** the `ready_title` _up_. I also tidied it.",
                "Moved the ready_title up.",
            ),
            ("- Changed [the link](https://example.com) colour", "Changed the link colour"),
        ],
    )
    def test_what_changed_is_one_plain_sentence(self, prose, said):
        assert change(_Curator(_answer(said=prose)), CURRENT, "x").said == said

    def test_what_changed_is_held_to_200_characters(self):
        said = change(_Curator(_answer(said="word " * 20_000)), CURRENT, "x").said

        assert len(said) <= 200
        assert said.endswith("…")


class TestRetry:
    def test_a_refused_template_is_asked_for_again_with_the_problem_its_line_and_the_template(self):
        curator = _Curator(_answer(BROKEN), _answer())

        assert change(curator, CURRENT, "Bigger heading").template == CHANGED
        again = curator.calls[1][1]
        assert "Line 2: There is no “headlin”. Did you mean “headline”?" in again
        assert f"<your_last_template>\n{BROKEN}</your_last_template>" in again
        assert f"<current_template>\n{CURRENT}\n</current_template>" in again

    def test_a_second_refused_template_fails_without_a_third_call(self):
        curator = _Curator(_answer(BROKEN), _answer(BROKEN), _answer())

        assert _failure(curator) == (
            "The AI's template did not work: Line 2: There is no “headlin”. Did you mean “headline”? "
            "Your template is unchanged. Try again."
        )
        assert len(curator.calls) == 2

    @pytest.mark.parametrize(
        ("answer", "problem"),
        [
            ("I can do that.", "The answer has no ```html block."),
            ("", "The answer has no ```html block."),
            (f"Done.\n```html\n{CHANGED}", "The answer stopped before the template ended."),
            ("Done.\n```html\n\n```", "The answer's template is empty."),
        ],
    )
    def test_an_answer_without_a_whole_template_is_a_problem(self, answer, problem):
        curator = _Curator(answer, answer)

        assert _failure(curator) == "The AI didn't send back a whole template. Your template is unchanged. Try again."
        assert len(curator.calls) == 2
        assert problem in curator.calls[1][1]
        assert "<your_last_template>" not in curator.calls[1][1]

    @pytest.mark.parametrize("answers", [[_answer(CURRENT)], [_answer(BROKEN), _answer(CURRENT)]])
    def test_the_template_the_owner_already_has_is_no_change(self, answers):
        curator = _Curator(*answers)

        assert _failure(curator) == "The AI changed nothing. Say it another way."
        assert len(curator.calls) == len(answers)


class TestProviderFailure:
    def test_the_owner_gets_advice_and_none_of_the_providers_words(self):
        error = RuntimeError("secret-key-fragment")
        error.status_code = 401
        curator = _Curator(error)

        assert _failure(curator) == KEY_REFUSED
        assert len(curator.calls) == 1

    def test_a_failure_on_the_second_call_is_not_retried(self):
        curator = _Curator(_answer(BROKEN), RuntimeError("secret-key-fragment"))

        assert _failure(curator) == NO_ANSWER
        assert len(curator.calls) == 2


class TestSystemPrompt:
    @pytest.fixture
    def prompt(self) -> str:
        curator = _Curator(_answer())
        change(curator, CURRENT, "x")
        return curator.calls[0][0]

    def test_it_names_every_value_with_its_description(self, prompt):
        for value in (*email_template.VALUES, *email_template.TITLE_VALUES):
            assert f"- {value.name}: {value.description}" in prompt

    def test_it_names_exactly_the_filters_and_tests_the_check_allows(self, prompt):
        assert f"Filters: {', '.join(email_template.FILTER_NAMES)}." in prompt
        assert f"Tests: {', '.join(email_template.TEST_NAMES)}." in prompt
        assert all(f"loop.{name}" in prompt for name in email_template.LOOP_KINDS)

    def test_every_value_a_made_up_email_leaves_empty_is_said_to_be_possibly_empty(self):
        for parts in ("ready", "ask"):
            sample = email_template._sample(parts)
            empty = {name for name, value in sample.items() if not value and not name.startswith("_")}
            assert empty <= {value.name for value in email_template.VALUES if value.can_be_empty}
            for title in (*sample["ready"], *sample["ask"]):
                assert {name for name, value in title.items() if not value} <= {
                    value.name for value in email_template.TITLE_VALUES if value.can_be_empty
                }

    def test_its_stop_link_lines_pass_the_check(self, prompt):
        line = next(line for line in prompt.splitlines() if line.startswith("- Keep the link that stops"))

        email_template.check(f"<body>{line.split(': ', 1)[1]}</body>")

    def test_it_holds_no_title_or_person(self, prompt):
        sample = email_template._sample("both")
        for title in (*sample["ready"], *sample["ask"]):
            assert title["title"] not in prompt
        assert sample["user"] not in prompt
