"""Explore rows (#138): give each person a new theme on a schedule, built a day ahead.

A daily job walks every enabled explore row and each person in its audience. Per (row, person) it does at most
one of: promote the "up next" theme, author the next theme, author the current theme (none yet), or nothing.
It writes the database only. The row's title and picks change in the row's own run, which reads whichever theme
the DB holds as `current` for that person, so the job's clock is never load-bearing.

A rotation never empties a row: any failure leaves the person's current theme alone, logs one event, and the
next pass tries again. Every target is its own transaction, so a failure rolls back only that target.
"""

from __future__ import annotations

import dataclasses
import threading
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from fastapi import HTTPException
from loguru import logger
from pydantic import ValidationError
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from shortlist.engine.breaker import Breaker
from shortlist.engine.curator import provider_configured
from shortlist.engine.curator.base import PlanError
from shortlist.engine.models import MediaType, TitleKey, UserProfile
from shortlist.engine.picking.web_guidance import AiInstructions
from shortlist.engine.timestamps import as_utc
from shortlist.server.db.models import (
    Collection,
    CollectionAudience,
    CollectionUserOverride,
    Event,
    PickRow,
    Run,
    Theme,
    ThemeHistory,
    User,
)
from shortlist.server.db.scopes import BUILT_FOR, gets_rows
from shortlist.server.services.audit import add_audit
from shortlist.server.services.chatgpt.plan import PlanUse, plan_curator
from shortlist.server.services.runs.context_builder import curator_kwargs
from shortlist.server.services.setup.messages import NO_PLEX, NO_TMDB
from shortlist.server.services.setup.plex_reachability import log_failure
from shortlist.server.services.themes.library_index import library_index
from shortlist.server.services.themes.season_catalogue import ai_name_language
from shortlist.server.services.themes.theme_author import (
    BUILD_SYSTEM_GUIDANCE,
    NO_AI_PROVIDER,
    ThemeAuthorError,
    ThemeDraft,
    author_theme,
)
from shortlist.server.services.themes.theme_models import (
    PICKS_MAX,
    TagNames,
    ThemeIn,
    ThemeSaveIn,
    refuse_unusable,
    row_view,
    spec_view,
)
from shortlist.server.services.themes.theme_store import (
    THEMES_REMEMBERED,
    RowPaused,
    ThemeStoreError,
    TitleClash,
    add_row_tokens,
    reject_person_title_clash,
    save_theme,
    spec_from_row,
)

#: The next theme is built this many days before it starts, so the owner can look at it and change it.
NEXT_LEAD_DAYS = 1
DEFAULT_THEME_DAYS = 7
_CLASH_NAMES = 3
_DEFAULT_BRIEF = "Choose a theme this person would love from what they watch."
TOP_UP_CHANGE = "Add about 40 more titles that fit this theme. Do not repeat any title already on the list."

Action = Literal["authored_current", "authored_next", "promoted", "kept", "skipped_paused", "failed"]


@dataclass(frozen=True)
class RotationOutcome:
    collection_id: int
    user_id: int
    action: Action


_TARGET_LOCKS: dict[tuple[int, int], threading.Lock] = {}
_THEME_LOCKS: dict[int, threading.Lock] = {}
_LOCKS_GUARD = threading.Lock()


def target_lock(collection_id: int, user_id: int) -> threading.Lock:
    """One lock per (row, person). The kind reads only, so the job queue may run two passes at once; both would
    see "no current theme", both would call the AI, and both would insert one. The second now waits, then reads
    what the first committed and finds nothing to do."""
    with _LOCKS_GUARD:
        return _TARGET_LOCKS.setdefault((collection_id, user_id), threading.Lock())


def theme_lock(theme_id: int) -> threading.Lock:
    """One lock per theme, so two overlapping top-up passes cannot both spend its one call."""
    with _LOCKS_GUARD:
        return _THEME_LOCKS.setdefault(theme_id, threading.Lock())


def _watched(author: Callable[..., ThemeDraft], breaker: Breaker) -> Callable[..., ThemeDraft]:
    """``author``, with each call counted. A reply that could not be used is still an answer."""

    def call(**kwargs) -> ThemeDraft:
        try:
            draft = author(**kwargs)
        except ThemeAuthorError as e:
            if e.answered:
                breaker.succeeded()
            else:
                breaker.failed()
            raise
        breaker.succeeded()
        return draft

    return call


