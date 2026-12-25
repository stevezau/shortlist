"""Check a release tag against the code it points at, and print that version's CHANGELOG notes.

CI runs this before a tag's image is pushed and again when it writes the GitHub release:

    python3 scripts/release_notes.py v1.2.3

Run it from the checkout's root. It fails unless the tag is `v` + `shortlist.__version__` and CHANGELOG.md has a
dated section for that version with some text in it. Standard library only: the publish job installs nothing.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.build_feed import releases

#: Read from the file rather than imported, so the check reads the tree it is run in.
VERSION = re.compile(r'^__version__ = "([^"]+)"$', re.M)


def notes(tag: str, changelog: str, version: str) -> str:
    """The release notes for `tag`, or SystemExit saying why the tag cannot be released."""
    if tag != f"v{version}":
        raise SystemExit(f"::error::tag {tag} does not match __version__ {version} in shortlist/__init__.py")
    body = next((release["body"] for release in releases(changelog) if release["version"] == version), "")
    if not body:
        raise SystemExit(f"::error::CHANGELOG.md has no notes under a dated [{version}] heading")
    return body + "\n"


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: release_notes.py <tag>")
    declared = VERSION.search(Path("shortlist/__init__.py").read_text(encoding="utf-8"))
    if declared is None:
        raise SystemExit("::error::shortlist/__init__.py declares no __version__")
    sys.stdout.write(notes(sys.argv[1], Path("CHANGELOG.md").read_text(encoding="utf-8"), declared.group(1)))
