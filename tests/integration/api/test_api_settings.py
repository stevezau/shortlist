"""API contract tests: settings validation, the settings API, settings that trigger real Plex work,
and repointing at another server."""

from __future__ import annotations

import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from shortlist.engine.clients.arr import ArrError
from shortlist.engine.clients.search import EXA_SEARCH_TYPES
from shortlist.engine.curator.base import CuratorError
from shortlist.server.db.models import Job, Setting, User
from shortlist.server.services import job_catalog, jobs
from shortlist.server.services.settings.connection_checks import TESTABLE_SERVICES
from shortlist.server.services.settings.connection_results import TESTED_SERVICE
from shortlist.server.settings_store import PRIVATE_KEYS, REDACTED_PLACEHOLDER, SECRET_KEYS, SettingsStore
from tests.integration.api.api_plex_support import stand_in_plex_client
from tests.log_support import captured_messages


def _web_search_fails(self, profile, seeds, k, **_kwargs):
    raise CuratorError("BadRequestError")


class TestRequestCardLanguage:
    def _queued(self, client: TestClient) -> list[int]:
        """The attempts each queued rewrite is allowed."""
        with client.app.state.sessions() as session:
            return [job.max_attempts for job in session.query(Job).filter(Job.kind == "requests.card_text")]

    def test_only_a_language_and_region_code_is_accepted(self, client: TestClient):
        assert client.put("/api/settings", json={"values": {"requests.display_language": "de-DE"}}).status_code == 200
        for refused in ("de", "german", "de-DE\n"):
            resp = client.put("/api/settings", json={"values": {"requests.display_language": refused}})
            assert resp.status_code == 422, f"{refused!r} was accepted"

    # The privacy setting queues a share-filter pass, and a save that changes only that waits for it.
    @pytest.mark.parametrize("alongside", [{}, {"privacy.hide_shared_from_disabled": False}])
    def test_a_change_queues_the_rewrite_once_without_waiting_for_it(
        self, client: TestClient, monkeypatch, alongside: dict
    ):
        drained: list[str] = []

        async def awaited(state, reason):
            drained.append("awaited")

        monkeypatch.setattr(jobs, "drain_now", awaited)
        monkeypatch.setattr(jobs, "drain_in_background", lambda state, reason: drained.append("background"))
        change = {"values": {"requests.display_language": "de-DE", **alongside}}

        assert client.put("/api/settings", json=change).status_code == 200
        assert client.put("/api/settings", json=change).status_code == 200

        # Nothing else queues it again, so it has to outlast a TMDB outage.
        assert self._queued(client) == [job_catalog.CARD_TEXT_ATTEMPTS]
        assert drained == ["background"]


