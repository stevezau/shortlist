"""Fetching a company's program: checked against what the company says, and only whole ones are ever run."""

from __future__ import annotations

import base64
import hashlib
import io
import os
import tarfile
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import respx

from shortlist.server.services.plans import install
from shortlist.server.services.plans.programs import PROGRAMS
from shortlist.server.services.plans.programs.base import Place, Release
from tests.log_support import captured_messages

BINARY = b"#!/bin/sh\necho made up\n"
CLAUDE = "https://downloads.claude.ai/claude-code-releases"
COPILOT = "https://github.com/github/copilot-cli/releases"
GROK = "https://x.ai/cli"
CODEX = "https://api.github.com/repos/openai/codex/releases/latest"
GOOGLE = "https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests"


@pytest.fixture(autouse=True)
def _a_machine_with_programs(monkeypatch):
    monkeypatch.setattr(install, "arch", lambda: "x64")


@pytest.fixture
def place(tmp_path) -> Place:
    return Place(tmp_path / "plans" / "made-up")


def _packed(name: str, body: bytes = BINARY) -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz") as tar:
        member = tarfile.TarInfo(name)
        member.size = len(body)
        tar.addfile(member, io.BytesIO(body))
    return out.getvalue()


def _claude(version: str = "2.0.0", *, body: bytes = BINARY, digest: str | None = None) -> respx.Route:
    respx.get(f"{CLAUDE}/latest").respond(200, text=f"{version}\n")
    built = {"binary": "claude", "checksum": digest or hashlib.sha256(body).hexdigest()}
    respx.get(f"{CLAUDE}/{version}/manifest.json").respond(200, json={"platforms": {"linux-x64": built}})
    return respx.get(f"{CLAUDE}/{version}/linux-x64/claude").respond(200, content=body)


def _left(place: Place) -> list[str]:
    shelf = place.root / "program"
    return sorted(path.relative_to(shelf).as_posix() for path in shelf.rglob("*")) if shelf.exists() else []


@respx.mock
def test_the_newest_version_is_fetched_and_can_be_run(place):
    _claude()

    program = install.install(PROGRAMS["claude"], place)

    assert program == place.root / "program" / "2.0.0" / "run"
    assert program.read_bytes() == BINARY
    assert os.access(program, os.X_OK)
    assert install.installed(place) == program
    assert _left(place) == ["2.0.0", "2.0.0/run"]


@pytest.mark.parametrize("version", ["/", "../../..", "2.0/../../..", "..", "", "coming", "2.0.0 x", "2" * 101])
@respx.mock
def test_a_version_that_is_no_folders_name_is_refused(place, version):
    keep = place.root / "program" / "1.0.0" / "run"
    keep.parent.mkdir(parents=True)
    keep.write_bytes(BINARY)
    release = Release(version, f"{CLAUDE}/made-up", "sha256", hashlib.sha256(BINARY).hexdigest())
    respx.get(release.url).respond(200, content=BINARY)
    program = SimpleNamespace(id="claude", title="Claude", release=lambda _http, _arch: release)

    with pytest.raises(install.InstallError, match="couldn't download"):
        install.install(program, place)

    assert _left(place) == ["1.0.0", "1.0.0/run"]


@respx.mock
def test_the_same_version_is_not_fetched_again_and_counts_as_fresh(place):
    download = _claude()
    program = install.install(PROGRAMS["claude"], place)
    os.utime(program, (0, 0))
    assert not install.is_fresh(program)

    assert install.install(PROGRAMS["claude"], place) == program

    assert install.is_fresh(program)

    assert download.call_count == 1


@respx.mock
def test_a_newer_version_takes_the_older_ones_place(place):
    _claude("1.0.0")
    install.install(PROGRAMS["claude"], place)
    _claude("2.0.0")

    install.install(PROGRAMS["claude"], place)

    assert _left(place) == ["2.0.0", "2.0.0/run"]


@respx.mock
def test_a_download_that_does_not_add_up_leaves_nothing_to_run(place):
    _claude(digest="0" * 64)

    with pytest.raises(install.InstallError, match="couldn't download Claude's program"):
        install.install(PROGRAMS["claude"], place)

    assert install.installed(place) is None
    assert _left(place) == []


@respx.mock
def test_a_refused_newer_download_keeps_the_one_that_works(place):
    _claude("1.0.0")
    working = install.install(PROGRAMS["claude"], place)
    _claude("2.0.0", digest="0" * 64)

    with pytest.raises(install.InstallError):
        install.install(PROGRAMS["claude"], place)

    assert install.installed(place) == working


def test_a_download_left_behind_by_a_restart_is_not_the_program(place):
    left = place.root / "program" / "coming" / "run"
    left.parent.mkdir(parents=True)
    left.write_bytes(BINARY[:5])

    assert install.installed(place) is None


@respx.mock
def test_a_download_left_behind_is_cleared_by_the_next_fetch(place):
    left = place.root / "program" / "coming" / "run"
    left.parent.mkdir(parents=True)
    left.write_bytes(b"half")
    _claude()

    install.install(PROGRAMS["claude"], place)

    assert _left(place) == ["2.0.0", "2.0.0/run"]