@dataclass(frozen=True)
class _Pass:
    """What every target of one pass shares. ``tools`` is only called when a theme is really needed."""

    sessions: Callable[[], Session]
    secrets: object
    author: Callable[..., ThemeDraft]
    tools: Callable[[], AuthoringTools]
    #: Stops the pass asking a hung provider, which would hold the job queue (and the privacy sync) for every person.
    breaker: Breaker
    profile_for: Callable[[Session, int], UserProfile] | None = None
    dry_run: bool = False


def rotate_themes(
    sessions: Callable[[], Session],
    *,
    now: datetime,
    secrets=None,
    author=author_theme,
    tools: Callable[[], AuthoringTools],
    profile_for: Callable[[Session, int], UserProfile],
    dry_run: bool = False,
) -> list[RotationOutcome]:
    """Run one pass over every enabled explore row and each person in its audience.

    ``tools`` builds the AI provider, TMDB client and Plex reader the first time a person actually needs a theme
    written. A pass that only promotes, or finds nothing to do, never connects to anything.

    A ``dry_run`` reports what each person is due, with no AI call and nothing saved or promoted. Once the AI
    provider stops answering, people still waiting for a theme keep theirs; queued themes are still promoted.
    """
    moment = as_utc(now).astimezone(UTC)
    targets = rotation_targets(sessions)
    breaker = Breaker()
    deps = _Pass(
        sessions=sessions,
        secrets=secrets,
        author=_watched(author, breaker),
        tools=call_once(tools),
        breaker=breaker,
        profile_for=profile_for,
        dry_run=dry_run,
    )
    outcomes: list[RotationOutcome] = []
    for collection_id, user_id in targets:
        spent: list[int] = []
        try:
            with target_lock(collection_id, user_id), sessions() as session:
                action = _rotate_one(session, collection_id, user_id, moment, deps, spent)
                if not dry_run:  # leaving the session discards whatever the pass staged
                    session.commit()
        except Exception as e:
            action = "failed"
            _log_failure(sessions, collection_id, user_id, e, tokens=sum(spent))
        outcomes.append(RotationOutcome(collection_id, user_id, action))
    return outcomes


def call_once[T](build: Callable[[], T]) -> Callable[[], T]:
    """``build`` called at most once, its failure remembered too: a Plex that is down is tried once a pass, not
    once a person."""
    box: list = []

    def get() -> T:
        if not box:
            try:
                box.append((build(), None))
            except Exception as e:
                box.append((None, e))
        value, error = box[0]
        if error is not None:
            raise error
        return value

    return get


@dataclass(frozen=True)
class AuthoringTools:
    """What authoring a theme needs. ``unavailable`` says why it cannot happen, with the HTTP status a route uses."""

    curator: object | None = None
    tmdb: object | None = None
    plex: object | None = None
    #: What a new theme's name is written in: `author_theme`'s ``name_language``.
    name_language: str = ""
    unavailable: str = ""
    status: int = 503


def authoring_tools(state, use: PlanUse | None = None) -> AuthoringTools:
    """The AI provider, TMDB client and Plex reader the way the themes API builds them. Connects to Plex.

    ``use`` is only given for a call that may use the owner's ChatGPT plan, which then wins over the provider.
    """
    from shortlist.engine.curator import make_curator
    from shortlist.server.settings_store import SettingsStore

    try:
        curator = plan_curator(state, use) if use is not None else None
    except PlanError as error:
        return AuthoringTools(unavailable=str(error), status=409)
    if curator is None:
        with state.sessions() as session:
            store = SettingsStore(session, state.secrets)
            provider = str(store.get("curator.provider") or "").strip().lower()
            if not provider_configured(provider):
                return AuthoringTools(unavailable=NO_AI_PROVIDER, status=422)
            try:
                curator = make_curator(provider, **curator_kwargs(store.get))
            except Exception as e:
                log_failure("theme authoring: could not set up the AI provider", e, "WARNING", with_message=False)
                return AuthoringTools(
                    unavailable="The AI provider settings are invalid. Check them in Settings.", status=422
                )
    tmdb = state.run_service.build_tmdb_only()
    if tmdb is None:
        return AuthoringTools(unavailable=NO_TMDB)
    plex = state.run_service.build_plex_reader()
    if plex is None:
        return AuthoringTools(unavailable=NO_PLEX)
    with state.sessions() as session:
        name_language = ai_name_language(session)
    return AuthoringTools(curator=curator, tmdb=tmdb, plex=plex, name_language=name_language)


def audience_users(session: Session, collection: Collection) -> list[User]:
    """The people a per-person row builds for: enabled, still on the server, and in the subset if it has one."""
    query = select(User).where(*BUILT_FOR)
    if collection.audience == "subset":
        query = query.where(
            User.id.in_(select(CollectionAudience.user_id).where(CollectionAudience.collection_id == collection.id))
        )
    return list(session.scalars(query.order_by(User.id)))


