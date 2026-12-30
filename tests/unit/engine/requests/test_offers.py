"""The shared chooser: what may be offered, and how little of the AI's answer is believed."""

from __future__ import annotations

import json

import pytest

from shortlist.engine.models import MediaType, PoolTitle
from shortlist.engine.requests.offers import choose


def title(tmdb_id: int, **kwargs) -> PoolTitle:
    values = {"title": f"Film {tmdb_id}", "votes": 1000, "rating": 7.0, "score": float(100 - tmdb_id)}
    return PoolTitle(tmdb_id=tmdb_id, **{"media_type": MediaType.MOVIE, **values, **kwargs})


class _Curator:
    can_complete = True

    def __init__(self, reply):
        self.reply = reply
        self.prompts: list[str] = []

    def complete(self, system, user, *, max_tokens=None):
        self.prompts.append(user)
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply if isinstance(self.reply, str) else json.dumps(self.reply)


def ids(offers) -> list[int]:
    return [o.title.tmdb_id for o in offers]


class TestWithoutAi:
    def test_score_order_and_the_watched_reason(self):
        offers = choose([title(2), title(1, seed_title="Past Lives")], 5)

        assert ids(offers) == [1, 2]
        assert [o.reason for o in offers] == ["Because you watched Past Lives", "Picked from what you watch."]

    def test_what_may_not_be_offered_is_left_out(self):
        pool = [title(1), title(2, votes=299), title(3), title(4, genres=("Horror",)), title(5)]

        offers = choose(pool, 8, skip={(1, MediaType.MOVIE)}, blocked={3}, excluded_genres={"horror"})

        assert ids(offers) == [5]

    def test_a_restriction_profile_gets_nothing(self):
        assert choose([title(1)], 3, restricted=True) == []

    def test_a_long_reason_is_cut_to_ninety_characters(self):
        offers = choose([title(1, seed_title="A very long name " * 10)], 1)

        assert len(offers[0].reason) <= 90


class TestWithAi:
    def test_it_orders_words_and_is_filled_up_from_score_order(self):
        curator = _Curator([{"id": "movie:3", "reason": "A quiet story."}])

        offers = choose([title(1), title(2), title(3)], 3, curator=curator, watched=["Heat"])

        assert ids(offers) == [3, 1, 2]
        assert offers[0].reason == "A quiet story."
        assert "Heat" in curator.prompts[0]

    def test_an_id_it_was_not_given_is_dropped(self):
        curator = _Curator([{"id": "movie:99", "reason": "Made up."}, {"id": "movie:2", "reason": "Real."}])

        assert ids(choose([title(1), title(2)], 1, curator=curator)) == [2]

    def test_a_reason_with_a_link_an_invented_number_or_too_long_is_replaced(self):
        curator = _Curator(
            [
                {"id": "movie:1", "reason": "See www.example.com"},
                {"id": "movie:2", "reason": "Won 9 Oscars."},
                {"id": "movie:3", "reason": "x" * 91},
                {"id": "movie:4", "reason": "Made in 1999."},
            ]
        )
        pool = [title(1), title(2, rating=6.5), title(3), title(4, year=1999)]

        offers = choose(pool, 4, curator=curator)

        assert [o.reason for o in offers] == ["Picked from what you watch."] * 3 + ["Made in 1999."]

    @pytest.mark.parametrize("site", ["evil.ru", "evil.zip/login", "bob@evil"])
    def test_a_reason_a_mail_app_would_turn_into_a_link_is_replaced(self, site):
        curator = _Curator([{"id": "movie:1", "reason": f"See {site} for more"}])

        assert choose([title(1)], 1, curator=curator)[0].reason == "Picked from what you watch."

    def test_a_provider_that_fails_leaves_score_order(self):
        offers = choose([title(2), title(1)], 2, curator=_Curator(RuntimeError("down")))

        assert ids(offers) == [1, 2]


class TestOnlyFilmsOrOnlyShows:
    POOL = (title(1), title(2, media_type=MediaType.SHOW), title(3), title(4, media_type=MediaType.SHOW))

    @pytest.mark.parametrize(
        ("media", "kept"), [(None, [1, 2, 3, 4]), (MediaType.MOVIE, [1, 3]), (MediaType.SHOW, [2, 4])]
    )
    def test_the_other_kind_is_left_out_before_anything_is_counted(self, media, kept):
        assert ids(choose(self.POOL, 4, media=media)) == kept
        assert ids(choose(self.POOL, 1, media=media)) == kept[:1]

    def test_the_ai_is_never_told_of_a_title_it_could_not_use(self):
        curator = _Curator([{"id": "show:4", "reason": "A quiet one."}, {"id": "movie:1", "reason": "Not asked for."}])

        offers = choose(self.POOL, 2, media=MediaType.SHOW, curator=curator)

        assert [t["id"] for t in json.loads(curator.prompts[0])["titles"]] == ["show:2", "show:4"]
        assert ids(offers) == [4, 2]

    def test_the_ai_words_as_many_as_it_is_asked_for_and_the_rest_follow_in_score_order(self):
        curator = _Curator([{"id": "movie:3", "reason": "A quiet one."}])

        offers = choose(self.POOL, 4, curator=curator, ask_for=2)

        assert json.loads(curator.prompts[0])["pick"] == 2
        assert ids(offers) == [3, 1, 2, 4]
        assert [o.reason for o in offers] == ["A quiet one.", *["Picked from what you watch."] * 3]
