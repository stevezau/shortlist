"""The stored plan of an assistant change, in words the owner can approve.

Built each time the review page is opened and never saved: the plan's summary, requirements and effects are
covered by the content hash an approval is checked against. A field with no wording here still gets a line
of its own, so nothing the owner is approving is left out.
"""

from __future__ import annotations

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
    Capability.AI_GENERATE: "spend money at your AI provider",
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
    "user.nickname_rename": "Renames rows on Plex to use the new nickname.",
    "rows.visibility": "Shows or hides rows on Plex to match their schedules.",
    "row.rename": "Renames {row} on Plex.",
    "row.reconcile": "Adds or removes the Plex collections of {row} to match.",
    "poster.reset": "Replaces the poster of {row} on Plex.",
    "schedule.rebuild": "Reloads the schedule of timed jobs.",
    "log.configure": "Changes how much is written to the log.",
    "cache.invalidate": "Reads your Plex libraries again.",
}

#: A new row's settings, where the field's own name would not tell the owner what it is.
_ROW_WORDS = {
    "library_keys": "libraries",
    "build": "made for",
    "media": "kind of title",
    "size": "titles in the row",
    "enabled": "switched on",
    "candidate_sources": "where picks come from",
    "agent_prompt": "what the AI is asked for",
    "season_lead_days": "days shown before the season",
    "season_after_days": "days shown after the season",
}
_ROW_VALUES = {
    "build": {"shared": "everyone, one list", "per_person": "each person, their own list"},
    "media": {"movie": "movies", "show": "shows", "both": "movies and shows"},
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


def _diff_lines(diff: dict, names: _Names) -> list[str]:
    lines = []
    for key, change in diff.items():
        label = names.request(key) if str(key).isdigit() else names.settings.get(key, _words(key))
        # Settings are recorded as from/to, rows and people as before/after.
        ends = next((pair for pair in _DIFF_ENDS if isinstance(change, dict) and set(pair) <= change.keys()), None)
        if ends:
            old, new = ends
            if key in SECRET_KEYS and change[new] == SECRET_CLEARED:
                text = SECRET_CLEARED
            else:
                text = f"from {_plain(change[old])} to {_plain(change[new])}"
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
        if key == "library_keys":
            value = [names.library(section_key) for section_key in value]
        value = _ROW_VALUES.get(key, {}).get(value, value) if isinstance(value, str) else value
        lines.append(_line(_ROW_WORDS.get(key, _words(key)), value))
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
                after.append(_line("runs on the schedule", value["recurring_schedule"]))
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
        "request_sends": "Can send requests to your download apps when it runs.",
    }
    lines = [sentence for key, sentence in said.items() if effects.get(key)]
    if effects.get("destinations"):
        lines.append(_line("sends to", effects["destinations"]))
    if effects.get("budget_notice"):
        lines.append(str(effects["budget_notice"]))
    rest = {key: value for key, value in effects.items() if key not in (*said, "destinations", "budget_notice")}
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
