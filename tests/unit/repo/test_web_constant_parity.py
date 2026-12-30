"""Numbers and option lists the server and the SPA both hold — pinned so neither can move alone.

Some engine constants and server defaults have to exist in TypeScript too: the SPA draws the curve it
advertises, validates input before the API sees it, and seeds controls before settings load. A copy
that silently disagrees is quiet — the UI keeps describing behaviour the server stopped having.

This reads the real TypeScript files and compares them against the real Python, so either side moving
alone fails here. Parsing the files (rather than duplicating their values a third time) is the point —
a third copy is another thing to drift.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

import pytest

from shortlist.engine.clients.mdblist import KNOWN_SOURCES as RATING_SOURCES
from shortlist.engine.clients.search import EXA_SEARCH_TYPES
from shortlist.engine.curator import supports_native_web_search
from shortlist.engine.models import (
    LANGUAGE_MODES,
    MAX_LIST_ROW_SIZE,
    MAX_MAX_SEEDS,
    MAX_MIN_HISTORY,
    MAX_PAST_COUNT,
    MAX_RECENT_COUNT,
    MAX_REFRESH_DAYS,
    MAX_REQUEST_YEAR,
    MAX_REQUESTS_PER_RUN,
    MAX_ROW_SIZE,
    MAX_RUNTIME_MINUTES,
    MAX_SEASON_COUNT,
    MAX_TITLE_YEAR,
    MIN_GLOBAL_MAX_SEEDS,
    MIN_MIN_HISTORY,
    MIN_RECENT_COUNT,
    MIN_ROW_MAX_SEEDS,
    MIN_ROW_SIZE,
    MIN_SEASON_COUNT,
    MIN_TITLE_YEAR,
    OTHER_LANGUAGE_BAR_GAP,
    SONARR_MONITOR_MODES,
)
from shortlist.engine.picking.candidates import KNOWN_SOURCES as CANDIDATE_SOURCES
from shortlist.engine.picking.ranking import OLDER_BOOST_MAX, OLDER_BOOST_YEARS, RECENCY_HALF_LIFE_YEARS
from shortlist.logging_config import LOG_LEVELS
from shortlist.server.notifications import PERMANENT_DISMISSALS
from shortlist.server.services.email.message import STYLES as EMAIL_STYLES
from shortlist.server.services.settings.validation import _at_most_weekly
from shortlist.server.settings_store import DEFAULTS

WEB_SRC = Path(__file__).resolve().parents[3] / "web" / "src"


def _typescript(file: str) -> str:
    path = WEB_SRC / file
    assert path.is_file(), f"expected the SPA source at {path}"
    return path.read_text(encoding="utf-8")


def _number(file: str, name: str) -> float:
    """The value of `const <name> = <number>;` in an SPA source."""
    match = re.search(rf"^(?:export )?const {re.escape(name)} = (-?[\d.]+);", _typescript(file), re.MULTILINE)
    assert match, f"{name} is not a numeric constant in {file} — did it get renamed?"
    return float(match.group(1))


def _strings(file: str, name: str, key: str | None = None) -> list[str]:
    """The strings in `const <name> = [...]`: every one of them, or only each entry's `<key>:` value."""
    match = re.search(
        rf"^(?:export )?const {re.escape(name)}\b[^=]*= \[(.*?)\](?: as const)?;",
        _typescript(file),
        re.MULTILINE | re.DOTALL,
    )
    assert match, f"{name} is not a constant list in {file} — did it get renamed?"
    pattern = rf'\b{key}: "([^"]+)"' if key else r'"([^"]+)"'
    return re.findall(pattern, match.group(1))


