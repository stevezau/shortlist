"""Reads the JSON an AI was asked for out of what it wrote."""

from __future__ import annotations

import json


def json_object(reply: str) -> dict | None:
    """The one JSON object in ``reply``, whatever is written around it. None when there isn't one."""
    start, end = reply.find("{"), reply.rfind("}")
    if start < 0 or end < start:
        return None
    try:
        parsed = json.loads(reply[start : end + 1])
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None
