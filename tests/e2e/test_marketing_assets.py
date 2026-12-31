"""Capture the docs images that are NOT screenshots of a Shortlist screen.

Same gate and the same technique as `test_screenshots.py` (skipped unless `SHOTS_DIR` is set, so
CI never runs it), but the subject is different: these compose an HTML page and photograph that,
because neither picture is a Shortlist screen.

    SHOTS_DIR=docs/images .venv/bin/python -m pytest tests/e2e/test_marketing_assets.py -m e2e --no-cov -n0

- `plex-picked-for-you.jpg` is NOT captured here. It needs no browser and no Plex, so it lives in
                      `tests/unit/repo/test_hero_image.py` — which also means its checks run on every
                      commit rather than only when someone regenerates it. Its source screenshot is
                      `assets/plex-shelf-source.jpg`.
- `two-account.webp`   two accounts' Plex Home hubs, side by side, read through their OWN server
                      tokens. Every poster on it is the fake PMS's real answer to that account's
                      token, so the picture cannot claim a privacy result the harness doesn't have.
- `two-homes.webp`     the same two Homes as a short clip, with `two-homes-still.webp` as its still.
- `social-preview.jpg` the og:image card. No live data at all, so it needs no Plex fixture.
"""

from __future__ import annotations

import html
import io
from pathlib import Path
from xml.etree import ElementTree

import httpx
import pytest
from PIL import Image
from playwright.sync_api import Browser, Locator, Page, expect

from tests.e2e.agent_support import PROMPT, FakeAgent
from tests.e2e.capture import shot_path, skip_unless_capturing, stack
from tests.e2e.conftest import ShortlistApp, build_real_rows
from tests.e2e.e2e_support import (
    LOAD,
    open_email_preview,
    pick_new_list_cadence,
    pick_row_kind,
    set_up_email,
    wait_for_images,
)
from tests.fakes.fake_plex import FakePlexState

pytestmark = pytest.mark.e2e

#: The docs site's own tokens (docs/assets/css/main.css). Duplicated rather than imported because
#: these images are rendered by a browser that never loads the site's stylesheet — keeping the hex
#: values here, named the same, is what makes a drift visible when someone re-reads both files.
PALETTE = """
  --bg: #08080a;
  --surface: #121216;
  --surface-2: #191920;
  --border: rgba(255, 255, 255, 0.09);
  --text: #f4f4f5;
  --muted: #94949f;
  --amber: #e5a00d;
  --amber-bright: #f5c04a;
"""

#: Tiles per shelf on the two-account image. A row holds far more titles than this; showing them
#: all at a readable size needs a canvas nobody will open, and the point of the picture is that the
#: two accounts hold DIFFERENT titles, not how many each holds.
TILES = 5


def _rows_visible_to(app: ShortlistApp, account_id: int) -> list[tuple[int, str, list[dict[str, str]]]]:
    """Every Shortlist row on that account's own Plex Home, with the items inside it.

    Asked of the fake PMS with `X-Plex-Token: server-<account_id>`, which is the same call
    `test_privacy_uninstall_e2e.py` uses to prove nobody sees anyone else's row. Reading it any
    other way (Shortlist's own API, the owner's token) would produce a picture of what Shortlist
    believes rather than of what Plex answers.

    Returns:
        One `(rating_key, row title, tiles)` per visible row, in hub order. A tile carries the
        item's title and artwork path.
    """
    rows: list[tuple[int, str, list[dict[str, str]]]] = []
    # Continue Watching and friends are not ours, and not what this picture is about.
    for rating_key, hub in app.collection_hubs_as(account_id).items():
        response = httpx.get(
            f"{app.pms_url}{hub['key']}",
            headers={"X-Plex-Token": f"server-{account_id}"},
            timeout=30,
        )
        response.raise_for_status()
        container = ElementTree.fromstring(response.text)
        # Plex serves movies as <Video> and shows as <Directory>; a row can hold either.
        tiles = [
            {"title": title, "thumb": element.get("thumb") or ""}
            for element in container
            if element.tag in ("Video", "Directory") and (title := element.get("title"))
        ]
        rows.append((rating_key, str(hub.get("title") or ""), tiles))
    return rows


