"""Seeds runs, rows on Plex and the plex.tv roster for the privacy status tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from fastapi.testclient import TestClient

from shortlist.engine.models import OwnedRow
from shortlist.server.db.models import Run


def _roster(monkeypatch, filters_by_user: dict[str, dict[str, str]], ids: dict[str, int] | None = None) -> None:
    """What plex.tv reports for every account, right now. Shared + Home users only — `list_users`
    never returns the owner, which is why the owner row is added by the endpoint."""
    from shortlist.server.services import privacy_status

    ids = ids or {}
    users = [
        SimpleNamespace(username=name, id=ids.get(name, 1000 + i), filters=filters)
        for i, (name, filters) in enumerate(filters_by_user.items())
    ]
    monkeypatch.setattr(
        privacy_status, "_plextv_client", lambda _store, _mid: SimpleNamespace(list_users=lambda: users)
    )


def _rows_on_plex(
    monkeypatch,
    slugs: list[str],
    *,
    marked_but_unlabelled: int = 0,
    shared: tuple[str, ...] = (),
    library_types: set[str] | None = None,
) -> None:
    """The per-person rows that exist on the PMS right now.

    `owned_row_surfaces` is NOT optional on this fake. `existing_row_labels` only consults it when
    the label read came back EMPTY — so a fake without it raised `AttributeError` inside the
    fail-safe's own `except`, and every test passing `[]` silently got `rows_error` set instead of
    the "no rows exist" answer it meant to set up. That made the one branch behind the SPA's "there's
    nothing for anyone to hide" banner unreachable from any test. A fake must be no easier than the
    real server; here it was harder, in the direction that hides a bug.
    """
    from shortlist.server.services import privacy_status

    owned = {slug: OwnedRow(label=f"shortlist_{slug}", section_types=set(library_types or ())) for slug in slugs}
    owned |= {f"_shared_{slug}": OwnedRow(label=f"shortlist__shared_{slug}") for slug in shared}
    # Every collection of ours carries the title marker, shared rows included.
    surfaces = [{"label": row.label, "marked": True} for row in owned.values()]
    surfaces += [{"label": "", "marked": True}] * marked_but_unlabelled
    monkeypatch.setattr(
        privacy_status,
        "_plex_client",
        lambda _store: SimpleNamespace(
            owned_collections=lambda: owned,
            owned_row_surfaces=lambda flags=False: surfaces,
        ),
    )


def _finished_run(client: TestClient, *, stats: dict, minutes_ago: int) -> int:
    with client.app.state.sessions() as session:
        run = Run(
            status="ok",
            trigger="manual",
            started_at=datetime.now(UTC) - timedelta(minutes=minutes_ago),
            finished_at=datetime.now(UTC) - timedelta(minutes=minutes_ago),
            stats=stats,
        )
        session.add(run)
        session.commit()
        return run.id
