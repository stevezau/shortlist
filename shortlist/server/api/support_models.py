"""The response shapes of the support endpoints."""

from __future__ import annotations

from shortlist.server.schema_base import PassthroughModel

# Under these names because the tools' tests replace them on this module.


class StatusOut(PassthroughModel):
    enabled: bool
    expires_at: str | None
    seconds_remaining: int


class SupportHealthCheckOut(PassthroughModel):
    name: str
    ok: bool
    detail: str


class SupportHealthOut(PassthroughModel):
    checks: list[SupportHealthCheckOut]
    text: str


class SupportTitleDeliveryOut(PassthroughModel):
    """One row the title is in right now, judged by that row's own cap."""

    row: str
    rank: int
    library: str
    counts_as_watched: bool
    cap_pct: float
    cap_source: str
    rewatch: bool
    watched_since_delivery: bool
    problem: bool


class SupportPastDeliveryOut(PassthroughModel):
    row: str
    until: str


class SupportTitleRowOut(PassthroughModel):
    """One person and one title: the watched record, the verdict and where it was delivered."""

    user: str
    title: str
    tmdb_id: int | None
    watched_record: bool
    media_type: str
    viewed_leaf_count: int | None
    leaf_count: int | None
    counts_as_watched: bool
    cap_pct: float
    cap_source: str
    rewatch: bool
    delivered: list[SupportTitleDeliveryOut]
    delivered_before: SupportPastDeliveryOut | None
    problem: bool


class SupportTitleLookupOut(PassthroughModel):
    query: str
    rows: list[SupportTitleRowOut]
    flagged: list[str]
    flagged_detail: list[str]
    capped: bool
    text: str


class SupportPersonLibraryOut(PassthroughModel):
    section_key: str
    library: str
    titles_known: int
    last_full_at: str | None
    last_incremental_at: str | None
    ever_read: bool


class SupportPersonOut(PassthroughModel):
    slug: str
    display_name: str
    user_type: str
    enabled: bool
    cold_start: bool
    restricted: bool
    restriction_profile: str
    watched_movies: int
    watched_shows: int
    libraries: list[SupportPersonLibraryOut]
    never_read: list[str]
    error: str | None
    muted_rows: list[int]
    text: str


class SupportLibraryOut(PassthroughModel):
    key: str
    title: str
    type: str
    items: int


class SupportLibrariesOut(PassthroughModel):
    libraries: list[SupportLibraryOut]
    error: str | None
    text: str


class SupportRowSettingOut(PassthroughModel):
    slug: str
    name: str
    enabled: bool
    media: str
    size: int
    watched_pct: float
    watched_pct_source: str
    refresh_days: int
    refresh_days_source: str
    idle_hold_days: int
    idle_hold_source: str
    rewatch: bool
    unstarted_only: bool


class SupportRowSettingsOut(PassthroughModel):
    rows: list[SupportRowSettingOut]
    global_watched_pct: float
    text: str


class SupportSuggestedPersonOut(PassthroughModel):
    slug: str
    display_name: str
    username: str
    enabled: bool


class SupportSuggestionsOut(PassthroughModel):
    people: list[SupportSuggestedPersonOut]
    titles: list[str]
