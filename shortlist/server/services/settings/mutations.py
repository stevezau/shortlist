"""Transaction-owned settings mutations shared by the browser and assistants.

Validation and the consequence list are computed before writes. Callers persist
that list in the jobs outbox and commit once; no network I/O belongs here.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import HTTPException
from loguru import logger
from sqlalchemy import event
from sqlalchemy.orm import Session

from shortlist.server.catalogs.templates import name_in_language
from shortlist.server.db.models import DEFAULT_SLUG, Collection, User
from shortlist.server.schedule_defaults import DEFAULT_CRONS
from shortlist.server.services import job_catalog, jobs
from shortlist.server.services.audit import add_audit
from shortlist.server.services.email import account, providers
from shortlist.server.services.email.template import WRITE_FIRST
from shortlist.server.services.people import names
from shortlist.server.services.plans.plan import chosen_id
from shortlist.server.services.requests import watchlists
from shortlist.server.services.rows import language as row_language
from shortlist.server.services.rows import poster_service, title_clashes
from shortlist.server.services.settings.validation import (
    audit_change,
    check_settings_change,
    settings_diff,
    stored_value,
)
from shortlist.server.services.setup.plex_reachability import describe_address
from shortlist.server.services.themes import season_changes
from shortlist.server.settings_store import (
    DEFAULTS,
    EMAIL_TEMPLATES,
    PLAN_PROVIDER,
    REDACTED_PLACEHOLDER,
    SECRET_KEYS,
    SettingsStore,
)

#: How many earlier versions of each of the owner's email templates are kept.
_TEMPLATE_VERSIONS = 10


@dataclass(frozen=True)
class SettingsMutation:
    values: dict
    resets: tuple[str, ...]
    changed: dict
    steps: tuple[dict, ...]
    #: The rows a new `row.language` names, the default row included.
    row_renames: tuple[row_language.RowRename, ...] = ()


def _ai_key_destination(get: Callable[[str], object]) -> tuple[str, str]:
    """Where the saved AI key may be sent: the provider, plus the server address for a self-hosted one."""
    provider = str(get("curator.provider") or DEFAULTS["curator.provider"]).lower()
    if provider != "openai_compatible":
        return provider, ""
    url = str(get("curator.openai_base_url") or "")
    return provider, url.strip().rstrip("/")


def ai_key_moves(saved: Callable[[str], object], proposed: Callable[[str], object]) -> bool:
    """Whether ``proposed`` settings would send the saved AI key to another provider or address."""
    return _ai_key_destination(proposed) != _ai_key_destination(saved)


def _mail_destination(get: Callable[[str], object]) -> tuple[str, ...]:
    """Where the saved mail password may be sent, and how."""
    provider = providers.read_provider(get)
    if provider in providers.PRESETS or provider == providers.OUTLOOK:
        return (provider,)
    return str(get("email.server") or "").strip().lower(), str(get("email.port")), str(get("email.security"))


_NO_EMAIL_ACCOUNT = "Connect your email account first, under Settings, Requests, Email."
#: What an email holds. Changed while it is on, they are held to what switching it on needs.
_EMAIL_CONTENT = ("email.count", "email.ready_count", "email.request_in", "email.overseerr_url")


def _require_email_account(proposed: Callable[[str], object], store: SettingsStore) -> None:
    from shortlist.server.services.email.sender import account_connected

    if not account_connected(proposed, store):
        raise HTTPException(status_code=422, detail=_NO_EMAIL_ACCOUNT)


def _require_email_setup(proposed: Callable[[str], object], store: SettingsStore) -> None:
    """Refuse an email that could not be sent, that would hold nothing, or whose button would do nothing."""
    from shortlist.server.services.email.sender import read_config

    cfg = read_config(proposed, signed_in=store.has_secret(account.MICROSOFT_KEY))
    if not (cfg.count or cfg.ready_count):
        detail = "Choose at least one title for the email, under Settings, Requests, Email."
    elif cfg.count and cfg.ask_problem:
        detail = cfg.ask_problem
    elif cfg.connected_as is None:
        detail = _NO_EMAIL_ACCOUNT
    else:
        return
    raise HTTPException(status_code=422, detail=detail)


def _row_names_moved(session: Session, old: str, new: str) -> dict[str, str]:
    """{slug -> the name in their row titles now} for everyone a new ``row.user_name`` renames.

    Everyone, as the rename reads them: a disabled or departed person can still have a row on Plex.
    """
    if old == new:
        return {}
    return {
        user.slug: names.name_for(user, old)
        for user in session.query(User)
        if names.name_for(user, old) != names.name_for(user, new)
    }


def prepare_settings_in_session(
    session: Session, secrets, values: dict, *, resets: tuple[str, ...] = ()
) -> SettingsMutation:
    """Validate a complete update and derive ordered effects without changing any row.

    The assistant's way in. It checks no address: an assistant may set none (`validate_assistant_values`).
    """
    checked = check_settings_change(SettingsStore(session, secrets), values, resets)
    return plan_settings_in_session(session, secrets, checked, resets=resets)


def plan_settings_in_session(
    session: Session, secrets, values: dict, *, resets: tuple[str, ...] = ()
) -> SettingsMutation:
    """The effects of an update that `check_settings_change` has already passed. Changes no row."""
    # These validators also serve the existing browser's connection/probe forms.
    from shortlist.server.services.convergence import (
        cache_invalidate_step,
        log_configure_step,
        nickname_rename_step,
        privacy_sync_step,
        row_rename_step,
        schedule_rebuild_step,
    )

    store = SettingsStore(session, secrets)
    normalized = {}
    reset_keys = set(resets)
    for key, value in values.items():
        if key in SECRET_KEYS and value == REDACTED_PLACEHOLDER:
            continue
        if value is None and key in DEFAULT_CRONS:
            reset_keys.add(key)
        else:
            normalized[key] = value

    def proposed(key: str):
        return DEFAULTS.get(key) if key in reset_keys else normalized.get(key, store.get(key))

    # A saved AI key belongs to the provider and address it was saved for. Moving either without bringing a key
    # clears it, so it is never sent to the new one. `has_secret` first: it never decrypts.
    if (
        not normalized.get("curator.api_key")
        and "curator.api_key" not in reset_keys
        and store.has_secret("curator.api_key")
        and ai_key_moves(store.get, proposed)
    ):
        normalized["curator.api_key"] = ""

    # The same rule for the mail password: moving the provider, server, port or encryption without it clears it.
    if (
        not normalized.get("email.password")
        and "email.password" not in reset_keys
        and store.has_secret("email.password")
        and _mail_destination(store.get) != _mail_destination(proposed)
    ):
        normalized["email.password"] = ""
    news = ("email.on_request", "email.on_ready")
    if any(proposed(key) and not store.get(key) for key in news):
        _require_email_account(proposed, store)
    if proposed("email.enabled") and (
        not store.get("email.enabled") or any(proposed(key) != store.get(key) for key in _EMAIL_CONTENT)
    ):
        _require_email_setup(proposed, store)

    for email in EMAIL_TEMPLATES.values():
        if (
            {email.mode, email.template} & (set(normalized) | reset_keys)
            and proposed(email.mode) == "own"
            and not str(proposed(email.template) or "").strip()
        ):
            wrong = f"Write a template for “{email.name}” first, or choose Standard." if email.name else WRITE_FIRST
            raise HTTPException(status_code=422, detail=wrong)

    if normalized.get("curator.provider") == PLAN_PROVIDER and not chosen_id(store):
        raise HTTPException(status_code=422, detail="Sign in to an AI plan first, under Settings, Connections.")

    default_row = session.query(Collection).filter_by(slug=DEFAULT_SLUG).first()
    old_name = str(store.get("row.name_template") or "")
    name_sent = "row.name_template" in normalized or "row.name_template" in reset_keys
    language = str(proposed("row.language"))
    row_renames: tuple[row_language.RowRename, ...] = ()
    if language != store.get("row.language"):
        row_renames = row_language.renames(session, language)
        translated = name_in_language(old_name, language)
        if not name_sent and translated != old_name:
            normalized["row.name_template"] = translated
            if default_row is not None:
                row_renames += (row_language.RowRename(DEFAULT_SLUG, default_row.build, old_name, translated),)

    changed = settings_diff(store, normalized)
    for key in reset_keys:
        if store.has_row(key):
            # A schedule's stored default is blank, which also reads as "off"; record the time it goes back to.
            built_in = DEFAULT_CRONS.get(key, DEFAULTS.get(key))
            changed[key] = {**audit_change(key, stored_value(store, key), built_in), "reset": True}

    ai_server_keys = {"curator.provider", "curator.openai_base_url"}
    if (
        ai_server_keys & (set(normalized) | reset_keys)
        and proposed("curator.provider") == "openai_compatible"
        and not str(proposed("curator.openai_base_url") or "").strip()
    ):
        raise HTTPException(
            status_code=422, detail="Enter the server URL to use a local or OpenAI-compatible AI provider."
        )

    new_name = str(proposed("row.name_template") or "")
    if name_sent and new_name and new_name != old_name:
        clashes = title_clashes.rows_titled_from(
            session,
            new_name,
            secrets=secrets,
            exclude_slug=DEFAULT_SLUG,
            build="per_person",
            media=default_row.media if default_row else "both",
            library_keys=default_row.library_keys if default_row else [],
        )
        if clashes:
            raise HTTPException(
                status_code=422, detail="The proposed row name conflicts with another row in the same library."
            )

    was_called = _row_names_moved(session, str(store.get(names.ROWS_KEY)), str(proposed(names.ROWS_KEY)))
    steps = []
    if bool(proposed("privacy.hide_shared_from_disabled")) != bool(store.get("privacy.hide_shared_from_disabled")):
        steps.append(privacy_sync_step("the shared-row privacy setting changed"))
    if proposed("privacy.group_labels") != store.get("privacy.group_labels"):
        steps.append(privacy_sync_step("the group labels setting changed"))
    if new_name != old_name:
        steps.append(
            row_rename_step(
                DEFAULT_SLUG,
                build=default_row.build if default_row else "per_person",
                new_template=new_name,
                old_template=old_name,
                # A name nobody sent changed with the language.
                scope="settings.rename" if name_sent else "settings.language",
                old_display_names=was_called,
            )
        )
    steps.extend(
        row_rename_step(
            rename.slug,
            build=rename.build,
            new_template=rename.new,
            old_template=rename.old,
            scope="settings.language",
            old_display_names=was_called,
        )
        for rename in row_renames
        if rename.slug != DEFAULT_SLUG
    )
    # After the row renames, which look for the old names themselves when both change at once.
    if was_called:
        steps.append(nickname_rename_step(was_called))
    if set(changed) & set(DEFAULT_CRONS):
        steps.append(schedule_rebuild_step())
    if "log.level" in changed:
        steps.append(log_configure_step(proposed("log.level")))
    if set(changed) & {"plex.url", "plex.token"}:
        steps.append(cache_invalidate_step())
    return SettingsMutation(normalized, tuple(sorted(reset_keys)), changed, tuple(steps), row_renames)


def save_settings_in_session(
    session: Session, secrets, values: dict, *, resets: tuple[str, ...] = (), actor: dict
) -> tuple[SettingsMutation, bool]:
    """Save an update that `check_settings_change` has passed, with its audit entry and its queued follow-up.

    The caller has opened the transaction for writing. It commits, then runs `apply_local_steps`.

    Returns:
        The change, and whether a job was queued for it.
    """
    from shortlist.server.services.convergence import queue_convergence_in_session

    mutation = plan_settings_in_session(session, secrets, values, resets=resets)
    apply_settings_in_session(session, secrets, mutation)
    if mutation.changed:
        add_audit(session, "settings.change", "info", changed=mutation.changed, actor=actor)
    job = None
    if mutation.steps:
        job = queue_convergence_in_session(session, list(mutation.steps), domain="settings")
    return mutation, job is not None


def _keep_template(store: SettingsStore, versions_key: str, template: str) -> None:
    """Put a replaced email template on its list of earlier versions, in the caller's transaction."""
    versions = store.get(versions_key) or []
    if versions and versions[0]["template"] == template:
        return
    newest = {"saved_at": datetime.now(UTC).isoformat(timespec="seconds"), "template": template}
    store.set_in_transaction(versions_key, [newest, *versions][:_TEMPLATE_VERSIONS])


