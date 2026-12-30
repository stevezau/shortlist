"""SSRF and path-traversal guards on URLs and filenames the server acts on.

The shape of these matters as much as the coverage: Shortlist is a self-hosted Docker app, so the
textbook SSRF defence — block RFC1918, block loopback — would break the product for everyone. These
tests pin BOTH halves: what is refused, and what must keep working.
"""

from __future__ import annotations

import sqlite3
from contextlib import closing, contextmanager

import pytest

from shortlist.server.net_guard import BlockedUrl, check_url, is_home_network, is_plain_http_url
from shortlist.server.services.settings.validation import FETCHED_URL_KEYS


class TestUrlsSelfHostersNeed:
    """If any of these ever start failing, the app is broken for its actual users."""

    @pytest.mark.parametrize(
        "url",
        [
            "http://192.168.1.50:32400",  # the single most common Plex URL there is
            "http://10.0.0.5:32400",
            "http://172.16.0.10:32400",  # the third RFC1918 block, which people do use
            "http://plex:32400",  # docker compose service name
            "http://localhost:11434",  # Ollama, the documented default
            "http://127.0.0.1:8181",  # Tautulli on the same host
            "https://plex.example.com",
            "http://[::1]:32400",
            "http://[fd00::10]:32400",  # unique-local is ordinary home and Docker addressing
            "http://[64:ff9b::c0a8:132]:32400",  # NAT64 form of a LAN address
        ],
    )
    def test_private_and_loopback_addresses_are_allowed(self, url):
        check_url(url)  # must not raise


class TestWhatIsRefused:
    @pytest.mark.parametrize(
        "url",
        [
            "http://169.254.169.254/latest/meta-data/",  # AWS/GCP/Azure/DO instance credentials
            "http://169.254.169.254",
            "http://100.100.100.200/",  # Alibaba
            "http://[fe80::1]/",  # IPv6 link-local
            "http://[::ffff:169.254.169.254]/",  # the same address written as IPv4-mapped IPv6
            "http://[::169.254.169.254]/",  # IPv4-compatible
            "http://[64:ff9b::a9fe:a9fe]/",  # NAT64
            "http://[2002:a9fe:a9fe::]/",  # 6to4
            "http://[fd00:ec2::254]/",  # AWS over IPv6
            "http://[fd20:ce::254]/",  # Google Cloud over IPv6
            "http://[fd00:c1::a9fe:a9fe]/",  # Oracle Cloud over IPv6
        ],
    )
    def test_cloud_metadata_addresses(self, url):
        """No media server runs here, and what does run here hands out IAM credentials to anything
        that can make an HTTP request from the instance."""
        with pytest.raises(BlockedUrl, match="metadata"):
            check_url(url)

    @pytest.mark.parametrize("url", ["file:///etc/passwd", "gopher://x/", "ftp://x/", "//evil.com", "not a url"])
    def test_non_http_schemes(self, url):
        with pytest.raises(BlockedUrl):
            check_url(url)

    @pytest.mark.parametrize("url", ["http://[::1", "http://plex.lan:port", "http://plex.lan:99999"])
    def test_a_malformed_address_is_refused_like_any_other(self, url, monkeypatch):
        """Callers catch `BlockedUrl` alone, so anything else reaches the owner as a 500."""
        import shortlist.server.net_guard as guard

        monkeypatch.setattr(guard.socket, "getaddrinfo", lambda *a, **k: [])
        with pytest.raises(BlockedUrl, match="not a valid address"):
            check_url(url)

    @pytest.mark.parametrize("url", ["http://plex..example.com", f"http://{'a' * 64}.example.com"])
    def test_a_host_the_resolver_cannot_encode_is_refused(self, url, monkeypatch):
        import shortlist.server.net_guard as guard

        def cannot_encode(*args, **kwargs):
            raise UnicodeError("label empty or too long")

        monkeypatch.setattr(guard.socket, "getaddrinfo", cannot_encode)
        with pytest.raises(BlockedUrl, match="not a valid address"):
            check_url(url)

    @pytest.mark.parametrize(
        "url",
        [
            # Read as example.com by `urlsplit` and as the metadata address by the HTTP library.
            "http://169.254.169.254\\@example.com/",
            "http://example.com/a b",
            "http://exa\tmple.com/",
            "http://example.com/\r\nHost: other",
            "http://example.com\x00/",
            "http://example.com\x7f/",
        ],
    )
    def test_a_backslash_space_or_control_character_is_refused(self, url):
        with pytest.raises(BlockedUrl, match="not a valid address"):
            check_url(url)

    def test_space_around_a_pasted_address_is_still_accepted(self):
        check_url("  http://192.168.1.50:32400\n")

    def test_a_url_with_no_host_is_refused(self):
        with pytest.raises(BlockedUrl, match="no host"):
            check_url("http://")

    def test_a_hostname_resolving_to_metadata_is_caught(self, monkeypatch):
        """The block cannot be by literal string: any DNS name can point at the metadata address."""
        import shortlist.server.net_guard as guard

        monkeypatch.setattr(
            guard.socket, "getaddrinfo", lambda *a, **k: [(None, None, None, None, ("169.254.169.254", 80))]
        )
        with pytest.raises(BlockedUrl, match="metadata"):
            check_url("http://totally-innocent.example.com")

    def test_a_metadata_address_behind_an_ordinary_one_is_caught(self, monkeypatch):
        """A name can resolve to several addresses, and the fetch may connect to any of them."""
        import shortlist.server.net_guard as guard

        answers = [(None, None, None, None, (ip, 80)) for ip in ("192.168.1.50", "169.254.169.254")]
        monkeypatch.setattr(guard.socket, "getaddrinfo", lambda *a, **k: answers)
        with pytest.raises(BlockedUrl, match="metadata"):
            check_url("http://two-faced.example.com")

    def test_an_unresolvable_host_is_allowed_through(self, monkeypatch):
        """A host that is merely down, or not up yet, must still be savable — otherwise a broken
        connection becomes unfixable from the UI, which is where you go to fix it."""
        import shortlist.server.net_guard as guard

        monkeypatch.setattr(guard.socket, "getaddrinfo", lambda *a, **k: (_ for _ in ()).throw(OSError))
        check_url("http://not-up-yet.local:32400")