class TestSettingsValidation:
    """PUT /api/settings validated the KEY but never the VALUE, so any non-UI client could push a
    value the engine then choked on — or, worse, one that quietly disabled a safety rule."""

    def test_the_plextv_throttle_floor_accepts_zero_and_rejects_out_of_range(self, client: TestClient):
        # `plextv.throttle_s` is now the FLOOR (min seconds) between plex.tv writes: 0 = as fast as
        # plex.tv accepts, safe because the client backs off adaptively on a 429 (rule 6). So 0 is
        # valid now — it's no longer an "off switch". Out-of-range values are still refused.
        assert client.put("/api/settings", json={"values": {"plextv.throttle_s": 0}}).status_code == 200
        assert client.put("/api/settings", json={"values": {"plextv.throttle_s": 2.5}}).status_code == 200
        assert client.put("/api/settings", json={"values": {"plextv.throttle_s": -1}}).status_code == 422
        assert client.put("/api/settings", json={"values": {"plextv.throttle_s": 61}}).status_code == 422

    def test_the_default_row_title_cannot_use_a_season(self, client: TestClient):
        """It titles the default row, which follows no season, so `{season}` would never be filled and the
        row would stop being built for everyone (discussion #124)."""
        resp = client.put("/api/settings", json={"values": {"row.name_template": "{season_emoji} {season} picks"}})
        assert resp.status_code == 422, resp.text

    def test_the_sonarr_monitor_mode_accepts_only_the_modes_shortlist_offers(self, client: TestClient):
        # Sonarr 400s the whole add on a monitor value it doesn't know, so a typo saved here would
        # surface a fortnight later as shows that never arrived — with nothing on screen to explain it.
        for offered in ("all", "firstSeason", "lastSeason", "pilot", "none"):
            resp = client.put("/api/settings", json={"values": {"requests.sonarr.monitor": offered}})
            assert resp.status_code == 200, f"{offered}: {resp.text}"

        # The accepted set is a SUBSET of Sonarr's enum, so these are refused even though Sonarr
        # itself would take them. `future`/`existing`/`recent` monitor nothing at all on a show the
        # server doesn't have yet (measured on Sonarr 4.0.19: 0 of 162 episodes), which is what
        # `none` says plainly; `missing` is the opposite — with nothing on disk it measured
        # identically to `all` (156/162), so it is `all` under a name suggesting restraint; `skip`
        # and `monitorSpecials` are internal / season-0 only. Accepting any of them would put a mode
        # in the DB that no screen can show or undo.
        for refused in ("recent", "future", "existing", "missing", "skip", "monitorSpecials", "first season"):
            resp = client.put("/api/settings", json={"values": {"requests.sonarr.monitor": refused}})
            assert resp.status_code == 422, f"{refused} was accepted"

    def test_the_season_count_accepts_one_to_ninety_nine(self, client: TestClient):
        for offered in (1, 2, 99):
            resp = client.put("/api/settings", json={"values": {"requests.season_count": offered}})
            assert resp.status_code == 200, f"{offered}: {resp.text}"
        # 2.5 and True as well: `int()` accepts both, so a bounds check alone stored 2.5 — which the run
        # read as 2 and the settings screen showed as 1.
        for refused in (0, 100, -3, "many", None, 2.5, True, "2"):
            resp = client.put("/api/settings", json={"values": {"requests.season_count": refused}})
            assert resp.status_code == 422, f"{refused!r} was accepted"

    def test_the_language_mode_accepts_only_the_modes_shortlist_offers(self, client: TestClient):
        for offered in ("any", "prefer", "only"):
            resp = client.put("/api/settings", json={"values": {"requests.language_mode": offered}})
            assert resp.status_code == 200, f"{offered}: {resp.text}"
        for refused in ("english_only", "prefer_english", "en", "", "ANY"):
            resp = client.put("/api/settings", json={"values": {"requests.language_mode": refused}})
            assert resp.status_code == 422, f"{refused} was accepted"

    def test_preferred_languages_must_be_iso_639_1_codes(self, client: TestClient):
        """A code that isn't two letters matches no title's `original_language`, so every title on the
        server would silently reclassify as "other" and take the higher bar — the feature appearing to
        misbehave, with nothing on screen to connect it to the typo that caused it."""
        assert client.put("/api/settings", json={"values": {"requests.preferred_languages": ["en"]}}).status_code == 200
        assert (
            client.put("/api/settings", json={"values": {"requests.preferred_languages": ["en", "ja"]}}).status_code
            == 200
        )
        # Empty is legal and meaningful: in "only" mode it requests nothing.
        assert client.put("/api/settings", json={"values": {"requests.preferred_languages": []}}).status_code == 200
        for refused in (["english"], ["e"], ["en-US"], ["e1"], "en", [5]):
            resp = client.put("/api/settings", json={"values": {"requests.preferred_languages": refused}})
            assert resp.status_code == 422, f"{refused} was accepted"

    def test_a_long_list_of_bad_codes_says_how_many_it_did_not_show(self, client: TestClient):
        """Same reason as the row endpoint: a truncated list without a count sends the owner round
        the loop twice."""
        resp = client.put(
            "/api/settings",
            json={"values": {"requests.preferred_languages": [f"{c}1" for c in "abcdefg"]}},
        )
        assert resp.status_code == 422
        assert "(+2 more)" in resp.text

    def test_too_many_languages_is_refused(self, client: TestClient):
        """Unbounded, this is a setting an owner can store megabytes into — and it is read on every
        run, so the ceiling is cheaper than the audit."""
        ok = client.put("/api/settings", json={"values": {"requests.preferred_languages": ["en"] * 50}})
        assert ok.status_code == 200
        too_many = client.put("/api/settings", json={"values": {"requests.preferred_languages": ["en"] * 51}})
        assert too_many.status_code == 422
        assert "too many languages" in too_many.text

    def test_the_other_language_bar_accepts_null_because_null_is_a_meaning(self, client: TestClient):
        """None is not "unset" here — it means "follow min_rating + 1.5", which is the SHIPPED default
        precisely so no fixed number of ours is imposed on anyone's server. A validator that rejected
        null would make the default unsettable from the UI."""
        assert client.put("/api/settings", json={"values": {"requests.min_rating_other": 11}}).status_code == 422
        assert client.put("/api/settings", json={"values": {"requests.min_rating_other": -1}}).status_code == 422

        def round_trip(value):
            """Accepting a value is not the same as STORING it — assert what reads back, because a
            store that coerced null to 0.0 would pass a status-code check and then hand every run a
            bar of zero."""
            assert client.put("/api/settings", json={"values": {"requests.min_rating_other": value}}).status_code == 200
            return client.get("/api/settings").json()["requests.min_rating_other"]

        assert round_trip(8.5) == 8.5
        assert round_trip(None) is None, "null must survive as null, or the bar stops following"
        # 0.0 is falsy and is a REAL bar (nothing can fail it). It must not read back as null, or the
        # owner's deliberate "send anything" becomes "follow my minimum rating + 1.5" on the next run.
        assert round_trip(0.0) == 0.0

    def test_the_shipped_language_defaults_change_nothing(self, client: TestClient):
        """An upgrade must not start filtering anyone's requests. The mode is what is off; the
        language list is merely the value that mode never reads."""
        values = client.get("/api/settings").json()
        assert values["requests.language_mode"] == "any"
        assert values["requests.preferred_languages"] == ["en"]
        assert values["requests.min_rating_other"] is None

    @staticmethod
    def _last_settings_event(client: TestClient) -> dict:
        import json

        from shortlist.server.db.models import Event

        with client.app.state.sessions() as session:
            event = session.query(Event).filter(Event.scope == "settings.change").order_by(Event.id.desc()).first()
        assert event is not None, "a settings change must leave an audit row"
        return json.loads(event.message) if isinstance(event.message, str) else event.message

    def test_a_settings_change_records_who_made_it(self, client: TestClient):
        """WHAT changed and WHEN were recorded; WHO was not — so a value that moved with nobody
        owning up to it was unanswerable. Observed live (2026-08-26): a request threshold moved by
        0.2 between two runs and no record could say what did it.

        Asserted as an ALLOWLIST on the whole dict, not key-by-key. A blacklist of forbidden names
        cannot catch a field added under a name nobody thought of — and the field this must never
        carry is a client IP, which could arrive as `origin`, `remote`, `host` or anything else.
        """
        resp = client.put(
            "/api/settings",
            json={"values": {"requests.min_rating": 7.9}},
            headers={"User-Agent": "Mozilla/5.0 (Macintosh) TestBrowser/1.0"},
        )
        assert resp.status_code == 200, resp.text

        message = self._last_settings_event(client)
        actor = message.get("actor")
        assert actor, "the audit row must say who made the change"
        assert set(actor) == {"via", "account_id", "client"}, (
            f"unexpected actor fields {sorted(set(actor) - {'via', 'account_id', 'client'})} — a client IP "
            f"must never reach an immutable row the support bundle exports"
        )
        assert actor["via"] == "browser", "a cookie session must not label itself as an API token"
        assert actor["account_id"], "the account id is the field the whole feature exists to record"
        assert "TestBrowser/1.0" in actor["client"]
        # The change itself is still recorded — the actor is an addition, not a replacement.
        assert "requests.min_rating" in message["changed"]

    def test_the_actor_distinguishes_an_api_token_from_a_browser(self, client: TestClient):
        """A programmatic owner mutation retains its API-token attribution in the audit record."""
        minted = client.post("/api/system/api-token")
        assert minted.status_code == 200, minted.text
        token = minted.json()["token"]

        # Use a separate cookie-less client: the Bearer token itself, rather than the owner browser
        # session, must authorize the write and determine the immutable audit actor.
        bare = TestClient(client.app)
        resp = bare.put(
            "/api/settings",
            json={"values": {"requests.min_votes": 111}},
            headers={"Authorization": f"Bearer {token}", "User-Agent": "curl/8.4.0"},
        )
        assert resp.status_code == 200, resp.text
        actor = self._last_settings_event(client)["actor"]
        assert actor["via"] == "api_token"
        assert actor["client"] == "curl/8.4.0"

    def test_a_client_that_sends_no_user_agent_simply_has_no_client_field(self, client: TestClient):
        """A script with no UA must not store an empty string that reads like a real client."""
        resp = client.put(
            "/api/settings",
            json={"values": {"requests.min_votes": 122}},
            headers={"User-Agent": ""},
        )
        assert resp.status_code == 200, resp.text
        actor = self._last_settings_event(client)["actor"]
        assert "client" not in actor

    def test_a_bad_plex_timeout_is_refused(self, client: TestClient):
        # It's read unguarded as int(...) in build_context, so a bad stored value would crash every run.
        assert client.put("/api/settings", json={"values": {"plex.timeout_s": 45}}).status_code == 200
        assert client.put("/api/settings", json={"values": {"plex.timeout_s": "abc"}}).status_code == 422
        assert client.put("/api/settings", json={"values": {"plex.timeout_s": 0}}).status_code == 422
        assert client.put("/api/settings", json={"values": {"plex.timeout_s": 301}}).status_code == 422

    def test_the_dislike_threshold_is_capped_below_the_top_of_the_scale(self, client: TestClient):
        """The cap is the whole reason this validator exists. `userRating` runs 0..10, so a naive
        0..10 bound would let someone set 10 — at which point EVERY rated title counts as disliked
        and every rating anyone ever gave stops seeding. 6 (three stars) is the last value where
        "disliked" is still a fair reading of what the person meant."""
        assert client.put("/api/settings", json={"values": {"recommendations.dislike_threshold": 0}}).status_code == 200
        assert client.put("/api/settings", json={"values": {"recommendations.dislike_threshold": 2}}).status_code == 200
        assert client.put("/api/settings", json={"values": {"recommendations.dislike_threshold": 6}}).status_code == 200
        assert client.put("/api/settings", json={"values": {"recommendations.dislike_threshold": 8}}).status_code == 422
        assert (
            client.put("/api/settings", json={"values": {"recommendations.dislike_threshold": 10}}).status_code == 422
        )
        assert (
            client.put("/api/settings", json={"values": {"recommendations.dislike_threshold": -1}}).status_code == 422
        )
        assert (
            client.put("/api/settings", json={"values": {"recommendations.dislike_threshold": "low"}}).status_code
            == 422
        )

    def test_respecting_plex_ratings_is_a_boolean(self, client: TestClient):
        assert (
            client.put("/api/settings", json={"values": {"recommendations.use_plex_ratings": False}}).status_code == 200
        )
        assert (
            client.put("/api/settings", json={"values": {"recommendations.use_plex_ratings": "yes"}}).status_code == 422
        )

    def test_a_non_numeric_row_size_is_refused(self, client: TestClient):
        # "abc" was stored happily, then raised ValueError inside every run and 500'd two endpoints.
        assert client.put("/api/settings", json={"values": {"row.size": "abc"}}).status_code == 422
        assert client.put("/api/settings", json={"values": {"row.size": 99}}).status_code == 422
        # The free number picker allows anything 5..40 (widened from 30; ceiling = pre-rank pool cap).
        assert client.put("/api/settings", json={"values": {"row.size": 40}}).status_code == 200
        assert client.put("/api/settings", json={"values": {"row.size": 41}}).status_code == 422
        assert client.put("/api/settings", json={"values": {"row.size": 4}}).status_code == 422

    def test_request_year_bounds_are_validated(self, client: TestClient):
        # Both ends of the request year window share the 0..2999 bound a row has (0 = that end disabled).
        assert client.put("/api/settings", json={"values": {"requests.max_year": 3000}}).status_code == 422
        assert client.put("/api/settings", json={"values": {"requests.max_year": 1990}}).status_code == 200
        assert client.put("/api/settings", json={"values": {"requests.max_year": 2999}}).status_code == 200
        assert client.put("/api/settings", json={"values": {"requests.min_year": 2000}}).status_code == 200

    def test_paused_all_must_be_a_real_boolean(self, client: TestClient):
        # A non-empty string is truthy in Python, so "false" PAUSED every run while the UI read "off".
        assert client.put("/api/settings", json={"values": {"paused_all": "false"}}).status_code == 422
        assert client.put("/api/settings", json={"values": {"paused_all": False}}).status_code == 200

    def test_an_unknown_candidate_source_is_refused(self, client: TestClient):
        # POST /collections already rejected this; the global key accepted it.
        r = client.put("/api/settings", json={"values": {"candidates.sources": ["totally_bogus"]}})
        assert r.status_code == 422
        ok = client.put("/api/settings", json={"values": {"candidates.sources": ["trakt", "tmdb_similar"]}})
        assert ok.status_code == 200

    def test_watched_cap_is_validated(self, client: TestClient):
        assert client.put("/api/settings", json={"values": {"recommendations.watched_pct": 1.5}}).status_code == 422
        assert client.put("/api/settings", json={"values": {"recommendations.watched_pct": 0.25}}).status_code == 200
        assert client.get("/api/settings").json()["recommendations.watched_pct"] == 0.25

    def test_curator_models_is_empty_for_the_built_in_picker(self, client: TestClient):
        client.put("/api/settings", json={"values": {"curator.provider": "none"}})
        body = client.post("/api/settings/curator/models").json()
        assert body == {"provider": "none", "models": [], "availability": "disabled"}

    def test_curator_models_lists_the_saved_providers_models(self, client: TestClient, monkeypatch):

        import shortlist.engine.curator as curator_mod

        client.put("/api/settings", json={"values": {"curator.provider": "anthropic", "curator.api_key": "sk-secret"}})
        captured: dict = {}

        def fake_make(provider, **kw):
            captured["provider"] = provider
            captured.update(kw)
            return SimpleNamespace(list_models=lambda: ["claude-a", "claude-b"])

        monkeypatch.setattr(curator_mod, "make_curator", fake_make)
        # No body → fall back to the SAVED provider + key server-side.
        body = client.post("/api/settings/curator/models").json()
        assert body == {"provider": "anthropic", "models": ["claude-a", "claude-b"], "availability": "available"}
        assert captured["provider"] == "anthropic"
        assert captured["api_key"] == "sk-secret"

    def test_curator_models_lists_the_provider_being_edited_from_the_request(self, client: TestClient, monkeypatch):

        import shortlist.engine.curator as curator_mod

        # A DIFFERENT provider is saved; the form is editing OpenAI with a not-yet-saved key. The picker
        # must list what's in the request, so the dropdown updates before Save — the bug the maintainer hit.
        client.put("/api/settings", json={"values": {"curator.provider": "anthropic", "curator.api_key": "sk-saved"}})
        captured: dict = {}

        def fake_make(provider, **kw):
            captured["provider"] = provider
            captured.update(kw)
            return SimpleNamespace(list_models=lambda: ["gpt-x", "gpt-y"])

        monkeypatch.setattr(curator_mod, "make_curator", fake_make)
        body = client.post(
            "/api/settings/curator/models",
            json={"provider": "openai", "api_key": "sk-new-openai"},
        ).json()
        assert body == {"provider": "openai", "models": ["gpt-x", "gpt-y"], "availability": "available"}
        # The edited provider + its typed key reached make_curator — not the saved anthropic ones.
        assert captured["provider"] == "openai"
        assert captured["api_key"] == "sk-new-openai"

    def test_curator_models_redacted_key_falls_back_to_saved(self, client: TestClient, monkeypatch):

        import shortlist.engine.curator as curator_mod

        client.put("/api/settings", json={"values": {"curator.provider": "anthropic", "curator.api_key": "sk-saved"}})
        captured: dict = {}

        def fake_make(provider, **kw):
            captured.update(kw)
            return SimpleNamespace(list_models=lambda: ["claude-a"])

        monkeypatch.setattr(curator_mod, "make_curator", fake_make)
        # The UI sends the redacted placeholder for an unchanged key → use the real saved key.
        client.post("/api/settings/curator/models", json={"provider": "anthropic", "api_key": "•••••"})
        assert captured["api_key"] == "sk-saved"

    def test_curator_models_degrades_to_empty_when_listing_fails(self, client: TestClient, monkeypatch):
        import shortlist.engine.curator as curator_mod

        client.put("/api/settings", json={"values": {"curator.provider": "anthropic"}})

        def boom(provider, **kw):  # a bad/absent key or an offline provider must never 500 the picker
            raise RuntimeError("unauthorized at http://api?X-Plex-Token=SEKRET")

        monkeypatch.setattr(curator_mod, "make_curator", boom)

        # rule 9: an LLM SDK error can embed the api_key in a shape redact() doesn't cover, so the
        # handler logs only the exception CLASS, never the exception itself — prove the secret never
        # reaches the log. loguru doesn't route through stdlib logging, so `caplog` sees nothing here;
        # capture with a real sink instead.

        with captured_messages("DEBUG") as lines:
            body = client.post("/api/settings/curator/models").json()
        captured = "".join(lines)

        assert body == {"provider": "anthropic", "models": [], "availability": "unavailable"}
        assert "SEKRET" not in captured
        assert "RuntimeError" in captured

    def test_web_search_provider_is_validated(self, client: TestClient):
        assert client.put("/api/settings", json={"values": {"llm_web.search_provider": "bogus"}}).status_code == 422
        for mode in ("native", "exa", "searxng", "keenable"):
            assert client.put("/api/settings", json={"values": {"llm_web.search_provider": mode}}).status_code == 200

    def test_log_level_is_validated_and_applied(self, client: TestClient, monkeypatch):
        applied: list[str] = []
        # A recorder, so the process-wide log sinks other tests share stay as they are.
        monkeypatch.setattr("shortlist.logging_config.configure_logging", lambda level, **kw: applied.append(level))

        assert client.put("/api/settings", json={"values": {"log.level": "LOUD"}}).status_code == 422
        assert client.put("/api/settings", json={"values": {"log.level": "WARNING"}}).status_code == 200

        assert client.get("/api/settings").json()["log.level"] == "WARNING"
        assert applied == ["WARNING"]

    def test_a_valid_settings_payload_still_saves(self, client: TestClient):
        r = client.put(
            "/api/settings",
            json={"values": {"row.size": 15, "requests.min_rating": 7.5, "requests.max_per_run": 5}},
        )
        assert r.status_code == 200