def _poster_tile(pms_url: str, tile: dict[str, str]) -> str:
    """One poster with its title under it.

    The caption is not redundant with the artwork's own title block: at five tiles across half of a
    1440px canvas a poster is ~130px wide, and the point of this picture is *which titles* each
    account holds — a title only legible at full size would not make it.
    """
    return (
        f'<figure class="tile"><img src="{html.escape(pms_url + tile["thumb"])}" alt="">'
        f"<figcaption>{html.escape(tile['title'])}</figcaption></figure>"
    )


def _column_html(
    pms_url: str,
    display_name: str,
    rows: list[tuple[int, str, list[dict[str, str]]]],
    hidden: list[str],
    per_row: int = TILES,
    screen: str = "Plex Home",
) -> str:
    """One account's Home column."""
    shelves = "".join(
        f"""
        <div class="shelf">
          <h3>{html.escape(title)}</h3>
          <div class="tiles">
            {"".join(_poster_tile(pms_url, tile) for tile in tiles[:per_row])}
          </div>
        </div>"""
        for _key, title, tiles in rows
    )
    hidden_html = "".join(f"<span>{html.escape(name)}</span>" for name in hidden)
    return f"""
    <section class="home">
      <header>
        <span class="avatar">{html.escape(display_name[0].upper())}</span>
        <div>
          <strong>{html.escape(display_name)}</strong>
          <span>{screen}</span>
        </div>
      </header>
      {shelves}
      <footer>
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
          <path d="M3 3l18 18"/>
          <path d="M10.6 5.1A9.9 9.9 0 0 1 12 5c5 0 9 4.5 9 7a12 12 0 0 1-2.2 3.2"/>
          <path d="M6.6 6.7C4.3 8.1 3 10.3 3 12c0 2.5 4 7 9 7a9.6 9.6 0 0 0 4.4-1.1"/>
          <path d="M9.9 9.9a3 3 0 0 0 4.2 4.2"/>
        </svg>
        <p>Not on this Home: {hidden_html}</p>
      </footer>
    </section>"""


def _two_account_html(columns: str) -> str:
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><style>
  :root {{{PALETTE}
    --font: ui-sans-serif, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; padding: 44px 48px 40px; width: 1440px;
    background: var(--bg); color: var(--text); font-family: var(--font);
    -webkit-font-smoothing: antialiased;
  }}
  .head {{ display: flex; align-items: baseline; gap: 16px; margin-bottom: 30px; }}
  .head h1 {{ font-size: 30px; letter-spacing: -0.02em; margin: 0; }}
  .head p {{ margin: 0; color: var(--muted); font-size: 17px; }}
  /* Equal-height columns with the footer pinned down: someone who watches both films and TV has
     a row in each library and someone who watches one has one, so the two cards hold different
     numbers of shelves. Left to size themselves the shorter card ends halfway up the image and
     reads as a broken render rather than as the point being made. */
  .cols {{ display: grid; grid-template-columns: 1fr 1fr; gap: 28px; align-items: stretch; }}
  .home {{
    display: flex; flex-direction: column;
    background: var(--surface); border: 1px solid var(--border);
    border-radius: 18px; padding: 22px 24px 20px;
  }}
  .home > footer {{ margin-top: auto; }}
  .home > header {{ display: flex; align-items: center; gap: 12px; margin-bottom: 22px; }}
  .avatar {{
    display: grid; place-items: center; width: 40px; height: 40px; border-radius: 50%;
    background: var(--amber); color: #1a1200; font-weight: 800; font-size: 18px;
  }}
  .home > header strong {{ display: block; font-size: 18px; }}
  .home > header span:last-child {{ color: var(--muted); font-size: 13px; }}
  .shelf {{ margin-bottom: 22px; }}
  .shelf h3 {{
    margin: 0 0 10px; font-size: 15px; font-weight: 700; color: var(--amber-bright);
  }}
  .tiles {{ display: grid; grid-template-columns: repeat({TILES}, 1fr); gap: 10px; }}
  .tile {{ margin: 0; }}
  .tile img {{
    display: block; width: 100%; aspect-ratio: 2 / 3; object-fit: cover;
    border-radius: 10px; border: 1px solid var(--border); background: var(--surface-2);
  }}
  .tile figcaption {{
    margin-top: 7px; text-align: center; color: var(--muted); font-size: 12px; font-weight: 600;
    white-space: nowrap; overflow: hidden; text-overflow: ellipsis;
  }}
  .home > footer {{
    display: flex; align-items: center; gap: 9px;
    border-top: 1px solid var(--border); padding-top: 14px; color: var(--muted); font-size: 13px;
  }}
  .home > footer svg {{ flex: none; width: 16px; height: 16px; }}
  .home > footer p {{ margin: 0; }}
  .home > footer span {{ color: var(--text); }}
  .home > footer span + span::before {{ content: ", "; color: var(--muted); }}
  .foot {{ margin: 26px 0 0; color: var(--muted); font-size: 15px; text-align: center; }}
  .foot b {{ color: var(--text); font-weight: 600; }}
