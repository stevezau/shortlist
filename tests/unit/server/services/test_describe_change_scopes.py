"""Every Plex-write scope has a sentence on the Activity page's "Changes on Plex" tab, and so do the errors its
Errors tab words.

`describeChange` (web/src/lib/describe-change.ts) falls back to the raw scope name for one it does not know,
so a scope added to the server alone would ship in internal wording.
"""

from __future__ import annotations

import re
from pathlib import Path

from shortlist.server.services.audit import PLEX_WRITE_SCOPES

DESCRIBE_CHANGE_TS = Path(__file__).resolve().parents[4] / "web" / "src" / "lib" / "describe-change.ts"


#: Errors that write nothing to Plex, so only the Errors tab (same `describeChange`) lists them.
ERRORS_TAB_ONLY_SCOPES = frozenset(
    (
        "agent.list",
        "backup.restore_failed",
        "requests.failed",
        "theme.rotate",
        "theme.topped_up",
        "user.departed.refused",
    )
)


def test_the_activity_page_has_a_case_for_every_plex_write_scope_and_listed_error_and_no_other() -> None:
    source = DESCRIBE_CHANGE_TS.read_text(encoding="utf-8")
    body = re.search(r"^function describeAsRecorded\(.*?^}", source, re.MULTILINE | re.DOTALL)
    assert body, "describeChange's cases are not in describeAsRecorded any more"

    assert (
        set(re.findall(r'^\s*case "([^"]+)":', body.group(0), re.MULTILINE))
        == PLEX_WRITE_SCOPES | ERRORS_TAB_ONLY_SCOPES
    )