class TestWebhookSettingsValidation:
    """The webhook's event list and auth header are sent to a third party on every alert, so a value that
    cannot work is refused at save rather than failing at 3am."""

    def test_events_must_be_ones_shortlist_sends(self, client: TestClient):
        ok = client.put("/api/settings", json={"values": {"notify.webhook.events": ["run.failed", "job.failed"]}})
        assert ok.status_code == 200, ok.text
        assert client.put("/api/settings", json={"values": {"notify.webhook.events": []}}).status_code == 200
        for refused in (["run.exploded"], "run.failed", [1]):
            resp = client.put("/api/settings", json={"values": {"notify.webhook.events": refused}})
            assert resp.status_code == 422, f"{refused!r} was accepted"

    def test_the_header_name_must_be_a_valid_http_header_name(self, client: TestClient):
        for offered in ("Authorization", "X-Gotify-Key", "x-api-key"):
            resp = client.put("/api/settings", json={"values": {"notify.webhook.auth_header_name": offered}})
            assert resp.status_code == 200, f"{offered}: {resp.text}"
        # Blank is allowed: it is how the owner stops sending a header without removing the webhook.
        assert client.put("/api/settings", json={"values": {"notify.webhook.auth_header_name": ""}}).status_code == 200
        for refused in ("X Gotify", "Auth:orization", "Bad\nName"):
            resp = client.put("/api/settings", json={"values": {"notify.webhook.auth_header_name": refused}})
            assert resp.status_code == 422, f"{refused!r} was accepted"

    def test_the_header_value_may_not_break_the_request(self, client: TestClient):
        """A line break in a header value is a header-injection shape; httpx refuses it at send time."""
        ok = client.put("/api/settings", json={"values": {"notify.webhook.auth_header_value": "Bearer abc.def"}})
        assert ok.status_code == 200, ok.text
        assert client.get("/api/settings").json()["notify.webhook.auth_header_value"] == "•••••"
        # h11's own rule: printable ASCII, whitespace only between words. Anything else fails every send
        # at 3am, and its error quotes the value back in an escaped form an exact-match scrub misses.
        for refused in ("Bearer abc\r\nX-Evil: 1", "abc\ndef", "key\t", " key", "key ", "kéy"):
            resp = client.put("/api/settings", json={"values": {"notify.webhook.auth_header_value": refused}})
            assert resp.status_code == 422, f"{refused!r} was accepted"
        # Empty is how the owner takes authentication off again.
        assert client.put("/api/settings", json={"values": {"notify.webhook.auth_header_value": ""}}).status_code == 200


class TestSettingsChangeAudit:
    """Every owner-made settings change leaves an auditable before/after (rule 10) — with the
    values of secrets never appearing in it, in either direction (rule 9)."""

    @staticmethod
    def _changes(client: TestClient) -> list[dict]:
        """Newest first. `/api/events/log` — NOT `/api/events`, which is the endless SSE stream."""
        return client.get("/api/events/log", params={"scope": "settings.change"}).json()

    def test_a_changed_setting_records_its_before_and_after(self, client: TestClient):
        client.put("/api/settings", json={"values": {"requests.auto_min_rating": 8.0}})
        client.put("/api/settings", json={"values": {"requests.auto_min_rating": 7.1}})

        latest = self._changes(client)[0]["message"]["changed"]
        assert latest["requests.auto_min_rating"] == {"from": 8.0, "to": 7.1}

    def test_switching_an_off_able_schedule_off_is_recorded_the_first_time(self, client: TestClient):
        """Turning the drift check off must be auditable, and on a fresh install it was not.

        `store.get` folds the DEFAULT in, so an absent `sync.check_cron` row and a stored blank both
        read as "" — the first time an owner switched it off, "" -> "" looked like no change and
        nothing was written. That is the one unattended job that writes corrections to Plex and can
        delete a collection, so it is exactly the change rule 10 exists to capture.
        """
        before = len(self._changes(client))
        assert client.put("/api/settings", json={"values": {"sync.check_cron": ""}}).status_code == 200

        after = self._changes(client)
        assert len(after) == before + 1, "switching the drift check off wrote no audit event"
        assert "sync.check_cron" in after[0]["message"]["changed"]

    def test_an_unchanged_key_is_not_recorded(self, client: TestClient):
        """The form PUTs the whole object, so recording every key would bury the one that moved."""
        client.put("/api/settings", json={"values": {"row.size": 20, "requests.max_per_run": 5}})
        before = len(self._changes(client))
        client.put("/api/settings", json={"values": {"row.size": 20, "requests.max_per_run": 5}})

        assert len(self._changes(client)) == before, "a no-op save must not add an event"

    def test_a_secrets_value_never_reaches_the_audit_in_either_direction(self, client: TestClient):
        """The change must be visible; the key must not. Asserted over the WHOLE serialised event,
        so a value leaking through some other field still fails."""
        client.put("/api/settings", json={"values": {"plex.token": "OLD-SECRET-VALUE"}})
        client.put("/api/settings", json={"values": {"plex.token": "NEW-SECRET-VALUE"}})

        events = self._changes(client)
        blob = str(events)
        assert "OLD-SECRET-VALUE" not in blob, "the previous secret leaked into the audit log"
        assert "NEW-SECRET-VALUE" not in blob, "the new secret leaked into the audit log"
        assert events[0]["message"]["changed"]["plex.token"] == {"from": "<redacted>", "to": "<redacted>"}

    def test_the_redacted_placeholder_is_not_recorded_as_a_change(self, client: TestClient):
        """The UI echoes '•••••' for a secret it never received — that is 'leave it alone', and the
        write loop skips it. Recording it would report a rotation that never happened."""
        client.put("/api/settings", json={"values": {"plex.token": "real-token"}})
        before = len(self._changes(client))
        client.put("/api/settings", json={"values": {"plex.token": "•••••"}})

        assert len(self._changes(client)) == before

    def test_a_long_value_is_summarised_rather_than_copied_whole(self, client: TestClient):
        """Object-valued settings would otherwise put a second copy of the config in every event."""
        client.put("/api/settings", json={"values": {"candidates.sources": ["tmdb_similar"]}})
        client.put(
            "/api/settings",
            json={"values": {"candidates.sources": ["tmdb_similar", "tmdb_discover", "trakt", "llm_web"] * 12}},
        )

        recorded = self._changes(client)[0]["message"]["changed"]["candidates.sources"]["to"]
        assert isinstance(recorded, str) and recorded.endswith("chars)")


