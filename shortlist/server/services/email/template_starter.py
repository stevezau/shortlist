"""The template an owner starts from: a short copy of the standard email that a person can read and change."""

from __future__ import annotations

from string import Template

from shortlist.server.services.email.message import FULL, IMAGE_POSITIONS, Design
from shortlist.server.services.email.template import always_empty

_TITLES = Template("""        {% for t in $part %}
        $over
        <table width="100%" cellpadding="0" cellspacing="0">
          <tr>
            <td width="$poster" valign="top" style="padding:0 14px 16px 0">
              {% if t.poster %}<img src="{{ t.poster }}" width="$poster" alt="" style="display:block;\
border-radius:6px">{% endif %}
            </td>
            <td valign="top" style="padding:0 0 16px">
              <b style="color:$text;font-size:$size">{{ t.title }}{% if t.year %} ({{ t.year }}){% endif\
 %}</b><br>
              {% if t.kind %}<span style="background:$chip;color:$chip_text;border-radius:5px;padding:2px 7px;\
font-size:12px;font-weight:bold">{{ t.kind }}</span>{% endif %}
              <span style="font-size:$small">{{ t.genres }}</span>
              {% if t.about %}<p style="margin:7px 0 0;color:$text">{{ t.about }}</p>{% endif %}
              {% if t.why %}<p style="margin:7px 0 0;font-size:$small">{{ t.why }}</p>{% endif %}
              <p style="margin:12px 0 0">
$go
                <span style="display:inline-block;white-space:nowrap">
                  {% if t.imdb %}<a href="{{ t.imdb }}" style="color:$text;font-weight:bold;text-decoration:none;\
margin:0 10px 0 0"><span style="background:$imdb;color:$imdb_text;font-size:12px;border-radius:4px;padding:3px 6px">\
IMDb</span> {{ t.imdb_score }}</a>{% endif %}
                  {% if t.tomatoes %}<a href="{{ t.tomatoes }}" title="Rotten Tomatoes" style="color:$text;\
font-weight:bold;text-decoration:none">&#127813; {{ t.tomatoes_score }}</a>{% endif %}
                </span>
              </p>
            </td>
          </tr>
        </table>
        {% endfor %}
""")

_LOOK = """background:$button;color:$button_text;border-radius:8px;padding:9px 15px;margin:0 12px 6px 0;\
font-weight:bold;text-decoration:none"""
_BUTTON = Template(f"""                <a href="{{{{ t.link }}}}" style="display:inline-block;{_LOOK}">{{{{\
 t.button }}}}</a>""")
#: A title to watch opens on the server from a computer and in the Plex app from a phone. The page's `<style>` shows
#: one of the two, and a mail app that reads no `<style>` shows the first. `mso-hide` is for Outlook.
_BUTTONS = Template(f"""                <a class="computer" href="{{{{ t.link }}}}" style="display:inline-block;\
{_LOOK}">{{{{ t.button }}}}</a>
                <a class="phone" href="{{{{ t.phone_link }}}}" style="display:none;mso-hide:all;\
{_LOOK}">{{{{ t.button }}}}</a>""")

#: Either part of an email that says what each title is about: a panel with its heading on a strip.
_STRIP_PANEL = Template("""    {% if $part %}
    <div style="background:$panel;border-radius:12px;overflow:hidden;margin:0 0 18px">
      {% if ${part}_title %}<h2 style="margin:0;padding:11px 18px;font-size:18px;background:$head">{{\
 ${part}_title }}</h2>{% endif %}
      <div style="padding:14px 18px 2px;color:$muted">
        {{ ${part}_text }}
$titles      </div>
    </div>
    {% endif %}
""")

#: One part of any other email. ``box`` is what sets the titles to request apart from the ones ready to watch.
_PLAIN = Template("""    {% if $part %}
    <div style="$box">
      {% if ${part}_title %}<h2 style="margin:0 0 6px;font-size:18px">{{ ${part}_title }}</h2>{% endif %}
      <div style="color:$muted">
        {{ ${part}_text }}
$titles      </div>
    </div>
    {% endif %}
""")

#: The one part of an email about a person's own request, which has no heading or words over its titles.
_ALONE = Template("""    <div style="color:$muted">
$titles    </div>
""")