</style></head>
<body>
  <div class="head">
    <h1>Two people, one server</h1>
    <p>Each Home as that account sees it</p>
  </div>
  <div class="cols">{columns}</div>
  <p class="foot">
    <b>Neither sees the other's rows.</b>
    Each account's share filter hides them.
  </p>
</body></html>"""


def _homes(app: ShortlistApp, state: FakePlexState, per_row: int, screen: str = "Plex Home") -> dict[str, str]:
    """Sarah's and Mike's Home columns, each read with that account's own server token."""
    owner_of = {}  # rating key -> slug, from the labels the fake PMS actually stored
    for collection in state.collections.values():
        for label in collection.labels:
            if label.lower().startswith("shortlist_"):
                owner_of[collection.rating_key] = label.lower().removeprefix("shortlist_")

    seen = {slug: _rows_visible_to(app, account_id) for account_id, slug in ((201, "Sarah"), (202, "Mike"))}
    for slug, rows in seen.items():
        assert rows, f"{slug} has no row to photograph — the run did not deliver one"
        assert all(tiles for _key, _title, tiles in rows), f"{slug} has an empty row"
        # A tile with no artwork path photographs as a blank box, and the picture would still be
        # committed. The image is the only place that failure would ever show.
        assert all(tile["thumb"] for _key, _title, tiles in rows for tile in tiles[:per_row]), (
            f"{slug} has a tile with no artwork"
        )
        others = {key for key, owner in owner_of.items() if owner != slug.lower()}
        assert not others & {key for key, _title, _tiles in rows}, f"{slug} can see someone else's row"

    columns = {}
    for slug, rows in seen.items():
        visible = {key for key, _title, _items in rows}
        # Whose rows exist on this server and are NOT on this Home. Counted per owner rather than
        # collected as a set of names, because someone who watches both films and TV has a row in
        # each library — calling that "Sarah's row" would undercount what is being hidden.
        withheld: dict[str, int] = {}
        for key, owner in owner_of.items():
            if key not in visible and owner != slug.lower():
                withheld[owner.title()] = withheld.get(owner.title(), 0) + 1
        hidden = [
            f"{name}'s row" if count == 1 else f"{name}'s {count} rows" for name, count in sorted(withheld.items())
        ]
        columns[slug] = _column_html(app.pms_url, slug, rows, hidden, per_row, screen)
    return columns


@skip_unless_capturing
def test_capture_two_account_image(browser: Browser, app: ShortlistApp, reset_fake_plex) -> None:
    """Two accounts' real Home hubs, side by side.

    Sarah and mike, not jess: the harness gives them deliberately disjoint watch sets (sarah
    movies plus some TV, mike a different set of shows), so their rows always hold different
    titles, while jess has no history and falls back to the cold-start row.
    """
    build_real_rows(app)
    columns = "".join(_homes(app, reset_fake_plex, TILES).values())

    context = browser.new_context(viewport={"width": 1440, "height": 900}, device_scale_factor=2)
    page = context.new_page()
    page.set_content(_two_account_html(columns))
    # Posters come off the fake PMS over HTTP, so the columns are empty until they land.
    page.wait_for_load_state("networkidle")
    # WebP for the same reason as the app captures: this one is almost entirely photographic cover
    # art, which costs 1.8MB as a PNG and 0.5MB as a JPEG against 0.2MB here, and it sits on the
    # home page.
    shot = page.locator("body").screenshot()
    Image.open(io.BytesIO(shot)).convert("RGB").save(shot_path("two-account.webp"), "WEBP", quality=88, method=6)
    context.close()


