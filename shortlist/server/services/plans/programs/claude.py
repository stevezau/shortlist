"""Claude, through Claude Code."""

from __future__ import annotations

import json

import httpx

from shortlist.server.services.plans.programs.base import (
    Job,
    Launch,
    Place,
    Program,
    Release,
    Reply,
    Run,
    fetch_json,
    fetch_text,
)
from shortlist.server.services.plans.tool_server import NAME

_RELEASES = "https://downloads.claude.ai/claude-code-releases"


class ClaudeProgram(Program):
    def release(self, http: httpx.Client, arch: str) -> Release:
        version = fetch_text(http, f"{_RELEASES}/latest").strip()
        built = fetch_json(http, f"{_RELEASES}/{version}/manifest.json")["platforms"][f"linux-{arch}"]
        return Release(version, f"{_RELEASES}/{version}/linux-{arch}/{built['binary']}", "sha256", built["checksum"])

    def account(self, run: Run, said: str) -> str | None:
        code, printed = run(["auth", "status"])
        if code != 0:
            return None
        status = json.loads(printed[printed.index("{") : printed.rindex("}") + 1])
        return str(status.get("email") or "") if status.get("loggedIn") else None

    def models(self, run: Run) -> list[str]:
        return ["sonnet", "opus", "haiku"]

    def launch(self, place: Place, job: Job) -> Launch:
        servers = {NAME: {"type": "http", "url": job.tools_url}} if job.tools_url else {}
        return Launch(
            [
                "--print",
                "--output-format=stream-json",
                "--verbose",
                # None of its own tools, and nothing it could find in a settings file.
                "--tools=",
                "--strict-mcp-config",
                f"--mcp-config={place.write('tools.json', json.dumps({'mcpServers': servers}))}",
                f"--allowedTools=mcp__{NAME}__*",
                "--setting-sources=",
                "--disable-slash-commands",
                "--no-session-persistence",
                f"--system-prompt-file={place.write('system.txt', job.system)}",
                f"--model={job.model or self.usual_model}",
            ],
            stdin=job.message,
        )

    def read(self, event: dict, reply: Reply) -> None:
        if event.get("type") == "assistant":
            # Counted as it goes, so a row's token limit works while the program is still running. Each part of a
            # message, such as one of its tool calls, comes on its own and repeats what the whole message used.
            message = event["message"]
            if (part_of := str(message.get("id") or "")) != reply.counted:
                reply.counted = part_of
                reply.tokens += _used(message.get("usage") or {})
        elif event.get("type") == "result":
            usage = event.get("usage") or {}
            reply.tokens, reply.output_tokens = _used(usage), int(usage.get("output_tokens") or 0)
            said = str(event.get("result") or "")
            if event.get("is_error"):
                reply.failed = said or str(event.get("subtype") or "error")
            else:
                reply.text = said


def _used(usage: dict) -> int:
    kinds = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
    return sum(int(usage.get(kind) or 0) for kind in kinds)


CLAUDE = ClaudeProgram(
    id="claude",
    title="Claude",
    destination="https://api.anthropic.com",
    size_mb=330,
    pastes_code=True,
    sign_in_hosts=("claude.ai", "claude.com"),
    sign_in=("auth", "login", "--claudeai"),
    sign_out=("auth", "logout"),
    code_shape=r"[^\s#]+#[^\s#]+",
    usual_model="sonnet",
    extra_environment={
        "DISABLE_AUTOUPDATER": "1",
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        # Without this, "@/some/file" in a message is replaced by that file.
        "CLAUDE_CODE_DISABLE_FILE_MENTIONS": "1",
    },
)