@pytest.fixture(scope="module")
def refusing_client(tmp_path_factory):
    """One signed-in app for every refused save: a refused PUT changes nothing, so they share it."""
    with TestTheGuardsAreWired._client(tmp_path_factory.mktemp("net-guard")) as client:
        yield client


class TestTheGuardsAreWired:
    """A guard nothing calls is a guard that does not exist. These pin the call sites."""

    @staticmethod
    def _database(path, marker: str) -> None:
        """A SQLite file that would pass every restore check, so only the name guard can refuse it."""
        with closing(sqlite3.connect(path)) as con, con:
            con.execute("CREATE TABLE alembic_version (version_num TEXT)")
            con.execute("CREATE TABLE marker (value TEXT)")
            con.execute("INSERT INTO marker VALUES (?)", (marker,))

    def test_restore_refuses_a_traversing_name_without_touching_the_db(self, tmp_path):
        """The backups directory must EXIST for the traversal to resolve: `a/backups/../x` is not a
        path at all if `backups` is missing."""
        from shortlist.server.services.backup import BACKUP_SUBDIR, restore_backup

        config = tmp_path / "config"  # tmp_path itself already holds a database
        (config / BACKUP_SUBDIR).mkdir(parents=True)
        self._database(config / "shortlist.db", "live")
        self._database(config / "elsewhere.db", "outside the backups folder")

        assert restore_backup(config, "../elsewhere.db") is False
        with closing(sqlite3.connect(config / "shortlist.db")) as con:
            assert con.execute("SELECT value FROM marker").fetchone() == ("live",), "the traversal was followed"

    def test_queueing_a_restore_refuses_a_traversing_name(self, tmp_path):
        """The guard an HTTP request reaches. The backups directory exists, so only the guard can say no."""
        from shortlist.server.services.backup import BACKUP_SUBDIR, RESTORE_PENDING, request_restore

        config = tmp_path / "config"  # tmp_path itself already holds a database
        (config / BACKUP_SUBDIR).mkdir(parents=True)
        self._database(config / "elsewhere.db", "outside the backups folder")

        assert request_restore(config, "../elsewhere.db") is False
        assert not (config / RESTORE_PENDING).exists()

    def test_the_setup_probe_refuses_a_metadata_url(self):
        """While the instance is unclaimed, any signed-in Plex account that owns a server can aim this fetch, so a
        caller who is not yet the owner reaches it."""
        from shortlist.server.net_guard import BlockedUrl
        from shortlist.server.services.setup.probe import run_capability_probe

        with pytest.raises(BlockedUrl, match="metadata"):
            run_capability_probe("http://169.254.169.254", "tok", "cid")

    @staticmethod
    @contextmanager
    def _client(config_dir):
        """Through the real endpoint — calling `reject_blocked_urls` directly proves the function
        works and nothing about whether the PUT handler calls it, which is the half that regresses."""
        from starlette.testclient import TestClient

        from shortlist.server.auth import CSRF_HEADER, SESSION_COOKIE, session_serializer
        from shortlist.server.db.models import Server
        from shortlist.server.main import create_app

        app = create_app(config_dir=config_dir)
        with TestClient(app) as client:
            with app.state.sessions() as session:
                session.add(Server(machine_id="m1", url="http://pms:32400", owner_account_id=7))
                session.commit()
            client.cookies.set(SESSION_COOKIE, session_serializer(app.state.session_secret).dumps({"account_id": 7}))
            client.headers[CSRF_HEADER] = "1"
            yield client

    @pytest.mark.parametrize("key", FETCHED_URL_KEYS)
    def test_saving_a_metadata_url_through_the_api_is_refused(self, refusing_client, key):
        """Parameterised over the tuple itself, not over one hand-picked key.

        `FETCHED_URL_KEYS` is the whole list of settings the SERVER later fetches, and it grows —
        it just gained `requests.overseerr.url`. Testing one member proves the guard runs for that
        member; testing the tuple proves a new door cannot be added without one.
        """
        r = refusing_client.put("/api/settings", json={"values": {key: "http://169.254.169.254"}})

        assert r.status_code == 422
        assert refusing_client.get("/api/settings").json().get(key) != "http://169.254.169.254"

    def test_saving_a_malformed_url_through_the_api_is_refused(self, refusing_client):
        r = refusing_client.put("/api/settings", json={"values": {"requests.radarr.url": "http://[::1"}})

        assert r.status_code == 422

    def test_saving_normal_self_hosted_urls_through_the_api_works(self, tmp_path):
        """The half that matters more: this app is useless if a LAN address is refused."""
        with self._client(tmp_path) as client:
            r = client.put(
                "/api/settings",
                json={
                    "values": {
                        "requests.radarr.url": "http://192.168.1.50:7878",
                        "curator.openai_base_url": "http://ollama:11434",
                    }
                },
            )

            assert r.status_code == 200
            assert client.get("/api/settings").json()["requests.radarr.url"] == "http://192.168.1.50:7878"