def muted_user_ids(session: Session, collection: Collection) -> set[int]:
    """Who muted the row."""
    return set(
        session.scalars(
            select(CollectionUserOverride.user_id).where(
                CollectionUserOverride.collection_id == collection.id, CollectionUserOverride.muted.is_(True)
            )
        )
    )


def rotating_users(session: Session, collection: Collection) -> list[User]:
    """The people a run builds this row for, so the only ones a theme or list is written for.

    The audience, minus anyone who muted the row and anyone no run builds rows for (`gets_rows`).
    """
    muted = muted_user_ids(session, collection)
    return [user for user in audience_users(session, collection) if user.id not in muted and gets_rows(user)]


def recent_theme_names(session: Session, collection_id: int, user_id: int, limit: int = THEMES_REMEMBERED) -> list[str]:
    """The names of the person's newest themes on this row, newest first, whatever their state."""
    query = (
        select(ThemeHistory.theme_name)
        .where(ThemeHistory.collection_id == collection_id, ThemeHistory.user_id == user_id)
        .order_by(ThemeHistory.started_at.desc(), ThemeHistory.id.desc())
        .limit(limit)
    )
    return [name for name in session.scalars(query) if name]


def promote_next(session: Session, collection_id: int, user_id: int, now: datetime) -> None:
    """Make the person's up-next theme current: the old current becomes `past`, the clock starts at ``now``."""
    rows = _history(session, collection_id, user_id)
    upcoming = rows["next"]
    if upcoming is None or upcoming.theme_id is None:
        raise ValueError("there is no up-next theme to promote")
    _retire_all_current(session, collection_id, user_id)
    days = _theme_days(session.get(Collection, collection_id))
    upcoming.state = "current"
    upcoming.started_at = as_utc(now).astimezone(UTC)
    upcoming.due_at = upcoming.started_at + timedelta(days=days)


def theme_guidance(instructions: AiInstructions | None) -> str:
    """The guidance to send the author for a row's AI instructions; "" lets the author use its own default."""
    if instructions is None:
        return ""
    if instructions.mode == "own":
        return instructions.text
    if instructions.mode == "add":
        return f"{BUILD_SYSTEM_GUIDANCE.strip()} {instructions.text}"
    return ""


def explore_brief_for(session: Session, collection: Collection, user_id: int) -> str:
    """What the author is asked: the row's brief (or the default), then the themes to steer clear of."""
    brief = (collection.explore_brief or "").strip() or _DEFAULT_BRIEF
    names = list(
        dict.fromkeys(
            [
                *_clash_names(session, collection.id, user_id),
                *_sibling_theme_names(session, collection, user_id),
                *recent_theme_names(session, collection.id, user_id),
            ]
        )
    )
    return f"{brief}\nAvoid these recent theme names: {', '.join(names)}." if names else brief


def _clash_names(session: Session, collection_id: int, user_id: int) -> list[str]:
    """Themes an earlier try for this person was refused for (a title clash), newest first, so the next try
    does not propose them again. Read from the failure events: a refused theme is never stored."""
    clash = Event.message["clash"].as_string()
    query = (
        select(clash)
        .where(
            Event.scope == "theme.rotate",
            Event.level == "error",
            Event.message["collection_id"].as_integer() == collection_id,
            Event.message["user_id"].as_integer() == user_id,
            clash != "",  # a failure that was not a clash has no name, which this leaves out too
        )
        .order_by(Event.id.desc())
        .limit(_CLASH_NAMES)
    )
    return list(session.scalars(query))


def _sibling_theme_names(session: Session, collection: Collection, user_id: int) -> list[str]:
    """The themes this person's OTHER AI rows wear now or have queued, so two rows are not given one theme name."""
    names: list[str] = []
    others = session.scalars(
        select(Collection).where(
            Collection.id != collection.id,
            Collection.enabled.is_(True),
            Collection.build == "per_person",
            or_(Collection.theme_id.is_not(None), Collection.theme_mode == "agent"),
        )
    )
    for other in others:
        if other.has_person_themes:
            names += session.scalars(
                select(ThemeHistory.theme_name).where(
                    ThemeHistory.collection_id == other.id,
                    ThemeHistory.user_id == user_id,
                    ThemeHistory.state.in_(("current", "next")),
                )
            )
        else:
            base = None if other.theme_id is None else session.get(Theme, other.theme_id)
            if base is not None:
                names.append(base.name)
    return [n for n in names if n]