_BANNER = '  {% if banner %}<img src="{{ banner }}" alt="{{ server }}" style="display:block;width:100%">{% endif %}\n'
_LOGO = Template(
    '    {% if banner %}<p align="$position" style="margin:0 0 16px">'
    '<img src="{{ banner }}" alt="{{ server }}" style="height:56px;max-width:240px"></p>{% endif %}\n'
)

_PAGE = Template("""<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<style>
  @media (max-width: 480px) {
    .computer { display: none !important; }
    .phone { display: inline-block !important; }
  }
</style>
</head>
<body style="margin:0;padding:16px;background:$page;color:$text;font:15px/1.5 Arial,Helvetica,sans-serif">
<div style="max-width:560px;margin:0 auto;background:$card;color:$text;font:15px/1.5 Arial,Helvetica,sans-serif;\
border-radius:14px;overflow:hidden">
$banner  <div style="padding:24px">
$logo    <h1 style="margin:0 0 12px;font-size:22px;line-height:1.25">{{ headline }}</h1>
    {{ message }}
    <div style="color:$muted">{{ opening }}</div>
$ready$ask    {{ closing }}
    <p style="margin:0;padding-top:14px;border-top:1px solid $rule;font-size:13px">
      {% if stop_link %}<a href="{{ stop_link }}" style="color:$muted">{{ stop_text }}</a>{% else %}{{\
 stop_text }}{% endif %}
    </p>
  </div>
</div>
</body>
</html>
""")


def _used(text: str, email: str) -> str:
    """``text`` without the lines that show what this email never has."""
    shown = [f"{{{{ {name} }}}}" for name in always_empty(email)]
    return "".join(line for line in text.splitlines(keepends=True) if not any(value in line for value in shown))


def starter(design: Design, *, descriptions: bool = False, email: str = "picks") -> str:
    """The template "Start from Standard" copies in.

    Args:
        design: The saved look. Its colours, button colours and image place are written into the text.
        descriptions: The email says what each title is about, which the standard email lays out on panels with
            bigger posters. Only the picks email can.
        email: Which email it is for: "picks", "asked" or "arrived".

    Returns:
        A template that passes `template.check`.
    """
    c = design.palette
    alone = email != "picks"
    descriptions = descriptions and not alone
    colours = {"page": c.page, "card": c.card, "text": c.text, "muted": c.muted, "chip_text": c.chip_text}
    colours |= {"imdb": c.imdb, "imdb_text": c.imdb_text}

    def part(name: str, button: str, button_text: str) -> str:
        on_panel = descriptions or (name == "ask" and not alone)
        rule = c.panel_rule if on_panel else c.rule
        line = f'<div style="border-top:1px solid {rule};padding:0 0 16px"></div>'
        titles = _TITLES.substitute(
            colours,
            part=name,
            poster=106 if descriptions else 64,
            size="16px" if descriptions else "17px",
            small="13px" if descriptions else "15px",
            # On a strip panel the heading is over the first title, so it needs no line.
            over=f"{{% if not loop.first %}}{line}{{% endif %}}" if descriptions else line,
            chip=c.panel_chip if on_panel else c.chip,
            go=(_BUTTONS if name == "ready" else _BUTTON).substitute(button=button, button_text=button_text),
        )
        if alone:
            return _ALONE.substitute(colours, titles=_used(titles, email))
        if descriptions:
            return _STRIP_PANEL.substitute(colours, part=name, titles=titles, panel=c.panel, head=c.panel_head)
        box = f"background:{c.panel};border-radius:12px;padding:20px 20px 4px;margin:8px 0 24px"
        return _PLAIN.substitute(colours, part=name, titles=titles, box=box if on_panel else "margin:0")

    position = design.image_position if design.image_position in IMAGE_POSITIONS else FULL
    return _PAGE.substitute(
        colours,
        rule=c.rule,
        banner=_BANNER if position == FULL else "",
        logo="" if position == FULL else _LOGO.substitute(position=position),
        ready="" if email == "asked" else part("ready", c.button, c.button_text),
        ask="" if email == "arrived" else part("ask", c.quiet, c.quiet_text),
    )