def apply_settings_in_session(session: Session, secrets, mutation: SettingsMutation) -> None:
    """Apply a validated change, leaving commit and the change's `steps` to the caller.

    The request card rewrite is queued here, in the caller's transaction: it is its own job, not a step, because
    steps hold the Plex writer lock and this only waits on TMDB.
    """
    store = SettingsStore(session, secrets)
    watchlist_mode = watchlists.effective_mode(store.get)
    language = store.get("row.language")
    old_name = str(store.get("row.name_template") or "")
    old_templates = {email: str(store.get(email.template) or "") for email in EMAIL_TEMPLATES.values()}
    for key, value in mutation.values.items():
        store.set_in_transaction(key, value)
    for key in mutation.resets:
        store.unset_in_transaction(key)
    for email, old_template in old_templates.items():
        if old_template and old_template != store.get(email.template):
            _keep_template(store, email.versions, old_template)
    watchlists.mode_changed_in_session(session, secrets, watchlist_mode, watchlists.effective_mode(store.get))
    if "row.name_template" in mutation.changed:
        default_row = session.query(Collection).filter_by(slug=DEFAULT_SLUG).first()
        if default_row is not None:
            poster_service.follow_name(default_row, old_name, str(store.get("row.name_template") or ""))
    if "row.language" in mutation.changed:
        spoken = str(store.get("row.language"))
        row_language.rename_in_session(session, spoken, mutation.row_renames)
        titles = season_changes.use_language_in_session(session, secrets, language)
        row_language.reject_clashes(session, secrets, spoken, mutation.row_renames, titles)
    if "requests.display_language" in mutation.changed:
        jobs.enqueue_in_session(session, "requests.card_text", max_attempts=job_catalog.CARD_TEXT_ATTEMPTS)
    if "plex.url" in mutation.changed:
        description = describe_address(str(store.get("plex.url") or ""))
        pending = True

        def after_commit(_session: Session) -> None:
            if pending:
                logger.info("settings: the Plex address is now {}", description)

        def after_rollback(_session: Session) -> None:
            nonlocal pending
            pending = False

        # The caller owns the transaction; a rolled-back proposal must not announce a new address.
        event.listen(session, "after_commit", after_commit, once=True)
        event.listen(session, "after_rollback", after_rollback, once=True)
