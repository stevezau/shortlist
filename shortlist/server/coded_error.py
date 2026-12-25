"""Refusals the web app treats differently from any other, told apart by a ``code`` beside ``detail``.

The wording of ``detail`` is free to change. The codes are not: `web/src/lib/api.ts` branches on them.
"""

from __future__ import annotations

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

PLEX_NOT_CONNECTED = "plex_not_connected"
TMDB_KEY_MISSING = "tmdb_key_missing"
SEASON_NAME_TAKEN = "season_name_taken"


class CodedError(HTTPException):
    """An `HTTPException` whose body also carries ``code``."""

    def __init__(self, status_code: int, detail: str, code: str) -> None:
        super().__init__(status_code=status_code, detail=detail)
        self.code = code


async def coded_error_response(_request: Request, error: CodedError) -> JSONResponse:
    return JSONResponse({"detail": error.detail, "code": error.code}, status_code=error.status_code)
