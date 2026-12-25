"""When a row was last built and when it is next due, for the schedule report."""

from __future__ import annotations

from datetime import UTC, datetime, time, timedelta

from sqlalchemy import func

from shortlist.engine.models import EngineConfig, RowSpec
from shortlist.engine.row_cadence import is_refresh_night
from shortlist.engine.row_settings import effective_idle_hold_days, effective_refresh_days, follows_a_watch
from shortlist.server.db.models import (
    DEFAULT_SLUG,
    PickRow,
    User,
)
from shortlist.server.scheduler import crontab_trigger
from shortlist.server.services.context_builder import BUILT_FOR

# Under these names because the tools' tests replace them on this module.
from shortlist.server.services.pick_outcomes import live_pick_ids

# --------------------------------------------------------------------------------------------
# row schedule
# --------------------------------------------------------------------------------------------


def effective_cadence(collection, global_days: int, global_template: str) -> tuple[int, str]:
    """How often this row rebuilds as the ENGINE will run it, in days, and where the answer came from.

    Calls the engine's `effective_refresh_days`, which FORCES 1 for a row that follows a watch — one
    named after its seed (`{top_seed}`) or one that cycles between several. The stored number is
    ignored for those, and the row editor hides the cadence control to match, so reporting it raw
    says "every 8d" about a row that runs nightly.

    That matters twice over now, because the hold is judged against this. A `{top_seed}` row with an
    8-day hold is a real 7-night hold precisely BECAUSE its cadence is forced to 1 — compared against
    the stored 8 it looks like a no-op, and the operator gets told to raise a setting already working.

    Template resolution mirrors `context_builder`, which is the thing that actually builds the spec:
    the DEFAULT row always renders the GLOBAL `row.name_template` (its own column is blank on purpose,
    and on older databases still carries a stale value the engine ignores — see `api/collections.py`);
    every other row uses `name_template or NAME`. The `or name` half is not optional: the Rows UI
    writes a typed title into `name` and leaves `name_template` empty, so reading the column alone
    misses every `{top_seed}` row made through the UI — which is most of them.

    It cannot see a PER-USER `row_name_template` override, and that cuts BOTH ways: a row named after
    a watch for one person only is reported at its stored cadence (the forcing missed), and a global
    `{top_seed}` template that one person has overridden away is reported as forced when for them it
    is not. The answer is per-person; this endpoint is per-row, so it reports the row's own.
    """
    template = (
        global_template if collection.slug == DEFAULT_SLUG else (collection.name_template or collection.name)
    ) or ""
    spec = RowSpec(
        slug=collection.slug,
        name_template=template,
        size=collection.size,
        seed_window=int(collection.seed_window or 1),
        refresh_days=collection.refresh_days,
    )
    days = max(0, effective_refresh_days(spec, template, EngineConfig(refresh_days=global_days)))
    if follows_a_watch(spec, template):
        return days, "forced"
    return days, "row" if collection.refresh_days is not None else "global"


def effective_hold(collection, global_hold: int) -> tuple[int, str]:
    """This row's idle ceiling as the ENGINE will apply it, and where the answer came from.

    CALLS the engine's own resolver rather than restating its rule. `effective_max_seeds` records
    why: two "identical" fallbacks written out twice is exactly how they drift apart. Only the
    shared-row case and the source LABEL are decided here — neither is something the engine has an
    opinion about, because `_shared_row` is a separate builder the hold never reaches, and a row with
    no single owner has nobody whose watching could be idle.

    Resolved at all — rather than reported raw — because these two endpoints exist to answer "why did
    nothing happen". Naming a ceiling the engine ignores points the operator at the wrong setting,
    which is worse than saying nothing: the same bug shape as the row editor hiding a control the
    engine still applies (issue #57), one layer out.
    """
    if collection.build == "shared":
        return 0, "n/a"
    spec = RowSpec(
        slug=collection.slug,
        name_template="",
        size=collection.size,
        seed_window=int(collection.seed_window or 1),
        idle_hold_days=collection.idle_hold_days,
    )
    days = effective_idle_hold_days(spec, EngineConfig(idle_hold_days=global_hold))
    if days != (collection.idle_hold_days if collection.idle_hold_days is not None else global_hold):
        return days, "forced"  # the engine overrode what is stored (a cycling row)
    return days, "row" if collection.idle_hold_days is not None else "global"


