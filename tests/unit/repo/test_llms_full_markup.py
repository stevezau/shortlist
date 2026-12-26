"""llms-full.txt carries a page's words, not the layout tags around them."""

import importlib.util
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("build_llms_full", REPO / "scripts" / "build_llms_full.py")
builder = importlib.util.module_from_spec(spec)
spec.loader.exec_module(builder)

CODE = re.compile(r"```.*?```|`[^`\n]*`", re.DOTALL)


def _render(body: str) -> str:
    return builder._render(body, {}, {"url": "https://docs.test"}, builder.DOCS / "index.md")


def test_no_layout_tag_reaches_the_reader_outside_code():
    prose = CODE.sub("", builder.build())

    assert re.findall(rf"</?(?:{builder.LAYOUT_TAG_NAMES})\b[^<>]*>", prose) == []


def test_a_table_becomes_lines_and_entities_are_decoded():
    body = '<table class="x">\n<tr><th>Tool</th><td>Plex &mdash; rows &amp; more</td></tr>\n</table>'

    assert _render(body) == "Tool | Plex \u2014 rows & more |"


def test_links_images_headings_and_list_items_keep_their_words():
    body = '<h2 id="a">Why</h2>\n<ul><li><a href="/x/">Read this</a></li></ul>\n<img src="a.png" alt="The Rows page">'

    assert _render(body) == "## Why\n- Read this (/x/)\nThe Rows page"


def test_placeholders_and_code_keep_their_angle_brackets():
    body = "Open http://<host>:5959.\n\n```\n<div>label!=shortlist_<userslug></div>\n```\n`<p>`"

    assert _render(body) == body