#: The clip is read on phones, so its posters are big and there are fewer of them.
CLIP_TILES = 4
CLIP_SIZE = (1200, 720)
CLIP_CAPTION = "Same server. Each person sees only their own rows."
HOLD_ONE_MS, HOLD_BOTH_MS = 3000, 4000
FADE_STEPS, FADE_STEP_MS = 3, 100  # 300 ms; more steps cost file size


def _clip_html(body: str, scene: str) -> str:
    """One scene of the clip: `one` is a single Home filling the frame, `both` is the two side by side."""
    width, height = CLIP_SIZE
    return f"""<!doctype html>
<html><head><meta charset="utf-8"><style>
  :root {{{PALETTE}
    --font: ui-sans-serif, -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; width: {width}px; height: {height}px; overflow: hidden;
    background: var(--bg); color: var(--text); font-family: var(--font);
    -webkit-font-smoothing: antialiased;
  }}
  h3 {{ margin: 0; font-weight: 700; color: var(--amber-bright); white-space: nowrap; }}
  .home > header {{ display: flex; align-items: center; }}
  .home > header strong {{ display: block; }}
  .home > header span:last-child {{ color: var(--muted); }}
  .avatar {{
    display: grid; place-items: center; flex: none; border-radius: 50%;
    background: var(--amber); color: #1a1200; font-weight: 800;
  }}
  .tiles {{ display: grid; grid-template-columns: repeat({CLIP_TILES}, 1fr); }}
  .tile {{ margin: 0; }}
  .tile img {{
    display: block; width: 100%; aspect-ratio: 2 / 3; object-fit: cover;
    border-radius: 10px; border: 1px solid var(--border);
  }}
  .tile figcaption, .home > footer {{ display: none; }}

  .one .home {{ display: grid; grid-template-columns: 280px 808px; column-gap: 32px; height: 100%;
    padding: 0 32px 0 48px; align-content: center; row-gap: 18px; }}
  .one .home > header {{ grid-column: 1; grid-row: 1 / span 2; flex-direction: column;
    justify-content: center; text-align: center; gap: 18px; }}
  .one .avatar {{ width: 140px; height: 140px; font-size: 68px; }}
  .one .home > header strong {{ font-size: 56px; }}
  .one .home > header span:last-child {{ font-size: 30px; }}
  .one .shelf {{ grid-column: 2; }}
  .one h3 {{ font-size: 30px; line-height: 36px; margin-bottom: 6px; }}
  .one .tiles {{ gap: 16px; }}

  .both {{ display: flex; flex-direction: column; justify-content: center; gap: 30px; padding: 0 24px; }}
  .both .cols {{ display: grid; grid-template-columns: 1fr 1fr; gap: 24px; }}
  .both .home {{ background: var(--surface); border: 1px solid var(--border); border-radius: 18px;
    padding: 20px; }}
  .both .home > header {{ gap: 14px; margin-bottom: 16px; }}
  .both .avatar {{ width: 56px; height: 56px; font-size: 28px; }}
  .both .home > header strong {{ font-size: 30px; }}
  .both .home > header span:last-child {{ font-size: 18px; }}
  .both .shelf + .shelf {{ margin-top: 16px; }}
  .both h3 {{ font-size: 24px; margin-bottom: 10px; }}
  .both .tiles {{ gap: 8px; }}
  .both p.caption {{ margin: 0; text-align: center; font-size: 42px; font-weight: 700;
    letter-spacing: -0.02em; }}
</style></head>
<body class="{scene}">{body}</body></html>"""


