"""The one rule a release-year range has, shared by rows and themes."""

from __future__ import annotations

from fastapi import HTTPException


def refuse_reversed_years(earliest: int | None, latest: int | None) -> None:
    """422 when both ends are set and the earliest year is after the latest."""
    if earliest is not None and latest is not None and earliest > latest:
        raise HTTPException(status_code=422, detail="The earliest year can't be later than the latest year.")
