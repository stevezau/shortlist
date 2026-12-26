"""What delivery's log lines say: the name a person reads and the number of titles the row holds."""

from __future__ import annotations

from unittest.mock import MagicMock

from shortlist.engine.models import EngineConfig, RowSpec
from shortlist.engine.plex.delivery import row_marker
from shortlist.engine.plex.marker import log_title
from tests.conftest import make_profile
from tests.log_support import captured_messages
from tests.unit.engine.plex.delivery_support import deliver_rows, picks, plex_mock


def _plex(movies: MagicMock, *, gone: tuple[int, ...] = ()) -> MagicMock:
    """A library where every pick asked for is still there except the ``gone`` ratingKeys."""
    plex = plex_mock(movies)
    plex.fetch_items.side_effect = lambda keys: (
        [MagicMock(ratingKey=k) for k in keys if k not in gone],
        [k for k in keys if k in gone],
    )
    plex.create_collection.return_value = MagicMock(ratingKey=7001, labels=[])
    return plex


def _lines(run) -> list[str]:
    with captured_messages("DEBUG") as lines:
        run()
    return lines


def _gems() -> RowSpec:
    return RowSpec(slug="gems", name_template="Gems", size=5)


def _existing(title: str, *keys: int) -> MagicMock:
    row = MagicMock(ratingKey=555, smart=False, labels=[])
    row.title = title
    row.items.return_value = [MagicMock(ratingKey=k, title=f"Movie {k}") for k in keys]
    return row


class TestACreatedRow:
    def test_the_delivered_line_counts_only_the_picks_plex_still_holds(self, engine_config: EngineConfig, movies):
        plex = _plex(movies, gone=(1002,))

        lines = _lines(lambda: deliver_rows(plex, make_profile(), picks(3), engine_config, _gems()))

        assert any("delivered 'Gems' to 'Movies' (2 items" in line for line in lines), lines

    def test_the_vanished_picks_warning_names_the_row_without_its_marker(self, engine_config: EngineConfig, movies):
        plex = _plex(movies, gone=(1002,))

        lines = _lines(lambda: deliver_rows(plex, make_profile(), picks(3), engine_config, _gems()))

        assert any("vanished from Plex before 'Gems' was created" in line for line in lines), lines


class TestAnUpdatedRow:
    def test_the_delivered_line_counts_only_the_picks_plex_still_holds(self, engine_config: EngineConfig, movies):
        profile = make_profile()
        plex = _plex(movies, gone=(1003,))
        plex.find_owned_collections.return_value = [_existing("Gems" + row_marker(profile.plex_account_id), 1001)]

        lines = _lines(lambda: deliver_rows(plex, profile, picks(3), engine_config, _gems()))

        assert any("delivered 'Gems' to 'Movies' (2 items" in line for line in lines), lines

    def test_the_ledger_match_line_names_the_row_without_its_marker(self, engine_config: EngineConfig, movies):
        profile = make_profile()
        plex = _plex(movies)
        title = "Gems" + row_marker(profile.plex_account_id)
        plex.find_owned_collections.return_value = [_existing("Old" + row_marker(profile.plex_account_id), 1001)]

        lines = _lines(lambda: deliver_rows(plex, profile, picks(), engine_config, _gems(), delivered_keys={"1": 555}))

        matched = [line for line in lines if "by ledger ratingKey" in line]
        assert matched and f"matched '{log_title(title)}'" in matched[0], lines
