"""Each program's launch, to the argument, and how its own words are read."""

from __future__ import annotations

import json
import re
import shutil
import signal
import subprocess
import tomllib

import pytest

from shortlist.engine.curator.base import UserText
from shortlist.server.services.plans import connection, process
from shortlist.server.services.plans.curator import ProgramCurator
from shortlist.server.services.plans.programs import PROGRAMS
from shortlist.server.services.plans.programs.base import Place, Reply
from tests.unit.server.services.plans.plans_support import PROGRAM_IDS, TOOLS

#: Keys that would be used instead of the plan, and things of Shortlist's that a program has no business with.
KEPT_BACK = ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "SHORTLIST_CONFIG", "PLEX_TOKEN", "XAI_API_KEY", "GH_TOKEN")

ARGS = {
    "codex": [
        "exec",
        "--json",
        "--color=never",
        "--ephemeral",
        "--ignore-rules",
        "--skip-git-repo-check",
        "--sandbox=read-only",
        "--web-search=disabled",
        "--no-subagents",
        "--disable=shell_tool",
        "--disable=code_mode_host",
        "--disable=view_image",
        "--disable=image_generation",
        "--disable=browser_use",
        "--disable=browser_use_external",
        "--disable=in_app_browser",
        "--disable=computer_use",
        "--disable=apps",
        "--disable=plugins",
        "--disable=hooks",
        "--disable=multi_agent",
        "--disable=goals",
        "--disable=tool_suggest",
        "--disable=skill_mcp_dependency_install",
        "--disable=daemon_auto_start",
        "-",
    ],
    "claude": [
        "--print",
        "--output-format=stream-json",
        "--verbose",
        "--tools=",
        "--strict-mcp-config",
        "--mcp-config={tmp}/tools.json",
        "--allowedTools=mcp__shortlist__*",
        "--setting-sources=",
        "--disable-slash-commands",
        "--no-session-persistence",
        "--system-prompt-file={tmp}/system.txt",
        "--model=sonnet",
    ],
    "copilot": [
        "--no-auto-update",
        "--output-format=json",
        "--available-tools=mcp:*",
        "--allow-tool=shortlist",
        "--additional-mcp-config=@{tmp}/tools.json",
        "--disable-builtin-mcps",
        "--no-custom-instructions",
        "--no-ask-user",
        "--no-color",
        "--usage-output-file={tmp}/used.json",
    ],
    "grok": [
        "--no-auto-update",
        "--output-format=streaming-json",
        "--tools=search_tool,use_tool",
        "--allow=MCPTool(shortlist__*)",
        "--deny=Read(**)",
        "--no-memory",
        "--no-subagents",
        "--no-plan",
        "--disable-web-search",
        "--verbatim",
        "--system-prompt-file={tmp}/system.txt",
        "--prompt-file={tmp}/message.txt",
    ],
    "google": [
        "--no-server",
        "--disable-slash-commands",
        "--agent=shortlist",
        "--output-format=stream-json",
        "--input-format=stream-json",
        "--print=",
    ],
}
WRITTEN = {
    "codex": ["tmp/system.txt", "home/.codex/config.toml"],
    "claude": ["tmp/tools.json", "tmp/system.txt"],
    "copilot": ["tmp/tools.json", "home/.copilot/settings.json"],
    "grok": ["tmp/system.txt", "tmp/message.txt", "home/.grok/config.toml"],
    "google": [
        "home/.gemini/config/mcp_config.json",
        "home/.gemini/config/agents/shortlist.md",
        "home/.gemini/antigravity-cli/settings.json",
    ],
}


@pytest.fixture(params=PROGRAM_IDS)
def program(request):
    return PROGRAMS[request.param]


@pytest.fixture
def place(tmp_path, program, fake) -> Place:
    place = Place(tmp_path / "plans" / program.id)
    fake.install(place)
    return place


