"""Resolving one row's effective request config from the global one plus that row's overrides.

The rule the whole per-row feature rests on: ceilings that protect a shared resource stay global,
settings that express taste go per-row. A row may make itself *more* restrictive and never less.
"""

from __future__ import annotations

from dataclasses import fields

import pytest

from shortlist.engine.models import ArrTarget, RequestConfig, RequestOverrides
from shortlist.engine.requests.config import resolve_request_config
from shortlist.server.db.models import Collection
from shortlist.server.services.runs.context_builder import row_request_overrides

RADARR = ArrTarget(url="http://radarr.test", api_key="rk", quality_profile_id=1, root_folder="/movies")
SONARR = ArrTarget(url="http://sonarr.test", api_key="sk", quality_profile_id=2, root_folder="/tv")


def _cfg(**kw) -> RequestConfig:
    defaults = dict(
        enabled=True,
        radarr=RADARR,
        sonarr=SONARR,
        rating_source="imdb",
        min_rating=7.0,
        min_votes=100,
        min_demand=2,
        min_year=2000,
        max_year=0,
        max_per_run=10,
        auto_send=True,
        auto_min_demand=3,
        auto_min_rating=8.0,
    )
    defaults.update(kw)
    return RequestConfig(**defaults)


class TestInheritance:
    def test_no_overrides_returns_an_equal_config(self):
        base = _cfg()
        assert resolve_request_config(base, None) == base

    def test_an_empty_override_set_changes_nothing(self):
        base = _cfg()
        assert resolve_request_config(base, RequestOverrides()) == base

    def test_resolving_never_mutates_the_global_config(self):
        """Every row resolves from the same base; mutating it would leak row A's floors into row B."""
        base = _cfg(min_rating=7.0)
        resolve_request_config(base, RequestOverrides(min_rating=9.0))
        assert base.min_rating == 7.0

    def test_an_override_replaces_only_its_own_field(self):
        out = resolve_request_config(_cfg(min_rating=7.0, min_year=2000), RequestOverrides(min_rating=8.5))
        assert (out.min_rating, out.min_year) == (8.5, 2000)

    def test_a_zero_override_is_honoured_not_treated_as_absent(self):
        """0 is meaningful for the year bounds — 'no lower bound' — so None must be the only 'inherit'."""
        out = resolve_request_config(_cfg(min_year=2020), RequestOverrides(min_year=0))
        assert out.min_year == 0

    def test_a_false_override_is_honoured(self):
        """Same trap for auto_send: False is a real choice, not 'unset'."""
        out = resolve_request_config(_cfg(auto_send=True), RequestOverrides(auto_send=False))
        assert out.auto_send is False


class TestTheGlobalCeilingsAreNotOverridable:
    """`max_per_run` is the run's protection. A row that could raise it would make the global setting a
    suggestion."""

    @pytest.mark.parametrize(("asked", "got"), [(999, 10), (-1, 0)])
    def test_a_row_limit_is_clamped_to_between_nothing_and_the_run_ceiling(self, asked, got):
        out = resolve_request_config(_cfg(max_per_run=10), RequestOverrides(max_per_row=asked))
        assert (out.max_per_row, out.max_per_run) == (got, 10)

    def test_max_per_row_is_carried_separately_for_the_allocator(self):
        out = resolve_request_config(_cfg(max_per_run=10), RequestOverrides(max_per_row=3))
        assert out.max_per_row == 3

    def test_max_per_row_defaults_to_the_run_ceiling(self):
        """No row limit means 'as much as the run allows' — the allocator still divides the cap."""
        assert resolve_request_config(_cfg(max_per_run=10), None).max_per_row == 10


