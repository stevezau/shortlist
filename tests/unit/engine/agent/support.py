"""A scripted model and a small library table for the agent tests. No network."""

from __future__ import annotations

import copy
from pathlib import Path

from shortlist.engine.curator.base import AgentTurn, ToolCall
from shortlist.engine.library.table import LibraryTable, TitleRow
from shortlist.engine.models import MediaType

FILMS = {tmdb_id: f"Film {tmdb_id}" for tmdb_id in range(1, 13)}


def library_table(path: Path, *, plot: str = "A plot.") -> LibraryTable:
    table = LibraryTable(path / "library.db")
    table.replace_section(
        "1",
        "sig",
        [
            TitleRow("1", 1000 + i, i, MediaType.MOVIE, title, year=2000 + i, summary=plot, genres="Drama")
            for i, title in FILMS.items()
        ],
    )
    return table


def calls(*wanted: tuple[str, dict]) -> AgentTurn:
    made = tuple(ToolCall(f"c{n}", name, arguments) for n, (name, arguments) in enumerate(wanted))
    return AgentTurn(text="", calls=made, stop="tools", raw=None)


def search(words: str = "") -> AgentTurn:
    return calls(("search_library", {"words": words}))


def build(ids, name: str = "Tonight", reason: str = "Fits.") -> AgentTurn:
    titles = [{"id": i, "reason": reason} for i in ids]
    return calls(("build_row", {"name": name, "idea": "An idea.", "titles": titles}))


SIX = [f"m{i}" for i in range(1, 7)]


class ScriptedCurator:
    """Answers with the next turn of its script. ``seen`` is every conversation it was sent, ``offered`` the tools."""

    supports_tools = True

    def __init__(self, *script, tokens: int = 100) -> None:
        self.script = list(script)
        self.seen: list[tuple[str, list]] = []
        self.offered: list[list[str]] = []
        self.last_tokens = 0
        self._tokens = tokens

    def converse(self, system, conversation, tools, *, max_tokens=8000):
        self.seen.append((system, copy.copy(conversation)))
        self.offered.append([tool.name for tool in tools])
        turn = self.script.pop(0)
        if isinstance(turn, Exception):
            self.last_tokens = 0
            raise turn
        self.last_tokens = self._tokens
        return turn
