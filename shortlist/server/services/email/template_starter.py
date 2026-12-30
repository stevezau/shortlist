"""The template an owner starts from: a short copy of the standard email that a person can read and change."""

from __future__ import annotations

from string import Template

from shortlist.server.services.email.message import FULL, IMAGE_POSITIONS, Design

_PART = Template("""    {% if $part %}
    <div style="background:$panel;border-radius:12px;overflow:hidden;margin:0 0 18px">
      {% if ${part}_title %}<h2 style="margin:0;padding:11px 18px;font-size:18px;background:$head">{{\
 ${part}_title }}</h2>{% endif %}
      <div style="padding:14px 18px 2px;color:$muted">
        {{ ${part}_text }}
        {% for t in $part %}
        <table width="100%" cellpadding="0" cellspacing="0" style="border-top:1px solid $rule">
          <tr>
            <td width="96" valign="top" style="padding:16px 14px 16px 0">
              {% if t.poster %}<img src="{{ t.poster }}" width="96" alt="" style="display:block;\
border-radius:6px">{% endif %}
            </td>
            <td valign="top" style="padding:16px 0">
              <b style="color:$text;font-size:16px">{{ t.title }}{% if t.year %} ({{ t.year }}){% endif\
 %}</b><br>
              {% if t.kind %}<span style="background:$chip;color:$chip_text;border-radius:5px;padding:2px 7px;\
font-size:12px;font-weight:bold">{{ t.kind }}</span>{% endif %}
              <span style="font-size:13px">{{ t.genres }}</span>
              {% if t.about %}<p style="margin:7px 0 0;color:$text">{{ t.about }}</p>{% endif %}
              {% if t.why %}<p style="margin:7px 0 0;font-size:13px">{{ t.why }}</p>{% endif %}
              <p style="margin:12px 0 0">
                <a href="{{ t.link }}" style="display:inline-block;background:$button;color:$button_text;\
border-radius:8px;padding:9px 15px;font-weight:bold;text-decoration:none">{{ t.button }}</a>
                {% if t.imdb %}<a href="{{ t.imdb }}" style="margin-left:12px;color:$muted;\
font-size:13px;white-space:nowrap">More on IMDb</a>{% endif %}
              </p>
            </td>
          </tr>
        </table>
        {% endfor %}
      </div>
    </div>
    {% endif %}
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
</head>
<body style="margin:0;padding:16px;background:$page;color:$text;font:15px/1.5 Arial,Helvetica,sans-serif">
<div style="max-width:560px;margin:0 auto;background:$card;border-radius:14px;overflow:hidden">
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


def starter(design: Design) -> str:
    """The template "Start from Standard" copies in.

    Args:
        design: The saved look. Its colours, button colours and image place are written into the text.

    Returns:
        A template that passes `template.check`.
    """
    c = design.palette
    colours = {
        "page": c.page,
        "card": c.card,
        "text": c.text,
        "muted": c.muted,
        "panel": c.panel,
        "head": c.panel_head,
        "rule": c.panel_rule,
        "chip": c.panel_chip,
        "chip_text": c.chip_text,
    }
    position = design.image_position if design.image_position in IMAGE_POSITIONS else FULL
    return _PAGE.substitute(
        colours,
        banner=_BANNER if position == FULL else "",
        logo="" if position == FULL else _LOGO.substitute(position=position),
        ready=_PART.substitute(colours, part="ready", button=c.button, button_text=c.button_text),
        ask=_PART.substitute(colours, part="ask", button=c.quiet, button_text=c.quiet_text),
    )