class TestSettingsApi:
    def test_get_put_round_trip_and_unknown_key_rejected(self, client: TestClient):
        settings = client.get("/api/settings").json()
        assert settings["row.size"] == 15
        r = client.put("/api/settings", json={"values": {"row.size": 20}})
        assert r.status_code == 200
        assert r.json()["row.size"] == 20
        assert client.put("/api/settings", json={"values": {"evil.key": 1}}).status_code == 422

    def test_resetting_a_connection_deletes_its_secrets_and_brings_its_defaults_back(self, client: TestClient):
        """What Remove on a connection card sends. Blanks would be refused for a choice, and a blank header
        name would be stored over the default one."""
        saved = {
            "llm_web.search_provider": "searxng",
            "exa.apikey": "made-up-exa-key",
            "exa.search_type": "auto",
            "searxng.username": "maya",
            "searxng.password": "made-up-password",
            "notify.webhook.auth_header_name": "X-Api-Key",
            "notify.webhook.auth_header_value": "made-up-header",
        }
        assert client.put("/api/settings", json={"values": saved}).status_code == 200

        resp = client.put("/api/settings", json={"values": {}, "resets": list(saved)})

        assert resp.status_code == 200, resp.text
        defaults = client.get("/api/settings/defaults").json()
        for key in ("llm_web.search_provider", "exa.search_type", "notify.webhook.auth_header_name"):
            assert resp.json()[key] == defaults[key]
        with client.app.state.sessions() as session:
            store = SettingsStore(session, client.app.state.secrets)
            assert not [key for key in saved if store.has_row(key)]

    def test_a_reset_of_an_unknown_or_also_assigned_key_is_refused(self, client: TestClient):
        assert client.put("/api/settings", json={"values": {}, "resets": ["evil.key"]}).status_code == 422
        both = {"values": {"row.size": 20}, "resets": ["row.size"]}
        assert client.put("/api/settings", json=both).status_code == 422

    def test_defaults_are_served_unchanged_by_what_has_been_saved_and_never_carry_a_secret(self, client: TestClient):
        """The Settings page marks a value that differs from its default, so these must be the
        built-in ones even after the owner has changed them, and nothing secret may ride along."""
        client.put("/api/settings", json={"values": {"row.size": 20, "tmdb.apikey": "real-key"}})

        defaults = client.get("/api/settings/defaults")

        assert defaults.status_code == 200
        body = defaults.json()
        assert body["row.size"] == 15
        from shortlist.server.settings_store import PRIVATE_KEYS, SECRET_KEYS

        assert not set(body) & (SECRET_KEYS | PRIVATE_KEYS)
        assert "real-key" not in defaults.text

    def test_every_stored_setting_survives_the_response_model(self, client: TestClient):
        """This endpoint's key set is genuinely dynamic — `DEFAULTS` plus whatever the DB holds — so
        its response model declares no fields at all and relies on `extra="allow"` to pass them
        through. That is exactly the arrangement a stricter model would break SILENTLY: every
        undeclared key would be dropped, and the settings page would render blank controls with a
        200 and nothing in the log.

        Asserted against the store itself rather than a hard-coded list, so a setting added tomorrow
        is covered the day it is written.
        """
        client.put("/api/settings", json={"values": {"row.size": 20, "plex.token": "real-token"}})
        with client.app.state.sessions() as session:
            expected = set(SettingsStore(session, client.app.state.secrets).all_public())

        served = client.get("/api/settings").json()
        put_back = client.put("/api/settings", json={"values": {"row.size": 21}}).json()

        assert set(served) == expected
        assert set(put_back) == expected, "PUT returns the same store, so it must not filter either"
        assert len(expected) > 50, "a vacuous pass if the store were somehow empty"
        assert served["plex.token"] == "•••••"  # …and secrets are still redacted on the way out

    @pytest.mark.parametrize("key", sorted(SECRET_KEYS - PRIVATE_KEYS))
    def test_a_secret_is_encrypted_at_rest_redacted_and_kept_when_echoed_back(self, client: TestClient, key: str):
        # A webhook address has to parse as one; every other secret is free text.
        value = "https://hooks.example.com/a-secret-token" if key == "notify.webhook.url" else f"secret-for-{key}"
        saved = client.put("/api/settings", json={"values": {key: value}})
        assert saved.status_code == 200, saved.text
        assert client.get("/api/settings").json()[key] == REDACTED_PLACEHOLDER

        client.put("/api/settings", json={"values": {key: REDACTED_PLACEHOLDER}})  # UI round-trip

        with client.app.state.sessions() as session:
            assert session.get(Setting, key).value["v"] != value
            assert SettingsStore(session, client.app.state.secrets).get(key) == value

    def test_exa_test_connection_probes_the_key(self, client: TestClient, monkeypatch):
        # No key → a plain-English error, not a crash.
        no_key = client.post("/api/settings/test/exa").json()
        assert no_key["ok"] is False and "Exa" in no_key["message"]
        # With a key, it pings Exa (mocked — no test may touch the network).
        client.put("/api/settings", json={"values": {"exa.apikey": "exa-secret-123"}})
        # Capture the MODE the probe runs on, which is the one parameter this endpoint controls.
        # It hardcoded "fast"; when that mode was dropped, `ExaClient` silently CLAMPED the unknown
        # value to the default, so every auto-test on the Settings page quietly ran `deep-lite` at
        # ~1.7x the price. Nothing failed — the only evidence was a log line — and this test passed
        # throughout, because it asserted the message and never the argument.
        seen: list[str] = []
        monkeypatch.setattr(
            "shortlist.engine.clients.search.ExaClient.ping",
            lambda self: seen.append(self._search_type) or "Exa key works",
        )
        ok = client.post("/api/settings/test/exa").json()
        assert ok["ok"] is True and "Exa key works" in ok["message"]
        assert seen == [EXA_SEARCH_TYPES[0]], "the probe must use the cheapest OFFERED mode, never a literal"
        # Both branches build their own dict, so both are checked against the response model.
        assert set(no_key) == {"ok", "message"} and set(ok) == {"ok", "message"}

    def test_overseerr_test_connection_needs_both_halves_then_pings(self, client: TestClient, monkeypatch):
        half = client.post("/api/settings/test/overseerr").json()
        assert half["ok"] is False and "Overseerr" in half["message"]

        client.put(
            "/api/settings",
            json={"values": {"requests.overseerr.url": "http://overseerr:5055", "requests.overseerr.apikey": "ok-123"}},
        )
        # The key is a secret like any other: encrypted at rest, redacted on read (rule 9).
        assert client.get("/api/settings").json()["requests.overseerr.apikey"] == "•••••"

        reached: list[tuple[str, str]] = []
        monkeypatch.setattr(
            "shortlist.engine.clients.seerr.SeerrClient.ping",
            lambda self: (
                reached.append((self.target.url, self.target.api_key)) or "Connected to Overseerr as serverowner"
            ),
        )
        ok = client.post("/api/settings/test/overseerr").json()
        assert ok["ok"] is True and "serverowner" in ok["message"]
        assert reached == [("http://overseerr:5055", "ok-123")]
        assert set(half) == {"ok", "message"} and set(ok) == {"ok", "message"}

    def test_overseerr_options_lists_the_accounts_and_says_when_it_cannot(self, client: TestClient, monkeypatch):
        """The "Request as" dropdown's source. 409 before it is connected — the UI shows its own
        "connect it first" panel on that, rather than an error it cannot act on."""
        assert client.get("/api/settings/overseerr/options").status_code == 409

        client.put(
            "/api/settings",
            json={"values": {"requests.overseerr.url": "http://overseerr:5055", "requests.overseerr.apikey": "ok-123"}},
        )
        users = [
            {
                "id": 1,
                "name": "serverowner",
                "auto_approve_movies": True,
                "auto_approve_tv": True,
                "is_plex_user": True,
                "plex_id": 111111,
            },
            {
                "id": 4,
                "name": "Shortlist",
                "auto_approve_movies": False,
                "auto_approve_tv": False,
                "is_plex_user": False,
                "plex_id": None,
            },
        ]
        reached: list[tuple[str, str]] = []
        monkeypatch.setattr(
            "shortlist.engine.clients.seerr.SeerrClient.users",
            lambda self: reached.append((self.target.url, self.target.api_key)) or users,
        )
        monkeypatch.setattr("shortlist.engine.clients.seerr.SeerrClient.whoami", lambda self: 1)
        body = client.get("/api/settings/overseerr/options").json()
        assert reached == [("http://overseerr:5055", "ok-123")]
        # `default_user_id` is what lets the screen resolve "Server default" to a real account and
        # say whether it approves — without it the commonest setting is an unknown.
        assert body == {"users": users, "default_user_id": 1}

        def boom(self):
            raise RuntimeError("Overseerr unreachable (ConnectError)")

        monkeypatch.setattr("shortlist.engine.clients.seerr.SeerrClient.users", boom)
        down = client.get("/api/settings/overseerr/options")
        assert down.status_code == 502
        # The card keeps its picker usable on this, so the message has to say what to do.
        assert "Overseerr" in down.json()["detail"]

    def test_the_request_target_only_accepts_a_known_route(self, client: TestClient):
        """A typo here would silently route every request to the wrong app, or to none."""
        assert client.put("/api/settings", json={"values": {"requests.target": "radarr"}}).status_code == 422
        assert client.put("/api/settings", json={"values": {"requests.target": "overseerr"}}).status_code == 200
        assert client.get("/api/settings").json()["requests.target"] == "overseerr"

    def test_testing_an_unknown_service_is_a_404_naming_it(self, client: TestClient):
        probe = client.post("/api/settings/test/no-such-service")

        assert probe.status_code == 404
        assert "no-such-service" in probe.json()["detail"]

    def test_the_searxng_url_and_username_stay_readable_beside_its_password(self, client: TestClient):
        values = {"searxng.url": "http://searx:8080", "searxng.username": "admin", "searxng.password": "hunter2"}
        client.put("/api/settings", json={"values": values})

        public = client.get("/api/settings").json()

        assert (public["searxng.url"], public["searxng.username"]) == ("http://searx:8080", "admin")

    def test_a_password_in_the_searxng_url_is_refused_at_the_boundary(self, client: TestClient):
        """`searxng.url` is deliberately NOT a secret: it is shown in the clear so an owner can spot a
        typo, it rides into the `settings.change` audit event, and that event is immutable history
        exported by the support bundle. So a credential must never be allowed INTO it — stripping it
        later in the client only ever protected the client's own error strings.

        The rejection is the fix, not just a guard: the message sends the owner to the fields that
        encrypt it.
        """
        bad = "http://admin:hunter2@searx.local:8080"
        response = client.put("/api/settings", json={"values": {"searxng.url": bad}})
        assert response.status_code == 422
        assert "username" in response.text.lower()

        # And nothing about it survives anywhere: not the setting, not the audit trail. The `events`
        # row is checked at the table, because that is the immutable record the support bundle ships.
        assert "hunter2" not in client.get("/api/settings").text
        with client.app.state.sessions() as session:
            import sqlalchemy

            rows = session.execute(sqlalchemy.text("SELECT message FROM events")).all()
        assert not [r for r in rows if "hunter2" in str(r[0])]

    @pytest.mark.parametrize(
        "bad",
        [
            "http://admin:hunter2@searx.local:8080",
            # A LEADING SPACE is the dangerous one: `httpx.URL` refuses to parse an authority it
            # can't see, so username/password both read as empty and the check waves it through —
            # while every consumer `.strip()`s the value, so the connection works perfectly and the
            # owner never learns their password was written to the audit trail. Pasting a URL with a
            # stray space is completely ordinary, and the Connections card does not trim.
            " http://admin:hunter2@searx.local:8080",
            "\thttp://admin:hunter2@searx.local:8080",
            "http://admin:hunter2@searx.local:8080 ",
        ],
    )
    def test_whitespace_cannot_smuggle_a_password_past_the_check(self, client: TestClient, bad: str):
        assert client.put("/api/settings", json={"values": {"searxng.url": bad}}).status_code == 422
        assert "hunter2" not in client.get("/api/settings").text
        with client.app.state.sessions() as session:
            import sqlalchemy

            rows = session.execute(sqlalchemy.text("SELECT message FROM events")).all()
        assert not [r for r in rows if "hunter2" in str(r[0])]

    def test_a_plain_searxng_url_is_still_accepted(self, client: TestClient):
        ok = client.put("/api/settings", json={"values": {"searxng.url": "http://searx.local:8080"}})
        assert ok.status_code == 200

    def test_a_url_pasted_with_stray_whitespace_is_stored_trimmed(self, client: TestClient):
        """Store what the consumers actually use. Leaving the space in means the stored value and the
        parsed value differ, which is exactly the gap the credential check fell through."""
        assert (
            client.put("/api/settings", json={"values": {"searxng.url": "  http://searx.local:8080  "}}).status_code
            == 200
        )
        assert client.get("/api/settings").json()["searxng.url"] == "http://searx.local:8080"

    def test_a_url_the_server_will_fetch_is_ssrf_guarded(self, client: TestClient):
        """`searxng.url` is fetched by the server (the Test button, and every nightly run), so it
        belongs to the same guard as every other server-fetched URL — not a separate honour system."""
        blocked = client.put("/api/settings", json={"values": {"searxng.url": "file:///etc/passwd"}})
        assert blocked.status_code == 422

    def test_native_search_test_actually_runs_a_web_search(self, client: TestClient, monkeypatch):
        """Being Claude/GPT/Gemini says the provider CAN web-search; it doesn't say this account is
        allowed to. A plan or model without the tool fails at run time, logs a warning and returns no
        titles — invisible in the UI. So the probe performs a real search rather than inferring."""
        client.put("/api/settings", json={"values": {"curator.provider": "anthropic", "curator.api_key": "k"}})
        called: dict = {}

        def _recommend_web(self, profile, seeds, k):
            called["k"] = k
            return [{"title": "Arrival", "year": 2016, "media": "movie"}]

        monkeypatch.setattr("shortlist.engine.curator.anthropic.AnthropicCurator.recommend_web", _recommend_web)
        body = client.post("/api/settings/test/native_search").json()
        assert body["ok"] is True and "own web search returned 1 titles" in body["message"]
        assert called["k"] >= 1  # a real call, not a capability lookup

    def test_native_search_test_says_gemini_did_not_search(self, client: TestClient, monkeypatch):
        client.put("/api/settings", json={"values": {"curator.provider": "google", "curator.api_key": "k"}})
        monkeypatch.setattr(
            "shortlist.engine.curator.google.GoogleCurator.recommend_web",
            lambda self, profile, seeds, k: [{"title": "Arrival", "year": 2016, "media": "movie"}],
        )

        body = client.post("/api/settings/test/native_search").json()

        assert body["ok"] is True
        assert "without searching" in body["message"]

    def test_native_search_test_fails_loudly_when_the_tool_returns_nothing(self, client: TestClient, monkeypatch):
        """The silent-failure case this probe exists for: the provider answers, its web-search tool
        does not, and every night the source quietly contributes nothing."""
        client.put("/api/settings", json={"values": {"curator.provider": "anthropic", "curator.api_key": "k"}})
        monkeypatch.setattr(
            "shortlist.engine.curator.anthropic.AnthropicCurator.recommend_web",
            lambda self, profile, seeds, k: [],
        )
        # The provider itself is healthy — so an empty result really is the web-search tool.
        monkeypatch.setattr("shortlist.engine.curator.anthropic.AnthropicCurator.ping", lambda self: "pong")
        body = client.post("/api/settings/test/native_search").json()
        assert body["ok"] is False
        assert "Exa" in body["message"] and "SearXNG" in body["message"]  # names the way out

    def test_native_search_test_reports_a_failed_call_as_a_failed_call(self, client: TestClient, monkeypatch):
        """A revoked key fails the search and the ping alike. Blaming the web-search tool would tell its owner to
        go and sign up for a paid search vendor, on the one button whose whole purpose is saying what is wrong."""
        client.put("/api/settings", json={"values": {"curator.provider": "anthropic", "curator.api_key": "k"}})
        monkeypatch.setattr(
            "shortlist.engine.curator.anthropic.AnthropicCurator.recommend_web",
            _web_search_fails,
        )

        def _boom(self):
            raise RuntimeError("401 invalid x-api-key")

        monkeypatch.setattr("shortlist.engine.curator.anthropic.AnthropicCurator.ping", _boom)

        body = client.post("/api/settings/test/native_search").json()
        assert body["ok"] is False
        assert "invalid x-api-key" in body["message"]  # the real cause
        assert "Exa" not in body["message"]  # NOT "go and buy a search vendor"

    @pytest.mark.parametrize(
        "values",
        [
            {"curator.provider": "openai_compatible"},
            {"curator.provider": "openai_compatible", "curator.openai_base_url": "  "},
        ],
        ids=["no-address", "blank-address"],
    )
    def test_a_local_provider_with_no_server_url_is_refused(self, client: TestClient, values):
        r = client.put("/api/settings", json={"values": values})

        assert r.status_code == 422 and "server URL" in r.json()["detail"]
        assert client.get("/api/settings").json()["curator.provider"] == "none"

    def test_native_search_test_names_the_web_search_tool_when_only_the_search_fails(
        self, client: TestClient, monkeypatch
    ):
        client.put("/api/settings", json={"values": {"curator.provider": "anthropic", "curator.api_key": "k"}})
        monkeypatch.setattr("shortlist.engine.curator.anthropic.AnthropicCurator.recommend_web", _web_search_fails)
        monkeypatch.setattr("shortlist.engine.curator.anthropic.AnthropicCurator.ping", lambda self: "pong")

        body = client.post("/api/settings/test/native_search").json()

        assert body["ok"] is False
        assert "BadRequestError" in body["message"] and "Exa" in body["message"]

    def test_native_search_test_refuses_a_provider_that_cannot_search(self, client: TestClient):
        values = {"curator.provider": "openai_compatible", "curator.openai_base_url": "http://llama:8080/v1"}
        assert client.put("/api/settings", json={"values": values}).status_code == 200
        body = client.post("/api/settings/test/native_search").json()
        assert body["ok"] is False and "cannot search the web" in body["message"]

    def test_searxng_test_connection_probes_the_instance(self, client: TestClient, monkeypatch):
        no_url = client.post("/api/settings/test/searxng").json()
        assert no_url["ok"] is False and "SearXNG" in no_url["message"]
        client.put("/api/settings", json={"values": {"searxng.url": "http://searx:8080"}})
        client.put("/api/settings", json={"values": {"searxng.username": "admin", "searxng.password": "hunter2"}})
        reached: list[tuple[str, tuple[str, str] | None]] = []
        monkeypatch.setattr(
            "shortlist.engine.clients.search.SearxngClient.ping",
            lambda self: reached.append((self._search_url, self._auth)) or "SearXNG responded: 8 results",
        )
        ok = client.post("/api/settings/test/searxng").json()
        assert ok["ok"] is True and "SearXNG responded" in ok["message"]
        assert reached == [("http://searx:8080/search", ("admin", "hunter2"))]
        assert set(no_url) == {"ok", "message"} and set(ok) == {"ok", "message"}

    def test_keenable_test_connection_works_with_and_without_a_key(self, client: TestClient, monkeypatch):
        pinged: list[str] = []

        def _ping(self):
            pinged.append(self._api_key)
            return "Keenable ok"

        monkeypatch.setattr("shortlist.engine.clients.search.KeenableClient.ping", _ping)
        assert client.post("/api/settings/test/keenable").json() == {"ok": True, "message": "Keenable ok"}
        client.put("/api/settings", json={"values": {"keenable.apikey": "kn-key"}})
        assert client.post("/api/settings/test/keenable").json()["ok"] is True
        assert pinged == ["", "kn-key"]

    def test_keenable_test_connection_reports_a_rejected_key_without_the_key(self, client: TestClient, monkeypatch):
        client.put("/api/settings", json={"values": {"keenable.apikey": "kn-secret"}})

        def _raise(self):
            raise RuntimeError("Keenable rejected the API key (HTTP 401) — check it is current.")

        monkeypatch.setattr("shortlist.engine.clients.search.KeenableClient.ping", _raise)
        body = client.post("/api/settings/test/keenable").json()
        assert body["ok"] is False and "rejected the API key" in body["message"]
        assert "kn-secret" not in body["message"]

    def test_searxng_json_misconfiguration_reaches_the_owner_verbatim(self, client: TestClient, monkeypatch):
        """The 403-means-enable-JSON message is the whole point of the probe — it must survive the
        error path intact and not be flattened into a generic "connection failed"."""
        client.put("/api/settings", json={"values": {"searxng.url": "http://searx:8080"}})

        def _raise(self):
            raise RuntimeError("SearXNG refused the JSON format (403). Add `json` to `search.formats` in its ...")

        monkeypatch.setattr("shortlist.engine.clients.search.SearxngClient.ping", _raise)
        body = client.post("/api/settings/test/searxng").json()
        assert body["ok"] is False and "search.formats" in body["message"]

    def test_notify_test_button_really_sends_down_the_3am_path(self, client: TestClient):
        """The deliberate antidote to a Test that proves nothing.

        A notifier whose Test succeeds while the nightly path is unwired is worse than no notifier: it
        is one the owner now trusts. So this button does not ping — it builds an item and hands it to
        the SAME `notify.deliver` a failed run reaches, with the same body builder, the same settings
        read and the same HTTP call. The body is asserted here, not merely the fact of a call.
        """
        import json

        import httpx
        import respx

        from shortlist.server.services import notify

        webhook = "https://discord.com/api/webhooks/123/tok-en"

        off = client.post("/api/settings/test/notify").json()
        assert off["ok"] is False and "switched off" in off["message"]

        client.put("/api/settings", json={"values": {"notify.webhook.enabled": True}})
        blank = client.post("/api/settings/test/notify").json()
        assert blank["ok"] is False and "address" in blank["message"]

        client.put("/api/settings", json={"values": {"notify.webhook.url": webhook}})
        # The address is a bearer token in a URL, so it is redacted on read like any other secret.
        assert client.get("/api/settings").json()["notify.webhook.url"] == "•••••"

        with respx.mock:
            route = respx.post(webhook).mock(return_value=httpx.Response(204))
            ok = client.post("/api/settings/test/notify").json()
        assert ok["ok"] is True and "204" in ok["message"]
        sent = json.loads(route.calls.last.request.content)
        assert sent | {"sent_at": ""} == notify.webhook_body(notify.sample_item(), now=None) | {"sent_at": ""}
        assert sent["source"] == "shortlist" and sent["id"] == "notify-test"
        assert set(off) == {"ok", "message"} and set(ok) == {"ok", "message"}

    def test_the_webhook_address_is_ssrf_checked_but_the_sentinel_still_round_trips(self, client: TestClient):
        """Both halves, because adding this key to `FETCHED_URL_KEYS` creates a new combination.

        It is the first setting that is BOTH a URL the server fetches AND a secret, so the redacted
        sentinel now reaches the SSRF guard. Checked as an address it fails ("must start with http"),
        which would 422 the entire settings save every time the owner pressed Save with a webhook
        configured — a guard breaking the page it was added to protect.
        """
        blocked = client.put(
            "/api/settings",
            json={"values": {"notify.webhook.url": "http://169.254.169.254/latest/meta-data/"}},
        )
        assert blocked.status_code == 422

        client.put("/api/settings", json={"values": {"notify.webhook.url": "https://hooks.example.com/abc"}})
        # Saving again with the sentinel the UI echoes back must be accepted AND leave the value alone.
        again = client.put(
            "/api/settings",
            json={"values": {"notify.webhook.url": "•••••", "notify.webhook.enabled": True}},
        )
        assert again.status_code == 200
        with client.app.state.sessions() as session:
            store = SettingsStore(session, client.app.state.secrets)
            assert store.get("notify.webhook.url") == "https://hooks.example.com/abc"

    def test_a_failing_notify_test_never_echoes_the_webhook_token(self, client: TestClient):
        """`api/settings.py` ends its probe with `redact(...)`, which does NOT know this URL shape —
        so the scrubbing has to happen where the exception is born, in `notify.deliver`. If it moves
        or is removed, the owner's token is served straight back in an API response (rule 9).
        """
        import httpx
        import respx

        webhook = "https://discord.com/api/webhooks/123456789/S3cr3t-T0ken-Value"
        client.put(
            "/api/settings",
            json={"values": {"notify.webhook.enabled": True, "notify.webhook.url": webhook}},
        )
        with respx.mock:
            respx.post(webhook).mock(return_value=httpx.Response(403, text="nope"))
            body = client.post("/api/settings/test/notify").json()
        assert body["ok"] is False and "403" in body["message"]
        assert webhook not in body["message"] and "S3cr3t-T0ken-Value" not in body["message"]

    def test_arr_options_serve_the_dropdowns_the_settings_form_needs(self, client: TestClient, monkeypatch):
        """Quality profiles and root folders, so a non-technical owner picks from a list instead of
        hunting down a numeric profile id and a server path."""
        from types import SimpleNamespace

        client.put(
            "/api/settings",
            json={"values": {"requests.radarr.url": "http://radarr", "requests.radarr.apikey": "k"}},
        )
        fake = SimpleNamespace(
            quality_profiles=lambda: [{"id": 1, "name": "HD-1080p"}],
            root_folders=lambda: [{"id": 2, "path": "/movies"}],
        )
        built: list[tuple[str, str, str]] = []

        def make(service, target):
            built.append((service, target.url, target.api_key))
            return fake

        monkeypatch.setattr("shortlist.engine.clients.arr.make_arr_client", make)

        body = client.get("/api/settings/arr/radarr/options").json()
        assert built == [("radarr", "http://radarr", "k")]

        assert body == {
            "quality_profiles": [{"id": 1, "name": "HD-1080p"}],
            "root_folders": [{"id": 2, "path": "/movies"}],
        }

    def test_arr_options_say_plainly_when_the_arr_does_not_answer(self, client: TestClient, monkeypatch):
        """The card shows this text as is: no class name, no secret, and the address to check."""
        from shortlist.engine.clients.arr import ArrError

        # Written straight to the store: an older version could save an address that a save now refuses.
        with client.app.state.sessions() as session:
            store = SettingsStore(session, client.app.state.secrets)
            store.set("requests.radarr.url", "http://user:pw@radarr.lan:7878/some/path?apikey=S3cr3tK3y")
            store.set("requests.radarr.apikey", "S3cr3tK3y")
            session.commit()

        def down(service, target):
            error = ArrError("Radarr unreachable (ConnectError)")
            error.unreachable = True
            raise error

        monkeypatch.setattr("shortlist.engine.clients.arr.make_arr_client", down)

        response = client.get("/api/settings/arr/radarr/options")

        assert response.status_code == 502
        detail = response.json()["detail"]
        assert detail == "Radarr didn't answer at http://radarr.lan:7878. Check the address and that it's running."
        assert "Error" not in detail and "S3cr3tK3y" not in detail and "pw" not in detail

    def test_arr_options_pass_a_rejected_key_through_in_plain_words(self, client: TestClient, monkeypatch):
        from shortlist.engine.clients.arr import ArrError

        client.put(
            "/api/settings",
            json={"values": {"requests.radarr.url": "http://radarr", "requests.radarr.apikey": "k"}},
        )

        def rejected(service, target):
            raise ArrError("Radarr rejected the API key")

        monkeypatch.setattr("shortlist.engine.clients.arr.make_arr_client", rejected)

        detail = client.get("/api/settings/arr/radarr/options").json()["detail"]

        assert detail == "Radarr rejected the API key"

    def test_arr_options_are_409_before_the_arr_is_connected(self, client: TestClient):
        assert client.get("/api/settings/arr/sonarr/options").status_code == 409

    def test_connection_error_redacts_a_plex_token(self, client: TestClient, monkeypatch):
        # plexapi errors can embed the tokened request URL; the connection-test response must never
        # echo it back (plex-safety rule 9). Simulate a probe that raises with a token in the message.
        client.put("/api/settings", json={"values": {"plex.url": "http://pms:32400", "plex.token": "tok"}})

        def boom(self, *a, **k):
            raise RuntimeError("BadRequest: http://pms:32400/library?X-Plex-Token=super-secret-abc failed")

        monkeypatch.setattr("shortlist.engine.clients.plex_pms.PlexClient.__init__", boom)
        body = client.post("/api/settings/test/plex").json()
        assert body["ok"] is False
        assert "super-secret-abc" not in body["message"]
        assert "X-Plex-Token=REDACTED" in body["message"]

    def test_an_unreachable_plex_is_explained_rather_than_dumped(self, client: TestClient, monkeypatch):
        # Issue #139: `localhost` typed into a container came back as
        # `ConnectionError: HTTPSConnectionPool(host='localhost', port=34000): Max retries exceeded...`.
        import requests

        from shortlist.server.services.setup import plex_reachability

        def refuse(self, url, *a, **k):
            raise requests.exceptions.ConnectionError(
                "HTTPSConnectionPool(host='localhost', port=34000): Max retries exceeded with url: / "
                "(Caused by NewConnectionError('[Errno 111] Connection refused'))",
                request=requests.Request("GET", url).prepare(),
            )

        monkeypatch.setattr("shortlist.engine.clients.plex_pms.PlexClient.__init__", refuse)
        monkeypatch.setattr(plex_reachability, "in_container", lambda: True)
        client.put("/api/settings", json={"values": {"plex.url": "https://localhost:34000", "plex.token": "tok"}})

        body = client.post("/api/settings/test/plex").json()

        assert body["ok"] is False
        assert body["message"].startswith("Shortlist could not reach Plex at https://localhost:34000.")
        assert "http://host.docker.internal:32400" in body["message"]
        assert "HTTPSConnectionPool" not in body["message"]


