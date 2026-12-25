"""Migrations after `0001_initial` that rewrite existing rows.

That the migrated schema matches the models is `test_migrations.py::TestTheMigratedSchemaMatchesTheORM`.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from alembic import command

from shortlist.server.db.session import make_engine, run_migrations
from tests.db_helpers import disposing_engine
from tests.migration_helpers import alembic_config
from tests.unit.test_migrations import _write_setting


class TestOllamaProviderMerge:
    """0032 was a no-op on every real database; 0034 is the one that does the work.

    The bug it fixes was invisible to a test that seeds raw SQL, because the wrong shape is exactly
    what the broken migration assumed. So these seed through `SettingsStore` itself — whatever the
    app actually writes is what the migration has to read.
    """

    @staticmethod
    def _seed_at_0031(config_dir: Path, *, provider: str = "ollama") -> None:
        from shortlist.server.settings_store import SettingsStore

        command.upgrade(alembic_config(config_dir), "0031")  # the revision an instance running `dev` sat at

        with disposing_engine(make_engine(config_dir)) as engine:
            from sqlalchemy.orm import Session

            with Session(engine) as session:
                store = SettingsStore(session)
                store.set("curator.provider", provider)
                session.commit()

        if provider == "ollama":
            # Written raw: the store no longer declares the key an install of the time saved.
            _write_setting(config_dir, "curator.ollama_url", "http://nas:11434")

    @staticmethod
    def _read(config_dir: Path, key: str):
        from sqlalchemy.orm import Session

        from shortlist.server.settings_store import SettingsStore

        with disposing_engine(make_engine(config_dir)) as engine, Session(engine) as session:
            return SettingsStore(session).get(key)

    def test_an_ollama_instance_is_carried_onto_the_merged_provider(self, tmp_path: Path):
        self._seed_at_0031(tmp_path)

        run_migrations(tmp_path)

        assert self._read(tmp_path, "curator.provider") == "openai_compatible"
        assert self._read(tmp_path, "curator.openai_base_url") == "http://nas:11434/v1"

    def test_settings_stay_readable_afterwards(self, tmp_path: Path):
        """The half-fix that only corrected the READ would store an unwrapped string here, and every
        later `SettingsStore.get` — for any key — would raise TypeError."""
        self._seed_at_0031(tmp_path)

        run_migrations(tmp_path)

        from sqlalchemy.orm import Session

        from shortlist.server.settings_store import SettingsStore

        with disposing_engine(make_engine(tmp_path)) as engine, Session(engine) as session:
            assert SettingsStore(session).all_public()["curator.provider"] == "openai_compatible"

    def test_an_instance_on_another_provider_is_left_alone(self, tmp_path: Path):
        """Seeded at 0031 like the others, NOT by migrating to head first: a DB already stamped at
        head replays nothing, so 0034 would never run and the test would pass with its guard
        deleted."""
        self._seed_at_0031(tmp_path, provider="anthropic")

        run_migrations(tmp_path)

        assert self._read(tmp_path, "curator.provider") == "anthropic"
        assert not self._read(tmp_path, "curator.openai_base_url"), "nothing else may be written either"


class TestCurateSettingsCleared:
    """0036 clears the dead curation-recipe settings and the cut `llm_library` source.

    Seeded through the real stores/models — whatever the app writes is what the migration must read
    — then the DB is stamped back to 0035 so `run_migrations` genuinely replays 0036. A DB already at
    head replays nothing, so stamping back is what actually exercises the migration.
    """

    @staticmethod
    def _seed_and_replay(tmp_path: Path) -> tuple[int, int]:
        from sqlalchemy.orm import Session

        from shortlist.server.db.models import Collection, Setting, User
        from shortlist.server.settings_store import SettingsStore

        run_migrations(tmp_path)  # full schema at head
        with disposing_engine(make_engine(tmp_path)) as engine, Session(engine) as session:
            store = SettingsStore(session)
            # Retired keys, which the store now refuses to write.
            session.add_all(
                Setting(key=f"curator.prompt_{name}", value={"v": value})
                for name, value in (("tone", "adventurous"), ("guidance", "be bold"), ("template", "tpl"))
            )
            store.set("candidates.sources", ["tmdb_similar", "llm_library", "llm_web"])
            store.set("curator.provider", "anthropic")  # a real, untouched setting
            user = User(
                plex_account_id=1,
                username="bob",
                slug="bob",
                prefs={"prompt_tone": "x", "prompt_guidance": "y", "excluded_genres": ["Horror"]},
            )
            session.add(user)
            row = Collection(
                slug="scifi",
                name="SciFi",
                media="movie",
                build="per_person",
                candidate_sources=["llm_library", "tmdb_discover"],
                prompt={"tone": "dark"},
            )
            session.add(row)
            session.flush()
            session.commit()
            ids = (row.id, user.id)

        # Stamp back to 0035 and re-migrate — twice, to prove idempotency (a second replay is a no-op).
        db = tmp_path / "shortlist.db"
        for _ in range(2):
            conn = sqlite3.connect(db)
            try:
                conn.execute("update alembic_version set version_num = '0035'")
                conn.commit()
            finally:
                conn.close()
            run_migrations(tmp_path)
        return ids

    def test_dead_recipe_settings_and_cut_source_are_gone(self, tmp_path: Path):
        from sqlalchemy.orm import Session

        from shortlist.server.db.models import Collection, User
        from shortlist.server.settings_store import SettingsStore

        collection_id, user_id = self._seed_and_replay(tmp_path)

        with disposing_engine(make_engine(tmp_path)) as engine, Session(engine) as session:
            store = SettingsStore(session)
            assert store.get("curator.prompt_tone") is None
            assert store.get("curator.prompt_guidance") is None
            assert store.get("curator.prompt_template") is None
            assert store.get("candidates.sources") == ["tmdb_similar", "llm_web"]  # llm_library stripped
            # A real setting and a non-prompt pref are untouched.
            assert store.get("curator.provider") == "anthropic"
            assert session.get(User, user_id).prefs == {"excluded_genres": ["Horror"]}
            row = session.get(Collection, collection_id)
            assert row.candidate_sources == ["tmdb_discover"]  # llm_library stripped, order kept
            assert row.prompt == {}  # dead recipe cleared