class TestPlainHttpUrl:
    @pytest.mark.parametrize("url", ["http://radarr:7878", "https://media.example.com/searxng", "http://[::1]:9/mcp"])
    def test_an_address_and_path_alone_is_plain(self, url):
        assert is_plain_http_url(url)

    @pytest.mark.parametrize(
        "url",
        [
            "",
            "radarr:7878",
            "ftp://radarr",
            "http://",
            "http://:7878",
            "http://user@radarr",
            "http://:pw@radarr",
            "http://radarr?key=1",
            "http://radarr#part",
            "http://[::1",
        ],
    )
    def test_anything_more_or_less_is_not(self, url):
        assert not is_plain_http_url(url)


@pytest.mark.parametrize(
    ("host", "expected"),
    [
        ("10.1.2.3", True),
        ("172.31.0.1", True),
        ("192.168.1.20", True),
        ("100.101.102.103", True),  # Tailscale
        ("127.0.0.1", True),
        ("::1", True),
        ("fd00::20", True),
        ("tower", True),
        ("Tower.LAN", True),
        ("nas.tail1234.ts.net", True),
        ("3dserver", True),
        ("134744072", False),  # 8.8.8.8
        ("0x08080808", False),
        ("172.32.0.1", False),
        ("8.8.8.8", False),
        ("100.128.0.1", False),
        ("2606:4700::1111", False),
        ("films.example.com", False),
        ("lan.example.com", False),
        ("notlocal.com", False),
        ("", False),
        (None, False),
    ],
)
def test_home_network_hosts_are_private_addresses_and_names_no_public_site_has(host, expected):
    assert is_home_network(host) is expected
