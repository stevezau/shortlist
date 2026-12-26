"""Fake curator, TMDB and Plex, and the runner for the AI theme author."""

from __future__ import annotations

import json

from shortlist.engine.models import MediaType
from shortlist.server.services.themes.theme_author import author_theme

BRIEF = "mind-bending films with a twist ending"


CATALOGUE = {
    "Memento": (1, 2000, 113),
    "Se7en": (2, 1995, 127),
    "The Prestige": (3, 2006, 130),
    "Short Cut": (4, 2010, 80),
}


class _Curator:
    name = "anthropic"
    can_complete = True
    last_tokens = 0
    #: What each call costs.
    cost = 321

    def __init__(self, answer: str):
        self.answer = answer
        self.calls: list[tuple[str, str]] = []

    def complete(self, system: str, user: str, *, max_tokens: int | None = None) -> str:
        self.calls.append((system, user))
        self.max_tokens = max_tokens
        self.last_tokens = self.cost
        return self.answer


class _Tmdb:
    def __init__(self):
        self.by_id = {i: (t, y, r) for t, (i, y, r) in CATALOGUE.items()}

    def search(self, title, media, *, year=None):
        found = CATALOGUE.get(title)
        return {"id": found[0], "title": title} if found else None

    def search_all(self, title, media):
        hit = self.search(title, media)
        return [hit] if hit else []

    def match_keywords(self, query, limit=10):
        return [{"id": 900, "name": "other"}, {"id": 901, "name": "twist ending"}] if query == "twist ending" else []

    def discover_all(self, media, params):
        return []

    def list_item(self, tmdb_id, media):
        title, year, _ = self.by_id[tmdb_id]
        return {"id": tmdb_id, "title": title, "release_date": f"{year}-01-01", "vote_average": 8.0, "vote_count": 999}

    def details(self, tmdb_id, media):
        return {"runtime": self.by_id[tmdb_id][2]}


class _Plex:
    def collection_members(self, section_key, title):
        return []


def _answer(**overrides) -> str:
    body = {
        "name": "Twist Endings",
        "emoji": "🌀",
        "rules": {"max_runtime": None},
        "tags": ["twist ending", "nothing matches this"],
        "genres": ["Thriller", "Not A Genre"],
        "titles": [
            {"media": "movie", "title": "Memento", "year": 2000, "reason": "Told backwards."},
            {"media": "movie", "title": "Se7en", "year": 1995, "reason": "That box."},
        ],
    }
    return json.dumps({**body, **overrides})


def _author(answer: str, **kwargs):
    curator = kwargs.pop("curator", None) or _Curator(answer)
    index = {MediaType.MOVIE: {1: 11, 2: 12, 4: 14}, MediaType.SHOW: {}}
    draft = author_theme(
        brief=kwargs.pop("brief", BRIEF),
        media=MediaType.MOVIE,
        curator=curator,
        tmdb=_Tmdb(),
        plex=_Plex(),
        library_index=index,
        **kwargs,
    )
    return draft, curator


def _run(answer: str, tmdb=None, **kwargs):
    curator = kwargs.pop("curator", None) or _Curator(answer)
    draft = author_theme(
        brief=kwargs.pop("brief", BRIEF),
        media=kwargs.pop("media", MediaType.MOVIE),
        curator=curator,
        tmdb=tmdb or _Tmdb(),
        plex=_Plex(),
        library_index={MediaType.MOVIE: {}, MediaType.SHOW: {}},
        **kwargs,
    )
    return draft, curator