def author_for_person(
    session: Session,
    *,
    sessions: Callable[[], Session],
    secrets,
    collection: Collection,
    user_id: int,
    author,
    tools: AuthoringTools,
    profile_for: Callable[[Session, int], UserProfile],
    spent: list[int] | None = None,
    max_details: int | None = None,
) -> Theme:
    """Write a new theme for one person on one row and save it through the theme store (tokens charged to the row).

    The caller owns the commit. Raises `ThemeAuthorError` or `ThemeStoreError` and leaves nothing half-saved.
    ``tools.unavailable`` is why authoring cannot happen at all (no provider, no TMDB key); it is raised as the
    error.
    ``spent`` receives the tokens the AI call cost the moment it returns, usable reply or not, so a caller can
    still charge them when nothing is saved.
    """
    if tools.unavailable:
        raise ThemeAuthorError(tools.unavailable)
    media = row_media(collection)
    brief = explore_brief_for(session, collection, user_id)
    # The library, their history and the AI each take up to a minute. Nothing is staged yet, so ending the
    # transaction before each gives the database connection back.
    session.commit()
    index = library_index(
        tools.plex,
        sessions,
        media=collection.media or "both",
        library_keys=[str(k) for k in collection.library_keys or []],
    )
    profile = profile_for(session, user_id)
    session.commit()
    names = TagNames(tools.tmdb)
    try:
        draft = author(
            brief=brief,
            media=media,
            curator=tools.curator,
            tmdb=names,
            plex=tools.plex,
            library_index=index,
            profile=profile,
            guidance=theme_guidance(AiInstructions.from_stored(collection.prompt)),
            max_details=max_details,
            name_language=tools.name_language,
        )
    except ThemeAuthorError as e:
        if spent is not None and e.tokens:
            spent.append(e.tokens)
        raise
    if spent is not None:
        spent.append(draft.tokens)
    try:
        body = _save_in(collection, draft, names.seen)
        refuse_unusable(body.draft)
    except HTTPException as e:
        raise ThemeAuthorError(str(e.detail)) from None
    except ValidationError:
        raise ThemeAuthorError("The AI's theme could not be saved. Try again.") from None
    theme = save_theme(session, secrets, body)
    reject_person_title_clash(session, secrets, collection, user_id, theme)
    return theme


def _rotate_one(
    session: Session, collection_id: int, user_id: int, now: datetime, deps: _Pass, spent: list[int]
) -> Action:
    collection = session.get(Collection, collection_id)
    rows = _history(session, collection_id, user_id)
    current, upcoming = rows["current"], rows["next"]
    days = _theme_days(collection)
    has_next = upcoming is not None and upcoming.theme_id is not None
    has_current = current is not None and current.theme_id is not None

    if has_current and not _due_to_promote(current, days, now):
        if has_next or not _due_to_author_next(current, days, now):
            return "kept"
        return _author(session, collection, user_id, "next", now, deps, spent)
    if has_next:
        if upcoming_theme := session.get(Theme, upcoming.theme_id):
            # Another of their rows may have taken this title since it was queued.
            try:
                reject_person_title_clash(session, deps.secrets, collection, user_id, upcoming_theme)
            except TitleClash as clash:
                # Discarded, not kept to fail every night: they keep the current theme, the name goes on the
                # avoid line, and the next pass writes a replacement.
                session.delete(upcoming)
                add_audit(
                    session,
                    "theme.rotate",
                    "error",
                    collection_id=collection_id,
                    user_id=user_id,
                    action="discarded",
                    detail=str(clash),
                    clash=clash.theme_name,
                )
                return "failed"
        promote_next(session, collection_id, user_id, now)
        add_audit(
            session,
            "theme.rotate",
            "info",
            collection_id=collection_id,
            user_id=user_id,
            action="promoted",
            theme=upcoming.theme_name,
        )
        return "promoted"
    return _author(session, collection, user_id, "current", now, deps, spent)


