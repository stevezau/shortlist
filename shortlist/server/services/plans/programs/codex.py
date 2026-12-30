"""ChatGPT, through OpenAI's Codex."""

from __future__ import annotations

import json
import re

import httpx

from shortlist.server.services.plans.programs.base import (
    Job,
    Launch,
    Link,
    Place,
    Program,
    Release,
    Reply,
    Run,
    fetch_json,
    write_private,
)
from shortlist.server.services.plans.tool_server import NAME

#: OpenAI's own package. GitHub has the same file, but tells an address its checksum only 60 times an hour.
_RELEASES = "https://registry.npmjs.org/@openai/codex"
_TARGET = {"x64": "x86_64", "arm64": "aarch64"}
#: It colours what it prints even when told not to.
_COLOUR = re.compile(r"\x1b\[[0-9;]*m")

#: Its own ways to act, all switched off. It refuses to start over a name it doesn't know, so none can come back
#: unnoticed under another name.
_OFF = (
    "shell_tool",
    "code_mode_host",
    "view_image",
    "image_generation",
    "browser_use",
    "browser_use_external",
    "in_app_browser",
    "computer_use",
    "apps",
    "plugins",
    "hooks",
    "multi_agent",
    "goals",
    "tool_suggest",
    "skill_mcp_dependency_install",
    "daemon_auto_start",
)

#: With its bundled skills on, "$" and a skill's name in somebody's text would add that skill to the prompt.
_SETTINGS = """\
cli_auth_credentials_store = "file"
check_for_update_on_startup = false
approval_policy = "never"
include_environment_context = false
include_permissions_instructions = false
include_collaboration_mode_instructions = false
project_doc_max_bytes = 0
{instructions}
[history]
persistence = "none"

[analytics]
enabled = false

[feedback]
enabled = false

[skills]
include_instructions = false

[skills.bundled]
enabled = false
"""
#: Without the first of these, most models would have to write a script to call a tool.
_TOOLS = """
[features.code_mode]
direct_only_tool_namespaces = ["mcp__{name}"]

[mcp_servers.{name}]
url = {url}
required = true
default_tools_approval_mode = "approve"
supports_parallel_tool_calls = true
omit_tools_from = ["deferred", "code_mode"]
tool_timeout_sec = 300
"""


class CodexProgram(Program):
    def release(self, http: httpx.Client, arch: str) -> Release:
        version = fetch_json(http, f"{_RELEASES}/latest")["version"]
        built = fetch_json(http, f"{_RELEASES}/{version}-linux-{arch}")["dist"]
        algorithm, _, digest = built["integrity"].partition("-")
        inside = f"package/vendor/{_TARGET[arch]}-unknown-linux-musl/bin/codex"
        return Release(version, built["tarball"], algorithm, digest, packed_as=inside)

    def prepare(self, place: Place) -> None:
        self._settings(place)

    @staticmethod
    def _settings(place: Place, instructions: str = "", tools_url: str = "") -> None:
        settings = _SETTINGS.format(instructions=instructions)
        if tools_url:
            settings += _TOOLS.format(name=NAME, url=json.dumps(tools_url))
        write_private(place.home / ".codex" / "config.toml", settings)

    def link(self, said: str) -> Link | None:
        return super().link(_COLOUR.sub("", said))

    def account(self, run: Run, said: str) -> str | None:
        # It says only that somebody is signed in. Who is in the sign-in itself, which Shortlist never reads.
        code, _printed = run(["login", "status"])
        return "" if code == 0 else None

    def models(self, run: Run) -> list[str]:
        code, printed = run(["debug", "models"])
        if code != 0 or "{" not in printed:
            return []
        listed, _end = json.JSONDecoder().raw_decode(printed[printed.index("{") :])
        # The others are offered a tool of its own that changes files. It is refused, but nothing turns it off.
        safe = [model for model in listed["models"] if model.get("tool_mode") == "code_mode_only"]
        return [str(model["slug"]) for model in safe if model.get("visibility") == "list"]

    def launch(self, place: Place, job: Job) -> Launch:
        system = place.write("system.txt", job.system)
        self._settings(place, f"model_instructions_file = {json.dumps(str(system))}\n", job.tools_url)
        return Launch(
            [
                "exec",
                "--json",
                "--color=never",
                "--ephemeral",
                "--ignore-rules",
                "--skip-git-repo-check",
                "--sandbox=read-only",
                "--web-search=disabled",
                "--no-subagents",
                *(f"--disable={feature}" for feature in _OFF),
                *([f"--model={job.model}"] if job.model else []),
                "-",
            ],
            stdin=job.message,
        )

    def read(self, event: dict, reply: Reply) -> None:
        kind, item = event.get("type"), event.get("item") or {}
        if kind == "item.completed" and item.get("type") == "agent_message":
            reply.text = str(item.get("text") or "")
        elif kind == "item.started" and item.get("type") == "mcp_tool_call":
            reply.text = ""
        elif kind == "turn.completed":
            usage = event.get("usage") or {}
            reply.output_tokens = int(usage.get("output_tokens") or 0)
            reply.tokens = int(usage.get("input_tokens") or 0) + reply.output_tokens
        elif kind == "turn.failed":  # An "error" on its own is a hiccup it gets over.
            reply.failed = str((event.get("error") or {}).get("message") or "error")


CODEX = CodexProgram(
    id="codex",
    title="ChatGPT",
    destination="https://chatgpt.com",
    size_mb=160,
    pastes_code=False,
    sign_in_hosts=("auth.openai.com",),
    sign_in=("login", "--device-auth"),
    sign_out=("logout",),
)
