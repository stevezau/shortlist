"""Which libraries one person can open, and which titles in them."""

from __future__ import annotations

from loguru import logger

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.context import EngineContext
from shortlist.engine.models import UserType
from shortlist.server.db.models import User
from shortlist.server.services.people.user_profiles import user_profile


def library_keys(ctx: EngineContext, user: User) -> set[str] | None:
    """The keys of the film and TV libraries this person can open, or None when Plex could not say."""
    try:
        if user.user_type == UserType.OWNER.value:
            return {str(section.key) for section in ctx.plex.sections()}
        token = ctx.history_source.server_token_for(user_profile(user))
        if token is None:
            return None
        reader = ctx.plex.as_account(token)
        try:
            return {str(section.key) for section in reader.sections()}
        finally:
            reader.close()
    except Exception as e:
        logger.warning("person {}'s libraries could not be read ({})", user.id, describe_error(e))
        return None


def never_readable(ctx: EngineContext, user: User) -> bool:
    """Whether Plex can never be read as this person: PIN-protected, or not given this server. Asking again changes
    nothing, so it is an answer and not an outage."""
    if user.user_type == UserType.OWNER.value:
        return False
    try:
        return ctx.history_source.unreadable_for_good(user_profile(user))
    except Exception as e:
        logger.warning("whether person {} can ever be read could not be checked ({})", user.id, describe_error(e))
        return False


def visible_items(ctx: EngineContext, user: User, rating_keys: list[int]) -> set[int] | None:
    """Those of these library items this person can see, or None when Plex could not say. The owner may hide a title
    in a library they can open, by its label or age rating."""
    if user.user_type == UserType.OWNER.value or not rating_keys:
        return set(rating_keys)
    try:
        token = ctx.history_source.server_token_for(user_profile(user))
        return None if token is None else ctx.plex.visible_to(token, rating_keys)
    except Exception as e:
        logger.warning("what person {} can see could not be read ({})", user.id, describe_error(e))
        return None
