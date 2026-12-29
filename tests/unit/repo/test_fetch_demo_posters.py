"""scripts/fetch_demo_posters.py never saves a failed download as a poster, and never prints the TMDB key."""

import importlib.util
from pathlib import Path

import httpx
import pytest
import respx

spec = importlib.util.spec_from_file_location(
    "fetch_demo_posters", Path(__file__).parents[3] / "scripts" / "fetch_demo_posters.py"
)
posters = importlib.util.module_from_spec(spec)
spec.loader.exec_module(posters)

KEY = "not-a-real-key"
TITLE = "Made Up Film"


@pytest.fixture(autouse=True)
def one_film(tmp_path: Path, monkeypatch) -> Path:
    monkeypatch.setenv("TMDB_API_KEY", KEY)
    out = tmp_path / "posters"
    monkeypatch.setattr(posters, "OUT", out)
    monkeypatch.setattr(posters, "DEMO_MOVIES", [(TITLE, 2001)])
    monkeypatch.setattr(posters, "DEMO_SHOWS", [])
    monkeypatch.setattr(posters, "DEMO_REQUESTABLE", (9, "Not In The Library", 2002))
    return out


def _search(response: httpx.Response) -> None:
    respx.get(url__startswith="https://api.themoviedb.org/3/search/movie").mock(return_value=response)


def _image(response: httpx.Response) -> None:
    respx.get(f"{posters.TMDB_IMAGE}/p.jpg").mock(return_value=response)


@respx.mock
def test_a_good_download_is_saved_under_the_name_it_is_served_by(one_film: Path):
    _search(httpx.Response(200, json={"results": [{"poster_path": "/p.jpg"}]}))
    _image(httpx.Response(200, content=b"jpeg"))

    assert posters.main() == 0
    assert {path.name: path.read_bytes() for path in one_film.iterdir()} == {"101.jpg": b"jpeg", "tmdb-9.jpg": b"jpeg"}


@pytest.mark.parametrize("status", [404, 429, 503])
@respx.mock
def test_a_failed_download_saves_nothing_and_fails_the_run(one_film: Path, status: int, capsys):
    _search(httpx.Response(200, json={"results": [{"poster_path": "/p.jpg"}]}))
    _image(httpx.Response(status, content=b"<html>error</html>"))

    assert posters.main() == 1
    assert list(one_film.iterdir()) == []
    assert f"{TITLE} (HTTP {status})" in capsys.readouterr().err


@respx.mock
def test_a_failed_search_is_reported_without_the_key(capsys):
    _search(httpx.Response(401))

    assert posters.main() == 1
    printed = capsys.readouterr()
    assert f"{TITLE} (HTTP 401)" in printed.err
    assert KEY not in printed.out + printed.err
