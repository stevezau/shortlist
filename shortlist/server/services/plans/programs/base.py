"""What Shortlist needs to know about one company's own program to use a plan through it.

A plan is only ever used through the company's unmodified program: it signs the owner in, keeps the sign-in and talks
to the company. Shortlist never reads that sign-in.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from shortlist.engine.curator.base import ToolSpec


@dataclass(frozen=True)
class Release:
    """The newest version of a program for this machine. ``digest`` is what the company says the file adds up to."""

    version: str
    url: str
    algorithm: str
    digest: str
    #: The file inside the download, or "" when the download is the program itself.
    packed_as: str = ""


@dataclass(frozen=True)
class Place:
    """A program's own folder: the program, its sign-in and what one run needs."""

    root: Path

    @property
    def home(self) -> Path:
        return self.root / "home"

    @property
    def work(self) -> Path:
        """Where it runs. Always empty."""
        return self.root / "work"

    @property
    def tmp(self) -> Path:
        """Emptied before each run."""
        return self.root / "tmp"

    def write(self, name: str, text: str) -> Path:
        """A file for one run, readable by nobody else."""
        return write_private(self.tmp / name, text)


def write_private(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
        file.write(text)
    return path


@dataclass(frozen=True)
class Job:
    """One request for a program to answer. ``tools_url`` is where it finds ``tools``; both are empty for none."""

    system: str
    message: str
    model: str = ""
    tools: Sequence[ToolSpec] = ()
    tools_url: str = ""


@dataclass(frozen=True)
class Launch:
    args: list[str]
    stdin: str = ""


@dataclass
class Reply:
    """What a program has said so far. ``failed`` is its own words, never shown to anyone."""

    text: str = ""
    tokens: int = 0
    output_tokens: int = 0
    failed: str = ""
    #: The company's id of the last message counted, for a program that prints one message in parts.
    counted: str = ""


@dataclass(frozen=True)
class Link:
    """Where the owner signs in, and the code to type there, if the company uses one."""

    url: str
    code: str = ""


#: Runs the program with these arguments and answers its exit code and everything it printed.
Run = Callable[[list[str]], tuple[int, str]]

_ADDRESS = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+\w")
_CODE = re.compile(r"\b[A-Z0-9]{4}-[A-Z0-9]{4,5}\b")


@dataclass(frozen=True)
class Program:
    """One company's program. A subclass says how to start it and how to read what it prints."""

    id: str
    #: The company's AI as the owner knows it, such as "Claude".
    title: str
    #: Where its program sends what it is asked, as an outside assistant's permissions name it.
    destination: str
    #: Roughly what is downloaded, to say before it starts.
    size_mb: int
    #: The owner copies a code from the company's page back into Shortlist.
    pastes_code: bool
    #: Where its sign-in page may be. A link anywhere else is not shown.
    sign_in_hosts: tuple[str, ...]
    sign_in: tuple[str, ...]
    sign_out: tuple[str, ...] = ()
    #: What the owner can do when the company refuses a request.
    when_refused: str = "Your plan or your server's region may not allow it."
    #: What a whole code looks like. A program given half of one asks again, where nobody would see it.
    code_shape: str = r"\S+"
    #: The model used when the owner picked none; "" leaves it to the program.
    usual_model: str = ""
    extra_environment: dict[str, str] = field(default_factory=dict)

    @property
    def plan(self) -> str:
        return f"{self.title} plan"

    def release(self, http: httpx.Client, arch: str) -> Release:
        """The newest version. ``arch`` is "x64" or "arm64"."""
        raise NotImplementedError

    def prepare(self, place: Place) -> None:
        """Write the settings the program needs before it is first run."""

    def link(self, said: str) -> Link | None:
        """The sign-in page in what the program has printed so far, once all of it is there."""
        hosts = "|".join(re.escape(host) for host in self.sign_in_hosts)
        found = re.search(rf"https://(?:{hosts})/\S+(?=\s)", said)
        if found is None:
            return None
        code = _CODE.search(said)
        if not self.pastes_code and code is None:
            return None
        return Link(found[0], "" if self.pastes_code else code[0])

    def account(self, run: Run, said: str) -> str | None:
        """Whose sign-in it holds, as an e-mail address or name; "" when it doesn't say, None when signed out.

        ``said`` is what signing in printed.
        """
        raise NotImplementedError

    def models(self, run: Run) -> list[str]:
        """The models the owner may choose from."""
        return []

    def launch(self, place: Place, job: Job) -> Launch:
        raise NotImplementedError

    def read(self, event: dict, reply: Reply) -> None:
        """Add one line of the program's JSON output to ``reply``."""
        raise NotImplementedError

    def finish(self, place: Place, reply: Reply) -> None:
        """Called once the program has ended, for a program that reports what it used in a file."""


def address_in(said: str) -> str:
    found = _ADDRESS.search(said)
    return found[0] if found else ""


def fetch_text(http: httpx.Client, url: str) -> str:
    response = http.get(url)
    response.raise_for_status()
    return response.text


def fetch_json(http: httpx.Client, url: str) -> dict:
    return json.loads(fetch_text(http, url))


def tool_guide(tools: Sequence[ToolSpec], how: str) -> str:
    """The tools written out, for a program that otherwise tells its model only their names."""
    if not tools:
        return ""
    listed = "\n\n".join(f"{t.name}: {t.description}\nArguments: {json.dumps(t.schema)}" for t in tools)
    return f"\n\n{how}\n\n{listed}"
