"""GitHub Copilot, through Copilot CLI."""

from __future__ import annotations

import json
import re
import shutil

import httpx

from shortlist.server.services.plans.programs.base import (
    Job,
    Launch,
    Place,
    Program,
    Release,
    Reply,
    Run,
    fetch_text,
    write_private,
)
from shortlist.server.services.plans.tool_server import NAME

_RELEASES = "https://github.com/github/copilot-cli/releases"
_USED = "used.json"


class CopilotProgram(Program):
    def release(self, http: httpx.Client, arch: str) -> Release:
        newest = str(http.get(f"{_RELEASES}/latest").url)
        tag = newest.rsplit("/", 1)[-1]
        name = f"copilot-linux-{arch}.tar.gz"
        listed = fetch_text(http, f"{_RELEASES}/download/{tag}/SHA256SUMS.txt")
        sums = {file: digest for digest, file in (line.split() for line in listed.splitlines() if line.strip())}
        return Release(
            tag.removeprefix("v"), f"{_RELEASES}/download/{tag}/{name}", "sha256", sums[name], packed_as="copilot"
        )

    def prepare(self, place: Place) -> None:
        # It keeps a sign-in in the system's password store, which a container doesn't have, and otherwise asks.
        # `remoteExport` is on by default, and copies every session to the owner's GitHub account.
        settings = {"storeTokenPlaintext": True, "remoteExport": False}
        write_private(place.home / ".copilot" / "settings.json", json.dumps(settings))
        _forget_sessions(place)

    def account(self, run: Run, said: str) -> str | None:
        # It has no command that says who is signed in, and signing in fails with an exit code when it didn't work.
        found = re.search(r"\bas (?:user )?@?([A-Za-z0-9][A-Za-z0-9-]*)", said)
        return found[1] if found else ""

    def models(self, run: Run) -> list[str]:
        _code, printed = run(["help", "config"])
        listed = printed.partition("`model`:")[2].partition("\n\n")[0]
        return re.findall(r'^\s*- "([\w.-]+)"', listed, re.MULTILINE)

    def launch(self, place: Place, job: Job) -> Launch:
        servers = {NAME: {"type": "http", "url": job.tools_url, "tools": ["*"]}} if job.tools_url else {}
        return Launch(
            [
                "--no-auto-update",
                "--output-format=json",
                # Only tools from outside: none of its own are shown to the model.
                "--available-tools=mcp:*",
                f"--allow-tool={NAME}",
                f"--additional-mcp-config=@{place.write('tools.json', json.dumps({'mcpServers': servers}))}",
                "--disable-builtin-mcps",
                "--no-custom-instructions",
                "--no-ask-user",
                "--no-color",
                f"--usage-output-file={place.tmp / _USED}",
                *([f"--model={job.model}"] if job.model else []),
            ],
            stdin=f"{job.system}\n\n{job.message}",
        )

    def read(self, event: dict, reply: Reply) -> None:
        data = event.get("data") or {}
        kind = str(event.get("type") or "")
        if kind == "assistant.message":
            reply.output_tokens += int(data.get("outputTokens") or 0)
            if not data.get("toolRequests"):
                reply.text = str(data.get("content") or "")
        elif kind.endswith("error"):
            reply.failed = str(data.get("message") or kind)

    def finish(self, place: Place, reply: Reply) -> None:
        try:
            used = json.loads((place.tmp / _USED).read_text(encoding="utf-8"))
            for model in used["modelMetrics"].values():
                reply.tokens += model["usage"]["inputTokens"] + model["usage"]["outputTokens"]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            reply.tokens = reply.output_tokens
        _forget_sessions(place)


def _forget_sessions(place: Place) -> None:
    """Delete what it keeps of each request, which names what people watch. It has no setting to keep nothing."""
    kept = place.home / ".copilot"
    for folder in ("session-state", "logs"):
        shutil.rmtree(kept / folder, ignore_errors=True)
    for file in kept.glob("session-store.db*"):
        file.unlink(missing_ok=True)


COPILOT = CopilotProgram(
    id="copilot",
    title="GitHub Copilot",
    destination="https://api.githubcopilot.com",
    size_mb=190,
    pastes_code=False,
    sign_in_hosts=("github.com",),
    sign_in=("--no-auto-update", "login", "--device-code"),
    when_refused="Check at github.com/settings/copilot that you have a Copilot plan and that Copilot CLI is turned on.",
    extra_environment={"COPILOT_AUTO_UPDATE": "false"},
)