def _author(
    session: Session, collection: Collection, user_id: int, state: str, now: datetime, deps: _Pass, spent: list[int]
) -> Action:
    # The owner may have switched the row off, or off Explore, while earlier people were being written.
    session.refresh(collection)
    if not collection.enabled or collection.theme_mode != "explore":
        return "kept"
    if collection.ai_paused:
        add_audit(
            session,
            "theme.rotate",
            "info",
            collection_id=collection.id,
            user_id=user_id,
            action="skipped_paused",
            detail="AI is paused for this row, so its theme was not changed.",
        )
        return "skipped_paused"
    if deps.dry_run:
        return "authored_current" if state == "current" else "authored_next"
    if deps.breaker.open:
        add_audit(
            session,
            "theme.rotate",
            "info",
            collection_id=collection.id,
            user_id=user_id,
            action="kept",
            detail="The AI provider isn't answering, so this theme was not changed. The next pass tries again.",
        )
        return "kept"
    built = deps.tools()
    try:
        theme = author_for_person(
            session,
            sessions=deps.sessions,
            secrets=deps.secrets,
            collection=collection,
            user_id=user_id,
            author=deps.author,
            tools=built,
            profile_for=deps.profile_for,
            spent=spent,
        )
    except RowPaused:
        # Paused mid-pass: the AI call already ran, so its cost stands.
        if spent:
            add_row_tokens(session, collection, sum(spent))
        return "skipped_paused"
    if state == "current":
        set_current(session, collection, user_id, theme, now)
        return "authored_current"
    queue_next(session, collection, user_id, theme, now, checked=True)
    return "authored_next"


def set_current(session: Session, collection: Collection, user_id: int, theme: Theme, now: datetime) -> None:
    """Make ``theme`` the person's current theme, starting at ``now``; the old one becomes `past`."""
    _retire_current_and_stale_next(session, collection.id, user_id)
    due = now + timedelta(days=_theme_days(collection))
    session.add(_history_row(collection.id, user_id, theme, "current", now, due))


def queue_next(
    session: Session,
    collection: Collection,
    user_id: int,
    theme: Theme,
    now: datetime,
    *,
    secrets=None,
    checked: bool = False,
) -> ThemeHistory:
    """Make ``theme`` the person's up-next theme, replacing any they had. It starts when the current one ends.

    Raises `TitleClash` when it would title this row what another of the person's rows already wears, unless
    the caller has ``checked`` that already (`author_for_person` does, before it saves the theme).
    """
    if not checked:
        reject_person_title_clash(session, secrets, collection, user_id, theme)
    moment = as_utc(now).astimezone(UTC)
    session.query(ThemeHistory).filter(
        ThemeHistory.collection_id == collection.id, ThemeHistory.user_id == user_id, ThemeHistory.state == "next"
    ).delete()
    current = _history(session, collection.id, user_id)["current"]
    starts = current.started_at + timedelta(days=_theme_days(collection)) if current is not None else moment
    row = _history_row(collection.id, user_id, theme, "next", moment, starts)
    session.add(row)
    return row


def _due_to_promote(current: ThemeHistory, days: int, now: datetime) -> bool:
    # Judged on the DAY, not the instant: `started_at` is the sub-second clock of the pass that promoted it, so
    # an exact comparison slips the switch a whole day whenever this pass starts a moment earlier than that one.
    return now.date() >= (current.started_at + timedelta(days=days)).date()


def _due_to_author_next(current: ThemeHistory, days: int, now: datetime) -> bool:
    return now.date() >= (current.started_at + timedelta(days=days - NEXT_LEAD_DAYS)).date()


def _history_row(collection_id, user_id, theme: Theme, state: str, started_at, due_at) -> ThemeHistory:
    return ThemeHistory(
        collection_id=collection_id,
        user_id=user_id,
        theme_id=theme.id,
        theme_name=theme.name,
        state=state,
        started_at=started_at,
        due_at=due_at,
    )


def _history(session: Session, collection_id: int, user_id: int) -> dict[str, ThemeHistory | None]:
    """The person's newest `current` and `next` rows on this row."""
    found: dict[str, ThemeHistory | None] = {"current": None, "next": None}
    query = (
        select(ThemeHistory)
        .where(
            ThemeHistory.collection_id == collection_id,
            ThemeHistory.user_id == user_id,
            ThemeHistory.state.in_(("current", "next")),
        )
        .order_by(ThemeHistory.started_at.desc(), ThemeHistory.id.desc())
    )
    for row in session.scalars(query):
        if found[row.state] is None:
            found[row.state] = row
    return found


def _retire_current_and_stale_next(session: Session, collection_id: int, user_id: int) -> None:
    _retire_all_current(session, collection_id, user_id)
    _drop_stale_next(session, collection_id, user_id)


def _retire_all_current(session: Session, collection_id: int, user_id: int) -> None:
    """Every `current` row, not just the newest, so a duplicate left by an earlier race heals."""
    for row in session.scalars(
        select(ThemeHistory).where(
            ThemeHistory.collection_id == collection_id,
            ThemeHistory.user_id == user_id,
            ThemeHistory.state == "current",
        )
    ):
        row.state = "past"


