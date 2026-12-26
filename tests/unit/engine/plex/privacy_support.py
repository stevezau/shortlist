"""What the share-filter tests share: a reading of a filter independent of the parser under test, the group-label
helpers, and the accounts and snapshots `tests.conftest` has no builder for."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import MagicMock
from urllib.parse import unquote

from hypothesis import strategies as st

from shortlist.engine.clients.plextv import PlexTvUser
from shortlist.engine.models import GROUP_BITS, FilterSnapshot, UserType
from shortlist.engine.plex.privacy import row_group_labels, sync_user_restrictions
from tests.conftest import MemorySnapshotStore, make_profile, plextv_user

codes = st.integers(0, 2**GROUP_BITS - 1)


def read_conditions(raw: str) -> list[tuple[str, str, str, set[str]]]:
    """``(separator-before, field, op, values)`` — an independent reading of the filter grammar."""
    if not raw:
        return []
    chunks = re.split(r"([|&])", raw)
    out = []
    for i in range(0, len(chunks), 2):
        sep = chunks[i - 1] if i else "&"
        field, op, rest = re.match(r"^([A-Za-z]+)(!=|=)(.*)$", chunks[i]).groups()
        out.append((sep, field, op, {unquote(v).casefold() for v in re.split(r"%2C|%2c|,", rest) if v}))
    return out


def _holds(condition, item: dict[str, set[str]]) -> bool:
    _sep, field, op, values = condition
    hit = bool({v.casefold() for v in item.get(field, set())} & values)
    return hit if op == "=" else not hit


def visible_left_to_right(raw: str, item: dict[str, set[str]]) -> bool:
    conditions = read_conditions(raw)
    if not conditions:
        return True
    result = _holds(conditions[0], item)
    for condition in conditions[1:]:
        result = (result and _holds(condition, item)) if condition[0] == "&" else (result or _holds(condition, item))
    return result


def visible_or_binds_tighter(raw: str, item: dict[str, set[str]]) -> bool:
    groups: list[list] = []
    for condition in read_conditions(raw):
        if condition[0] == "&" or not groups:
            groups.append([condition])
        else:
            groups[-1].append(condition)
    return all(any(_holds(c, item) for c in group) for group in groups)


def visible_and_binds_tighter(raw: str, item: dict[str, set[str]]) -> bool:
    groups: list[list] = []
    for condition in read_conditions(raw):
        if condition[0] == "|" or not groups:
            groups.append([condition])
        else:
            groups[-1].append(condition)
    return any(all(_holds(c, item) for c in group) for group in groups)


MODELS = (visible_left_to_right, visible_or_binds_tighter)


def titlecase(label: str) -> str:
    """How Plex stores a label."""
    return label[:1].upper() + label[1:]


def hidden_everywhere(raw: str, labels: set[str]) -> bool:
    item = {"label": set(labels)}
    return all(model(raw, item) is False for model in MODELS)


def sync_account(raw: str, *, code, row_groups, stored, own_label=None, raw_tv=None, reread=None, **kw):
    """One group-labelled sync over `raw`, returning the filters plex.tv then holds and the diff.

    `reread` is what the second read before the write finds in both fields; None means unchanged since the roster.
    """
    plextv = MagicMock()
    user = plextv_user(1, "me", filters={"filterMovies": raw, "filterTelevision": raw if raw_tv is None else raw_tv})
    held = user
    if reread is not None:
        held = plextv_user(1, "me", filters={"filterMovies": reread, "filterTelevision": reread})
    plextv.current_user.return_value = held
    result = sync_user_restrictions(
        plextv,
        make_profile("me", account_id=1),
        user,
        stored,
        MemorySnapshotStore(),
        own_label=own_label,
        group_code=code,
        row_groups=row_groups,
        **kw,
    )
    out = dict(held.filters)
    if plextv.update_user_filters.called:
        out.update(plextv.update_user_filters.call_args.args[1])
    return out, result


def coded_row(code):
    return frozenset(label.lower() for label in row_group_labels(code))


def managed_account(movies: str = "", tv: str = "", *, profile: str = "") -> PlexTvUser:
    """A Plex Home account. `restricted` is True either way — that is the whole point of #20: `/api/users` cannot
    tell a parental-controlled account from a plain managed one."""
    account = plextv_user(500, "kid", filters={"filterMovies": movies, "filterTelevision": tv}, home=True)
    return replace(account, user_type=UserType.MANAGED, restricted=True, restriction_profile=profile)


def filter_snapshot(
    account_id: int = 100, username: str = "sarah", filters: dict[str, str] | None = None
) -> FilterSnapshot:
    return FilterSnapshot(
        plex_account_id=account_id,
        username=username,
        taken_at=datetime.now(UTC),
        filters=filters or {"filterMovies": "contentRating!=R"},
    )
