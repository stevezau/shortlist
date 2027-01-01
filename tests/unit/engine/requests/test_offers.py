"""The shared chooser: what may be offered, and how little of the AI's answer is believed."""

from __future__ import annotations

import json

import pytest

from shortlist.engine.models import MediaType, PoolTitle, RowLimits
from shortlist.engine.requests.offers import MAX_CONSIDERED, MAX_LOOKED_THROUGH, choose


def title(tmdb_id: int, **kwargs) -> PoolTitle:
    values = {"title": f"Film {tmdb_id}", "votes": 1000, "rating": 7.0, "score": float(100 - tmdb_id)}
    return PoolTitle(tmdb_id=tmdb_id, **{"media_type": MediaType.MOVIE, **values, **kwargs})


class _Curator:
    can_complete = True

    def __init__(self, reply):
        self.reply = reply
        self.prompts: list[str] = []
        self.systems: list[str] = []

    def complete(self, system, user, *, max_tokens=None):
        self.systems.append(system)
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


class TestReleaseDate:
    POOL = (title(1, year=1986, score=12.0), title(2, year=2018, score=11.0), title(3, year=2026, score=10.0))

    @pytest.mark.parametrize(
        ("recency", "order"), [(0.0, [1, 2, 3]), (0.05, [2, 1, 3]), (1.0, [3, 2, 1]), (-1.0, [1, 2, 3])]
    )
    def test_the_lean_reorders_and_removes_nothing(self, recency, order):
        assert ids(choose(self.POOL, 3, recency=recency, year_now=2026)) == order

    def test_a_newer_title_reaches_the_ai_ahead_of_older_ones_with_a_better_score(self):
        older = [title(i, year=1980, score=50.0) for i in range(100, 100 + MAX_CONSIDERED)]
        curator = _Curator([])

        choose([*older, title(1, year=2026, score=10.0)], 5, curator=curator, recency=1.0, year_now=2026)

        assert json.loads(curator.prompts[0])["titles"][0]["id"] == "movie:1"

    @pytest.mark.parametrize(
        ("recency", "said"),
        [
            (0.2, "Lean a little towards newer titles."),
            (0.5, "Prefer newer titles."),
            (0.8, "Strongly prefer newer titles."),
            (-0.2, "Lean a little towards older titles."),
            (-0.5, "Prefer older titles."),
            (-0.8, "Strongly prefer older titles."),
        ],
    )
    def test_the_ai_is_told_which_way_and_how_hard_to_lean(self, recency, said):
        curator = _Curator([])

        choose([title(1)], 1, curator=curator, recency=recency, year_now=2026)

        assert said in curator.systems[0]

    def test_the_ai_is_told_of_no_lean_when_release_date_does_not_count(self):
        curator = _Curator([])

        choose([title(1)], 1, curator=curator, recency=0.0, year_now=2026)

        assert "newer" not in curator.systems[0] and "older" not in curator.systems[0]


class TestTitlesThatGoFirst:
    FIRST = frozenset({(3, MediaType.MOVIE)})

    def test_they_go_ahead_of_a_better_score(self):
        assert ids(choose([title(1), title(2), title(3)], 2, first=self.FIRST)) == [3, 1]

    def test_the_ai_cannot_move_them_back_and_still_words_them(self):
        curator = _Curator([{"id": "movie:2", "reason": "Loud."}, {"id": "movie:3", "reason": "Quiet."}])

        offers = choose([title(1), title(2), title(3)], 2, first=self.FIRST, curator=curator)

        assert [(o.title.tmdb_id, o.reason) for o in offers] == [(3, "Quiet."), (2, "Loud.")]

    def test_many_the_last_check_turns_down_leave_the_places_to_the_others(self):
        turned_down = [title(n) for n in range(100, 140)]
        first = {(t.tmdb_id, t.media_type) for t in turned_down}

        offers = choose(
            [*turned_down, title(1), title(2)], 2, first=first, allow=lambda ts: [t for t in ts if t.tmdb_id < 100]
        )

        assert ids(offers) == [1, 2]

    def test_the_ai_is_told_of_no_more_titles_than_without_them(self):
        curator = _Curator([])
        pool = [title(n) for n in range(1, 101)]

        choose(pool, 2, first={(n, MediaType.MOVIE) for n in range(1, 41)}, curator=curator)

        assert len(json.loads(curator.prompts[0])["titles"]) == MAX_CONSIDERED

    def test_one_that_may_not_be_offered_stays_out(self):
        assert ids(choose([title(1), title(3)], 2, first=self.FIRST, skip={(3, MediaType.MOVIE)})) == [1]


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


