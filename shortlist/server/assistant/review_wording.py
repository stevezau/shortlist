"""The stored plan of an assistant change, in words the owner can approve.

Built each time the review page is opened and never saved: the plan's summary, requirements and effects are
covered by the content hash an approval is checked against. A field with no wording here still gets a line
of its own, so nothing the owner is approving is left out.
"""

from __future__ import annotations

import re
from calendar import day_name
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from shortlist.server.assistant_auth import Capability
from shortlist.server.catalogs.settings import get_settings_catalog
from shortlist.server.db.models import Collection, PickRow, RequestCandidate, User
from shortlist.server.services.rows.models import CollectionIn
from shortlist.server.services.rows.views import row_display_name
from shortlist.server.services.settings.validation import SECRET_CLEARED
from shortlist.server.settings_store import SECRET_KEYS

CAPABILITY_WORDS: dict[str, str] = {
    Capability.INSTANCE_READ: "see how Shortlist is set up",
    Capability.CONFIG_READ: "read settings",
    Capability.CATALOG_READ: "read the lists of settings and templates",
    Capability.PEOPLE_READ: "see people",
    Capability.ACTIVITY_READ: "see runs and activity",
    Capability.CHANGES_PREPARE: "prepare changes",
    Capability.HISTORY_USE: "use watch history",
    Capability.HISTORY_PROVIDERS: "send watch history to your AI provider",
    Capability.HISTORY_EXPORT: "read watch history",
    Capability.ROWS_CREATE: "create rows",
    Capability.ROWS_UPDATE: "change rows",
    Capability.ROWS_ACTIVATE: "turn rows on or off",
    Capability.ROWS_DELETE: "delete rows",
    Capability.AUDIENCES_WRITE: "change who sees a row",
    Capability.THEMES_WRITE: "change themes",
    Capability.SEASONS_WRITE: "change seasons",
    Capability.CONFIG_WRITE: "change settings",
    Capability.PEOPLE_WRITE: "change people",
    Capability.SCHEDULES_WRITE: "change schedules",
    Capability.CONNECTIONS_MANAGE: "manage connections",
    Capability.RUNS_PREVIEW: "preview runs",
    Capability.RUNS_EXECUTE: "start runs",
    Capability.JOBS_CANCEL: "cancel jobs",
    Capability.AI_GENERATE: "use your AI, which can cost money",
    Capability.REQUESTS_READ: "see requests",
    Capability.REQUESTS_MANAGE: "manage requests",
    Capability.REQUESTS_SEND: "send requests to your download apps",
    Capability.MAINTENANCE_EXECUTE: "run maintenance",
    Capability.SECRETS_READ: "read saved keys and passwords",
    Capability.GRANTS_MANAGE: "manage assistant connections",
}

_STEP_WORDS = {
    "privacy.sync": "Updates share filters so each person sees the right rows.",
    "user.cleanup": "Removes {who}'s rows from Plex.",
    "user.hide": "Hides {who}'s rows on Plex.",
    "user.restore": "Shows {who}'s rows on Plex again.",
    "user.nickname_rename": "Renames rows on Plex to use the new name.",
    "rows.visibility": "Shows or hides rows on Plex to match their schedules.",
    "row.rename": "Renames {row} on Plex.",
    "row.reconcile": "Adds or removes the Plex collections of {row} to match.",
    "poster.reset": "Replaces the poster of {row} on Plex.",
    "schedule.rebuild": "Updates the times Shortlist runs.",
    "log.configure": "Changes how much is written to the log.",
    "cache.invalidate": "Reads your Plex libraries again.",
}