def last_built(session) -> dict[str, datetime]:
    """When each row's contents were last chosen, for the rows that have ever delivered."""
    # `built_at`, NOT `created_at`. A carried-forward row is re-persisted under every run, so
    # `created_at` means "last delivered" — on a nightly server it is always today, which made
    # every row report `days_since_built: 0, due: false`, the exact answer this exists to
    # replace. `created_at` stays as the fallback wherever there is no stamp: picks written
    # before 0086, and — permanently — SHARED rows (`_shared_row` builds its own picks and
    # stamps nothing) and cold-start rows (that branch returns before the stamp). Those keep
    # reporting `age 0d`, which for a shared row is honest enough, since `_shared_row` rebuilds
    # it every run regardless. A wrong-but-familiar number still beats reporting every row on
    # the server as never built on the night of the upgrade.
    built_at = func.max(func.coalesce(PickRow.built_at, PickRow.created_at))
    return dict(session.query(PickRow.collection_slug, built_at).group_by(PickRow.collection_slug).all())


#: How many of a row's run dates to walk for its next refresh. A cadence whose nights never fall on the
#: schedule's days (every 7 days on a weekly schedule, say) has none, so the walk has to stop somewhere.
_RUN_DATES_WALKED = 400


def next_refresh(collection, period: int, owners: list[str], now: datetime) -> datetime | None:
    """The first scheduled run that re-selects someone's titles in this row, or None when no run will.

    A per-person copy refreshes on its own night, and only if the row runs that day. A shared, requests or
    watchlist row, and a row with no copy yet, is built on whichever run comes next.
    """
    if not collection.enabled or not (collection.schedule or "").strip():
        return None
    try:
        trigger = crontab_trigger(collection.schedule)
    except ValueError:
        return None
    every_run = collection.build == "shared" or collection.requests_row or collection.watchlist_row or not owners
    after = now.astimezone()
    for _ in range(_RUN_DATES_WALKED):
        fire = trigger.get_next_fire_time(None, after)
        if fire is None:
            return None
        day = fire.astimezone(UTC).date()  # the engine's `run_day` is the run's UTC date
        if every_run or any(is_refresh_night(collection.slug, owner, day.toordinal(), period) for owner in owners):
            return fire
        if not period:
            return None  # built once and never refreshed
        after = datetime.combine(day + timedelta(days=1), time.min, tzinfo=UTC).astimezone()
    return None


def copy_build_dates(session) -> dict[str, tuple[datetime, datetime, list[str]]]:
    """Per row, when the oldest and the newest copy now on Plex had its contents chosen, and whose they are.

    Each person's copy rebuilds on its own night, so the newest build alone hides a copy that is days older.
    Only enabled people's live picks count: a copy that left Plex will never rebuild. A row with none (shared
    rows have no personal picks) answers with its newest build for both.
    """
    enabled = {uid for (uid,) in session.query(User.id).filter(*BUILT_FOR)}
    live = [pick_id for uid, ids in live_pick_ids(session).items() if uid in enabled for pick_id in ids]
    built_at = func.max(func.coalesce(PickRow.built_at, PickRow.created_at))
    copies: dict[str, list[tuple[datetime, str]]] = {}
    for slug, owner, built in (
        session.query(PickRow.collection_slug, User.slug, built_at)
        .join(User, User.id == PickRow.user_id)
        .filter(PickRow.id.in_(live))
        .group_by(PickRow.collection_slug, User.slug)
    ):
        copies.setdefault(slug, []).append((built, owner))
    newest_anywhere = {slug: (built, built, []) for slug, built in last_built(session).items()}
    return newest_anywhere | {
        slug: (min(built for built, _ in found), max(built for built, _ in found), [owner for _, owner in found])
        for slug, found in copies.items()
    }
