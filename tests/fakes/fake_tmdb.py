"""Stub TMDB over the fake Plex server's titles, served on loopback by the tests that run the engine."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from tests.fakes.fake_plex import DEMO_REQUESTABLE, FakePlexState


@dataclass(frozen=True)
class FakeTmdbTag:
    """A TMDB tag (keyword) the fake knows: its name, and the titles a discover by it lists.

    `*_in_library` are TMDB ids the fake PMS holds; `*_elsewhere` counts titles TMDB tags that no library
    here has, as most of a real tag's list is. They are what a season's count has to leave out.
    """

    name: str
    movies_in_library: tuple[int, ...] = ()
    shows_in_library: tuple[int, ...] = ()
    movies_elsewhere: int = 0
    shows_elsewhere: int = 0


#: Thanksgiving is the one tag of both Thanksgiving presets (#137). Its 31 films are two discover pages, and
#: the six the library holds (1994 on) sort after the 25 it doesn't (1951-1975) in the release order a season
#: reads, so they are all on page 2: a count that stopped at page 1 would find none of them.
THANKSGIVING_TAG = 4543
#: Made up: a second tag for the tag search to find beside it.
THANKSGIVING_DINNER_TAG = 990001
FAKE_TMDB_TAGS: dict[int, FakeTmdbTag] = {
    THANKSGIVING_TAG: FakeTmdbTag(
        "thanksgiving",
        movies_in_library=(9011, 9012, 9013, 9014, 9015, 9016),
        shows_in_library=(7003,),
        movies_elsewhere=25,
        shows_elsewhere=2,
    ),
    THANKSGIVING_DINNER_TAG: FakeTmdbTag("thanksgiving dinner", movies_elsewhere=3),
}
#: TMDB pages a list 20 at a time (tmdb_discover_paged.json: 676 results over 34 pages).
TMDB_PAGE_SIZE = 20


def make_fake_tmdb(
    state: FakePlexState,
    *,
    similar: dict[tuple[str, int], list[int]] | None = None,
    discover: dict[str, list[int]] | None = None,
) -> FastAPI:
    """A TMDB over the fake library, read from `state` on every request.

    By default, suggestions are the next 10 catalog titles after the seed: deterministic and always
    in the library. Movie seeds suggest movies and TV seeds suggest shows, exactly as TMDB does. A
    movies-only fake would never produce a show pick, so it could never catch a show being delivered
    into a movie collection.

    `app.state.tv_status` sets how TV suggestions fail: "ok", "empty" (a polite answer with no
    results) or an HTTP status such as 429, which raises out of `TmdbClient`. The two take different
    code paths.

    Args:
        state: The fake Plex server whose titles are TMDB's catalog.
        similar: Scripted suggestions, {(kind, tmdb id): ids}; a title not listed suggests nothing. Ids
            the library does not hold are served too, as TMDB serves titles nobody owns.
        discover: Scripted discover lists, {kind: ids}, in place of the tag lists. Title details then
            carry a genre, without which the engine never asks discover.
    """
    app = FastAPI()
    app.state.tv_status = "ok"

    def _catalog(kind: str) -> dict:
        return {item.tmdb_id: item for item in (state.movies if kind == "movie" else state.shows).values()}

    def _title(kind: str, tmdb_id: int) -> tuple[str, int, float]:
        """(title, year, rating), made up for an id the library does not hold."""
        if (item := _catalog(kind).get(tmdb_id)) is not None:
            return item.title, item.year, item.audience_rating
        return f"{kind}-{tmdb_id}", 2015, 7.5

    def _listed(kind: str, tmdb_id: int, title: str, year: int) -> dict:
        """One title as a TMDB list serves it (tmdb_discover_paged.json), less fields nothing reads."""
        named = (
            ("title", "original_title", "release_date")
            if kind == "movie"
            else ("name", "original_name", "first_air_date")
        )
        return {
            "adult": False,
            "id": tmdb_id,
            named[0]: title,
            named[1]: title,
            named[2]: f"{year}-11-01",
            "genre_ids": [1],
            "original_language": "en",
            "poster_path": f"/poster-{tmdb_id}.jpg",
            "vote_average": 6.5,
            "vote_count": 100 + tmdb_id % 900,
        }

    def _tagged(kind: str, tag_id: int) -> list[dict]:
        tag = FAKE_TMDB_TAGS.get(tag_id)
        if tag is None:
            return []
        held = tag.movies_in_library if kind == "movie" else tag.shows_in_library
        elsewhere = tag.movies_elsewhere if kind == "movie" else tag.shows_elsewhere
        titles = [_listed(kind, tmdb_id, *_title(kind, tmdb_id)[:2]) for tmdb_id in held]
        titles += [
            _listed(kind, tag_id * 1000 + n, f"{tag.name.title()} {kind} {n}", 1950 + n)
            for n in range(1, elsewhere + 1)
        ]
        return titles

    def _suggest(kind: str, tmdb_id: int, endpoint: str) -> dict:
        if similar is None:
            catalog = sorted(_catalog(kind))
            base = catalog.index(tmdb_id) if tmdb_id in catalog else 0
            ids = [catalog[(base + offset) % len(catalog)] for offset in range(1, 11)]
        elif endpoint in ("recommendations", "similar"):
            ids = similar.get((kind, tmdb_id), [])
        else:
            return {}
        key, dated = ("title", "release_date") if kind == "movie" else ("name", "first_air_date")
        results = []
        for suggested in ids:
            title, year, rating = _title(kind, suggested)
            results.append(
                {
                    "id": suggested,
                    key: title,
                    "vote_average": rating,
                    "genre_ids": [1],
                    # Real TMDB list responses carry the poster path; the request inbox reads it from
                    # here rather than paying a detail call per title.
                    "poster_path": f"/poster-{suggested}.jpg",
                    dated: f"{year}-06-01",
                }
            )
        return {"results": results}

    @app.get("/configuration")
    def configuration() -> dict:
        return {"images": {"base_url": "http://127.0.0.1/img"}}

    @app.get("/genre/movie/list")
    @app.get("/genre/tv/list")
    def genres() -> dict:
        return {"genres": [{"id": 1, "name": "Drama"}]}

    @app.get("/search/movie")
    @app.get("/search/tv")
    def search_title(request: Request, query: str = "") -> dict:
        """A title search over the fake library, by a piece of its name (`TmdbClient.search`)."""
        kind = "movie" if request.url.path.endswith("/movie") else "tv"
        needle = query.strip().casefold()
        found = [
            _listed(kind, item.tmdb_id, item.title, item.year)
            for item in _catalog(kind).values()
            if needle and needle in item.title.casefold()
        ]
        return {"page": 1, "results": found, "total_pages": 1, "total_results": len(found)}

    @app.get("/search/keyword")
    def search_keyword(query: str = "") -> dict:
        found = [
            {"id": tag_id, "name": tag.name}
            for tag_id, tag in FAKE_TMDB_TAGS.items()
            if query.strip().casefold() in tag.name.casefold()
        ]
        return {"page": 1, "results": found, "total_pages": 1, "total_results": len(found)}

    @app.get("/discover/movie")
    @app.get("/discover/tv")
    def discover_list(request: Request) -> dict:
        """A tag list, paged as TMDB pages one and in the release order a season asks for.

        `|` between tag ids is OR (tmdb_discover_paged.json). Only tags are listed: a genre query is
        answered empty, which keeps every other e2e's taste-discover source as it was.
        """
        kind = request.url.path.rsplit("/", 1)[-1]
        if discover is not None:
            return {"results": [_listed(kind, i, *_title(kind, i)[:2]) for i in discover[kind]]}
        params = request.query_params
        page = int(params.get("page") or 1)
        if page > 500:
            raise HTTPException(status_code=400, detail="page must be less than or equal to 500")
        titles: dict[int, dict] = {}
        for raw in (params.get("with_keywords") or "").split("|"):
            if raw.strip().isdigit():
                for title in _tagged(kind, int(raw)):
                    titles.setdefault(title["id"], title)
        dated = "release_date" if kind == "movie" else "first_air_date"
        listing = sorted(titles.values(), key=lambda title: (title[dated], title["id"]))
        start = (page - 1) * TMDB_PAGE_SIZE
        return {
            "page": page,
            "results": listing[start : start + TMDB_PAGE_SIZE],
            "total_pages": max(1, -(-len(listing) // TMDB_PAGE_SIZE)),
            "total_results": len(listing),
        }

    # Declared before the two-segment catch-all below, which would answer it with a suggestion list.
    @app.get("/movie/{tmdb_id}/keywords")
    def movie_keywords(tmdb_id: int) -> dict:
        """A film's tags, shaped as TMDB serves `/movie/{id}/keywords`: `keywords`, not `results`."""
        tags = [
            {"id": tag_id, "name": tag.name}
            for tag_id, tag in FAKE_TMDB_TAGS.items()
            if tmdb_id in tag.movies_in_library
        ]
        return {"id": tmdb_id, "keywords": tags}

    @app.get("/movie/{tmdb_id}/{endpoint}")
    def movie_suggestions(tmdb_id: int, endpoint: str) -> dict:
        return _suggest("movie", tmdb_id, endpoint)

    @app.get("/tv/{tmdb_id}/{endpoint}")
    def tv_suggestions(tmdb_id: int, endpoint: str) -> Response:
        status = app.state.tv_status
        if status == "ok":
            return JSONResponse(_suggest("tv", tmdb_id, endpoint))
        if status == "empty":
            return JSONResponse({"results": []})
        return JSONResponse({"status_message": "the api is unhappy"}, status_code=int(status))

    # The title detail endpoints — how a poster is recovered for a title a NON-TMDB source surfaced
    # (Trakt, the web search), which never carries one. Declared after the two-segment routes above so
    # those keep matching `/movie/123/similar`.
    #
    # A title the fake library holds also carries its name, date and votes, as a real detail payload does:
    # a season's hand pick is read from here (`TmdbClient.list_item`) and shows by that name in its sample.
    # No `genres` without `discover`, so the genre-led sources stay out of every other test.
    @app.get("/movie/{tmdb_id}")
    @app.get("/tv/{tmdb_id}")
    def title_detail(tmdb_id: int, request: Request) -> dict:
        kind = request.url.path.split("/")[1]
        detail = {"id": tmdb_id, "poster_path": f"/poster-{tmdb_id}.jpg"}
        if (item := _catalog(kind).get(tmdb_id)) is not None:
            detail = {**_listed(kind, tmdb_id, item.title, item.year), **detail}
            del detail["genre_ids"]  # a detail payload carries `genres`, never `genre_ids`
        elif (kind, tmdb_id) == ("movie", DEMO_REQUESTABLE[0]):  # the one title TMDB has and the library doesn't
            detail |= {"title": DEMO_REQUESTABLE[1], "release_date": f"{DEMO_REQUESTABLE[2]}-08-23"}
        if discover is not None:
            detail["genres"] = [{"id": 1, "name": "Drama"}]
        return detail

    return app
