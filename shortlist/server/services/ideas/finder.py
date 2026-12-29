"""Ask the owner's AI for ideas for new rows, and keep what it found.

It is sent the counted sentences (`server_facts`), the rows there are with people's names taken out, and the titles it
looks up. Nothing here writes to Plex or saves a row.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import asdict
from datetime import date
from functools import partial

from loguru import logger
from sqlalchemy import select
from sqlalchemy.orm import Session

from shortlist.engine.agent.ideas import (
    IDEAS_TOOL,
    RowIdea,
    ideas_finish,
    ideas_message,
    ideas_prompt,
    ideas_tool,
)
from shortlist.engine.agent.loop import AgentResult, run_agent
from shortlist.engine.agent.tools import Toolbox
from shortlist.engine.curator.base import Curator
from shortlist.server.catalogs.templates import get_template_catalog
from shortlist.server.db.models import DEFAULT_SLUG, AgentRun, Collection, iso_utc
from shortlist.server.services.agents import records
from shortlist.server.services.agents.lists import NOT_INDEXED
from shortlist.server.services.ideas.server_facts import Server, count_facts, read_server
from shortlist.server.services.setup.plex_reachability import log_failure
from shortlist.server.services.similar_titles import watcher_counts
from shortlist.server.services.suggestions.facts import display_name, row_facts
from shortlist.server.services.suggestions.proposal import scrub
from shortlist.server.services.themes.season_catalogue import ai_name_language
from shortlist.server.settings_store import SettingsStore

_MAX_STEPS = 14
_MAX_TOKENS = 200_000
#: How many earlier runs' ideas it is told not to repeat.
_BEFORE = 3
_ROWS_MAX = 60
_PROMPT_SHOWN = 200
_FAILED = "Something went wrong while looking for ideas. The log has the details."
#: Templates that ask an AI for a list, as every idea for everyone does.
_AI_TEMPLATES = {"describe-a-row", "ai-agent"}
_MEDIA = {"movie": "films", "show": "shows"}


def find_ideas(state, run_id: int, curator: Curator) -> None:
    """Look for ideas for the claimed run ``run_id`` and keep them. Never raises."""
    result = AgentResult(error=_FAILED)
    try:
        result = _find(state, run_id, curator)
    except Exception as e:
        log_failure("row ideas: the search stopped", e, "WARNING", with_message=False)
    try:
        with state.sessions() as session:
            records.finish(session, run_id, result)
            session.commit()
        logger.info("row ideas: {} {}, {} tokens", result.status, result.error, result.tokens)
    except Exception as e:
        log_failure("row ideas: could not keep what was found", e, "WARNING", with_message=False)
    finally:
        records.release(run_id)


def _find(state, run_id: int, curator: Curator) -> AgentResult:
    table = state.run_service.library_table
    if table is None or not table.section_keys():
        return AgentResult(error=NOT_INDEXED)
    with state.sessions() as session:
        server = read_server(session, table)
        rows = _rows(session, state.secrets, server)
        before = [idea["name"] for run in _ended_ok(session, _BEFORE) for idea in _ideas(run)]
        language = ai_name_language(session)
    facts = count_facts(server)
    watched_by = watcher_counts(state.sessions, server.fewest)
    finish, ideas = ideas_finish(facts, [*(name for name, _about in rows), *before])
    tools = Toolbox(
        table,
        media=[media for media, held in server.by_media.items() if held],
        trending=False,
        similar_titles=state.run_service.similar_titles(),
        # With nothing known yet, no title is called unwatched.
        watched_by=watched_by if server.opened else None,
        finish=ideas_tool(),
    )
    result = run_agent(
        curator,
        tools,
        system=ideas_prompt(
            today=date.today(),
            # An AI row hears the counts of two or more only.
            counts_shown=len(server.people) > 1 and bool(watched_by),
            name_language=language,
        ),
        message=ideas_message(facts, [f"{name} ({about})" for name, about in rows], list(_ready_made()), before),
        max_steps=_MAX_STEPS,
        max_tokens=_MAX_TOKENS,
        on_step=partial(records.progress, state.sessions, run_id),
        finish=finish,
    )
    if result.status == "ok":
        result.steps.append({"tool": IDEAS_TOOL, "asked": "", "found": len(ideas), "ideas": [_kept(i) for i in ideas]})
    return result


def _rows(session: Session, secrets, server: Server) -> list[tuple[str, str]]:
    """Each row's name and what it is, without anybody's name."""
    default = str(SettingsStore(session, secrets).get("row.name_template") or "")
    use = {facts.collection_id: facts for facts in row_facts(session, secrets, server.now)}
    found = []
    for row in session.scalars(select(Collection).order_by(Collection.sort_order, Collection.id).limit(_ROWS_MAX)):
        template = default if row.slug == DEFAULT_SLUG else row.name_template or row.name
        about = [
            "one list for everyone" if row.build == "shared" else "each person their own",
            _MEDIA.get(row.media, "films and shows"),
        ]
        if not row.enabled:
            about.append("switched off")
        elif (facts := use.get(row.id)) is not None and facts.people:
            # A shared row is also seen by people who get none of their own.
            fewest = 2 if row.build == "shared" else server.fewest
            about.append(f"{_players(facts.played, fewest)} of {facts.people} people played from it this month")
        if row.theme_mode == "agent" and row.agent_prompt:
            about.append(f"an AI fills it from this request: {scrub(session, row.agent_prompt)[:_PROMPT_SHOWN]}")
        found.append((scrub(session, display_name(session, row, template)), ", ".join(about)))
    return found


def _players(played: int, fewest: int) -> str:
    return str(played) if played >= fewest else "few or none"


def _ready_made() -> Iterator[str]:
    for template in get_template_catalog():
        if template.id not in _AI_TEMPLATES:
            yield f"{template.title}: {template.summary}"


def _kept(idea: RowIdea) -> dict:
    """An idea as its run keeps it, and as the API shows it."""
    titles = [
        {"tmdb_id": t.tmdb_id, "media": t.media.value, "title": t.title, "year": t.year, "rating_key": t.rating_key}
        for t in idea.titles
    ]
    return asdict(idea) | {"facts": list(idea.facts), "show_days": list(idea.show_days), "titles": titles}


def _ended_ok(session: Session, limit: int) -> list[AgentRun]:
    query = select(AgentRun).where(AgentRun.cause == records.IDEAS, AgentRun.status == "ok")
    return list(session.scalars(query.order_by(AgentRun.id.desc()).limit(limit)))


def _ideas(run: AgentRun) -> list[dict]:
    return next((step["ideas"] for step in reversed(run.steps or []) if step.get("tool") == IDEAS_TOOL), [])


def newest(session: Session) -> dict:
    """The newest search, and the ideas of the newest one that found some."""
    run = session.scalars(
        select(AgentRun).where(AgentRun.cause == records.IDEAS).order_by(AgentRun.id.desc()).limit(1)
    ).first()
    found = next(iter(_ended_ok(session, 1)), None)
    return {
        "run": None if run is None else records.progress_view(run),
        "ideas": [] if found is None else _ideas(found),
        "found_at": None if found is None else iso_utc(found.finished_at or found.started_at),
    }
