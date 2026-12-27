"""Group labels: seven labels per private row, seven excludes per account, instead of one exclude per person.

A coded owner's rows carry `shortlistgroup_<bit>_<value>` for each of 7 bits. An account with a different code
differs in at least one bit, so excluding the OPPOSITE of each of its own bits hides every foreign coded row
and never its own. The person label is added back only where those excludes cannot hide a row.

Filters are judged with the independent evaluators in `privacy_support.py`, never with the parser
under test.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import ClassVar
from unittest.mock import MagicMock

from hypothesis import given, settings
from hypothesis import strategies as st

from shortlist.engine.models import GROUP_BITS, GROUP_LABEL_PREFIX, OwnedRow
from shortlist.engine.plex.delivery import _apply_shortlist_label
from shortlist.engine.plex.privacy import (
    PAIR_CODE,
    clear_our_excludes,
    complete_code,
    covered_person_labels,
    enforced_excludes,
    group_excludes,
    is_group_label,
    row_group_labels,
    rows_hidden,
    unenforced_excludes,
    verified_row_groups,
)
from tests.conftest import make_profile, plextv_user
from tests.plex_doubles import plex_client
from tests.strategies import filter_string
from tests.unit.engine.plex.privacy_support import (
    coded_row,
    codes,
    hidden_everywhere,
    read_conditions,
    sync_account,
    titlecase,
    visible_left_to_right,
    visible_or_binds_tighter,
)

ALL_GROUP_LABELS = sorted({f"{GROUP_LABEL_PREFIX}_{bit}_{value}" for bit in range(GROUP_BITS) for value in (0, 1)})
FIELDS = ("filterMovies", "filterTelevision")


class TestTheCode:
    @given(codes, codes)
    def test_any_two_different_codes_hide_each_other(self, c, d):
        if c != d:
            assert group_excludes(c) & set(row_group_labels(d))

    @given(codes)
    def test_an_account_never_excludes_its_own_code(self, c):
        assert not group_excludes(c) & set(row_group_labels(c))
        assert len(group_excludes(c)) == GROUP_BITS

    @given(codes)
    def test_the_no_code_pair_hides_every_coded_row(self, c):
        """The docs tell owners to put these two names on invites (#327), so they can never change."""
        pair = group_excludes(None)
        assert pair == {"shortlistgroup_0_0", "shortlistgroup_0_1"}
        assert pair & set(row_group_labels(c))

    @given(codes, st.integers(0, GROUP_BITS - 1))
    def test_complete_code_round_trips_and_refuses_partial_or_doubled_codes(self, c, bit):
        row = list(row_group_labels(c))
        assert len(row) == GROUP_BITS
        assert complete_code(row) == c
        assert complete_code([titlecase(label) for label in row]) == c, "Plex title-cases what it stores"
        assert complete_code([*row, "Shortlist_sam", "Shortlist"]) == c, "other labels are not part of the code"
        assert complete_code(row[:bit] + row[bit + 1 :]) is None
        assert complete_code([*row, group_excludes(c) and sorted(group_excludes(c))[bit]]) is None
        assert complete_code([]) is None

    def test_a_label_outside_the_seven_bits_is_not_a_code(self):
        assert complete_code([*row_group_labels(3)[:-1], "shortlistgroup_9_0"]) is None

    def test_is_group_label_reads_decoded_and_casefolded(self):
        assert is_group_label("Shortlistgroup_3_1")
        assert is_group_label("shortlistgroup%5F3%5F1")
        assert not is_group_label("shortlist_sam")
        assert not is_group_label("shortlist")


class TestRowsHidden:
    def test_rows_hidden_is_false_for_a_person_with_no_rows_or_one_uncovered_row(self):
        enforced = {"shortlistgroup_1_1"}
        covered = frozenset({"shortlistgroup_1_1", "shortlistgroup_2_0"})
        uncovered = frozenset({"shortlistgroup_2_0"})
        assert rows_hidden([], enforced) is False
        assert rows_hidden([covered], enforced) is True
        assert rows_hidden([covered, uncovered], enforced) is False
        assert rows_hidden([uncovered], enforced) is False

    @given(
        filter_string,
        st.sampled_from("&|"),
        st.sets(st.sampled_from(ALL_GROUP_LABELS), max_size=4),
        st.sets(st.sampled_from(ALL_GROUP_LABELS), max_size=7),
        st.sampled_from(["lower", "title"]),
    )
    def test_rows_hidden_matches_the_fake_pms_evaluator(self, raw, sep, excluded, row, case):
        filt = f"{raw}{sep if raw else ''}label!={','.join(sorted(excluded))}" if excluded else raw
        stored = {titlecase(x) if case == "title" else x for x in row}
        enforced = enforced_excludes(filt)
        hidden = rows_hidden([frozenset(x.lower() for x in stored)], enforced)
        if hidden:
            assert hidden_everywhere(filt, stored), f"rows_hidden said hidden, a real PMS shows it: {filt!r} {stored}"
        if not raw:
            # With nothing but the exclude clause, hidden is exactly "carries an excluded label".
            assert hidden is (bool(excluded & {x.lower() for x in stored}))
            assert hidden is hidden_everywhere(filt, stored)

    def test_visible_collection_keys_lists_what_the_account_sees(self):
        pms = plex_client()
        pms.sections = lambda: ["s1", "s2"]
        pms._section_collections = lambda s: (
            [SimpleNamespace(ratingKey=5), SimpleNamespace(ratingKey=6)]
            if s == "s1"
            else [SimpleNamespace(ratingKey=7)]
        )
        assert pms.visible_collection_keys() == {5, 6, 7}


@st.composite
def _merge_case(draw):
    raw = draw(filter_string)
    code = draw(st.none() | codes)
    pre = draw(st.sets(st.sampled_from(ALL_GROUP_LABELS), max_size=8))
    # A group clause joined by `|` is damage of the pre-#116 kind: repairing it restores the owner's own
    # condition, which is a different meaning on purpose, so only the undamaged shapes are compared below.
    damaged = False
    if pre:
        clause = "label!=" + ",".join(sorted(pre))
        sep = draw(st.sampled_from("&|")) if raw else ""
        damaged = sep == "|"
        raw = f"{raw}{sep}{clause}"
    people = {}
    for name in ("ann", "bob", "cat"):
        rows = []
        for _ in range(draw(st.integers(0, 2))):
            kind = draw(st.sampled_from(["complete", "partial", "doubled", "empty", "own"]))
            other = draw(codes)
            labels = set(row_group_labels(other))
            if kind == "partial":
                labels = set(draw(st.lists(st.sampled_from(sorted(labels)), max_size=6, unique=True)))
            elif kind == "doubled":
                labels |= set(draw(st.lists(st.sampled_from(ALL_GROUP_LABELS), min_size=1, max_size=3)))
            elif kind == "empty":
                labels = set()
            elif kind == "own" and code is not None:
                labels = set(row_group_labels(code))
            rows.append(frozenset(labels))
        people[name] = rows
    return raw, code, people, damaged


class TestTheMerge:
    @settings(max_examples=300, deadline=None)
    @given(_merge_case())
    def test_merge_property_every_foreign_row_is_hidden_after_the_write(self, case):
        raw, code, people, damaged = case
        stored = {name: f"Shortlist_{name}" for name in people}
        row_groups = {f"shortlist_{name}": rows for name, rows in people.items()}
        out, _ = sync_account(raw, code=code, row_groups=row_groups, stored=stored)
        pool = sorted(
            {v for _s, _f, _o, values in read_conditions(raw) for v in values if not v.startswith("shortlist")} | {"zz"}
        )
        for field in FIELDS:
            for name, rows in people.items():
                for groups in rows or [frozenset()]:
                    row = {f"Shortlist_{name}", "Shortlist", *(titlecase(g) for g in groups)}
                    assert hidden_everywhere(out[field], row), (raw, code, name, groups, out[field])
            assert unenforced_excludes(out[field], group_excludes(code)) == set()
            for subset in () if damaged else ([], pool[:1], pool[:2], pool):
                item = {"label": set(subset)}
                for model in (visible_left_to_right, visible_or_binds_tighter):
                    assert model(out[field], item) is model(raw, item), (raw, out[field], subset)

    def test_a_covered_person_label_is_never_added_and_never_removed_by_the_merge(self):
        ann, bob = coded_row(9), frozenset()
        enforced_filter = "label!=" + ",".join(sorted(group_excludes(5)))
        stored = {"ann": "Shortlist_ann", "bob": "Shortlist_bob"}
        groups = {"shortlist_ann": [ann], "shortlist_bob": [bob]}

        out, _ = sync_account(enforced_filter, code=5, row_groups=groups, stored=stored)
        assert "Shortlist_ann" not in out["filterMovies"], "never added"
        assert "Shortlist_bob" in out["filterMovies"]

        out, _ = sync_account(enforced_filter + ",Shortlist_ann", code=5, row_groups=groups, stored=stored)
        assert "Shortlist_ann" in out["filterMovies"], "never removed"

    def test_the_write_and_its_credit_start_from_the_second_read(self):
        """The roster copy enforces the group excludes that would cover ann; by the time of the write the owner's
        edit has replaced them, so her person label has to go on and nothing of the older copy survives."""
        enforced_filter = "label!=" + ",".join(sorted(group_excludes(5)))
        stored = {"ann": "Shortlist_ann", "bob": "Shortlist_bob"}
        groups = {"shortlist_ann": [coded_row(9)], "shortlist_bob": [frozenset()]}

        out, diff = sync_account(enforced_filter, code=5, row_groups=groups, stored=stored, reread="contentRating=G")

        for field in FIELDS:
            assert diff[field][0] == "contentRating=G"
            assert out[field].startswith("contentRating=G&")
            assert unenforced_excludes(out[field], {"Shortlist_ann", "Shortlist_bob", *group_excludes(5)}) == set()

    def test_group_excludes_added_in_this_write_never_justify_leaving_a_person_out(self):
        stored = {"ann": "Shortlist_ann", "bob": "Shortlist_bob"}
        groups = {"shortlist_ann": [coded_row(9)], "shortlist_bob": [coded_row(12)]}

        out, _ = sync_account("", code=5, row_groups=groups, stored=stored)

        for field in FIELDS:
            assert not unenforced_excludes(out[field], {"Shortlist_ann", "Shortlist_bob", *group_excludes(5)})

    def test_a_row_with_a_partial_or_wrong_code_keeps_its_person_label(self):
        enforced_filter = "label!=" + ",".join(sorted(group_excludes(5)))
        stored = {"ann": "Shortlist_ann", "bob": "Shortlist_bob"}
        missing_the_differing_bits = frozenset(coded_row(9) - group_excludes(5))
        groups = {"shortlist_ann": [missing_the_differing_bits], "shortlist_bob": [coded_row(5)]}

        out, _ = sync_account(enforced_filter, code=5, row_groups=groups, stored=stored)

        assert "Shortlist_ann" in out["filterMovies"]
        assert "Shortlist_bob" in out["filterMovies"], "a row carrying this account's own code is not hidden by it"

    def test_a_person_with_one_covered_and_one_uncovered_row_keeps_the_person_label(self):
        enforced_filter = "label!=" + ",".join(sorted(group_excludes(5)))
        groups = {"shortlist_ann": [coded_row(9), frozenset()]}

        out, _ = sync_account(enforced_filter, code=5, row_groups=groups, stored={"ann": "Shortlist_ann"})

        assert "Shortlist_ann" in out["filterMovies"]

    def test_group_labels_behind_a_pipe_are_lifted_like_person_labels(self):
        behind_pipe = f"contentRating=G|label!={sorted(group_excludes(5))[0]}"
        groups = {"shortlist_ann": [coded_row(9)]}

        out, _ = sync_account(behind_pipe, code=5, row_groups=groups, stored={"ann": "Shortlist_ann"})

        for field in FIELDS:
            assert not unenforced_excludes(out[field], group_excludes(5))
            assert "contentRating=G" in out[field]
            assert "Shortlist_ann" in out[field], "a pipe-joined exclude is not enforced, so it earns no credit"

    def test_a_codeless_account_gets_the_pair_and_a_newly_coded_one_loses_its_own_bit_zero(self):
        out, _ = sync_account("", code=None, row_groups={}, stored={})
        assert out["filterMovies"] == "label!=shortlistgroup_0_0,shortlistgroup_0_1"

        coded = sync_account(out["filterMovies"], code=6, row_groups={}, stored={})[0]["filterMovies"]
        assert not coded.lower().count("shortlistgroup_0_0"), "bit 0 of code 6 is 0, so its own row carries 0_0"
        assert not unenforced_excludes(coded, group_excludes(6))

    def test_an_own_bit_zero_exclude_earns_no_credit_for_the_rows_only_it_hid(self):
        pair = "label!=shortlistgroup_0_0,shortlistgroup_0_1"
        only_bit_zero = frozenset({"shortlistgroup_0_0"})

        out, _ = sync_account(
            pair, code=6, row_groups={"shortlist_ann": [only_bit_zero]}, stored={"ann": "Shortlist_ann"}
        )

        assert "Shortlist_ann" in out["filterMovies"]
        assert hidden_everywhere(out["filterMovies"], {"Shortlist_ann", "Shortlistgroup_0_0"})

    def test_left_alone_clears_group_excludes_too(self):
        plextv = MagicMock()
        both = "label!=Shortlist_ann,shortlistgroup_1_1&contentRating=G"
        user = plextv_user(1, "me", filters={"filterMovies": both})
        plextv.current_user.return_value = user

        clear_our_excludes(plextv, make_profile("me", account_id=1), user)

        assert plextv.update_user_filters.call_args.args[1] == {"filterMovies": "contentRating=G"}

    def test_shared_row_excludes_are_unchanged_by_group_labels(self):
        stored = {"pop": "Shortlist__shared_popular"}
        kwargs = {"stored": stored, "shared_labels": {"shortlist__shared_popular": {99}}}

        legacy, _ = sync_account("", code=None, row_groups=None, **kwargs)
        grouped, _ = sync_account("", code=5, row_groups={}, **kwargs)

        assert "Shortlist__shared_popular" in legacy["filterMovies"]
        assert "Shortlist__shared_popular" in grouped["filterMovies"]

    def test_a_departed_slug_matching_a_group_suffix_never_prunes_a_group_exclude(self):
        # `shortlistgroup_3_0` read as a person label yields the slug `roup_3_0`.
        out, _ = sync_account(
            "label!=shortlistgroup_3_0",
            code=8,
            row_groups={},
            stored={"ann": "Shortlist_ann"},
            collections_known=True,
            departed_slugs={"roup_3_0"},
            marker_present_slugs=set(),
        )
        assert "shortlistgroup_3_0" in out["filterMovies"]

    @settings(max_examples=200, deadline=None)
    @given(filter_string, st.lists(st.sampled_from(["ann", "bob", "cat"]), unique=True, max_size=3))
    def test_row_groups_none_writes_exactly_todays_desired_set(self, raw, names):
        from shortlist.engine.plex.privacy import desired_excludes, plan_share_filter

        stored = {name: f"Shortlist_{name}" for name in names}
        out, _ = sync_account(raw, code=None, row_groups=None, stored=stored)
        for field in FIELDS:
            assert out[field] == plan_share_filter(
                raw, desired_excludes(None, stored, account_id=1), own_row_label=None, show=False
            )


class TestTheGroupPrefixIsNeverAPerson:
    def test_the_group_prefix_is_never_read_as_a_person(self):
        group = SimpleNamespace(tag="Shortlistgroup_3_1")
        collection = SimpleNamespace(ratingKey=11, title="row", labels=[SimpleNamespace(tag="Shortlist_sam"), group])
        client = plex_client()
        client.sections = lambda: [SimpleNamespace(type="movie")]
        client._section_collections = lambda _section: [collection]

        owned = client.owned_collections()

        assert set(owned) == {"sam"}
        assert owned["sam"].label == "Shortlist_sam"
        assert isinstance(owned["sam"], OwnedRow)

    def test_a_row_labelled_only_with_group_labels_gets_no_constant_label_write(self):
        plex = MagicMock()
        collection = SimpleNamespace(title="row", labels=[SimpleNamespace(tag="Shortlistgroup_3_1")])

        _apply_shortlist_label(plex, collection, "sam")

        plex.stored_label.assert_not_called()

    def test_a_coded_row_whose_in_memory_labels_lack_its_group_labels_gets_no_constant_label_write(self):
        # addLabel PUTs the in-memory list as an absolute set: a stale one would drop the group labels.
        plex = MagicMock()
        collection = SimpleNamespace(title="row", labels=[SimpleNamespace(tag="Shortlist_sam")])

        _apply_shortlist_label(plex, collection, "sam", group_code=5)

        plex.stored_label.assert_not_called()

    def test_a_coded_row_that_shows_all_its_group_labels_gets_the_constant_label(self):
        plex = MagicMock()
        labels = [
            SimpleNamespace(tag="Shortlist_sam"),
            *(SimpleNamespace(tag=x.capitalize()) for x in row_group_labels(5)),
        ]
        collection = SimpleNamespace(title="row", labels=labels)

        _apply_shortlist_label(plex, collection, "sam", group_code=5)

        plex.stored_label.assert_called_once_with(collection, "shortlist")


class TestCoveredPersonLabels:
    """The one answer to "which person labels do the group excludes already cover", shared by the merge, the trim
    and the privacy status."""

    CODE: ClassVar[int] = 1
    ENFORCED: ClassVar[frozenset[str]] = frozenset({label.casefold() for label in group_excludes(1)})

    def _rows(self, owner_code: int | None) -> dict[str, list[frozenset[str]]]:
        return {"shortlist_mike": [frozenset(row_group_labels(owner_code))]}

    def test_a_person_whose_rows_all_carry_an_enforced_exclude_is_covered(self):
        covered = covered_person_labels(["shortlist_mike"], self._rows(2), self.ENFORCED, self.CODE)

        assert covered == {"shortlist_mike"}

    def test_nothing_is_covered_until_the_account_enforces_every_one_of_its_group_excludes(self):
        partial = set(sorted(self.ENFORCED)[:-1])

        assert covered_person_labels(["shortlist_mike"], self._rows(2), partial, self.CODE) == set()

    def test_a_person_with_a_row_that_does_not_spell_a_complete_code_is_not_covered(self):
        # One group label that an enforced exclude happens to match: Plex hides the row, but the row's code
        # cannot be read, so the person label stays.
        one = frozenset(sorted(self.ENFORCED)[:1])
        rows = {"shortlist_mike": [frozenset(row_group_labels(2)), one]}

        assert covered_person_labels(["shortlist_mike"], rows, self.ENFORCED, self.CODE) == set()

    def test_a_person_with_no_rows_is_not_covered(self):
        assert covered_person_labels(["shortlist_mike"], {}, self.ENFORCED, self.CODE) == set()


class TestVerifiedRowGroups:
    ROWS: ClassVar[dict] = {"shortlist_mike": [frozenset(row_group_labels(2))]}

    def test_the_rows_count_only_when_the_server_verified_the_current_code(self):
        assert verified_row_groups(self.ROWS, group_code=1, verified_code=1) == self.ROWS
        assert verified_row_groups(self.ROWS, group_code=1, verified_code=3) == {}
        assert verified_row_groups(self.ROWS, group_code=1, verified_code=None) == {}

    def test_an_account_with_no_code_is_vouched_for_by_the_pair_record(self):
        assert verified_row_groups(self.ROWS, group_code=None, verified_code=PAIR_CODE) == self.ROWS
        assert verified_row_groups(self.ROWS, group_code=None, verified_code=None) == {}