#: A row's settings, where the field's own name would not tell the owner what it is.
_ROW_WORDS = {
    "build": "made for",
    "audience": "who gets it",
    "audience_user_ids": "chosen people",
    "enabled": "switched on",
    "schedule": "schedule",
    "size": "titles in the row",
    "media": "kind of title",
    "library_keys": "libraries",
    "sort_order": "place on the Rows page",
    "name_template": "name on Plex",
    "fallback_name": "name for new people",
    "min_watchers": "how many people must have watched a title",
    "request_tag": "tag on titles this row asks for",
    "candidate_sources": "where picks come from",
    "watched_pct": "share of titles they have already watched",
    "defer_rename": "rename on Plex later",
    "dry_run": "dry run",
    "rewatch": "titles to watch again",
    "rewatch_cooldown_days": "days before a finished title can come back",
    "unstarted_only": "only series they haven't started",
    "refresh_days": "days between new titles",
    "idle_hold_days": "days to hold the row for inactive people",
    "recency": "lean towards recent releases",
    "recent_count": "recent watches for AI web search",
    "favourite_count": "favourites for AI web search",
    "older_count": "older watches for AI web search",
    "max_seeds": "recent watches to match",
    "max_runtime": "longest running time in minutes",
    "min_year": "oldest year",
    "max_year": "newest year",
    "min_rating": "lowest rating",
    "cold_start": "fallback for new people",
    "req_min_rating": "lowest rating to request",
    "req_min_votes": "fewest votes to request",
    "req_min_demand": "people who must want a title to request it",
    "req_min_year": "oldest year to request",
    "req_max_year": "newest year to request",
    "req_auto_send": "send requests without asking you",
    "req_auto_min_demand": "people who must want a title to send it without asking you",
    "req_auto_min_rating": "lowest rating to send without asking you",
    "req_max_per_row": "most requests from this row",
    "req_radarr_quality_profile_id": "Radarr quality profile",
    "req_radarr_root_folder": "Radarr folder",
    "req_sonarr_quality_profile_id": "Sonarr quality profile",
    "req_sonarr_root_folder": "Sonarr folder",
    "req_sonarr_monitor": "episodes Sonarr gets",
    "req_season_count": "seasons to request",
    "req_language_mode": "languages to request",
    "req_preferred_languages": "preferred languages",
    "req_skip_library_keys": "libraries that get no requests",
    "req_min_rating_other": "lowest rating to send other languages without asking you",
    "req_auto_user_tag": "tag requests with who they are for",
    "seed_window": "recent watches to take turns between",
    "pick_order": "what order the titles appear in",
    "sorted_by": "who sorts the row",
    "hide_watched": "hide titles each person has watched",
    "popular_days": "days of watching to count",
    "placement": "where it shows for you",
    "placement_friends": "where it shows for everyone else",
    "show_days": "days it shows",
    "hub_anchor": "position on the Recommended shelf",
    "ai_instructions": "AI instructions",
    "sort_title_prefix": "sort title prefix",
    "requests_row": "titles they asked for",
    "requests_window_days": "days a requested title stays",
    "requests_tag_pattern": "your own request tags",
    "requests_early_refresh": "update as soon as a request lands",
    "watchlist_row": "titles from their Watchlist",
    "trailer_row": "titles they can ask for",
    "titles_from": "where its titles come from",
    "season_lead_days": "days shown before the season",
    "season_after_days": "days shown after the season",
    "theme_id": "theme",
    "theme_mode": "kind of AI row",
    "agent_prompt": "what the AI is asked for",
    "agent_scope": "who each AI list is for",
    "agent_tools": "what the AI can look at",
    "agent_history": "watched titles the AI reads",
    "agent_ask_missing": "also ask for titles you don't have",
    "agent_max_steps": "most steps for one AI list",
    "agent_max_searches": "most web searches for one AI list",
    "agent_max_tokens": "most tokens for one AI list",
    "triggers": "refresh when someone watches",
    "trigger_gap_minutes": "fewest minutes between those refreshes",
    "explore_brief": "kinds of lists to pick",
    "theme_days": "days each list or theme lasts",
    "min_titles": "fewest titles to show the row with",
    "refresh_share": "share of titles swapped each time",
    "repeat_cooldown_days": "days before a title can repeat",
    "avoid_rows": "keep out titles already in",
    "ai_paused": "AI paused",
}
_ROW_VALUES = {
    "build": {"shared": "everyone together", "per_person": "each person separately"},
    "media": {"movie": "movies", "show": "shows", "both": "movies and shows"},
    "audience": {"subset": "chosen people"},
    "theme_mode": {
        "fixed": "one list that stays the same",
        "explore": "a theme for each person that changes",
        "agent": "the AI makes a new list every few days",
    },
    "agent_scope": {"person": "each person", "everyone": "the same list for everyone"},
    "agent_tools": {
        "trending": "trending charts",
        "web": "web search",
        "popular": "what people here watch",
        "similar": "similar titles",
        "watchlist": "their Watchlist",
    },
}

_DIFF_ENDS = (("from", "to"), ("before", "after"))

#: Summary fields that say nothing the sections do not already: the heading, ids shown by name elsewhere,
#: and counts of lists that are printed in full.
_SAID_ELSEWHERE = frozenset({"description", "candidate_ids", "count"})