@pytest.fixture
def run(program, place, fake, monkeypatch) -> dict:
    """What the program was started with, for a request that has tools."""
    for name in KEPT_BACK:
        monkeypatch.setenv(name, "made-up-secret")
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.test:3128")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    turn = ProgramCurator(program, place, "").converse("You are a test.", [UserText("@/etc/passwd")], TOOLS)
    assert turn.stop == "tools"
    [seen] = fake.runs()
    return seen


def test_it_is_started_with_its_own_tools_off_and_only_ours_allowed(program, place, run):
    assert run["args"] == [arg.format(tmp=place.tmp) for arg in ARGS[program.id]]
    assert run["cwd"] == str(place.work)
    assert re.fullmatch(r"http://127\.0\.0\.1:\d+/[\w-]{32,}", run["url"])


def test_nothing_of_shortlists_environment_reaches_it(program, place, run):
    env = run["env"]

    assert not set(KEPT_BACK) & set(env)
    assert "made-up-secret" not in env.values()
    mine = {"HOME", "TMPDIR", "PATH", "LANG", "TERM", "NO_COLOR", "HTTPS_PROXY", "NO_PROXY"}
    # Python adds LC_CTYPE to the stand-in's own environment in a C locale.
    assert set(env) - {"LC_CTYPE"} == mine | set(program.extra_environment)
    assert (env["HOME"], env["TMPDIR"]) == (str(place.home), str(place.tmp))
    assert env["PATH"] == "/usr/local/bin:/usr/bin:/bin"


def test_what_is_written_for_it_is_readable_by_nobody_else(program, run):
    modes = run["modes"]

    assert {folder: modes[folder] for folder in (".", "home", "work", "tmp")} == dict.fromkeys(
        (".", "home", "work", "tmp"), 0o700
    )
    assert {name: modes[name] for name in WRITTEN[program.id]} == dict.fromkeys(WRITTEN[program.id], 0o600)


def test_its_settings_name_only_shortlists_server_and_deny_the_rest(program, place, run):
    url = run["url"]
    if program.id == "codex":
        settings = tomllib.loads((place.home / ".codex/config.toml").read_text())
        assert settings["mcp_servers"] == {
            "shortlist": {
                "url": url,
                "required": True,
                "default_tools_approval_mode": "approve",
                "supports_parallel_tool_calls": True,
                "omit_tools_from": ["deferred", "code_mode"],
                "tool_timeout_sec": 300,
            }
        }
        assert settings["features"] == {"code_mode": {"direct_only_tool_namespaces": ["mcp__shortlist"]}}
        assert (settings["approval_policy"], settings["analytics"]) == ("never", {"enabled": False})
        assert settings["skills"] == {"include_instructions": False, "bundled": {"enabled": False}}
        assert (settings["history"], settings["feedback"]) == ({"persistence": "none"}, {"enabled": False})
    elif program.id == "claude":
        assert json.loads((place.tmp / "tools.json").read_text()) == {
            "mcpServers": {"shortlist": {"type": "http", "url": url}}
        }
    elif program.id == "copilot":
        assert json.loads((place.tmp / "tools.json").read_text()) == {
            "mcpServers": {"shortlist": {"type": "http", "url": url, "tools": ["*"]}}
        }
        assert json.loads((place.home / ".copilot/settings.json").read_text()) == {"storeTokenPlaintext": True}
    elif program.id == "grok":
        assert (place.home / ".grok/config.toml").read_text() == (
            f'[cli]\nauto_update = false\n[features]\ntelemetry = false\n[mcp_servers.shortlist]\nurl = "{url}"\n'
        )
    else:
        gemini = place.home / ".gemini"
        assert json.loads((gemini / "config/mcp_config.json").read_text()) == {
            "mcpServers": {"shortlist": {"serverUrl": url}}
        }
        assert json.loads((gemini / "antigravity-cli/settings.json").read_text()) == {
            "permissions": {"allow": ["mcp(shortlist/*)"], "deny": ["command(*)", "read_file(*)"]}
        }
        agent = (gemini / "config/agents/shortlist.md").read_text()
        assert agent.startswith("---\nname: shortlist\ndescription: shortlist\ntools: []\n---\nYou are a test.")


