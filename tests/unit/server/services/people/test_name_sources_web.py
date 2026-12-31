"""The settings page shows the order of names before any person is picked, so the web app repeats it."""

from __future__ import annotations

import json
import re
from pathlib import Path

from shortlist.server.services.people import names

SOURCE = Path(__file__).resolve().parents[5] / "web/src/lib/people/name-sources.ts"


def _listed(name: str, source: str) -> str:
    """The array ``name`` is given in the web source, as written."""
    found = re.search(rf"\b{name}(?::[^=\n]*)?\s*[=:]\s*(\[[^\]]*\])", source)
    assert found, f"{name} is not in {SOURCE.name}"
    return found.group(1)


def test_the_web_app_lists_the_same_order_for_the_owner_and_for_each_choice():
    source = SOURCE.read_text(encoding="utf-8")
    owner = _listed("OWNER_ORDER", source)
    choices = source.split("CHOICE_ORDERS", 1)[1]

    assert json.loads(owner) == list(names.OWNER_ORDER)
    for choice in names.CHOICES:
        listed = _listed(choice, choices).replace("...OWNER_ORDER", owner[1:-1])
        assert json.loads(listed) == list(names.order_for(choice))
