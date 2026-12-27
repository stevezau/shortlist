"""Takes a played trailer clip back out of someone's watch history.

Plex keys watch state on a title's `plex://` guid, and a stand-in clip carries the real title's (with Plex Pass a film
clip keeps a state of its own; a show clip never does). So one person playing a clip to the end has watched the title
as far as Plex knows, and it is still marked watched when the real one arrives. Two paths find such a play, the
playback listener (`note_play`) and the daily preparation (`sweep`), and both write through `reset`.

The state is shared both ways: a clip nobody opened shows a watch from before the title left the server, or from
another server. So a clip is reset only while Plex counts one play on it and the server's log shows that play was of
the clip.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import httpx
from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from starlette.datastructures import State

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.clients.plex_pms import SectionNotShared
from shortlist.engine.context import EngineContext
from shortlist.engine.models import MediaType, UserProfile, UserType
from shortlist.server.db.models import TRAILER_ON_DISK, Collection, TrailerFile, User, WatchedTitle
from shortlist.server.db.scopes import BUILT_FOR
from shortlist.server.services import jobs
from shortlist.server.services.audit import add_audit
from shortlist.server.services.people.user_profiles import user_profile
from shortlist.server.services.requests.title_state import owned_titles
from shortlist.server.services.themes.theme_rotation import audience_users, muted_user_ids
from shortlist.server.services.trailers import files
from shortlist.server.services.trailers import state as trailer_state
from shortlist.server.services.trailers.state import Key
from shortlist.server.services.watching.identity import LOCAL_OWNER_ACCOUNT_ID
from shortlist.server.settings_store import SettingsStore

JOB_KIND = "trailers.unwatch"
#: How far apart the log and the clip may put the same play, in seconds. They agreed on every play measured.
_SAME_PLAY_S = 1

#: ``{rating key: (plays, last played)}`` of one account, from `PlexClient.plays_in`.
Plays = dict[int, tuple[int, int]]


@dataclass(frozen=True)
class _Clip:
    """A clip of ours that Plex has matched: the film's item, or the show's."""

    media: str
    tmdb_id: int
    rating_key: int
    section_key: str
    title: str
    made_at: datetime

    @property
    def key(self) -> Key:
        return self.media, self.tmdb_id


def _clip(record: TrailerFile) -> _Clip:
    return _Clip(record.media, record.tmdb_id, record.rating_key, record.section_key, record.title, record.made_at)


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
        if SettingsStore(session, state.secrets).get("paused_all"):
            return {"detail": "Shortlist is paused, so the play stays until the next preparation"}
        user = session.query(User).filter(User.plex_account_id == payload["account_id"]).first()
        record = session.get(TrailerFile, payload["file_id"])
        if user is None:
            logger.info("trailers: account {} is not on the People list, so its play stays", payload["account_id"])
            return {"detail": "Skipped. That person isn't on the Users page"}
        if record is None or record.state not in TRAILER_ON_DISK or record.rating_key is None:
            return {"detail": "Skipped. That clip is no longer there"}
        clip, user_id, profile = _clip(record), user.id, user_profile(user)
    owned = owned_titles(state, [clip.key])
    if owned is None:
        raise RuntimeError("The libraries could not be read, so the play was left as it is")
    ctx = state.run_service.build_context(dry_run=False, plex_only=True)
    token = ctx.history_source.server_token_for(profile)
    if token is None:
        logger.info("trailers: no server token for person {}, so their play stays", user_id)
        return {"detail": "Skipped. Plex gave no access to that account"}
    played = _played(ctx, token, {(clip.section_key, clip.media)})
    done = reset(state, ctx, clip, user_id, profile, token, owned=owned, played=played)
    if not done:
        return {"detail": "Nothing to reset"}
    verb = "Would reset" if ctx.config.dry_run else "Reset"
    return {"detail": f"{verb} the played clip of {clip.title}"}


def sweep(state: State, ctx: EngineContext, owned: set[Key]) -> None:
    """Reset the plays the listener missed, for everyone a trailer row is for, paused people included: a clip they
    played before they were paused still counts as watching the film. With no trailer row on, that is everyone,
    because the clips are about to go.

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
        rows = session.query(Collection).filter(Collection.enabled, Collection.trailer_row).all()
        people = {
            user.id: user_profile(user)
            for row in rows
            for muted in [muted_user_ids(session, row)]
            for user in audience_users(session, row)
            if user.id not in muted
        }
        if not rows:
            people = {user.id: user_profile(user) for user in session.query(User).filter(*BUILT_FOR)}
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