#: Summary fields that are already a sentence for the owner.
_SENTENCES = frozenset(
    {
        "recurring_policy",
        "quota_policy",
        "billing",
        "retry_policy",
        "delivery",
        "library_scope",
        "theme_reference",
        "provider_managed_search_notice",
    }
)


#: Each way cron writes a day, as its place in a week that starts on Monday. Cron counts Sunday as 0 and as 7.
_CRON_DAYS = {str(day): (day - 1) % 7 for day in range(8)} | {name[:3].lower(): i for i, name in enumerate(day_name)}


def _words(key: str) -> str:
    return str(key).replace("_", " ").replace(".", " ")


def _plain(value: Any) -> str:
    if value is None or value == "" or value == [] or value == {}:
        return "none"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, list | tuple):
        return ", ".join(_plain(item) for item in value)
    if isinstance(value, dict):
        return ", ".join(f"{_words(key)} {_plain(item)}" for key, item in value.items())
    return str(value)


def _line(label: str, value: Any) -> str:
    return f"{label[:1].upper()}{label[1:]}: {_plain(value)}"


def _when(cron: str) -> str | None:
    """A row's cron schedule as "every day at 3:30 AM", or None when it isn't one time on days it can name.

    Worded like `describeCron` in web/src/lib/cron.ts, which says the same schedule on the Rows page.
    """
    match = re.fullmatch(r"(\d{1,2}) (\d{1,2}) \* \* (\S+)", cron.strip())
    if match is None:
        return None
    minute, hour, days = int(match[1]), int(match[2]), _which_days(match[3].lower())
    if minute > 59 or hour > 23 or days is None:
        return None
    return f"{days} at {hour % 12 or 12}:{minute:02d} {'AM' if hour < 12 else 'PM'}"


def _which_days(field: str) -> str | None:
    """A cron's day-of-week field in words, or None for a range or step other than Monday to Friday."""
    if field == "*":
        return "every day"
    if field in ("1-5", "mon-fri"):
        return "every weekday"
    days = {_CRON_DAYS.get(token) for token in field.split(",")}
    if None in days:
        return None
    *others, last = [day_name[day] for day in sorted(days)]
    return f"every {', '.join(others)} and {last}" if others else f"every {last}"


class _Names:
    """What the ids and slugs in a plan are called on screen. Anything since deleted keeps its id."""

    def __init__(self, session: Session) -> None:
        self._session = session
        rows = session.scalars(select(Collection)).all()
        self.rows = {row.id: row_display_name(session, row) for row in rows}
        self.rows_by_slug = {row.slug: self.rows[row.id] for row in rows}
        people = session.scalars(select(User)).all()
        self.people = {user.id: user.display_name for user in people}
        self.people_by_slug = {user.slug: user.display_name for user in people}
        self.settings = {setting.key: setting.label for setting in get_settings_catalog()}

    def row(self, row_id: Any) -> str:
        return self.rows.get(row_id, f"row {row_id}")

    def person(self, person_id: Any) -> str:
        return self.people.get(person_id, f"person {person_id}")

    def friendly(self, value: Any) -> Any:
        """``value`` with every ``row_id`` and ``person_id`` inside it replaced by the name."""
        if isinstance(value, list | tuple):
            return [self.friendly(item) for item in value]
        if not isinstance(value, dict):
            return value
        by_id = {"row_id": ("row", self.row), "person_id": ("person", self.person)}
        return dict(
            (by_id[key][0], by_id[key][1](item)) if key in by_id else (key, self.friendly(item))
            for key, item in value.items()
        )

    def library(self, section_key: Any) -> str:
        """The library's name on its newest pick, the only place it is kept."""
        newest = select(PickRow.library).where(PickRow.section_key == str(section_key)).order_by(PickRow.id.desc())
        return self._session.scalar(newest.limit(1)) or f"library {section_key}"

    def request(self, candidate_id: Any) -> str:
        found = self._session.get(RequestCandidate, int(candidate_id)) if str(candidate_id).isdigit() else None
        return found.title if found else f"request {candidate_id}"