class TestAFailedTestIsAFinishedSentence:
    """The card, the key fields and the wizard all show the message as sent."""

    @pytest.mark.parametrize(
        ("error", "expected"),
        [
            (ArrError("Radarr rejected the API key"), "Radarr rejected the API key"),
            (
                ArrError("Radarr unreachable (ConnectError)"),
                "Radarr didn't answer at http://radarr:7878. Check the address and that it's running.",
            ),
            (
                httpx.ReadTimeout("timed out"),
                "Radarr didn't answer at http://radarr:7878. Check the address and that it's running.",
            ),
            (
                httpx.HTTPStatusError(
                    "bad key", request=httpx.Request("GET", "http://radarr:7878"), response=httpx.Response(401)
                ),
                "Radarr refused the key. Check it, then test it again. It said: bad key",
            ),
            (
                httpx.HTTPStatusError(
                    '{"code": 7}', request=httpx.Request("GET", "http://radarr:7878"), response=httpx.Response(401)
                ),
                "Radarr refused the key. Check it, then test it again.",
            ),
            (ValueError("weird"), "weird"),
        ],
        ids=["our-sentence", "unreachable", "timeout", "refused-key", "refused-key-body-only", "unfamiliar"],
    )
    def test_the_message_carries_no_class_name(self, client: TestClient, monkeypatch, error, expected):
        client.put(
            "/api/settings",
            json={"values": {"requests.radarr.url": "http://radarr:7878", "requests.radarr.apikey": "k"}},
        )

        def _raise(*args, **kwargs):
            raise error

        monkeypatch.setattr("shortlist.server.services.settings.connection_checks.probe_read_only_connection", _raise)

        assert client.post("/api/settings/test/radarr").json() == {"ok": False, "message": expected}

    @pytest.mark.parametrize(
        ("provider", "name"), [("anthropic", "Claude"), ("openai", "OpenAI"), ("google", "Gemini")]
    )
    def test_a_refused_ai_key_names_the_provider_and_shows_no_body(
        self, client: TestClient, monkeypatch, provider, name
    ):
        client.put("/api/settings", json={"values": {"curator.provider": provider}})
        error = httpx.HTTPStatusError(
            "Error code: 401 - {'type': 'error', 'error': {'message': 'invalid x-api-key'}}",
            request=httpx.Request("POST", "http://ai"),
            response=httpx.Response(401),
        )

        def _raise(*args, **kwargs):
            raise error

        monkeypatch.setattr("shortlist.server.api.settings.probe_connection", _raise)

        assert client.post("/api/settings/test/llm").json() == {
            "ok": False,
            "message": f"{name} refused the key. Check it, then test it again.",
        }

    def test_another_ai_error_keeps_its_words_without_the_body(self, client: TestClient, monkeypatch):
        def _raise(*args, **kwargs):
            raise RuntimeError("Error code: 404 - {'type': 'error', 'error': {'message': 'model: nope'}}")

        monkeypatch.setattr("shortlist.server.api.settings.probe_connection", _raise)

        assert client.post("/api/settings/test/llm").json()["message"] == "Error code: 404 - model: nope"

    @pytest.mark.parametrize(
        ("said", "shown"),
        [
            ('{"status":"fail"}', "Tautulli returned an error. Check it, then test it again."),
            (r'Tautulli: {"message":"no \"admin\" user\nfound"}', 'Tautulli: no "admin" user found'),
            ('Tautulli: [{"errorMessage": "Invalid path"}]', "Tautulli: Invalid path"),
            ('library ["Films"] not found', 'library ["Films"] not found'),
        ],
    )
    def test_a_body_is_never_shown_raw(self, client: TestClient, monkeypatch, said, shown):
        def _raise(*args, **kwargs):
            raise RuntimeError(said)

        monkeypatch.setattr("shortlist.server.api.settings.probe_connection", _raise)

        assert client.post("/api/settings/test/tautulli").json()["message"] == shown

    def test_a_cut_off_body_full_of_backslashes_is_read_at_once(self):
        """Sixty thousand of them: a pattern that backtracks would hold up every request for minutes."""
        from shortlist.server.services.settings.connection_results import without_body

        started = time.monotonic()
        assert without_body('Tautulli: {"message": "' + "dir\\\\" * 15_000) == "Tautulli"
        assert time.monotonic() - started < 2

    def test_a_refused_address_is_named_in_words_not_by_setting_key(self, client: TestClient):
        response = client.put("/api/settings", json={"values": {"tautulli.url": "ftp://tautulli"}})

        assert response.status_code == 422
        assert response.json()["detail"] == "The Tautulli address must start with http:// or https://"

    def test_every_testable_service_has_a_name(self):
        assert set(TESTED_SERVICE) == TESTABLE_SERVICES


