"""Takes a played trailer clip back out of someone's watch history.

Plex keys watch state on a title's `plex://` guid, and a stand-in clip carries the real title's. So one person
playing a clip to the end has watched the film (or show) as far as Plex knows, and it is still marked watched when the
real one arrives. Two paths find such a play, the playback listener (`note_play`) and the daily preparation
(`sweep`), and both write through `reset`.
"""

from __future__ import annotations

from dataclasses import dataclass

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from starlette.datastructures import State

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.clients.plex_pms import SectionNotShared
from shortlist.engine.context import EngineContext
from shortlist.engine.models import MediaType, UserProfile
from shortlist.server.db.models import TRAILER_ON_DISK, Collection, TrailerFile, User, WatchedTitle
from shortlist.server.services import jobs
from shortlist.server.services.audit import add_audit
from shortlist.server.services.people.user_profiles import user_profile
from shortlist.server.services.requests.title_state import owned_titles
from shortlist.server.services.themes.theme_rotation import rotating_users
from shortlist.server.services.trailers import state as trailer_state
from shortlist.server.services.trailers.state import Key

JOB_KIND = "trailers.unwatch"


@dataclass(frozen=True)
class _Clip:
    """A clip of ours that Plex has matched: the film's item, or the show's."""

    media: str
    tmdb_id: int
    rating_key: int
    section_key: str
    title: str

    @property
    def key(self) -> Key:
        return self.media, self.tmdb_id


def _clip(record: TrailerFile) -> _Clip:
    return _Clip(record.media, record.tmdb_id, record.rating_key, record.section_key, record.title)


def note_play(
    sessions: sessionmaker[Session], *, account_id: int, rating_key: int, show_rating_key: int | None
) -> bool:
    """Queue a reset when the playback that just ended was one of our clips. Never raises.

    Args:
        sessions: The session factory.
        account_id: Who played it, as their plex.tv account id.
        rating_key: What played: a film, or an episode.
        show_rating_key: The episode's show, else None.

    Returns:
        Whether a job was queued.
    """
    try:
        with sessions() as session:
            file_id = session.scalar(
                select(TrailerFile.id)
                .where(
                    TrailerFile.state.in_(TRAILER_ON_DISK),
                    TrailerFile.rating_key.in_([key for key in (rating_key, show_rating_key) if key]),
                )
                .limit(1)
            )
        if file_id is None:
            return False
        jobs.enqueue(sessions, JOB_KIND, {"account_id": account_id, "file_id": file_id})
    except Exception as e:
        logger.warning("trailers: a played clip could not be noted ({})", describe_error(e))
        return False
    return True


def run_unwatch(state: State, payload: dict) -> dict:
    """The `trailers.unwatch` job: reset one clip for one account."""
    with state.sessions() as session:
        user = session.query(User).filter(User.plex_account_id == payload["account_id"]).first()
        record = session.get(TrailerFile, payload["file_id"])
        if user is None:
            logger.info("trailers: account {} is not on the People list, so its play stays", payload["account_id"])
            return {"detail": "Skipped. That account is not on the People list"}
        if record is None or record.state not in TRAILER_ON_DISK or record.rating_key is None:
            return {"detail": "Skipped. That clip is no longer there"}
        clip, user_id, profile, enabled = _clip(record), user.id, user_profile(user), user.enabled
    owned = owned_titles(state, [clip.key])
    if owned is None:
        raise RuntimeError("The libraries could not be read, so the play was left as it is")
    ctx = state.run_service.build_context(dry_run=False, plex_only=True)
    token = ctx.history_source.server_token_for(profile)
    if token is None:
        logger.info("trailers: no server token for person {}, so their play stays", user_id)
        return {"detail": "Skipped. Plex gave no access to that account"}
    if not enabled and _plays(ctx, token, clip) > 1:
        # Shortlist keeps no history for someone switched off, so an earlier play may be of the real title.
        logger.info("trailers: person {} is switched off and had an earlier play, so it stays", user_id)
        return {"detail": "Skipped. They may have watched the title before"}
    played = _played(ctx, token, {(clip.section_key, clip.media)})
    done = reset(state, ctx, clip, user_id, profile, token, owned=owned, played=played)
    if not done:
        return {"detail": "Nothing to reset"}
    verb = "Would reset" if ctx.config.dry_run else "Reset"
    return {"detail": f"{verb} the played clip of {clip.title}"}


