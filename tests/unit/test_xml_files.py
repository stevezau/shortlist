"""Every `.xml` file in the repo is well-formed XML.

Unraid Community Apps reads each `.xml` file in the repo as an app template and reports any it can't
parse. A Jekyll template that outputs XML needs another extension and a `permalink:`, as
`docs/sitemap.liquid` has.
"""

from __future__ import annotations

import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
XML_FILES = subprocess.run(
    ["git", "ls-files", "*.xml"], cwd=REPO, check=True, capture_output=True, text=True
).stdout.splitlines()


def test_the_unraid_template_is_among_the_files_checked():
    assert "unraid-templates/shortlist.xml" in XML_FILES


@pytest.mark.parametrize("path", XML_FILES)
def test_xml_file_parses(path):
    ET.parse(REPO / path)