class TestTargetOverrides:
    """A row files into its own folder with its own profile, on the SAME Radarr/Sonarr instance."""

    def test_profile_and_folder_override_but_url_and_key_do_not(self):
        out = resolve_request_config(_cfg(), RequestOverrides(radarr_quality_profile_id=9, radarr_root_folder="/kids"))
        assert (out.radarr.url, out.radarr.api_key) == ("http://radarr.test", "rk")
        assert (out.radarr.quality_profile_id, out.radarr.root_folder) == (9, "/kids")

    def test_overriding_radarr_leaves_sonarr_alone(self):
        out = resolve_request_config(_cfg(), RequestOverrides(radarr_root_folder="/kids"))
        assert out.sonarr == SONARR

    def test_sonarr_overrides_independently(self):
        out = resolve_request_config(
            _cfg(), RequestOverrides(sonarr_quality_profile_id=7, sonarr_root_folder="/kidstv")
        )
        assert (out.sonarr.quality_profile_id, out.sonarr.root_folder) == (7, "/kidstv")
        assert out.radarr == RADARR

    def test_an_override_on_an_unconfigured_arr_stays_none(self):
        """No global Radarr means no URL and no key, so a row override cannot conjure a target —
        it would be an ArrTarget pointing nowhere, and `_request_one` would try to send to it."""
        out = resolve_request_config(_cfg(radarr=None), RequestOverrides(radarr_root_folder="/kids"))
        assert out.radarr is None

    def test_a_partial_target_override_keeps_the_other_half(self):
        out = resolve_request_config(_cfg(), RequestOverrides(radarr_root_folder="/kids"))
        assert (out.radarr.quality_profile_id, out.radarr.root_folder) == (1, "/kids")

    def test_the_arr_tag_is_preserved(self):
        tagged = ArrTarget(url="u", api_key="k", quality_profile_id=1, root_folder="/m", tag="shortlist")
        out = resolve_request_config(_cfg(radarr=tagged), RequestOverrides(radarr_root_folder="/kids"))
        assert out.radarr.tag == "shortlist"


class TestTheSonarrMonitorMode:
    """How much of a show Sonarr takes is taste, not a shared ceiling, so it goes per row."""

    def test_it_inherits_the_global_when_the_row_says_nothing(self):
        resolved = resolve_request_config(_cfg(sonarr_monitor="firstSeason"), RequestOverrides())
        assert resolved.sonarr_monitor == "firstSeason"

    def test_a_row_can_take_less_of_a_show_than_the_global(self):
        resolved = resolve_request_config(_cfg(sonarr_monitor="all"), RequestOverrides(sonarr_monitor="firstSeason"))
        assert resolved.sonarr_monitor == "firstSeason"

    def test_a_row_can_also_take_more_because_this_is_taste_not_a_ceiling(self):
        # Unlike max_per_row, nothing here is clamped: the mode says which episodes of ONE show the
        # row wanted, and max_per_run still caps how many shows the run may ask for at all.
        resolved = resolve_request_config(_cfg(sonarr_monitor="firstSeason"), RequestOverrides(sonarr_monitor="all"))
        assert resolved.sonarr_monitor == "all"

    def test_overriding_the_mode_leaves_the_sonarr_target_alone(self):
        resolved = resolve_request_config(_cfg(), RequestOverrides(sonarr_monitor="pilot"))
        assert resolved.sonarr == SONARR


class TestTheSeasonCount:
    def test_it_inherits_the_global_when_the_row_says_nothing(self):
        assert resolve_request_config(_cfg(season_count=3), RequestOverrides()).season_count == 3

    def test_a_row_can_override_it(self):
        assert resolve_request_config(_cfg(season_count=3), RequestOverrides(season_count=1)).season_count == 1


class TestZeroIsARealChoiceNotAnUnsetSentinel:
    """The editor offers 0 for `max_per_row` ("this row never asks for anything on its own"), so 0 must not
    read as "inherit": that would hand the row the FULL run cap, the inverse of the control, on the path that
    adds titles to Radarr."""

    def test_zero_means_zero(self):
        out = resolve_request_config(_cfg(max_per_run=5), RequestOverrides(max_per_row=0))
        assert out.max_per_row == 0

    def test_none_still_means_inherit(self):
        assert resolve_request_config(_cfg(max_per_run=5), RequestOverrides(max_per_row=None)).max_per_row == 5
        assert resolve_request_config(_cfg(max_per_run=5), None).max_per_row == 5

    def test_a_bare_config_still_defaults_to_its_own_run_cap(self):
        """Nothing else in the codebase passes `max_per_row`, so the default must keep working."""
        assert _cfg(max_per_run=7).max_per_row == 7