def _drop_stale_next(session: Session, collection_id: int, user_id: int) -> None:
    """A `next` whose theme was deleted points at nothing; it is replaced, not kept."""
    stale = _history(session, collection_id, user_id)["next"]
    if stale is not None and stale.theme_id is None:
        session.delete(stale)


def _theme_days(collection: Collection) -> int:
    return collection.theme_days or DEFAULT_THEME_DAYS


def row_media(collection: Collection) -> tuple[MediaType, ...]:
    """The kinds to ask the AI for: the row's own setting, never the base theme's (which a draft may have narrowed)."""
    if collection.media in ("movie", "show"):
        return (MediaType(collection.media),)
    return (MediaType.MOVIE, MediaType.SHOW)


def _save_in(collection: Collection, draft: ThemeDraft, tag_names: dict[int, str]) -> ThemeSaveIn:
    """The author's draft as the save the themes API takes, so both paths store a theme the same way."""
    view = spec_view(draft.spec, brief=draft.brief, origin="ai", titles=draft.titles, tag_names=tag_names)
    view["brief"] = (collection.explore_brief or "").strip() or _DEFAULT_BRIEF
    return ThemeSaveIn(
        draft=ThemeIn.model_validate(view),
        tokens=draft.tokens,
        collection_id=collection.id,
        stats={k: v for k, v in dataclasses.asdict(draft.stats).items() if isinstance(v, int)},
    )


def rotation_targets(sessions) -> list[tuple[int, int]]:
    with sessions() as session:
        rows = session.scalars(
            select(Collection).where(
                Collection.enabled.is_(True),
                Collection.theme_id.is_not(None),
                Collection.theme_mode == "explore",
                Collection.build == "per_person",
            )
        )
        return [(c.id, u.id) for c in rows for u in rotating_users(session, c)]


def _log_failure(sessions, collection_id: int, user_id: int, error: Exception, *, tokens: int = 0) -> None:
    # A ThemeAuthorError is plain English by contract; anything else is its class name only, since an SDK's
    # message can carry a fragment of a key.
    detail = str(error) if isinstance(error, ThemeAuthorError | ThemeStoreError) else type(error).__name__
    logger.warning("theme rotation: collection {} user {} kept its theme ({})", collection_id, user_id, detail)
    try:
        with sessions() as session:
            if tokens:
                # The AI call happened, so its cost stands even though the save rolled back.
                collection = session.get(Collection, collection_id)
                if collection is not None:
                    add_row_tokens(session, collection, tokens)
            clash = {"clash": error.theme_name} if isinstance(error, TitleClash) and error.theme_name else {}
            add_audit(
                session,
                "theme.rotate",
                "error",
                collection_id=collection_id,
                user_id=user_id,
                action="failed",
                detail=detail,
                tokens=tokens,
                **clash,
            )
            session.commit()
    except Exception:
        logger.exception("theme rotation: could not record the failure for collection {}", collection_id)


def top_up_rows(sessions) -> list[int]:
    """The enabled AI rows whose lists could be topped up: not paused, and built per person from a theme."""
    with sessions() as session:
        return list(
            session.scalars(
                select(Collection.id).where(
                    Collection.enabled.is_(True),
                    Collection.theme_id.is_not(None),
                    Collection.build == "per_person",
                    Collection.ai_paused.is_not(True),
                    Collection.theme_mode != "agent",
                )
            )
        )


def _row_themes(session: Session, collection: Collection) -> dict[int, list[tuple[int, datetime | None]]]:
    """{theme id -> [(person, when it became theirs)]}: the row's one theme, or each person's current Explore
    theme. The start is None for a fixed theme, which belongs to everyone from the moment it was saved."""
    people = rotating_users(session, collection)
    if collection.theme_mode != "explore":
        return {collection.theme_id: [(u.id, None) for u in people]} if collection.theme_id is not None else {}
    themes: dict[int, list[tuple[int, datetime | None]]] = {}
    for user in people:
        current = _history(session, collection.id, user.id)["current"]
        if current is not None and current.theme_id is not None:
            themes.setdefault(current.theme_id, []).append((user.id, current.started_at))
    return themes


def _saved_at(session: Session, theme: Theme) -> datetime:
    """When the theme's current list was written: its creation, or the latest save recorded in the audit log."""
    last_save = session.scalar(
        select(func.max(Event.ts)).where(Event.scope == "theme.build", Event.message["theme"].as_string() == theme.slug)
    )
    return max(t for t in (theme.created_at, last_save) if t is not None)