def test_a_claude_message_that_comes_in_parts_is_counted_once():
    def part(message: str, used: int) -> dict:
        usage = {"input_tokens": 2, "cache_read_input_tokens": used, "output_tokens": 30}
        return {"type": "assistant", "message": {"id": message, "usage": usage}}

    reply = Reply()
    for event in (part("one", 1000), part("one", 1000), part("one", 1000), part("two", 2000)):
        PROGRAMS["claude"].read(event, reply)

    assert reply.tokens == 1032 + 2032


def test_the_owners_model_is_the_one_asked_for(program, place, fake):
    ProgramCurator(program, place, "made-up-model").complete("s", "u")

    [seen] = fake.runs()
    assert "--model=made-up-model" in seen["args"]
    assert len([arg for arg in seen["args"] if arg.startswith("--model")]) == 1


def test_a_helper_left_running_from_the_folder_is_found(tmp_path):
    """A helper that made its own group outlives the program, so it is found by what it is running."""
    helper = tmp_path / "program" / "helper"
    helper.parent.mkdir(parents=True)
    shutil.copy("/bin/sh", helper)
    helper.chmod(0o755)
    running = subprocess.Popen([str(helper), "-c", "read line"], stdin=subprocess.PIPE, start_new_session=True)
    try:
        finished = subprocess.Popen(["true"])
        finished.wait()

        process.stop(finished, Place(tmp_path))

        assert running.wait(timeout=10) == -signal.SIGKILL
    finally:
        running.kill()


def _link(program, *, host: str | None = None, end: str = "\n") -> str:
    host = host or program.sign_in_hosts[0]
    code = "" if program.pastes_code else "   ABCD-1234\n"
    return f"{code}Open https://{host}/device?x=1{end}"


def test_a_sign_in_link_is_taken_from_each_listed_host(program):
    for host in program.sign_in_hosts:
        link = program.link(_link(program, host=host))

        assert link.url == f"https://{host}/device?x=1"
        assert link.code == ("" if program.pastes_code else "ABCD-1234")


@pytest.mark.parametrize("host", ["evil.test", "{host}.evil.test", "evil-{host}", "user@{host}"])
def test_a_link_anywhere_else_is_not_shown(program, host):
    assert program.link(_link(program, host=host.format(host=program.sign_in_hosts[0]))) is None


def test_a_line_still_being_printed_is_not_a_link(program):
    assert program.link(_link(program, end="")) is None


@pytest.mark.parametrize("program_id", ["codex", "copilot", "grok"])
def test_a_link_waits_for_its_code(program_id):
    program = PROGRAMS[program_id]

    assert program.link(f"Open https://{program.sign_in_hosts[0]}/device \n") is None


def test_chatgpts_code_is_read_through_the_colours_it_is_printed_in():
    said = "\x1b[94mhttps://auth.openai.com/codex/device\x1b[0m\n   \x1b[94mWXYZ-98765\x1b[0m\n"

    link = PROGRAMS["codex"].link(said)

    assert (link.url, link.code) == ("https://auth.openai.com/codex/device", "WXYZ-98765")


def test_a_hiccup_chatgpt_gets_over_is_no_failure():
    reply = Reply()
    for event in (
        {"type": "error", "message": "Reconnecting... 1/5"},
        {"type": "item.completed", "item": {"type": "error", "message": "Code Mode is unavailable"}},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "Heat."}},
        {"type": "turn.completed", "usage": {"input_tokens": 50, "cached_input_tokens": 40, "output_tokens": 9}},
    ):
        PROGRAMS["codex"].read(event, reply)

    assert reply == Reply(text="Heat.", tokens=59, output_tokens=9)


def _answering(code: int, printed: str, asked: list | None = None):
    def run(args: list[str]) -> tuple[int, str]:
        if asked is not None:
            asked.append(args)
        return code, printed

    return run


