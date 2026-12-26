"""Every `.xml` file in the repo is well-formed XML, and the ones Unraid reads have the shape it expects.

Unraid Community Apps reads each `.xml` file in the repo as an app template and reports any it can't
parse. A Jekyll template that outputs XML needs another extension and a `permalink:`, as
`docs/sitemap.liquid` has.
"""

from __future__ import annotations

import os
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
# Untracked output and dependencies. Hidden folders (.git, .venv, scratch worktrees) are skipped too.
SKIPPED_DIRS = {"node_modules", "dist", "build", "venv", "devconfig", "_site"}


def _xml_files() -> list[str]:
    """Every `.xml` file in the source tree, staged or not. Read from disk, so it needs no git."""
    found = []
    for directory, subdirs, files in os.walk(REPO):
        subdirs[:] = [d for d in subdirs if d not in SKIPPED_DIRS and not d.startswith(".")]
        found += [(Path(directory) / name).relative_to(REPO).as_posix() for name in files if name.endswith(".xml")]
    return found


def test_every_xml_file_parses():
    found = _xml_files()
    assert "unraid-templates/shortlist.xml" in found

    broken = []
    for path in found:
        try:
            ET.parse(REPO / path)
        except ET.ParseError as error:
            broken.append(f"{path}: {error}")

    assert not broken


@pytest.mark.parametrize(
    ("path", "root", "children"),
    [
        ("unraid-templates/shortlist.xml", "Container", ("Name", "Repository", "Overview", "Category", "Config")),
        ("ca_profile.xml", "CommunityApplications", ("Profile", "Icon")),
    ],
)
def test_a_community_apps_file_has_the_elements_it_is_read_for(path, root, children):
    element = ET.parse(REPO / path).getroot()

    assert element.tag == root
    for child in children:
        assert element.find(child) is not None, child