class TestSettingsThatDoRealWork:
    """Two settings change what is on somebody's Plex server, and saving them used to change only the
    database: the toggle flipped, the page said "saved", and nothing on the server moved until the
    next nightly run — or, for the row name, ever.
    """

    def test_flipping_the_hide_shared_from_disabled_toggle_queues_the_filter_pass(self, client: TestClient):
        """This toggle decides whether an opted-out account still sees the public shared rows, which is
        purely a `label!=` exclude on their share. Only a filter write makes it true — in BOTH
        directions: turning it off owes those accounts the REMOVAL of an exclude, which is just as
        invisible until something writes."""
        client.put("/api/settings", json={"values": {"privacy.hide_shared_from_disabled": False}})

        queued = client.get("/api/system/jobs").json()
        assert len(queued) == 1 and queued[0]["kind"] == "assistant.converge"
        assert queued[0]["payload"]["steps"] == [
            {"kind": "privacy.sync", "payload": {"reason": "the shared-row privacy setting changed"}}
        ]

    def test_switching_group_labels_off_queues_a_privacy_sync(self, client: TestClient):
        """`off` makes the merge re-add every person's exclude, and only a filter pass writes it."""
        client.put("/api/settings", json={"values": {"privacy.group_labels": "off"}})

        queued = client.get("/api/system/jobs").json()
        assert len(queued) == 1 and queued[0]["kind"] == "assistant.converge"
        assert queued[0]["payload"]["steps"] == [
            {"kind": "privacy.sync", "payload": {"reason": "the group labels setting changed"}}
        ]

    def test_group_labels_accepts_only_auto_or_off(self, client: TestClient):
        assert client.put("/api/settings", json={"values": {"privacy.group_labels": "on"}}).status_code == 422
        assert client.put("/api/settings", json={"values": {"privacy.group_labels": "auto"}}).status_code == 200

    def test_saving_the_same_value_queues_nothing(self, client: TestClient):
        """A settings save sends the whole form, so every unrelated edit would otherwise trigger a
        server-wide pass over throttled plex.tv."""
        client.put("/api/settings", json={"values": {"privacy.hide_shared_from_disabled": False}})
        before = len(client.get("/api/system/jobs").json())

        client.put("/api/settings", json={"values": {"privacy.hide_shared_from_disabled": False, "row.size": 20}})

        assert len(client.get("/api/system/jobs").json()) == before

    def test_renaming_the_default_row_from_settings_retitles_the_collections(self, client: TestClient, monkeypatch):
        """The default row's title IS `row.name_template`. The Rows page reconciled a rename; this door
        did not — so the next run built a SECOND collection under the new name and left the old one
        labelled and promoted for ever, with nothing able to address a title no run would write again."""
        from unittest.mock import MagicMock

        from shortlist.engine.models import EngineConfig
        from shortlist.engine.plex.delivery import row_marker

        with client.app.state.sessions() as session:
            user = session.query(User).order_by(User.id).first()
            uslug, acct = user.slug, user.plex_account_id

        renames: list[tuple[str, str]] = []
        col = MagicMock(title="✨ Movies Picked for You" + row_marker(acct))
        col.editTitle.side_effect = lambda new: renames.append((col.title, new))
        plex = MagicMock()
        plex.sections.return_value = [SimpleNamespace(title="Movies", key="1", type="movie")]
        plex.find_owned_collections.side_effect = lambda s, label: [col] if label == f"shortlist_{uslug}" else []
        ctx = SimpleNamespace(plex=plex, config=EngineConfig())
        monkeypatch.setattr(client.app.state.run_service, "build_context", lambda **kw: ctx)

        r = client.put("/api/settings", json={"values": {"row.name_template": "🔥 {library_name} Handpicked"}})
        assert r.status_code == 200

        marker = row_marker(acct)
        assert renames == [("✨ Movies Picked for You" + marker, "🔥 Movies Handpicked" + marker)]