def _unnamed_shown(session: Session, slug: str, user_id: int, theme: Theme, since: datetime) -> set[tuple[int, str]]:
    """The titles in the person's latest real run of the row that are none of the theme's picks (any origin).

    Empty when that run started before ``since``: it was built from an earlier theme or list, so what it showed
    says nothing about this one.
    """
    latest = session.execute(
        select(Run.id, Run.started_at)
        .join(PickRow, PickRow.run_id == Run.id)
        .where(PickRow.user_id == user_id, PickRow.collection_slug == slug, Run.dry_run.is_not(True))
        .order_by(Run.id.desc())
        .limit(1)
    ).first()
    if latest is None or latest.started_at <= since:
        return set()
    shown = session.execute(
        select(PickRow.tmdb_id, PickRow.media_type).where(
            PickRow.user_id == user_id, PickRow.collection_slug == slug, PickRow.run_id == latest.id
        )
    ).all()
    named = {(int(p["tmdb_id"]), p["media"]) for p in theme.picks or []}
    return {(tmdb_id, media) for tmdb_id, media in shown if (tmdb_id, media) not in named}


def _collection_members(theme: Theme, tools: Callable[[], AuthoringTools]) -> set[tuple[int, str]] | None:
    """The titles in the theme's Plex collections, or None when any cannot be read tonight."""
    members: set[tuple[int, str]] = set()
    try:
        plex = tools().plex
        for ref in theme.collections or []:
            found = plex.collection_members(ref["section_key"], ref["title"])
            if found is None:
                return None
            members |= {(int(t.tmdb_id), t.media_type.value) for t in found}
    except Exception as e:
        log_failure(f"theme top-up: theme {theme.id} collections unreadable", e, "WARNING")
        return None
    return members


def _is_low(
    session: Session,
    slug: str,
    people: list[tuple[int, datetime | None]],
    theme: Theme,
    tools: Callable[[], AuthoringTools],
) -> bool:
    """Whether someone's row shows a title that came only from the theme's tags and genres.

    A pick (the owner's or the AI's) and a member of one of the theme's collections is a named title, not filler.
    A collection that cannot be read tonight means "not low": no AI call is spent on a guess.
    """
    saved_at = _saved_at(session, theme)
    unnamed = [
        u
        for u in (
            _unnamed_shown(session, slug, user_id, theme, max(saved_at, started) if started else saved_at)
            for user_id, started in people
        )
        if u
    ]
    if not unnamed:
        return False
    if not theme.collections:
        return True
    members = _collection_members(theme, tools)
    return members is not None and any(titles - members for titles in unnamed)


def top_up_themes(
    sessions: Callable[[], Session],
    *,
    now: datetime,
    secrets=None,
    author=author_theme,
    tools: Callable[[], AuthoringTools],
    dry_run: bool = False,
) -> int:
    """Extend each AI row's theme ONCE, when someone's row has run out of the titles the theme names.

    A theme is low when a person's latest real run of the row held a title that is neither one of its picks (the
    owner's or the AI's) nor in one of its Plex collections (tag and genre filler). The collections are read from
    Plex, and one that cannot be read means not low. One AI call per theme, ever: ``topped_up_at`` is set
    whenever a call was made, whatever it returned, and left alone when none was (paused, no provider, a
    setup failure). The new picks are MERGED into the list; nothing the theme has is removed or changed.
    Returns how many themes were topped up. A dry run makes no call and writes nothing.
    """
    moment = as_utc(now).astimezone(UTC)
    breaker = Breaker()
    deps = _Pass(
        sessions=sessions, secrets=secrets, author=_watched(author, breaker), tools=call_once(tools), breaker=breaker
    )
    done = 0
    for collection_id in top_up_rows(sessions):
        with sessions() as session:
            collection = session.get(Collection, collection_id)
            if collection is None:
                continue
            low = [
                theme_id
                for theme_id, people in _row_themes(session, collection).items()
                if (theme := session.get(Theme, theme_id)) is not None
                and theme.topped_up_at is None
                and _is_low(session, collection.slug, people, theme, deps.tools)
            ]
        for theme_id in low:
            if dry_run:
                logger.info("[dry-run] theme {} on row {} is low: would top it up once", theme_id, collection_id)
                continue
            try:
                with theme_lock(theme_id), sessions() as session:
                    done += _top_up_one(session, collection_id, theme_id, moment, deps)
            except Exception as e:
                # Not marked: the failure came before any AI call was made.
                log_failure(f"theme top-up: theme {theme_id} not topped up", e, "WARNING", with_message=False)
    return done


