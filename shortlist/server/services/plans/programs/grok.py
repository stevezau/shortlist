"""Grok, through Grok Build."""

from __future__ import annotations

import json
import re

import httpx

from shortlist.server.services.plans.programs.base import (
    Job,
    Launch,
    Place,
    Program,
    Release,
    Reply,
    Run,
    address_in,
    fetch_text,
    tool_guide,
    write_private,
)
from shortlist.server.services.plans.tool_server import NAME

_RELEASES = "https://x.ai/cli"
_CALLING = f"Call these tools with use_tool, naming each one {NAME}__ and then its name:"


class GrokProgram(Program):
    def release(self, http: httpx.Client, arch: str) -> Release:
        version = fetch_text(http, f"{_RELEASES}/stable").strip()
        url = f"{_RELEASES}/grok-{version}-linux-{'x86_64' if arch == 'x64' else 'aarch64'}"
        # The company publishes no checksum beside it, but the server names one for the file it is sending.
        said = http.head(url)
        said.raise_for_status()
        md5 = next(h.removeprefix("md5=") for h in said.headers.get_list("x-goog-hash") if h.startswith("md5="))
        return Release(version, url, "md5", md5)

    def prepare(self, place: Place) -> None:
        self._settings(place, "")

    @staticmethod
    def _settings(place: Place, tools_url: str) -> None:
        lines = ["[cli]", "auto_update = false", "[features]", "telemetry = false"]
        if tools_url:
            lines += [f"[mcp_servers.{NAME}]", f"url = {json.dumps(tools_url)}"]
        write_private(place.home / ".grok" / "config.toml", "\n".join(lines) + "\n")

    def account(self, run: Run, said: str) -> str | None:
        _code, printed = run(["models"])
        return None if "not authenticated" in printed.lower() else address_in(said)

    def models(self, run: Run) -> list[str]:
        _code, printed = run(["models"])
        return re.findall(r"^\s*[*-] ([\w.-]+)", printed, re.MULTILINE)

    def launch(self, place: Place, job: Job) -> Launch:
        self._settings(place, job.tools_url)
        system = job.system + tool_guide(job.tools, _CALLING)
        return Launch(
            [
                "--no-auto-update",
                "--output-format=streaming-json",
                # The two that reach tools from outside. Everything of its own is left out.
                "--tools=search_tool,use_tool",
                f"--allow=MCPTool({NAME}__*)",
                # "@/some/file" in a message is otherwise replaced by that file, whatever its tools may do.
                "--deny=Read(**)",
                "--no-memory",
                "--no-subagents",
                "--no-plan",
                "--disable-web-search",
                "--verbatim",
                f"--system-prompt-file={place.write('system.txt', system)}",
                f"--prompt-file={place.write('message.txt', job.message)}",
                *([f"--model={job.model}"] if job.model else []),
            ]
        )

    def read(self, event: dict, reply: Reply) -> None:
        kind = event.get("type")
        if kind == "text":
            reply.text += str(event.get("data") or "")
        elif kind == "tool_call":
            reply.text = ""
        elif kind == "end":
            usage = event.get("usage") or {}
            reply.tokens, reply.output_tokens = usage.get("total_tokens") or 0, usage.get("output_tokens") or 0
        elif kind == "error":
            reply.failed = str(event.get("message") or "error")


GROK = GrokProgram(
    id="grok",
    title="Grok",
    destination="https://api.x.ai",
    size_mb=240,
    pastes_code=False,
    sign_in_hosts=("accounts.x.ai", "auth.x.ai", "grok.com"),
    sign_in=("--no-auto-update", "login", "--device-auth"),
    sign_out=("--no-auto-update", "logout"),
    extra_environment={"GROK_MEMORY": "0", "GROK_WORKFLOWS": "0", "DISABLE_TELEMETRY": "1"},
)
