"""Google AI, through Antigravity's own command-line program."""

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
    fetch_json,
    tool_guide,
    write_private,
)
from shortlist.server.services.plans.tool_server import NAME

_RELEASES = "https://antigravity-cli-auto-updater-974169037036.us-central1.run.app/manifests"
_CALLING = f"Call these tools with call_mcp_tool, with {NAME} as the ServerName:"


class GoogleProgram(Program):
    def release(self, http: httpx.Client, arch: str) -> Release:
        newest = fetch_json(http, f"{_RELEASES}/linux_{'amd64' if arch == 'x64' else 'arm64'}.json")
        return Release(newest["version"], newest["url"], "sha512", newest["sha512"])

    def account(self, run: Run, said: str) -> str | None:
        code, printed = run(["login", "--status"])
        return address_in(printed) or address_in(said) if code == 0 else None

    def models(self, run: Run) -> list[str]:
        code, printed = run(["models"])
        return re.findall(r"^\s*(?:[*-] )?((?:gemini|claude|gpt)[\w.-]+)", printed, re.MULTILINE) if code == 0 else []

    def launch(self, place: Place, job: Job) -> Launch:
        settings = place.home / ".gemini"
        servers = {NAME: {"serverUrl": job.tools_url}} if job.tools_url else {}
        write_private(settings / "config" / "mcp_config.json", json.dumps({"mcpServers": servers}))
        write_private(
            settings / "antigravity-cli" / "settings.json",
            json.dumps({"permissions": {"allow": [f"mcp({NAME}/*)"], "deny": ["command(*)", "read_file(*)"]}}),
        )
        # An agent of ours with an empty tool list is what leaves out every tool of its own. There is no option for it.
        system = job.system + tool_guide(job.tools, _CALLING)
        write_private(
            settings / "config" / "agents" / f"{NAME}.md",
            f"---\nname: {NAME}\ndescription: {NAME}\ntools: []\n---\n{system}\n",
        )
        message = {"event": "user", "message": {"role": "user", "content": job.message}}
        return Launch(
            [
                "--no-server",
                "--disable-slash-commands",
                f"--agent={NAME}",
                "--output-format=stream-json",
                "--input-format=stream-json",
                *([f"--model={job.model}"] if job.model else []),
                "--print=",
            ],
            stdin=json.dumps(message) + "\n",
        )

    def read(self, event: dict, reply: Reply) -> None:
        if event.get("event") != "result":
            return
        result = event["result"]
        usage = result.get("usage") or {}
        reply.tokens, reply.output_tokens = usage.get("total_tokens") or 0, usage.get("output_tokens") or 0
        reply.text = str(result.get("response") or "")
        if result.get("status") != "SUCCESS":
            reply.failed = str(result.get("error") or "error")


GOOGLE = GoogleProgram(
    id="google",
    title="Google AI",
    destination="https://antigravity.google",
    size_mb=380,
    pastes_code=True,
    sign_in_hosts=("accounts.google.com",),
    sign_in=("login", "--no-browser"),
    sign_out=("logout",),
    packed_as="antigravity",
    extra_environment={"AGY_CLI_DISABLE_AUTO_UPDATE": "1", "AGY_CLI_FORCE_FILE_TOKEN_STORAGE": "1"},
)