def _top_up_one(session, collection_id: int, theme_id: int, moment: datetime, deps: _Pass) -> int:
    """One theme's top-up; 1 when the provider answered (the one spend is used), else 0.

    ``topped_up_at`` is committed BEFORE the call, so a crash during the minute the call takes cannot make a
    second call the next night. It is cleared again when the provider raised without answering.
    """
    collection = session.get(Collection, collection_id, populate_existing=True)
    theme = session.get(Theme, theme_id, populate_existing=True)
    if collection is None or theme is None or theme.topped_up_at is not None or collection.ai_paused:
        return 0
    if deps.breaker.open:
        logger.info("theme top-up: theme {} waits (the AI provider isn't answering)", theme_id)
        return 0
    session.commit()  # only read so far: give the connection back while Plex answers
    tool = deps.tools()
    if tool.unavailable:
        logger.info("theme top-up: theme {} waits ({})", theme_id, tool.unavailable)
        return 0
    names = TagNames(tool.tmdb)
    index = library_index(
        tool.plex,
        deps.sessions,
        media=collection.media or "both",
        library_keys=[str(k) for k in collection.library_keys or []],
    )
    request = {
        "brief": theme.brief,
        "media": row_media(collection),
        "curator": tool.curator,
        "tmdb": names,
        "plex": tool.plex,
        "library_index": index,
        "current": spec_from_row(theme),
        "change": TOP_UP_CHANGE,
        "current_tag_names": {t["id"]: t["name"] for t in theme.tags or []},
        "guidance": theme_guidance(AiInstructions.from_stored(collection.prompt)),
    }
    theme.topped_up_at = moment
    session.commit()
    tokens, ok, drafted = 0, False, False
    try:
        draft = deps.author(**request)
        tokens, drafted = draft.tokens, True
        # The call can take a minute: merge onto what the theme holds NOW, so an edit made meanwhile survives.
        session.rollback()
        theme = session.get(Theme, theme_id, populate_existing=True)
        before = len(theme.picks or [])
        theme = _merge_new_picks(session, deps.secrets, session.get(Collection, collection_id), theme, draft)
        ok = True
    except Exception as e:
        session.rollback()
        tokens = tokens or int(getattr(e, "tokens", 0) or 0)
        answered = drafted or tokens > 0 or bool(getattr(e, "answered", False))
        log_failure(f"theme top-up: theme {theme_id} kept its list", e, "WARNING", with_message=False)
        theme = session.get(Theme, theme_id, populate_existing=True)
        before = len(theme.picks or [])
        if not answered:
            # The provider never replied: nothing was spent, so the next pass tries again.
            theme.topped_up_at = None
            session.commit()
            return 0
        if tokens:
            # The reply is paid for even though nothing could be saved from it.
            theme.ai_tokens = (theme.ai_tokens or 0) + tokens
            add_row_tokens(session, session.get(Collection, collection_id, populate_existing=True), tokens)
    add_audit(
        session,
        "theme.topped_up",
        "info" if ok else "error",
        theme_id=theme_id,
        collection_id=collection_id,
        titles_before=before,
        titles_after=len(theme.picks or []),
        tokens=tokens,
        ok=ok,
    )
    session.commit()
    return 1


def _merge_new_picks(session, secrets, collection: Collection, theme: Theme, draft: ThemeDraft) -> Theme:
    """Save ``theme`` with the draft's new AI picks appended and everything else exactly as it was."""
    have = {(int(p["tmdb_id"]), p["media"]) for p in theme.picks or []}
    added = [
        {
            "tmdb_id": p.tmdb_id,
            "media": p.media.value,
            "origin": "ai",
            "reason": p.reason,
            "title": draft.titles.get(TitleKey(p.tmdb_id, p.media), ""),
            "year": None,
        }
        for p in draft.spec.picks
        if p.origin == "ai" and (p.tmdb_id, p.media.value) not in have
    ]
    # Trimmed to what a theme may hold: over it, the save is refused and the paid call adds nothing.
    added = added[: max(PICKS_MAX - len(theme.picks or []), 0)]
    view = row_view(theme)
    view["picks"] = [*view["picks"], *added]
    body = ThemeSaveIn(draft=ThemeIn.model_validate(view), tokens=draft.tokens, collection_id=collection.id)
    saved = save_theme(session, secrets, body, existing=theme)
    # Kept in the stats the theme card already shows, so the card can say how many titles the top-up added.
    saved.stats = {**(saved.stats or {}), "topped_up": len(added)}
    return saved