@pytest.mark.parametrize(
    ("file", "ts_name", "python_value", "owner"),
    [
        ("lib/constants.ts", "ROW_SIZE_MIN", MIN_ROW_SIZE, "engine.models.MIN_ROW_SIZE"),
        ("lib/constants.ts", "ROW_SIZE_MAX", MAX_ROW_SIZE, "engine.models.MAX_ROW_SIZE"),
        ("lib/constants.ts", "LIST_ROW_SIZE_MAX", MAX_LIST_ROW_SIZE, "engine.models.MAX_LIST_ROW_SIZE"),
        ("lib/constants.ts", "MIN_RECENT_COUNT", MIN_RECENT_COUNT, "engine.models.MIN_RECENT_COUNT"),
        ("lib/constants.ts", "MAX_RECENT_COUNT", MAX_RECENT_COUNT, "engine.models.MAX_RECENT_COUNT"),
        ("lib/constants.ts", "MAX_PAST_COUNT", MAX_PAST_COUNT, "engine.models.MAX_PAST_COUNT"),
        ("lib/constants.ts", "MIN_ROW_MAX_SEEDS", MIN_ROW_MAX_SEEDS, "engine.models.MIN_ROW_MAX_SEEDS"),
        ("lib/constants.ts", "MIN_GLOBAL_MAX_SEEDS", MIN_GLOBAL_MAX_SEEDS, "engine.models.MIN_GLOBAL_MAX_SEEDS"),
        ("lib/constants.ts", "MAX_MAX_SEEDS", MAX_MAX_SEEDS, "engine.models.MAX_MAX_SEEDS"),
        ("lib/constants.ts", "MIN_MIN_HISTORY", MIN_MIN_HISTORY, "engine.models.MIN_MIN_HISTORY"),
        ("lib/constants.ts", "MAX_MIN_HISTORY", MAX_MIN_HISTORY, "engine.models.MAX_MIN_HISTORY"),
        ("lib/constants.ts", "MAX_RUNTIME_MINUTES", MAX_RUNTIME_MINUTES, "engine.models.MAX_RUNTIME_MINUTES"),
        ("lib/constants.ts", "MIN_TITLE_YEAR", MIN_TITLE_YEAR, "engine.models.MIN_TITLE_YEAR"),
        ("lib/constants.ts", "MAX_TITLE_YEAR", MAX_TITLE_YEAR, "engine.models.MAX_TITLE_YEAR"),
        ("lib/constants.ts", "MAX_REQUESTS_PER_RUN", MAX_REQUESTS_PER_RUN, "engine.models.MAX_REQUESTS_PER_RUN"),
        ("lib/requests/sonarr-monitor.ts", "MIN_SEASON_COUNT", MIN_SEASON_COUNT, "engine.models.MIN_SEASON_COUNT"),
        ("lib/requests/sonarr-monitor.ts", "MAX_SEASON_COUNT", MAX_SEASON_COUNT, "engine.models.MAX_SEASON_COUNT"),
        (
            "lib/constants.ts",
            "RECENCY_HALF_LIFE_YEARS",
            RECENCY_HALF_LIFE_YEARS,
            "engine.ranking.RECENCY_HALF_LIFE_YEARS",
        ),
        ("lib/constants.ts", "OLDER_BOOST_MAX", OLDER_BOOST_MAX, "engine.ranking.OLDER_BOOST_MAX"),
        ("lib/constants.ts", "OLDER_BOOST_YEARS", OLDER_BOOST_YEARS, "engine.ranking.OLDER_BOOST_YEARS"),
        ("lib/constants.ts", "MAX_REFRESH_DAYS", MAX_REFRESH_DAYS, "engine.models.MAX_REFRESH_DAYS"),
        (
            "lib/constants.ts",
            "REFRESH_DAYS_DEFAULT",
            DEFAULTS["recommendations.refresh_days"],
            'settings_store.DEFAULTS["recommendations.refresh_days"]',
        ),
        (
            "lib/constants.ts",
            "IDLE_HOLD_DAYS_DEFAULT",
            DEFAULTS["recommendations.idle_hold_days"],
            'settings_store.DEFAULTS["recommendations.idle_hold_days"]',
        ),
        ("lib/constants.ts", "ROW_SIZE_DEFAULT", DEFAULTS["row.size"], 'settings_store.DEFAULTS["row.size"]'),
        # The SPA works in whole percent; these two are stored as fractions.
        (
            "lib/constants.ts",
            "WATCHED_PCT_DEFAULT",
            DEFAULTS["recommendations.watched_pct"] * 100,
            'settings_store.DEFAULTS["recommendations.watched_pct"]',
        ),
        (
            "lib/constants.ts",
            "RECENCY_DEFAULT",
            DEFAULTS["recommendations.recency"] * 100,
            'settings_store.DEFAULTS["recommendations.recency"]',
        ),
        (
            "lib/constants.ts",
            "RECENT_COUNT_DEFAULT",
            DEFAULTS["recommendations.recent_count"],
            'settings_store.DEFAULTS["recommendations.recent_count"]',
        ),
        (
            "lib/constants.ts",
            "MAX_SEEDS_DEFAULT",
            DEFAULTS["recommendations.max_seeds"],
            'settings_store.DEFAULTS["recommendations.max_seeds"]',
        ),
        ("lib/requests/request-language.ts", "OTHER_LANGUAGE_BAR_GAP", OTHER_LANGUAGE_BAR_GAP, "engine.models"),
        ("components/settings/requests/shared.tsx", "MAX_YEAR", MAX_REQUEST_YEAR, "engine.models.MAX_REQUEST_YEAR"),
        (
            "components/rows/fields/row-request-settings.tsx",
            "MAX_YEAR",
            MAX_REQUEST_YEAR,
            "engine.models.MAX_REQUEST_YEAR",
        ),
    ],
)
def test_the_spa_mirrors_the_engine(file: str, ts_name: str, python_value: float, owner: str) -> None:
    """Each SPA constant equals the server value it mirrors. Python is the authority; if this
    fails, change the TypeScript to match it — not the other way round."""
    assert _number(file, ts_name) == pytest.approx(float(python_value)), f"{file} {ts_name} disagrees with {owner}"