class TestLanguageOverrides:
    """A row's language settings resolve like every other floor: None inherits, a value wins."""

    def test_a_row_inherits_all_three_when_it_sets_none(self):
        base = RequestConfig(language_mode="prefer", preferred_languages=("en",), min_rating_other=8.5)
        cfg = resolve_request_config(base, RequestOverrides())
        assert (cfg.language_mode, cfg.preferred_languages, cfg.min_rating_other) == ("prefer", ("en",), 8.5)

    def test_a_row_may_pick_its_own_mode(self):
        base = RequestConfig(language_mode="prefer")
        assert resolve_request_config(base, RequestOverrides(language_mode="only")).language_mode == "only"
        assert resolve_request_config(base, RequestOverrides(language_mode="any")).language_mode == "any"

    def test_an_empty_language_list_on_a_row_is_kept_not_treated_as_unset(self):
        """`pick()` compares against None, never falsiness. An empty tuple is a row that CLEARED its
        languages — in "only" mode it requests nothing — and collapsing it into "inherit the owner's"
        would be the inverse of the control on a path that adds titles to Radarr."""
        base = RequestConfig(preferred_languages=("en",))
        cfg = resolve_request_config(base, RequestOverrides(preferred_languages=()))
        assert cfg.preferred_languages == ()

    def test_a_row_that_raises_its_own_floor_carries_the_derived_bar_up_with_it(self):
        """The point of inheriting `min_rating_other` as None rather than as a number: the bar is
        derived from THIS row's resolved floor, so a stricter row is stricter in both places."""
        from shortlist.engine.requests.missing import other_language_bar

        base = RequestConfig(min_rating=7.0, language_mode="prefer")  # min_rating_other unset -> derive
        assert other_language_bar(resolve_request_config(base, RequestOverrides())) == 8.5
        assert other_language_bar(resolve_request_config(base, RequestOverrides(min_rating=8.0))) == 9.5

    def test_a_row_may_set_an_explicit_bar_over_the_derived_one(self):
        from shortlist.engine.requests.missing import other_language_bar

        base = RequestConfig(min_rating=7.0, language_mode="prefer")
        assert other_language_bar(resolve_request_config(base, RequestOverrides(min_rating_other=9.5))) == 9.5

    def test_a_row_zero_bar_survives_resolution(self):
        """0.0 is falsy and is a real choice (a bar nothing can fail). It must not be read as unset."""
        from shortlist.engine.requests.missing import other_language_bar

        base = RequestConfig(min_rating=7.0, language_mode="prefer")
        assert other_language_bar(resolve_request_config(base, RequestOverrides(min_rating_other=0.0))) == 0.0


# A value for every per-row setting that differs from both `_cfg()` and the stored column's default.
# `skip_library_keys` is left out of the resolve test: it has no global, and `rows.demand.record_demand` applies it.
ROW_VALUES = {
    "min_rating": 9.1,
    "min_votes": 321,
    "min_demand": 7,
    "min_year": 1991,
    "max_year": 2019,
    "auto_send": False,
    "auto_min_demand": 9,
    "auto_min_rating": 9.4,
    "max_per_row": 4,
    "radarr_quality_profile_id": 21,
    "radarr_root_folder": "/kids-movies",
    "sonarr_quality_profile_id": 22,
    "sonarr_root_folder": "/kids-tv",
    "sonarr_monitor": "firstSeason",
    "language_mode": "only",
    "preferred_languages": ("fr",),
    "min_rating_other": 9.7,
    "season_count": 3,
}
# The overrides that do not land on the `RequestConfig` field of the same name.
ARR_FIELDS = {
    "radarr_quality_profile_id": ("radarr", "quality_profile_id"),
    "radarr_root_folder": ("radarr", "root_folder"),
    "sonarr_quality_profile_id": ("sonarr", "quality_profile_id"),
    "sonarr_root_folder": ("sonarr", "root_folder"),
}


class TestEveryRowSettingTakesEffect:
    """A setting that silently stops applying sends titles the owner's row should have held."""

    def test_every_override_reaches_the_resolved_config(self):
        assert set(ROW_VALUES) | {"skip_library_keys"} == {f.name for f in fields(RequestOverrides)}
        base = _cfg()

        out = resolve_request_config(base, RequestOverrides(**ROW_VALUES))

        for name, value in ROW_VALUES.items():
            owner, attr = ARR_FIELDS.get(name, (None, name))
            was, now = (getattr(base, owner), getattr(out, owner)) if owner else (base, out)
            assert getattr(was, attr) != value, f"{name} must differ from the base to prove anything"
            assert getattr(now, attr) == value, name

    def test_every_stored_column_reaches_the_overrides(self):
        stored = ROW_VALUES | {"preferred_languages": ["fr"], "skip_library_keys": ["2"]}
        columns = {c.name for c in Collection.__table__.columns if c.name.startswith("req_")}
        # `req_auto_user_tag` is not a request override: it names who the Arr tag credits, on `RowSpec`.
        assert columns == {f"req_{name}" for name in stored} | {"req_auto_user_tag"}
        row = Collection(slug="r", name="R", build="per_person", **{f"req_{n}": v for n, v in stored.items()})

        out = row_request_overrides(row)

        assert out == RequestOverrides(**ROW_VALUES, skip_library_keys=("2",))
