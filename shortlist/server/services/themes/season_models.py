"""The season bodies the seasons router and the assistant's season tools share."""

from __future__ import annotations

from typing import Literal

from pydantic import ConfigDict, Field

from shortlist.engine.themes.seasons import MAX_AFTER_DAYS, MAX_LEAD_DAYS
from shortlist.server.schema_base import PassthroughModel
from shortlist.server.services.themes.theme_models import CollectionIO, TagIO


# Request and response share these, so they pass undeclared keys through (`schema_base.PassthroughModel`); the
# bodies that SAVE a season refuse an unknown top-level field instead (`SeasonIn`).
class DateRuleIO(PassthroughModel):
    """When a season falls. `weekday` is Monday=0. `nth` is 1 to 4, or -1 for the last."""

    # See seasons.DateRule.

    kind: Literal["fixed", "nth", "easter", "month"]
    month: int = 1
    day: int = 1
    nth: int = 1
    weekday: int = 0
    offset: int = 0


class PickIO(PassthroughModel):
    """A title the owner picked by hand."""

    tmdb_id: int
    media_type: Literal["movie", "show"]
    title: str
    year: int | None = None


class SeasonSourcesIO(PassthroughModel):
    """Where a season's films come from. Only titles in the libraries are ever used."""

    tags: list[TagIO] = Field(default_factory=list, max_length=20)
    #: A whole TMDB film genre, read at the discover vote floor.
    genre: int | None = None
    #: Genres a tag or collection film may not carry (a hand pick is never left out).
    excluded_genres: list[int] = Field(default_factory=list, max_length=5)
    collections: list[CollectionIO] = Field(default_factory=list, max_length=10)
    picks: list[PickIO] = Field(default_factory=list, max_length=200)


class SeasonNameIO(PassthroughModel):
    """What a season is called: `{season}` and `{season_emoji}` in a row's name."""

    name: str = Field(min_length=1, max_length=40)
    emoji: str = Field(min_length=1, max_length=8)


class SeasonNameIn(SeasonNameIO):
    """A built-in season's new name and emoji."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class SeasonIn(SeasonNameIO, SeasonSourcesIO):
    """A custom season, to create or replace."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    rule: DateRuleIO
    lead_days: int = Field(7, ge=0, le=MAX_LEAD_DAYS)
    after_days: int = Field(0, ge=0, le=MAX_AFTER_DAYS)
    #: The ready-made season this was added from (`GET /presets`), so it stops being offered. Set on create
    #: only: an edit keeps where the season came from.
    preset: str | None = None
