"""Tags shaped `<number>-<name>`: Seerr's requester tag, which an owner's own tag or pattern can also take."""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest

from shortlist.engine.clients.seerr import SeerrError
from shortlist.engine.models import ArrTarget, RequestSources, SeerrTarget, UserProfile, UserType
from shortlist.engine.requests_row import RequestLedger, collect_requests

SEERR = SeerrTarget(url="http://seerr", api_key="k")
ARR = ArrTarget(url="http://arr", api_key="k", quality_profile_id=0, root_folder="")


def _person(n: int, **kw) -> UserProfile:
    kw.setdefault("username", f"person{n}")
    return UserProfile(plex_account_id=100000 + n, user_type=UserType.SHARED, slug=f"person{n}", **kw)


def _seerr(users: dict[int, int | None] | None = None, *, down: bool = False) -> MagicMock:
    client = MagicMock()
    client.requests.return_value = []
    client.arr_settings.return_value = {}
    client.media_dates.return_value = {}
    if down:
        client.user_identities.side_effect = SeerrError("down")
    else:
        client.user_identities.return_value = {
            uid: {"created_at": None, "plex_id": pid} for uid, pid in (users or {}).items()
        }
    return client


def _collect(
    label: str, people: list[UserProfile], seerr: MagicMock | None, *, patterns: tuple[str, ...] = ()
) -> RequestLedger:
    radarr = MagicMock()
    radarr.app_name = "Radarr"
    radarr.tags.return_value = {1: label}
    radarr.movies.return_value = [{"tmdbId": 501, "tags": [1], "hasFile": True, "movieFile": {}, "title": "A"}]
    sources = RequestSources(overseerr=SEERR if seerr else None, radarr=ARR)
    return collect_requests(sources, people, seerr=seerr, radarr=radarr, patterns=frozenset(patterns))


def _credited(ledger: RequestLedger) -> list[int]:
    return [t.plex_account_id for t in ledger.titles]


class TestAnOwnTagWhileOverseerrCannotBeRead:
    """The number may be someone else's Overseerr account, and nothing can say so: nobody is credited."""

    @pytest.mark.parametrize(
        "seerr",
        [_seerr(down=True), _seerr(users={})],
        ids=["user-list-fails", "user-list-empty"],
    )
    def test_a_number_shaped_own_tag_credits_nobody(self, seerr):
        ledger = _collect("12-x", [_person(1), _person(2, requested_by_tag="12-x")], seerr)

        assert ledger.titles == []
        assert [m.plex_account_id for m in ledger.tag_matches] == [None]

    def test_the_holders_own_chosen_account_still_credits_them(self):
        ben = _person(2, requested_by_tag="12-x", seerr_user_id=12)

        assert _credited(_collect("12-x", [ben], _seerr(down=True))) == [ben.plex_account_id]

    def test_a_tag_without_a_number_is_unaffected(self):
        ben = _person(2, requested_by_tag="kids")

        assert _credited(_collect("kids", [ben], _seerr(down=True))) == [ben.plex_account_id]

    def test_a_read_that_works_credits_the_holder_of_an_unknown_number(self):
        ben = _person(2, requested_by_tag="12-x")

        assert _credited(_collect("12-x", [ben], _seerr(users={1: 5}))) == [ben.plex_account_id]


DADS = {"username": "dads", "nickname": "2 Dads"}


class TestAPatternTagThatStartsWithANumber:
    def test_it_is_theirs_when_overseerr_has_no_account_with_that_number(self):
        dads = _person(1, **DADS)

        ledger = _collect("2-dads", [dads], _seerr(users={7: 5}), patterns=("{name}",))

        assert _credited(ledger) == [dads.plex_account_id]
        assert [m.source for m in ledger.tag_matches] == ["pattern"]

    def test_it_is_theirs_without_overseerr_and_raises_no_advice(self):
        dads = _person(1, **DADS)

        ledger = _collect("2-dads", [dads], None, patterns=("{name}",))

        assert _credited(ledger) == [dads.plex_account_id]
        assert ledger.problems == []

    def test_a_number_tag_no_pattern_claims_still_says_to_connect_overseerr(self):
        ledger = _collect("9-zed", [_person(1, **DADS)], None, patterns=("{name}",))

        assert ledger.titles == []
        assert any("Overseerr isn't connected" in p for p in ledger.problems)

    def test_the_overseerr_account_and_the_pattern_naming_one_person_holds_for_every_row(self):
        dads = _person(1, **DADS)

        ledger = _collect("2-dads", [dads], _seerr(users={2: dads.plex_account_id}), patterns=("{name}",))

        assert [(t.plex_account_id, t.pattern) for t in ledger.titles] == [(dads.plex_account_id, "")]

    @pytest.mark.parametrize("account_of", [100002, 999], ids=["someone-else", "nobody-on-the-server"])
    def test_an_overseerr_account_of_that_number_that_is_not_theirs_makes_it_ambiguous(self, account_of):
        people = [_person(1, **DADS), _person(2)]

        ledger = _collect("2-dads", people, _seerr(users={2: account_of}), patterns=("{name}",))

        assert ledger.titles == []
        assert [(m.plex_account_id, m.ambiguous) for m in ledger.tag_matches] == [(None, True)]

    def test_a_number_chosen_for_someone_else_is_ambiguous_without_overseerr(self):
        people = [_person(1, **DADS), _person(2, seerr_user_id=2)]

        ledger = _collect("2-dads", people, None, patterns=("{name}",))

        assert ledger.titles == []
        assert [m.ambiguous for m in ledger.tag_matches] == [True]

    def test_nobody_is_credited_while_overseerr_cannot_be_read(self):
        ledger = _collect("2-dads", [_person(1, **DADS)], _seerr(down=True), patterns=("{name}",))

        assert ledger.titles == []