@pytest.mark.parametrize(
    ("file", "ts_name", "key", "python_values"),
    [
        ("lib/requests/sonarr-monitor.ts", "SONARR_MONITOR_MODES", None, SONARR_MONITOR_MODES),
        ("lib/requests/request-language.ts", "LANGUAGE_MODES", None, LANGUAGE_MODES),
        ("lib/requests/rating-sources.ts", "RATING_SOURCES", None, RATING_SOURCES),
        ("lib/rows/sources.ts", "SOURCES", "id", CANDIDATE_SOURCES),
        ("components/settings/connections-section.tsx", "EXA_SEARCH_TYPES", "value", EXA_SEARCH_TYPES),
        ("components/settings/advanced-section.tsx", "LEVELS", None, LOG_LEVELS),
    ],
)
def test_the_spa_offers_exactly_the_engines_options(
    file: str, ts_name: str, key: str | None, python_values: Iterable[str]
) -> None:
    """A value only the SPA has is one the server refuses or ignores; one only the server has cannot be chosen."""
    assert sorted(_strings(file, ts_name, key)) == sorted(python_values)


def test_the_web_app_lists_the_providers_the_engine_can_search_with() -> None:
    providers = ("anthropic", "openai", "openai_compatible", "google", "none")
    native = {provider for provider in providers if supports_native_web_search(provider)}

    assert set(_strings("lib/rows/sources.ts", "NATIVE_WEB_SEARCH_PROVIDERS")) == native


def test_the_star_link_answers_an_ask_the_bell_really_makes() -> None:
    """With an id the server doesn't know, the sidebar's star would be saved as an answer to nothing."""
    found = re.search(r'STAR_ASK_ID = "([^"]+)"', _typescript("lib/support.ts"))
    assert found and found.group(1) in PERMANENT_DISMISSALS


def test_the_email_design_shows_the_standard_button_colours():
    source = _typescript("components/settings/email-design.tsx")
    button = re.search(r'STANDARD_BUTTON = "(#\w{6})"', source)
    request = re.search(r'STANDARD_REQUEST = \{ light: "(#\w{6})", dark: "(#\w{6})" \}', source)

    assert button and request, "the standard colours moved: look for them in email-design.tsx"
    assert {style.button for style in EMAIL_STYLES.values()} == {button[1]}
    assert (EMAIL_STYLES["light"].quiet, EMAIL_STYLES["dark"].quiet) == request.groups()


@pytest.mark.parametrize("weekly", [True, False])
def test_the_page_and_the_server_agree_on_what_is_at_most_weekly(weekly):
    """The schedules `isAtMostWeekly` is tested with, which its own test says are allowed or refused."""
    tests = re.search(
        r'describe\("isAtMostWeekly".*?^\}\);', _typescript("test/lib/cron.test.ts"), re.DOTALL | re.MULTILINE
    )
    assert tests, "the isAtMostWeekly tests moved: look for them in cron.test.ts"
    lists = re.findall(r"it\.each\(\[(.*?)\]\)", tests[0], re.DOTALL)
    assert len(lists) == 2
    crons = re.findall(r'"([^"]+)"', lists[0 if weekly else 1])

    assert crons and {cron: _at_most_weekly(cron) for cron in crons} == dict.fromkeys(crons, weekly)