#: What the AI picked on an earlier day, best first.
_CHOSEN = {(3, MediaType.MOVIE): "A quiet one.", (2, MediaType.MOVIE): "", (9, MediaType.MOVIE): "Gone."}


class TestPickedEarlierByTheAi:
    def test_they_go_ahead_of_a_better_score_in_the_ais_order_with_its_words(self):
        offers = choose([title(1), title(2), title(3)], 3, chosen=_CHOSEN)

        assert [(o.title.tmdb_id, o.by_ai) for o in offers] == [(3, True), (2, True), (1, False)]
        assert [o.reason for o in offers] == ["A quiet one.", *["Picked from what you watch."] * 2]

    def test_one_that_may_no_longer_be_offered_stays_out(self):
        assert ids(choose([title(1), title(3)], 2, chosen=_CHOSEN, skip={(3, MediaType.MOVIE)})) == [1]

    def test_what_goes_first_still_does(self):
        assert ids(choose([title(1), title(3)], 2, chosen=_CHOSEN, first={(1, MediaType.MOVIE)})) == [1, 3]

    def test_only_what_the_ai_answered_with_is_marked_as_its_own(self):
        offers = choose([title(1), title(2)], 2, curator=_Curator([{"id": "movie:2", "reason": "Loud."}]))

        assert [(o.title.tmdb_id, o.by_ai) for o in offers] == [(2, True), (1, False)]


class TestTheRowsOwnLimits:
    POOL = (title(1, year=1999), title(2, year=2015, rating=6.4), title(3, year=2024, rating=7.96), title(4, year=None))

    @pytest.mark.parametrize(
        ("limits", "kept"),
        [
            (RowLimits(), [1, 2, 3, 4]),
            (RowLimits(min_year=2015), [2, 3, 4]),
            (RowLimits(max_year=2015), [1, 2, 4]),
            (RowLimits(min_year=2000, max_year=2020), [2, 4]),
            (RowLimits(min_rating=7.0), [1, 3, 4]),
            (RowLimits(min_rating=8.0), [3]),
            (RowLimits(min_rating=0), [1, 2, 3, 4]),
        ],
        ids=["none", "from", "to", "between", "rated", "rated as shown", "rated 0 is no limit"],
    )
    def test_a_title_outside_them_is_not_offered(self, limits, kept):
        assert ids(choose(self.POOL, 4, limits=limits)) == kept

    def test_they_hold_for_a_title_that_waits_and_for_one_the_ai_picked_before(self):
        waiting, picked = (1, MediaType.MOVIE), (2, MediaType.MOVIE)
        offers = choose(self.POOL, 4, limits=RowLimits(min_year=2016), first={waiting}, chosen={picked: "A quiet one."})
        assert ids(offers) == [3, 4]

    def test_the_ai_is_told_of_none_it_could_not_use(self):
        curator = _Curator([])
        choose(self.POOL, 4, limits=RowLimits(min_year=2016), curator=curator)
        assert [t["id"] for t in json.loads(curator.prompts[0])["titles"]] == ["movie:3", "movie:4"]


class TestWhatTheOwnerSaysToLookFor:
    def test_the_ai_is_told_in_the_owners_words_and_shown_more_titles(self):
        curator, plain = _Curator([]), _Curator([])
        pool = [title(n) for n in range(1, 101)]

        choose(pool, 2, look_for="Nothing scary.", curator=curator)
        choose(pool, 2, curator=plain)

        assert "\nNothing scary.\n" in curator.systems[0]
        assert "what to look for" not in plain.systems[0]
        shown = [len(json.loads(asked.prompts[0])["titles"]) for asked in (curator, plain)]
        assert shown == [MAX_LOOKED_THROUGH, MAX_CONSIDERED]