class TestRepointingPlexAtAnotherServer:
    """Everything Shortlist knows is scoped to ONE machine: which collection is whose (the delivery
    ledger), whose share filters were snapshotted before we touched them, which account is the owner.

    Silently accepting a `plex.url`/`plex.token` that points somewhere else leaves all of that
    describing a machine nobody is talking to — and the next reconcile goes looking for those
    collections on a server that never had them. Switching servers is a re-link, not a settings edit.
    """

    def _machine(self, client: TestClient, monkeypatch, machine_id: str | None):
        """Point PlexClient at a fake whose machine_id is `machine_id`; None = unreachable."""
        with client.app.state.sessions() as session:
            SettingsStore(session, client.app.state.secrets).set("plex.token", "owner-token")
            session.commit()

        stand_in_plex_client(monkeypatch, machine_id=machine_id)

    def test_a_different_machine_id_is_refused_with_an_explanation(self, client: TestClient, monkeypatch):
        self._machine(client, monkeypatch, "some-other-server")

        r = client.put("/api/settings", json={"values": {"plex.url": "http://elsewhere:32400"}})

        assert r.status_code == 409
        assert "different plex server" in r.json()["detail"].lower()
        # And the value is NOT stored — a rejected save must change nothing.
        assert client.get("/api/settings").json()["plex.url"] != "http://elsewhere:32400"

    def test_the_same_server_saves_normally(self, client: TestClient, monkeypatch):
        self._machine(client, monkeypatch, "m1")  # the fixture links machine_id "m1"

        r = client.put("/api/settings", json={"values": {"plex.url": "http://pms:32400/"}})

        assert r.status_code == 200
        assert client.get("/api/settings").json()["plex.url"] == "http://pms:32400/"

    def test_an_unreachable_server_is_saved_rather_than_refused(self, client: TestClient, monkeypatch):
        """A box that is merely down, or a URL not routable yet, must still be savable — otherwise a
        broken connection becomes unfixable through the UI, which is where you go to fix it."""
        self._machine(client, monkeypatch, None)

        r = client.put("/api/settings", json={"values": {"plex.url": "http://not-up-yet:32400"}})

        assert r.status_code == 200
        assert client.get("/api/settings").json()["plex.url"] == "http://not-up-yet:32400"

    def test_a_changed_plex_address_logs_what_kind_it_now_is(self, client: TestClient, monkeypatch):

        self._machine(client, monkeypatch, None)
        with captured_messages("INFO", format="{level}|{message}") as lines:
            client.put("/api/settings", json={"values": {"plex.url": "https://localhost:34000"}})

        assert "INFO|settings: the Plex address is now a loopback address (https)" in lines

    def test_a_redacted_token_sent_with_a_new_address_probes_with_the_stored_one(self, client: TestClient, monkeypatch):
        """Probed with the placeholder, the read fails, a failed read is allowed, and another server saves."""
        self._machine(client, monkeypatch, "m1")
        built = stand_in_plex_client(monkeypatch)

        response = client.put(
            "/api/settings", json={"values": {"plex.url": "http://pms:32400", "plex.token": REDACTED_PLACEHOLDER}}
        )

        assert response.status_code == 200, response.text
        assert [c["token"] for c in built] == ["owner-token"]

    def test_settings_unrelated_to_plex_never_probe(self, client: TestClient, monkeypatch):
        """The check costs a PMS round-trip. Every other save on the page must not pay it."""
        built = stand_in_plex_client(monkeypatch)
        # Stored directly: a PUT would probe, and with neither stored the check stops short of a client anyway.
        with client.app.state.sessions() as session:
            store = SettingsStore(session, client.app.state.secrets)
            store.set("plex.url", "http://pms:32400")
            store.set("plex.token", "owner-token")

        assert client.put("/api/settings", json={"values": {"row.size": 25}}).status_code == 200
        assert built == []


