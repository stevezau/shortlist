"""A broken row rule, raised by the services the web app and MCP assistants both save rows through."""

from __future__ import annotations

from fastapi import HTTPException


class RuleError(HTTPException):
    """A 422 that also says whether its text may be repeated to an assistant connection.

    ``safe_to_show`` is True only when the text is made of fixed wording and what the caller sent. A rule that
    quotes another row, a person or the server's catalogue leaves it False: the web app shows the owner every
    reason, an assistant gets a general one.
    """

    def __init__(self, detail: str, *, safe_to_show: bool = False) -> None:
        super().__init__(status_code=422, detail=detail)
        self.safe_to_show = safe_to_show