def sweep(state: State, ctx: EngineContext, owned: set[Key]) -> None:
    """Reset the plays the listener missed, for everyone a trailer row is built for.

    Args:
        state: The app state.
        ctx: The pass's engine context.
        owned: Which clips' titles the libraries now hold.
    """
    with state.sessions() as session:
        records = session.query(TrailerFile).filter(
            TrailerFile.state.in_(TRAILER_ON_DISK), TrailerFile.rating_key.is_not(None)
        )
        clips = [_clip(record) for record in records]
        rows = session.query(Collection).filter(Collection.enabled, Collection.trailer_row)
        people = {user.id: user_profile(user) for row in rows for user in rotating_users(session, row)}
    if not clips:
        return
    libraries = {(clip.section_key, clip.media) for clip in clips}
    for user_id, profile in people.items():
        try:
            token = ctx.history_source.server_token_for(profile)
            if token is None:
                logger.info("trailers: no server token for person {}, so their plays were not read", user_id)
                continue
            played = _played(ctx, token, libraries)
            for clip in clips:
                if clip.rating_key in played:
                    reset(state, ctx, clip, user_id, profile, token, owned=owned, played=played)
        except Exception as e:
            logger.warning("trailers: person {}'s played clips were not reset ({})", user_id, describe_error(e))


def _plays(ctx: EngineContext, token: str, clip: _Clip) -> int:
    """How many times the account has played the clip's title, as Plex counts it."""
    theirs = ctx.plex.as_account(token)
    try:
        return theirs.watch_counts(clip.rating_key)[0]
    finally:
        theirs.close()


def _played(ctx: EngineContext, token: str, libraries: set[tuple[str, str]]) -> set[int]:
    """The films and shows in these trailer libraries the account has a play or a position on."""
    theirs = ctx.plex.as_account(token)
    try:
        found: set[int] = set()
        for section_key, media in sorted(libraries):
            try:
                found |= theirs.played_in(section_key, MediaType(media))
            except SectionNotShared:
                logger.debug("trailers: trailer library {} is not shared with that account", section_key)
        return found
    finally:
        theirs.close()


def reset(
    state: State,
    ctx: EngineContext,
    clip: _Clip,
    user_id: int,
    profile: UserProfile,
    token: str,
    *,
    owned: set[Key],
    played: set[int],
) -> bool:
    """Mark one clip unwatched for one person, only when nothing real can be lost by it.

    Args:
        state: The app state.
        ctx: The context whose client writes, and whose `dry_run` decides whether it does.
        clip: The clip.
        user_id: The person's id.
        profile: Who they are to Plex.
        token: Their server token.
        owned: Titles the libraries hold.
        played: What `_played` read as them.

    Returns:
        Whether the clip was reset, or in safe mode would have been.
    """
    with state.sessions() as session:
        keys = trailer_state.library_keys(session)
        watched_before = (
            session.query(WatchedTitle.id)
            .filter(
                WatchedTitle.user_id == user_id,
                WatchedTitle.media_type == clip.media,
                WatchedTitle.tmdb_id == clip.tmdb_id,
                # A row read off the clip itself says nothing about the real title.
                WatchedTitle.section_key.notin_(keys),
                WatchedTitle.rating_key != clip.rating_key,
            )
            .first()
        )
    why = ""
    if clip.section_key not in keys:
        why = "it is not in a trailer library"
    elif clip.key in owned:
        # Without Plex Pass the clip and the real title share one state, so this would wipe a real watch.
        why = "the server now has the title"
    elif watched_before:
        why = "they had watched the title before"
    elif clip.rating_key not in played:
        why = "it shows no play"
    if why:
        logger.info("trailers: left the clip of tmdb {} for person {} as it is: {}", clip.tmdb_id, user_id, why)
        return False
    dry = ctx.config.dry_run
    if not ctx.plex.unscrobble_as(clip.rating_key, token, dry_run=dry):
        logger.info("trailers: person {} cannot see the clip of tmdb {}", user_id, clip.tmdb_id)
        return False
    with state.sessions() as session:
        add_audit(
            session,
            "trailers.unwatch",
            "info",
            user_id=user_id,
            account_id=profile.plex_account_id,
            username=profile.username,
            media=clip.media,
            tmdb_id=clip.tmdb_id,
            title=clip.title,
            section=clip.section_key,
            dry_run=dry,
        )
        session.commit()
    return True