def _row_value(key: str, value: Any, names: _Names) -> Any:
    """A row setting's value as the owner knows it."""
    if key in ("library_keys", "req_skip_library_keys"):
        return [names.library(section_key) for section_key in value or []]
    if key == "audience_user_ids":
        return [names.person(person_id) for person_id in value or []]
    if key == "avoid_rows":
        return [names.rows_by_slug.get(slug, slug) for slug in value or []]
    if key == "schedule":
        return (_when(value) or value) if value else value
    if key == "show_days":
        return [day_name[day - 1] for day in value or []]
    words = _ROW_VALUES.get(key, {})
    if isinstance(value, list):
        return [words.get(item, item) if isinstance(item, str) else item for item in value]
    return words.get(value, value) if isinstance(value, str) else value


def _diff_lines(diff: dict, names: _Names) -> list[str]:
    lines = []
    for key, change in diff.items():
        label = (
            names.request(key) if str(key).isdigit() else names.settings.get(key) or _ROW_WORDS.get(key, _words(key))
        )
        # Settings are recorded as from/to, rows and people as before/after.
        ends = next((pair for pair in _DIFF_ENDS if isinstance(change, dict) and set(pair) <= change.keys()), None)
        if ends:
            new = ends[1]
            if key in SECRET_KEYS and change[new] == SECRET_CLEARED:
                text = SECRET_CLEARED
            else:
                was, now = (_plain(_row_value(key, change[end], names)) for end in ends)
                text = f"from {was} to {now}"
            rest = {name: value for name, value in change.items() if name not in ends}
            if rest.pop("reset", False):
                text += " (back to the default)"
            if rest:
                text += f" ({_plain(rest)})"
            lines.append(f"{label[:1].upper()}{label[1:]}: {text}.")
        else:
            lines.append(_line(label, names.friendly(change)))
    return lines


def _is_new_row(diff: dict) -> bool:
    return {"name", "build", "library_keys"} <= diff.keys() and all(
        isinstance(change, dict) and "after" in change and change.get("before") is None for change in diff.values()
    )


def _new_row_lines(diff: dict, names: _Names) -> list[str]:
    """What sets this row apart from a plain new one. Its plan carries every setting a row has."""
    plain = CollectionIn(name="new").model_dump()
    lines = []
    for key, change in diff.items():
        value = change["after"]
        if key != "enabled" and key in plain and value == plain[key]:
            continue
        lines.append(_line(_ROW_WORDS.get(key, _words(key)), _row_value(key, value, names)))
    return [*lines, "Every other setting is the default for a new row."]


def _summary_lines(summary: dict, names: _Names) -> tuple[list[str], list[str]]:
    """``(what changes, what happens next)`` from a plan's summary."""
    change: list[str] = []
    after: list[str] = []
    for key, value in summary.items():
        if key in _SAID_ELSEWHERE or value is None:
            continue
        if key == "configuration_diff":
            change += _new_row_lines(value, names) if _is_new_row(value) else _diff_lines(value, names)
        elif key in ("theme", "row") and isinstance(value, dict):
            inner_change, inner_after = _summary_lines(value, names)
            heading = str(value.get("description", _words(key)))
            change += [heading, *inner_change]
            after += inner_after
        elif key in ("row_ids", "affected_row_ids"):
            change.append(_line("rows", [names.row(row_id) for row_id in value]))
        elif key == "person_ids":
            change.append(_line("people", [names.person(person_id) for person_id in value]))
        elif key == "person_id":
            change.append(_line("person", names.person(value)))
        elif key == "unchanged_candidate_ids":
            if value:
                change.append(_line("left as they are", [names.request(item) for item in value]))
        elif key == "titles":
            for entry in value:
                target = entry["target"]
                address = f" at {target['destination']}" if target.get("destination") else ""
                change.append(f"Sends {entry['title']['title']} to {target['service'].title()}{address}.")
        elif key == "destinations" and "titles" in summary:
            continue  # each title's line names its own
        elif key == "dry_run":
            change.append("Dry run: nothing is written to Plex." if value else "A real run: it writes to Plex.")
        elif key == "declared_effects":
            after += list(dict.fromkeys(effect["description"] for effect in value))
        elif key == "future_scope":
            if value.get("includes_future_people"):
                after.append("People you add later are included.")
            if value.get("includes_future_libraries"):
                after.append("Libraries you add later are included.")
            if value.get("recurring_schedule"):
                cron = value["recurring_schedule"]
                when = _when(cron)
                after.append(f"Runs {when}." if when else _line("runs on the schedule", cron))
        elif key == "future_effects":
            after += _future_effect_lines(value)
        elif key == "ownership_evidence":
            after.append(str(value.get("scope", "")) or _line("checked against", value))
            rest = {name: item for name, item in value.items() if name not in ("kind", "scope")}
            after += [_line(_words(name), item) for name, item in rest.items()]
        elif key == "recurring_external_effects":
            if value:
                after.append("It can keep spending at your AI provider or sending requests on a schedule.")
        elif key == "provider_generation":
            after.append("Uses your AI provider." if value else "Does not use your AI provider.")
        elif key == "protected_maintenance":
            continue  # an internal marker: the lines above say what the maintenance does
        elif key == "setup_readiness":
            after.append("Setup is checked again before it is marked complete.")
        elif key in _SENTENCES:
            after.append(str(value))
        else:
            change.append(_line(_words(key), names.friendly(value)))
    return change, after