@respx.mock
def test_a_packed_program_is_taken_out_of_its_download(place):
    packed = _packed("copilot")
    tag = f"{COPILOT}/tag/v1.0.0"
    respx.get(f"{COPILOT}/latest").respond(302, headers={"location": tag})
    respx.get(tag).respond(200)
    sums = f"{hashlib.sha256(packed).hexdigest()}  copilot-linux-x64.tar.gz\n"
    respx.get(f"{COPILOT}/download/v1.0.0/SHA256SUMS.txt").respond(200, text=sums)
    respx.get(f"{COPILOT}/download/v1.0.0/copilot-linux-x64.tar.gz").respond(200, content=packed)

    program = install.install(PROGRAMS["copilot"], place)

    assert program.read_bytes() == BINARY
    assert _left(place) == ["1.0.0", "1.0.0/run"]


@pytest.mark.parametrize("body", [_packed("something-else"), b"not a tar file"], ids=["another-program", "not-a-tar"])
@respx.mock
def test_a_download_without_the_program_in_it_is_refused(place, body):
    respx.get(f"{GOOGLE}/linux_amd64.json").respond(
        200, json={"version": "1", "url": "https://dl.test/agy", "sha512": hashlib.sha512(body).hexdigest()}
    )
    respx.get("https://dl.test/agy").respond(200, content=body)

    with pytest.raises(install.InstallError, match="couldn't download"):
        install.install(PROGRAMS["google"], place)

    assert _left(place) == []


@pytest.mark.parametrize(
    "answer", [httpx.Response(503), httpx.ConnectError("down"), httpx.Response(200, text="not a manifest")]
)
@respx.mock
def test_a_company_that_does_not_answer_is_said(place, answer):
    respx.get(f"{CLAUDE}/latest").respond(200, text="2.0.0")
    route = respx.get(f"{CLAUDE}/2.0.0/manifest.json")
    route.mock(side_effect=[answer])

    with pytest.raises(install.InstallError) as error:
        install.install(PROGRAMS["claude"], place)

    assert str(error.value) == "Shortlist couldn't download Claude's program. Try again in a moment."


@respx.mock
def test_a_download_far_larger_than_any_program_is_dropped(place, monkeypatch):
    monkeypatch.setattr(install, "_MOST_BYTES", 4)
    _claude()

    with pytest.raises(install.InstallError):
        install.install(PROGRAMS["claude"], place)

    assert _left(place) == []