def _played(ctx: EngineContext, token: str, libraries: set[tuple[str, str]]) -> Plays:
    """What the account has played in these trailer libraries, as Plex counts it."""
    theirs = ctx.plex.as_account(token)
    try:
        found: Plays = {}
        for section_key, media in sorted(libraries):
            try:
                found |= theirs.plays_in(section_key, MediaType(media))
            except SectionNotShared:
                logger.debug("trailers: trailer library {} is not shared with that account", section_key)
            except httpx.HTTPStatusError as e:
                if e.response.status_code != 404:
                    raise
                logger.info("trailers: Plex no longer has trailer library {}", section_key)
        return found
    finally:
        theirs.close()


def _is_the_clips_play(ctx: EngineContext, clip: _Clip, profile: UserProfile, plays: tuple[int, int]) -> bool:
    """Whether the one play Plex counts is the last play of the clip in the server's own log.

    With two or more, one could be of the real title: the log keeps plays the person has since marked unwatched. A
    play from before the clip was made is of a real copy this library once held.
    """
    count, last = plays
    if count != 1 or last < int(clip.made_at.timestamp()):
        return False
    accounts = {profile.plex_account_id}
    if profile.user_type is UserType.OWNER:
        accounts.add(LOCAL_OWNER_ACCOUNT_ID)
    return any(
        event.plex_account_id in accounts
        and event.section_key == clip.section_key
        and abs(event.viewed_at.timestamp() - last) <= _SAME_PLAY_S
        for event in ctx.plex.play_history(rating_key=clip.rating_key)
    )


def _real_copy_beside(ctx: EngineContext, clip: _Clip) -> bool:
    """Whether someone put the real title in the trailer library, where `owned_titles` does not look."""
    media = MediaType(clip.media)
    listed = ctx.plex.library_files(clip.section_key, media)
    return any(item.tmdb_id == clip.tmdb_id and not files.is_ours(media, item.file) for item in listed)


def reset(
    state: State,
    ctx: EngineContext,
    clip: _Clip,
    user_id: int,
    profile: UserProfile,
    token: str,
    *,
    owned: set[Key],
    played: Plays,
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
    elif not _is_the_clips_play(ctx, clip, profile, played[clip.rating_key]):
        why = "Plex counts more than one play, or one that was not of the clip"
    elif _real_copy_beside(ctx, clip):
        why = "the real title is in the trailer library"
    if why:
        logger.info("trailers: left the clip of tmdb {} for person {} as it is: {}", clip.tmdb_id, user_id, why)
        return False
    dry = ctx.config.dry_run

    def record(level: str, **extra) -> None:
        with state.sessions() as session:
            add_audit(
                session,
                "trailers.unwatch",
                level,
                user_id=user_id,
                account_id=profile.plex_account_id,
                username=profile.username,
                media=clip.media,
                tmdb_id=clip.tmdb_id,
                title=clip.title,
                section=clip.section_key,
                dry_run=dry,
                **extra,
            )
            session.commit()

    try:
        reset_it = ctx.plex.unscrobble_as(clip.rating_key, token, dry_run=dry)
    except Exception:
        # Plex may have done it and lost the reply, so the write is on record either way.
        record("warning", verified=False)
        raise
    if not reset_it:
        logger.info("trailers: person {} cannot see the clip of tmdb {}", user_id, clip.tmdb_id)
        return False
    record("info")
    return True