@skip_unless_capturing
def test_capture_two_homes_clip(browser: Browser, app: ShortlistApp, reset_fake_plex) -> None:
    """Sarah's Home, then Mike's on the same server, then the two side by side, as a looping clip."""
    build_real_rows(app)
    homes = _homes(app, reset_fake_plex, CLIP_TILES, "Home screen")
    scenes = [
        _clip_html(homes["Sarah"], "one"),
        _clip_html(homes["Mike"], "one"),
        _clip_html(f'<div class="cols">{"".join(homes.values())}</div><p class="caption">{CLIP_CAPTION}</p>', "both"),
    ]

    width, height = CLIP_SIZE
    context = browser.new_context(viewport={"width": width, "height": height}, device_scale_factor=2)
    page = context.new_page()
    stills = []
    for scene in scenes:
        page.set_content(scene)
        page.wait_for_load_state("networkidle")
        page.wait_for_function("() => [...document.images].every(i => i.complete && i.naturalWidth > 0)")
        fits = "() => [...document.querySelectorAll('.home, p')].every(e => e.getBoundingClientRect().bottom <= "
        assert page.evaluate(f"{fits}{height})"), "a scene runs off the bottom of the frame"
        shot = Image.open(io.BytesIO(page.screenshot())).convert("RGB")
        stills.append(shot.resize(CLIP_SIZE, Image.LANCZOS))
    context.close()

    frames, durations = [], []
    for i, still in enumerate(stills):
        frames.append(still)
        durations.append(HOLD_BOTH_MS if still is stills[-1] else HOLD_ONE_MS)
        if still is not stills[-1]:
            for step in range(1, FADE_STEPS):
                frames.append(Image.blend(still, stills[i + 1], step / FADE_STEPS))
                durations.append(FADE_STEP_MS)
    # No fade back to the start: the last frame of the file is then the still.
    frames[0].save(
        shot_path("two-homes.webp"),
        "WEBP",
        save_all=True,
        append_images=frames[1:],
        duration=durations,
        loop=0,
        quality=72,
        method=6,
        # Every frame whole: frames patched onto the one before leave blocks of the old posters behind.
        kmin=0,
        kmax=1,
    )
    stills[-1].save(shot_path("two-homes-still.webp"), "WEBP", quality=86, method=6)


#: The home page shows these about 380px wide, so they are drawn from a phone-width window at 2x.
CARD_SIZE = (800, 500)


def _phone_page(browser: Browser, app: ShortlistApp, width: int) -> Page:
    context = app.owner_context(browser, viewport={"width": width, "height": 2400}, device_scale_factor=2)
    page = context.new_page()
    page.set_default_timeout(60_000)
    return page


def _element(element: Locator) -> Image.Image:
    wait_for_images(element)
    return Image.open(io.BytesIO(element.screenshot(animations="disabled"))).convert("RGB")


def _save_card(image: Image.Image, name: str) -> None:
    assert image.size == CARD_SIZE, image.size
    image.save(shot_path(name), "WEBP", quality=88, method=6)


@skip_unless_capturing
def test_capture_movie_night_card(browser: Browser, app: ShortlistApp) -> None:
    build_real_rows(app)
    page = _phone_page(browser, app, 400)
    page.goto("/rows/movie-night")
    people = page.get_by_role("list", name="Who is watching")
    for name in ("sarah", "mike"):
        people.get_by_role("button", name=name).click()
    page.get_by_role("button", name="Preview", exact=True).click()
    films = page.get_by_role("list", name="Films")
    expect(films.get_by_role("listitem").first).to_be_visible(timeout=LOAD)
    # One line of four, so who is watching and what they get are both in the card.
    page.add_style_tag(
        content="ul[aria-label=Films] { grid-template-columns: repeat(4, 1fr) !important; gap: 10px !important }"
        " ul[aria-label=Films] li:nth-child(n+5) { display: none }"
        # Small enough that no title breaks inside a word.
        " ul[aria-label=Films] li * { font-size: 12px !important; line-height: 16px !important }"
    )
    page.wait_for_timeout(1200)
    heading = page.get_by_role("heading", name="neither has seen")
    pieces = [_element(people), _element(heading), _element(films)]
    card = stack(pieces, CARD_SIZE, gap=28, background=pieces[0].getpixel((0, 0)))
    _save_card(card, "card-movie-night.webp")
    page.context.close()


