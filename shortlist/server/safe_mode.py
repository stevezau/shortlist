"""Global safe-mode: SHORTLIST_DRY_RUN forces every Plex-touching action and request send to write nothing.

For a demo or test instance pointed at a real Plex server. When set, runs, the manual row
delete/rename/poster-reset/disable-user reconciles, sends from the request inbox, AND uninstall all become
previews. The app builds its clients and logs the would-be changes, never mutates Plex/plex.tv, and asks
Radarr, Sonarr and Overseerr for nothing.
"""

from __future__ import annotations

import os

_TRUTHY = frozenset({"1", "true", "yes", "on"})
_FALSY = frozenset({"0", "false", "no", "off", ""})


def force_dry_run() -> bool:
    """True when ``SHORTLIST_DRY_RUN`` is set to a recognized truthy value."""
    return os.environ.get("SHORTLIST_DRY_RUN", "").strip().lower() in _TRUTHY


def misconfigured_dry_run() -> str | None:
    """The raw value if ``SHORTLIST_DRY_RUN`` is neither a recognized on nor off value, else None.

    A safety toggle that fails open on a typo ('tru', 'enabled') would leave an operator who believed
    the server protected taking live writes — so a caller (boot) can surface this instead."""
    raw = os.environ.get("SHORTLIST_DRY_RUN")
    if raw is None or raw.strip().lower() in _TRUTHY | _FALSY:
        return None
    return raw