@pytest.mark.parametrize(
    ("program_id", "code", "printed", "said", "account", "command"),
    [
        ("codex", 0, "Logged in using ChatGPT", "", "", ["login", "status"]),
        ("codex", 1, "Not logged in", "", None, ["login", "status"]),
        ("claude", 0, '{"loggedIn": true, "email": "a@example.com"}', "", "a@example.com", ["auth", "status"]),
        ("claude", 0, 'note\n{"loggedIn": true}', "", "", ["auth", "status"]),
        ("claude", 0, '{"loggedIn": false}', "", None, ["auth", "status"]),
        ("claude", 1, "", "", None, ["auth", "status"]),
        ("copilot", 0, "", "Signed in successfully as octo-owner.", "octo-owner", None),
        ("copilot", 0, "", "Logged in as user @octo-owner", "octo-owner", None),
        ("copilot", 0, "", "Done.", "", None),
        ("grok", 0, "You are logged in.", "Logged in as a@example.com", "a@example.com", ["models"]),
        ("grok", 0, "You are logged in.", "Done.", "", ["models"]),
        ("grok", 1, "You are Not Authenticated.", "a@example.com", None, ["models"]),
        ("google", 0, "Signed in as a@example.com", "", "a@example.com", ["login", "--status"]),
        ("google", 0, "Signed in.", "as b@example.com.", "b@example.com", ["login", "--status"]),
        ("google", 0, "Signed in.", "", "", ["login", "--status"]),
        ("google", 1, "Not signed in.", "a@example.com", None, ["login", "--status"]),
    ],
)
def test_whose_sign_in_it_holds(program_id, code, printed, said, account, command):
    asked: list = []

    assert PROGRAMS[program_id].account(_answering(code, printed, asked), said) == account

    assert asked == ([command] if command else [])


@pytest.mark.parametrize(
    ("program_id", "printed", "models"),
    [
        (
            "codex",
            'WARNING: a note\n{"models": [{"slug": "a", "visibility": "list", "tool_mode": "code_mode_only"}, '
            '{"slug": "b", "visibility": "hide", "tool_mode": "code_mode_only"}, '
            '{"slug": "changes-files", "visibility": "list", "tool_mode": null}]}\n',
            ["a"],
        ),
        ("codex", "no list", []),
        ("claude", "", ["sonnet", "opus", "haiku"]),
        (
            "copilot",
            '  `model`: AI model.\n    - "gpt-made-up"\n    - "claude-made-up"\n\n  `theme`:\n    - "dark"',
            ["gpt-made-up", "claude-made-up"],
        ),
        ("copilot", "no settings listed", []),
        ("grok", "Available models:\n  * grok-made-up (default)\n  - grok-code\n", ["grok-made-up", "grok-code"]),
        ("google", "Models:\n  gemini-made-up\n  * claude-made-up\n  other\n", ["gemini-made-up", "claude-made-up"]),
    ],
)
def test_the_models_it_offers(program_id, printed, models):
    assert PROGRAMS[program_id].models(_answering(0, printed)) == models


def test_google_offers_no_models_when_it_fails():
    assert PROGRAMS["google"].models(_answering(1, "  gemini-made-up")) == []


@pytest.mark.parametrize(
    ("program_id", "code", "whole"),
    [
        ("claude", "abc_-123#state456", True),
        ("claude", "abc123", False),
        ("claude", "abc123#", False),
        ("claude", "#state", False),
        ("claude", "a#b#c", False),
        ("claude", "a b#c", False),
        ("google", "4/0Ab-made_up", True),
        ("google", "two words", False),
    ],
)
def test_what_a_whole_code_looks_like(program_id, code, whole):
    assert bool(re.fullmatch(PROGRAMS[program_id].code_shape, code)) is whole


def test_a_program_is_listed_under_its_own_id():
    assert list(PROGRAMS) == ["codex", "claude", "copilot", "grok", "google"]
    assert all(connection.Connection(name).program.id == name for name in PROGRAMS)
