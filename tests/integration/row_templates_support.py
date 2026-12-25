"""The row templates as the web app ships them, and an engine context to run each one."""

from __future__ import annotations

import json
import re
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from shortlist.engine.context import EngineContext
from shortlist.engine.models import EngineConfig, MediaType, RowSpec
from tests.conftest import MemorySnapshotStore, fake_media_item
from tests.unit.delivery_support import _labelling_plex_mock

TEMPLATES_TS = Path(__file__).resolve().parents[2] / "web" / "src" / "lib" / "row-templates.generated.ts"


#: Every template in the gallery. Kept here so a NEW template cannot be added without either
#: extending the proofs below or deliberately deleting its name from this list.
EXPECTED_IDS = {
    "picked-for-you",
    "because-you-watched",
    "seen-it-already",
    "your-requests",
    "from-your-watchlist",
    "fresh-finds",
    "from-the-vault",
    "popular-here",
    "movie-night",
    "more-tv",
    "seasonal",
}


#: The AI templates (`AI_TEMPLATES` in row-templates.ts), kept apart so the ordinary gallery's set above
#: stays exactly as strict. The AI row needs a theme to build, so its delivery proof builds one.
AI_TEMPLATE_IDS = {"describe-a-row"}


def _load_templates() -> dict[str, dict]:
    """`id -> values` straight out of the generated TypeScript source.

    The generated catalog contains JSON-shaped literals. Keep this parser deliberately strict: anything
    it cannot read is a shape change that should FAIL rather than yield an empty dict a test would happily
    pass on.
    """
    source = TEMPLATES_TS.read_text(encoding="utf-8")

    out: dict[str, dict] = {}
    for block in re.finditer(r'"id":\s*"([^"]+)".*?"values":\s*(\{.*?\n    \})', source, re.DOTALL):
        template_id, values_src = block.group(1), block.group(2)
        try:
            out[template_id] = json.loads(values_src)
        except json.JSONDecodeError as e:  # pragma: no cover - only on a shape change
            raise AssertionError(f"could not parse template {template_id!r} from {TEMPLATES_TS}: {e}") from e

    assert set(out) == EXPECTED_IDS | AI_TEMPLATE_IDS, (
        f"parsed {sorted(out)} but expected {sorted(EXPECTED_IDS | AI_TEMPLATE_IDS)} — the gallery changed, so these "
        "proofs must be updated to match rather than left asserting a stale set"
    )
    return out


TEMPLATES = _load_templates()


def _spec(template_id: str, **overrides) -> RowSpec:
    """The template's values as the RowSpec the engine actually runs.

    `build: "shared"` is the API's spelling of the engine's `shared: True`; everything else is
    one-for-one. `context_builder` does the same translation for real rows, so an unmapped key here
    means a field the engine cannot honour — which is exactly what this file is for.
    """
    values = {k: v for k, v in TEMPLATES[template_id].items() if k != "name"}
    build = values.pop("build", "per_person")
    # A season's window is the server's to resolve against its clock: it becomes `season` (and the
    # placement) on the spec, never a field the engine reads.
    values.pop("season_lead_days", None)
    values.pop("season_after_days", None)
    # Whether the row runs at all is the server's switch, not a recipe the engine reads (the AI template
    # ships switched off until the owner has seen its list).
    values.pop("enabled", None)
    # Whether the server polls Overseerr for this row is the scheduler's switch, not an engine setting.
    values.pop("requests_early_refresh", None)

    unsupported = [k for k in values if not hasattr(RowSpec, k) and k not in RowSpec.__annotations__]
    assert not unsupported, f"{template_id}: the engine has no setting for {unsupported}"

    return RowSpec(
        slug=template_id.replace("-", "_"),
        name_template=TEMPLATES[template_id]["name"],
        shared=(build == "shared"),
        **values,
        **overrides,
    )


@pytest.fixture
def engine_ctx(engine_config: EngineConfig, mock_plextv, mock_tmdb, mock_curator) -> EngineContext:
    """A context whose library holds two movies and two shows, so any template can be exercised."""
    plex = MagicMock()
    movie_section, show_section = MagicMock(), MagicMock()
    movie_section.type, movie_section.title, movie_section.key = "movie", "Movies", "1"
    show_section.type, show_section.title, show_section.key = "show", "TV Shows", "2"
    for sec in (movie_section, show_section):
        sec.collections.return_value = []
    plex.sections.return_value = [movie_section, show_section]
    plex.sections_by_type.return_value = {MediaType.MOVIE: movie_section, MediaType.SHOW: show_section}
    plex.build_library_index.return_value = {
        900: 999,
        800: 998,  # the SHOW seed — without this no show is ever searched from
        901: 9901,
        902: 9902,
        903: 9903,
        10: 1010,
        20: 1020,
        30: 1030,
        40: 1040,
    }
    plex.owned_collections.return_value = {}
    plex.find_owned_collections.return_value = []

    _labelling_plex_mock(plex)
    # (items, missing) — see PlexClient.fetch_items: a partial batch drops dead keys silently.
    plex.fetch_items.side_effect = lambda keys: ([fake_media_item(k, f"item{k}") for k in keys], [])

    history = MagicMock()
    mock_tmdb.genre_names.return_value = {}

    def put(account_id, fields):
        for u in mock_plextv.users:
            if u.id == account_id:
                u.filters.update(fields)

    mock_plextv.update_user_filters.side_effect = put

    return EngineContext(
        config=engine_config,
        plex=plex,
        plextv=mock_plextv,
        tmdb=mock_tmdb,
        history_source=history,
        curator=mock_curator,
        snapshots=MemorySnapshotStore(),
    )


def _movies(*ids):
    return [
        ({"id": i, "title": f"Movie {i}", "genre_ids": [], "vote_average": 8.0 - n}, 1.0) for n, i in enumerate(ids)
    ]


def _shows(*ids):
    return [({"id": i, "name": f"Show {i}", "genre_ids": [], "vote_average": 8.0 - n}, 1.0) for n, i in enumerate(ids)]


def _picks_by_row(report) -> dict[str, list]:
    out: dict[str, list] = {}
    for pick in sorted(report.users[0].picks, key=lambda p: p.rank):
        out.setdefault(pick.collection_slug, []).append(pick)
    return out
