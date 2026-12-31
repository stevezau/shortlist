"""The IMDb and Rotten Tomatoes scores of titles no library holds, from MDBList."""

from __future__ import annotations

from loguru import logger

from shortlist.engine.clients.http_retry import describe_error
from shortlist.engine.clients.mdblist import MdbListClient
from shortlist.engine.models import MediaType
from shortlist.server.services.email.message import NO_SCORES, Scores

#: The most titles one pass asks MDBList about. Its free key answers about 1,000 a day, and the nightly run uses it too.
MOST_LOOKUPS = 100


class ListedScores:
    """MDBList's scores for one pass. A title it says nothing about goes without them, and the email still goes.

    ``client`` None is no MDBList key, or an owner who left the scores out. ``cached_only`` asks it nothing new.
    """

    def __init__(self, client: MdbListClient | None, *, cached_only: bool = False) -> None:
        self._client = client
        self._most = 0 if cached_only else MOST_LOOKUPS

    def of(self, tmdb_id: int, media: MediaType) -> Scores:
        client = self._client
        if client is None:
            return NO_SCORES
        client.cached_only = client.live_lookups >= self._most
        try:
            # Both come from the one answer, which the client keeps.
            imdb, tomatoes = (client.rating(tmdb_id, media, source) for source in ("imdb", "tomatoes"))
        except Exception as e:  # no score is worth an email
            logger.warning("email: MDBList is not asked again for this email run ({})", describe_error(e))
            # One lookup that fails can take most of a minute, so the rest use only what is on file.
            self._most = 0
            return NO_SCORES
        return Scores(imdb[0] if imdb else None, tomatoes[0] if tomatoes else None)