def _future_effect_lines(effects: dict) -> list[str]:
    said = {
        "plex_delivery": "Writes the row to Plex when it runs.",
        "provider_generation": "Uses your AI provider when it runs.",
        "chatgpt_plan": "Uses your AI plan when it runs.",
        "request_sends": "Can send requests to your download apps when it runs.",
    }
    lines = [sentence for key, sentence in said.items() if effects.get(key)]
    if effects.get("destinations"):
        lines.append(_line("sends to", effects["destinations"]))
    if effects.get("budget_notice"):
        lines.append(str(effects["budget_notice"]))
    # `first_delivery` words the card's "Done" line; `plex_delivery` already says it here.
    handled = (*said, "destinations", "budget_notice", "first_delivery")
    rest = {key: value for key, value in effects.items() if key not in handled}
    return lines + [_line(_words(key), value) for key, value in rest.items()]


def _access_lines(requirements: dict, names: _Names) -> list[str]:
    lines: list[str] = []
    later = {
        "dynamic_rows": "Rows you add later, too.",
        "dynamic_audience": "People you add later, too.",
        "dynamic_libraries": "Libraries you add later, too.",
    }
    for key, value in requirements.items():
        # Every plan on this page needs the owner's approval or has asked for it, so that flag says nothing.
        if key == "requires_approval" or value is None or value is False or value == [] or value == ():
            continue
        if key == "capabilities":
            lines.append(_line("lets the assistant", [CAPABILITY_WORDS.get(item, item) for item in value]))
        elif key == "row_ids":
            lines.append(_line("rows", [names.row(row_id) for row_id in value]))
        elif key == "person_ids":
            lines.append(_line("people", [names.person(person_id) for person_id in value]))
        elif key in later:
            lines.append(later[key])
        elif key == "library_keys":
            lines.append(_line("Plex libraries", [names.library(section_key) for section_key in value]))
        elif key == "setting_groups":
            lines.append(_line("settings areas", [_words(item) for item in value]))
        elif key == "destination_ids":
            lines.append(_line("sends to", list(value)))
        elif key == "batch_size":
            lines.append(_line("items changed at once, at most", value))
        elif key == "provider_calls":
            lines.append(_line("paid AI or search requests, at most", value))
        else:
            lines.append(_line(_words(key), value))
    return lines


def _effect_lines(effects: list[dict], names: _Names) -> list[str]:
    lines: list[str] = []
    for effect in effects:
        kind, payload = effect.get("kind"), effect.get("payload") or {}
        if kind == "assistant.converge":
            for step in payload.get("steps", []):
                args = step.get("payload") or {}
                slug = str(args.get("slug") or "")
                sentence = _STEP_WORDS.get(step["kind"])
                if sentence is None:
                    lines.append(_line(_words(step["kind"]), args))
                    continue
                text = sentence.format(
                    who=names.people_by_slug.get(slug, slug), row=names.rows_by_slug.get(slug, slug or "the row")
                )
                lines.append(f"{text} (dry run, nothing is written)" if args.get("dry_run") else text)
        elif kind == "assistant.request_send":
            lines.append("Sends the titles listed above. Each is sent once.")
        elif kind == "assistant.run":
            lines.append("Queues one run.")
        elif kind == "sync.users":
            lines.append("Reads your Plex accounts and updates people, share filters and rows to match.")
        else:
            lines.append(_line(_words(str(kind)), payload))
    return list(dict.fromkeys(lines))


def review_lines(session: Session, summary: dict, requirements: dict, effects: list[dict]) -> dict[str, list[str]]:
    """The review page's three lists: what changes, what it may touch, and what happens next."""
    names = _Names(session)
    change, after = _summary_lines(summary, names)
    return {
        "change": change,
        "access": _access_lines(requirements, names),
        "after": _effect_lines(effects, names) + after,
    }
