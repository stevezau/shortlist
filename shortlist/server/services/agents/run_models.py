"""How the API shows an AI at work, for every page that starts one and watches it."""

from __future__ import annotations

from pydantic import Field

from shortlist.server.schema_base import PassthroughModel


class AgentStartedOut(PassthroughModel):
    run_id: int


class AgentStepOut(PassthroughModel):
    tool: str
    asked: str = Field(description="What was asked, shortened. For build_row, the row's name.")
    found: int = Field(description="How many titles or results came back.")
    held: int | None = Field(
        default=None, description="For check_titles: how many names the libraries hold, usable in the row or not."
    )
    order: str | None = Field(default=None, description="For a search given only a sort order: that order.")
    names: list[str] = Field(
        default_factory=list,
        description="The first 40 titles or web pages found. Empty for the finished list and for older runs.",
    )
    terms: list[str] = Field(
        default_factory=list,
        description="What was asked in its separate parts, such as a genre and a length. Empty for older runs.",
    )
    rating_keys: list[int] = Field(
        default_factory=list,
        description="Plex keys of the first 6 titles in `names`, in the same order. Empty for web pages.",
    )
    seen: int | None = Field(default=None, description="How many titles it could choose from after this look-up.")