@skip_unless_capturing
def test_capture_ai_row_card(browser: Browser, app: ShortlistApp, monkeypatch) -> None:
    agent = FakeAgent()
    monkeypatch.setattr("shortlist.server.services.runs.context_builder.make_curator", lambda provider, **_: agent)
    app.put_settings({"curator.provider": "anthropic", "curator.api_key": "sk-fake"})
    job = app.api_ok("POST", "/api/system/jobs", json={"kind": "library.index"}).json()
    assert app.wait_for_job(job["id"])["status"] == "done"

    page = _phone_page(browser, app, 440)
    page.goto("/rows")
    pick_row_kind(page, "AI row")
    pick_new_list_cadence(page)
    page.get_by_role("button", name="Continue").click()
    request = page.get_by_label("What should this row do?")
    request.fill(PROMPT)
    page.get_by_role("region", name="Try it").get_by_role("button", name="Try it", exact=True).click()
    titles = page.get_by_role("list", name="Titles")
    expect(titles.get_by_role("listitem")).to_have_count(8)
    page.add_style_tag(
        content="textarea { height: 64px !important; min-height: 0 !important; resize: none }"
        " ul[aria-label=Titles] { grid-template-columns: repeat(4, 1fr) !important }"
        " ul[aria-label=Titles] li:nth-child(n+5), ul[aria-label=Titles] li p { display: none }"
    )
    request.blur()
    page.wait_for_timeout(1200)
    label = page.locator("label", has_text="What should this row do?")
    pieces = [_element(label), _element(request), _element(titles)]
    _save_card(stack(pieces, CARD_SIZE, background=pieces[0].getpixel((0, 0))), "card-ai-row.webp")
    page.context.close()


@skip_unless_capturing
def test_capture_email_card(browser: Browser, app: ShortlistApp) -> None:
    """The top of the email: one title to watch. A title to request does not fit at a readable size."""
    set_up_email(app)
    width = 520  # CSS px of email in the card
    context = app.owner_context(
        browser, viewport={"width": 1440, "height": 2400}, device_scale_factor=CARD_SIZE[0] / width
    )
    page = context.new_page()
    open_email_preview(page)
    # On a page of its own: the preview's frame is narrower than the card, and would cut it off.
    page.set_content(page.locator("#email iframe").get_attribute("srcdoc"))
    card = page.locator("body > div")
    look = {"width": f"{width}px", "boxSizing": "border-box", "borderRadius": "0"}
    card.evaluate("(node, look) => Object.assign(node.style, look)", look)
    wait_for_images(card)
    heading = card.get_by_text("want any of these?")
    heading.scroll_into_view_if_needed()
    # A few px in from the card's edges, or the dark page shows as a line down one side.
    left, top, shown = card.bounding_box()["x"] + 4, heading.bounding_box()["y"] - 20, width - 8
    png = page.screenshot(clip={"x": left, "y": top, "width": shown, "height": shown * CARD_SIZE[1] / CARD_SIZE[0]})
    _save_card(Image.open(io.BytesIO(png)).convert("RGB").resize(CARD_SIZE, Image.LANCZOS), "card-email.webp")
    context.close()


@skip_unless_capturing
def test_capture_social_preview(browser: Browser) -> None:
    """The og:image card, from a static HTML source anyone can edit without touching Python.

    Captured at device_scale_factor=1: `docs/_config.yml` wants exactly 1280x640 pixels, because
    Reddit, Discord, Slack and X crop anything taller than 2:1. That is a pixel size, not a CSS
    size, so the 2x used for in-app screenshots would produce a 2560x1280 file.
    """
    source = Path(__file__).parent / "assets" / "social_preview.html"
    context = browser.new_context(viewport={"width": 1280, "height": 640}, device_scale_factor=1)
    page = context.new_page()
    page.goto(source.as_uri())

    # Fill the shelf motif with real cover art if it has been fetched. Injected here rather than
    # written into the HTML so that file keeps its one useful property — no external references, so
    # it renders standalone from any directory — while the card that actually gets unfurled into
    # Slack and Discord stops being a grid of empty boxes.
    posters = sorted((Path(__file__).parent / "assets" / "posters").glob("*.jpg"))
    if posters:
        page.eval_on_selector_all(
            ".shelf i",
            "(tiles, urls) => tiles.forEach((t, i) => { t.style.backgroundImage = `url(${urls[i % urls.length]})`; })",
            [p.as_uri() for p in posters],
        )
        page.wait_for_timeout(600)

    page.wait_for_timeout(300)
    # JPEG rather than PNG, and NOT WebP: real cover art costs 549KB as a PNG against 152KB here,
    # and this is the one image fetched by every service that unfurls a link — the same place WebP
    # support is still not safe to assume. Non-progressive on purpose: some unfurlers read only the
    # first bytes of the response to size the image.
    shot = page.screenshot()
    Image.open(io.BytesIO(shot)).convert("RGB").save(
        shot_path("social-preview.jpg"), "JPEG", quality=90, optimize=True, progressive=False
    )
    context.close()