@respx.mock
def test_a_disk_that_cannot_take_it_is_said(place, monkeypatch):
    _claude()

    def full(*_args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(Path, "chmod", full)

    with captured_messages() as logged, pytest.raises(install.InstallError) as error:
        install.install(PROGRAMS["claude"], place)

    assert str(error.value) == ("Shortlist couldn't save Claude's program. Check that the config folder has 1 GB free.")
    assert any("No space left on device" in line for line in logged)
    assert install.installed(place) is None


def test_a_machine_without_a_program_is_said_before_anything_is_asked(place, monkeypatch):
    monkeypatch.setattr(install, "arch", lambda: None)

    with respx.mock, pytest.raises(install.InstallError, match="has no program for this kind of server"):
        install.install(PROGRAMS["claude"], place)

    assert not place.root.exists()


class _Chunks:
    """An answer whose header says one size, in the chunks given."""

    def __init__(self, chunks: list[bytes], length: int | None):
        self.headers = {} if length is None else {"content-length": str(length)}
        self._chunks = chunks

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def raise_for_status(self) -> None:
        pass

    def iter_bytes(self, _size):
        yield from self._chunks

    def stream(self, *_):
        return self


@pytest.mark.parametrize(
    ("chunks", "length", "told"),
    [
        (4, 4, [25, 50, 75, 99]),
        (4, 4000, [0]),
        (4, None, [0]),
        (400, 400, list(range(100))),
    ],
)
def test_progress_is_told_only_when_it_changes(tmp_path, chunks, length, told):
    response = _Chunks([b"x"] * chunks, length)
    release = Release("1", "https://dl.test", "sha256", hashlib.sha256(b"x" * chunks).hexdigest())
    percents: list[int] = []

    install._download(response, release, tmp_path / "download", percents.append)

    assert percents == told


@pytest.mark.parametrize(
    ("system", "libc", "machine", "expected"),
    [
        ("Linux", "glibc", "x86_64", "x64"),
        ("Linux", "glibc", "AMD64", "x64"),
        ("Linux", "glibc", "aarch64", "arm64"),
        ("Linux", "glibc", "armv7l", None),
        ("Linux", "", "x86_64", None),
        ("Darwin", "", "arm64", None),
    ],
)
def test_which_machines_have_a_program(monkeypatch, system, libc, machine, expected):
    monkeypatch.undo()
    monkeypatch.setattr(install.platform, "system", lambda: system)
    monkeypatch.setattr(install.platform, "libc_ver", lambda: (libc, "2.39"))
    monkeypatch.setattr(install.platform, "machine", lambda: machine)

    assert install.arch() == expected


@pytest.mark.parametrize(("arch", "name"), [("x64", "linux-x64"), ("arm64", "linux-arm64")])
@respx.mock
def test_claude_says_its_newest_version(arch, name):
    respx.get(f"{CLAUDE}/latest").respond(200, text="2.1.0\n")
    platforms = {f"linux-{a}": {"binary": "claude", "checksum": f"sum-{a}"} for a in ("x64", "arm64")}
    respx.get(f"{CLAUDE}/2.1.0/manifest.json").respond(200, json={"platforms": platforms})

    with httpx.Client() as http:
        release = PROGRAMS["claude"].release(http, arch)

    assert release == Release("2.1.0", f"{CLAUDE}/2.1.0/{name}/claude", "sha256", f"sum-{arch}")


@pytest.mark.parametrize("arch", ["x64", "arm64"])
@respx.mock
def test_copilot_says_its_newest_version(arch):
    tag = f"{COPILOT}/tag/v1.0.129"
    respx.get(f"{COPILOT}/latest").respond(302, headers={"location": tag})
    respx.get(tag).respond(200)
    sums = "aaa  copilot-linux-x64.tar.gz\nbbb  copilot-linux-arm64.tar.gz\n\n"
    respx.get(f"{COPILOT}/download/v1.0.129/SHA256SUMS.txt").respond(200, text=sums)

    with httpx.Client(follow_redirects=True) as http:
        release = PROGRAMS["copilot"].release(http, arch)

    assert release == Release(
        "1.0.129",
        f"{COPILOT}/download/v1.0.129/copilot-linux-{arch}.tar.gz",
        "sha256",
        {"x64": "aaa", "arm64": "bbb"}[arch],
        packed_as="copilot",
    )


@pytest.mark.parametrize(("arch", "name"), [("x64", "x86_64"), ("arm64", "aarch64")])
@respx.mock
def test_chatgpts_program_says_its_newest_version(arch, name):
    assets = [
        {
            "name": f"{file}-{cpu}-unknown-linux-musl.tar.gz",
            "digest": f"sha256:{file}-{cpu}",
            "browser_download_url": f"https://dl.test/{file}-{cpu}",
        }
        for file in ("codex-app-server", "codex")
        for cpu in ("x86_64", "aarch64")
    ]
    respx.get(CODEX).respond(200, json={"tag_name": "rust-v0.180.0", "assets": assets})

    with httpx.Client() as http:
        release = PROGRAMS["codex"].release(http, arch)

    binary = f"codex-{name}-unknown-linux-musl"
    assert release == Release("0.180.0", f"https://dl.test/codex-{name}", "sha256", f"codex-{name}", packed_as=binary)


@pytest.mark.parametrize(("arch", "name"), [("x64", "x86_64"), ("arm64", "aarch64")])
@respx.mock
def test_grok_says_its_newest_version_and_what_the_file_adds_up_to(arch, name):
    md5 = base64.b64encode(hashlib.md5(BINARY).digest()).decode()
    respx.get(f"{GROK}/stable").respond(200, text="1.0.122\n")
    url = f"{GROK}/grok-1.0.122-linux-{name}"
    respx.head(url).respond(200, headers=[("x-goog-hash", "crc32c=AAAA=="), ("x-goog-hash", f"md5={md5}")])

    with httpx.Client() as http:
        release = PROGRAMS["grok"].release(http, arch)

    assert release == Release("1.0.122", url, "md5", md5)


@respx.mock
def test_grok_with_no_checksum_is_not_fetched(place):
    respx.get(f"{GROK}/stable").respond(200, text="1.0.122")
    respx.head(f"{GROK}/grok-1.0.122-linux-x86_64").respond(200)

    with pytest.raises(install.InstallError):
        install.install(PROGRAMS["grok"], place)


@respx.mock
def test_a_checksum_given_in_base64_is_accepted(place):
    md5 = base64.b64encode(hashlib.md5(BINARY).digest()).decode()
    respx.get(f"{GROK}/stable").respond(200, text="1.0.122")
    url = f"{GROK}/grok-1.0.122-linux-x86_64"
    respx.head(url).respond(200, headers={"x-goog-hash": f"md5={md5}"})
    respx.get(url).respond(200, content=BINARY)

    assert install.install(PROGRAMS["grok"], place).read_bytes() == BINARY


@pytest.mark.parametrize(("arch", "name"), [("x64", "amd64"), ("arm64", "arm64")])
@respx.mock
def test_google_says_its_newest_version(arch, name):
    newest = {"version": "1.6.4", "url": "https://dl.test/agy.tar.gz", "sha512": "abc"}
    respx.get(f"{GOOGLE}/linux_{name}.json").respond(200, json=newest)

    with httpx.Client() as http:
        release = PROGRAMS["google"].release(http, arch)

    assert release == Release("1.6.4", newest["url"], "sha512", "abc", packed_as="antigravity")