def test_ai_instructions_setting_accepts_text_up_to_2000_characters(client: TestClient):
    assert client.put("/api/settings", json={"values": {"llm_web.instructions": "Favour classics."}}).status_code == 200
    assert client.put("/api/settings", json={"values": {"llm_web.instructions": "x" * 2001}}).status_code == 422
    assert client.put("/api/settings", json={"values": {"llm_web.instructions": 7}}).status_code == 422


@pytest.mark.parametrize(
    ("provider", "hosted_name", "expected"),
    [
        ("openai_compatible", "", "Nothing found at that address. Check the server URL."),
        ("openai_compatible", "OpenRouter", "Error code: 404"),
        ("openai", "", "Error code: 404"),
    ],
)
def test_an_ai_address_that_answers_404_points_at_the_address(provider: str, hosted_name: str, expected: str):
    from shortlist.server.services.settings.connection_results import failure_sentence

    error = RuntimeError("Error code: 404")
    error.status_code = 404

    assert failure_sentence("llm", "", error, provider, hosted_name) == expected


def test_the_dashboard_items_the_owner_hid_are_saved_and_bounded(client):
    assert client.get("/api/settings").json()["dashboard.guide_hidden"] == []

    saved = client.put("/api/settings", json={"values": {"dashboard.guide_hidden": ["ai", "email"]}})

    assert saved.json()["dashboard.guide_hidden"] == ["ai", "email"]
    refused = client.put("/api/settings", json={"values": {"dashboard.guide_hidden": ["a"] * 21}})
    assert refused.status_code == 422
