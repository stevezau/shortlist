"""The person bodies the users router and the assistant's people tools share."""

from __future__ import annotations

from typing import Literal

from pydantic import Field, field_validator

from shortlist.engine.rows.placeholders import refusal
from shortlist.server.schema_base import StrictRequestModel


class BlockSeedBody(StrictRequestModel):
    #: Kept in the person's settings and looked up on every run, so one the database cannot hold would fail them all.
    tmdb_id: int = Field(ge=1, le=2**31 - 1)
    title: str = ""
    media_type: Literal["", "movie", "show"] = ""  # blank on a client that predates it
    year: int | None = None


class UserPrefs(StrictRequestModel):
    # There is no per-person `row_size` or `max_rating` here: a row's own size always wins and a
    # rating cap filtered nothing. Per-person row size lives on the row override
    # (PUT /users/{id}/rows/{collection_id}), which the UI actually exposes.
    row_name_tpl: str | None = None
    excluded_genres: list[str] | None = None
    # int entries are the original storage shape and are still accepted for ever; dict entries carry
    # the title, so the UI can show a name instead of "tmdb 346648". See `blocked_entries`.
    # `BlockSeedBody`, not a bare `dict`: an untyped element publishes as an opaque object in the
    # OpenAPI schema, so the SPA's generated type lost the record shape and had to re-declare it.
    blocked_seeds: list[int | BlockSeedBody] | None = None
    paused: bool | None = None

    @field_validator("row_name_tpl")
    @classmethod
    def _no_seed_in_a_per_user_name(cls, value: str | None) -> str | None:
        """A per-user row name may not use ``{top_seed}``.

        A name that follows a watch needs a fallback for people who have not got one, and that field
        is per-ROW — there is no per-USER one. Delivery does pass the ROW's fallback whichever template
        won, so this override is only safe when the row already has one; set on a row without, it
        leaves exactly the person who set it with a default row that stops being built while their
        history is thin. Nothing surfaces who is in that state either: the "no name for newcomers"
        alert reads rows, not user prefs. So the honest answer is to refuse it and point at the field
        that has a fallback beside it.
        """
        if value and (why := refusal(value, "person_name")):
            raise ValueError(why)
        return value


class UserPatch(StrictRequestModel):
    enabled: bool | None = None
    # False = never touch this account's Plex sharing settings again, and take back out the excludes
    # already added. The account can then see other people's rows, so the UI says so at the point of
    # the choice; the API takes the owner at their word.
    manage_sharing: bool | None = None
    # What to call them in a row title. "" clears the override and falls back to Tautulli's friendly
    # name, then their Plex username. Never touches the slug, so their label (and every share filter
    # that excludes it) is unaffected.
    nickname: str | None = Field(default=None, max_length=255)
    request_tag: str | None = Field(default=None, max_length=64)  # tag added to titles requested for this user
    # The tag the *arrs put on what this person asked for (issue #127); wins over a row's tag pattern.
    requested_by_tag: str | None = Field(default=None, max_length=64)
    # The Overseerr account this person's requests come from (issue #181); 0 = automatic, by Plex sign-in.
    seerr_user_id: int | None = Field(default=None, ge=0)
    prefs: UserPrefs | None = None


class OwnerUserPatch(UserPatch):
    """What the owner's own screens may change. The assistant's person patch builds on `UserPatch`, so it
    cannot switch on mail to somebody."""

    email_picks: bool | None = None
    # Where to send their email instead of the Plex address; "" clears it. Checked in `prepare_person_in_session`,
    # so a refusal never echoes what was typed. Never log or audit the value.
    email_address: str | None = None
    # The name they see on their rows and in emails; "" clears it. Characters checked in `prepare_person_in_session`.
    shown_name: str | None = Field(default=None, max_length=60)
