"""The webhook the notification tests send to, and the settings that switch it on."""

from __future__ import annotations

from shortlist.server.settings_store import SettingsStore

# A real Discord webhook's shape. The token is the second path segment — which is exactly why the
# PATH is what has to be stripped from any error text, not merely the query string.
WEBHOOK = "https://discord.com/api/webhooks/123456789012345678/AbCdEf-GhIjKl_MnOpQrStUvWxYz0123456789"


def configure(
    sessions, secrets, *, url: str = WEBHOOK, events: list[str] | None = None, enabled: bool = True, **extra
) -> None:
    """Save the webhook settings; `extra` is any further setting by its key."""
    with sessions() as session:
        store = SettingsStore(session, secrets)
        store.set("notify.webhook.enabled", enabled)
        store.set("notify.webhook.url", url)
        if events is not None:
            store.set("notify.webhook.events", events)
        for key, value in extra.items():
            store.set(key, value)
