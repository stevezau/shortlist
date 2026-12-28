"""The mocked Plex server and `EngineContext` that pipeline runs are tested against."""

from __future__ import annotations

from unittest.mock import MagicMock

from shortlist.engine.context import EngineContext
from shortlist.engine.models import EngineConfig, MediaType
from tests.conftest import MemorySnapshotStore, fake_media_item


def engine_context(
    config: EngineConfig,
    plextv,
    tmdb,
    curator,
    *,
    sections: list[MagicMock],
    library_index: dict[int, int],
) -> EngineContext:
    """A context over a server holding ``sections`` (one per media type) and no collections yet.

    plex.tv share-filter writes land on ``plextv.users``. The history source and the label writes are the
    caller's to fake.
    """
    plex = MagicMock()
    for section in sections:
        section.collections.return_value = []
    plex.sections.return_value = sections
    plex.read_collections.side_effect = lambda section: section.collections()
    plex.sections_by_type.return_value = {MediaType(section.type): section for section in sections}
    plex.build_library_index.return_value = library_index
    plex.owned_collections.return_value = {}
    plex.find_owned_collections.return_value = []  # delivery finds by title; promotion enumerates rows
    # (items, missing) — the real client reports what Plex no longer has, because a partial batch
    # omits dead keys silently and delivery must not claim it delivered them.
    plex.fetch_items.side_effect = lambda keys: ([fake_media_item(k, f"item{k}") for k in keys], [])

    def put(account_id, fields):
        for u in plextv.users:
            if u.id == account_id:
                u.filters.update(fields)

    plextv.update_user_filters.side_effect = put

    return EngineContext(
        config=config,
        plex=plex,
        plextv=plextv,
        tmdb=tmdb,
        history_source=MagicMock(),
        curator=curator,
        snapshots=MemorySnapshotStore(),
    )
