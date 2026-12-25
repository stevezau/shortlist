"""Every Plex-write scope has a sentence on the Activity page's "Changes on Plex" tab.

`describeChange` (web/src/lib/describe-change.ts) falls back to the raw scope name for one it does not know,
so a scope added to the server alone would ship in internal wording.
"""

from __future__ import annotations

import re
from pathlib import Path

from shortlist.server.services.audit import PLEX_WRITE_SCOPES

DESCRIBE_CHANGE_TS = Path(__file__).resolve().parents[2] / "web" / "src" / "lib" / "describe-change.ts"


def test_the_activity_page_has_a_case_for_every_plex_write_scope_and_no_other() -> None:
    source = DESCRIBE_CHANGE_TS.read_text(encoding="utf-8")
    body = re.search(r"^export function describeChange\(.*?^}", source, re.MULTILINE | re.DOTALL)
    assert body, "describeChange is not in describe-change.ts any more"

    assert set(re.findall(r'^\s*case "([^"]+)":', body.group(0), re.MULTILINE)) == set(PLEX_WRITE_SCOPES)
