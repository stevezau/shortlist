#!/usr/bin/env python3
"""The command lines of Codex, Claude Code, Copilot CLI, Grok Build and Antigravity, as far as Shortlist drives them.

One script for all five: which one it is comes from the folder it is run from (``<id>/program/<version>/run``). Like
the real ones it takes the tool server's address from its own settings, and it refuses to run without the options that
keep its own tools away.

``LOG`` and ``STEER`` are filled in by whoever installs a copy. ``STEER`` is a JSON file that says how to behave, and a
"FAIL <kind>", "SILENT", "IGNORE" or "SIGILL" in the prompt does the same for one run.
"""

from __future__ import annotations

import json
import os
import re
import signal
import stat
import sys
import threading
import time
import tomllib
import urllib.request
from pathlib import Path

LOG = Path("__LOG__")
STEER = Path("__STEER__")

PROGRAM = Path(__file__).parents[2].name
VERSION = Path(__file__).parent.name
ROOT = Path(__file__).parents[2]
HOME = Path(os.environ.get("HOME", "/nonexistent"))
SIGNED_IN = HOME / "signed-in"
ARGS = sys.argv[1:]

#: What each says when it fails, with words of its own that must never reach the owner.
FAILURES = {
    "limit": "Usage limit reached for your plan. PROGRAM-WORDS",
    "signed-out": "Invalid API key. Please run /login PROGRAM-WORDS",
    "refused": "403 Forbidden PROGRAM-WORDS",
    "unexplained": "Something odd happened PROGRAM-WORDS",
}
#: One reply's tokens: all of them, and those the model wrote.
ALL, WRITTEN = 59, 9


def steer() -> dict:
    return json.loads(STEER.read_text()) if STEER.exists() else {}


def modes() -> dict[str, int]:
    found = {}
    for path in ROOT.rglob("*"):
        relative = path.relative_to(ROOT)
        if relative.parts[0] not in ("program", "tmp", "work", "home"):
            continue
        found[relative.as_posix()] = stat.S_IMODE(path.stat().st_mode)
    found["."] = stat.S_IMODE(ROOT.stat().st_mode)
    return found


def log(**entry) -> None:
    with LOG.open("a") as file:
        file.write(json.dumps({"program": PROGRAM, "pid": os.getpid(), **entry}) + "\n")


def emit(event: dict) -> None:
    print(json.dumps(event), flush=True)


def refuse(why: str) -> None:
    print(f"refusing to run: {why}", file=sys.stderr, flush=True)
    log(refused=why)
    sys.exit(64)


def need(*flags: str) -> None:
    for flag in flags:
        if flag not in ARGS:
            refuse(f"missing {flag}")


def value(flag: str) -> str:
    found = [arg.removeprefix(f"{flag}=") for arg in ARGS if arg.startswith(f"{flag}=")]
    if not found:
        refuse(f"missing {flag}=")
    return found[0]


# The sign-in, and the commands around it.


def ask_for_code() -> None:
    how = steer().get("login", "ok")
    for line in sys.stdin:
        code = line.strip()
        log(pasted=code)
        if how == "deaf":
            continue
        if how == "wrong-code" or code.startswith("wrong"):
            print("OAuth error: Invalid code PROGRAM-WORDS", flush=True)
            sys.exit(1)
        break


def login() -> None:
    how = steer().get("login", "ok")
    if how == "no-link":
        print("Could not reach the sign-in service PROGRAM-WORDS", flush=True)
        sys.exit(1)
    if how == "hang-before-link":
        time.sleep(60)
    if PROGRAM == "claude":
        print("Opening browser to sign in...")
        print(
            "If the browser didn't open, visit: https://claude.com/cai/oauth/authorize?code=true&state=abc", flush=True
        )
        print("Paste code here if prompted > ", flush=True)
    elif PROGRAM == "google":
        print("Visit this address to sign in: https://accounts.google.com/o/oauth2/v2/auth?client_id=x&state=abc")
        print("Then paste the authorization code: ", flush=True)
    elif PROGRAM == "codex":
        settings = tomllib.loads((HOME / ".codex" / "config.toml").read_text())
        if settings["cli_auth_credentials_store"] != "file":
            refuse("there is no password store here, and it was not told to keep the sign-in in a file")
        print("1. Open this link in your browser\n   \x1b[94mhttps://auth.openai.com/codex/device\x1b[0m\n")
        print("2. Enter this one-time code \x1b[90m(expires in 15 minutes)\x1b[0m", flush=True)
        print("   \x1b[94mWXYZ-98765\x1b[0m\n", flush=True)
    elif PROGRAM == "copilot":
        settings = HOME / ".copilot" / "settings.json"
        if not settings.exists() or not json.loads(settings.read_text()).get("storeTokenPlaintext"):
            refuse("there is no password store here, and it was not told to keep the sign-in in a file")
        print("To authenticate, visit https://github.com/login/device and enter code ABCD-1234.", flush=True)
    else:
        print("Open https://accounts.x.ai/oauth2/device and confirm this code: WXYZ-9876 ", flush=True)
    if how == "hang":
        time.sleep(60)
    if how == "ends":
        sys.exit(1)
    if PROGRAM in ("claude", "google"):
        ask_for_code()
    else:
        while not steer().get("approved", True):
            time.sleep(0.02)
    SIGNED_IN.write_text("yes")
    log(kept=True)
    if how == "lingers":  # Has kept the sign-in, and has not said so yet.
        time.sleep(60)
    said = {"copilot": "Signed in successfully as octo-owner.", "grok": "Logged in as owner@example.com"}
    print(said.get(PROGRAM, "Login successful."), flush=True)


def signed_in() -> bool:
    return SIGNED_IN.exists() and steer().get("status") != "out"


def logout() -> None:
    code = int(steer().get("logout_exit", 0))
    if not code:
        SIGNED_IN.unlink(missing_ok=True)
    print("Signed out.")
    sys.exit(code)


def status() -> None:
    if PROGRAM == "claude":
        emit({"loggedIn": signed_in(), "email": "owner@example.com" if signed_in() else None})
    else:
        print("Signed in as owner@example.com" if signed_in() else "Not signed in.")
    sys.exit(0 if signed_in() else 1)


def models() -> None:
    if PROGRAM == "codex":
        listed = [("gpt-made-up", "list"), ("codex-hidden", "hide")]
        emit({"models": [{"slug": slug, "visibility": seen, "tool_mode": "code_mode_only"} for slug, seen in listed]})
    elif PROGRAM == "copilot":
        print('  `model`: AI model to use.\n    - "gpt-made-up"\n    - "claude-made-up"\n\n  `theme`: colours.')
    elif PROGRAM == "grok":
        if not signed_in():
            print("You are not authenticated.")
            sys.exit(1)
        print("You are logged in with grok.com.\n\nAvailable models:\n  * grok-made-up (default)\n  - grok-code")
    else:
        if not signed_in():
            print("Not signed in.")
            sys.exit(1)
        print("Available models:\n  gemini-made-up\n  claude-made-up\n  gpt-made-up")


# One run.


def tool_server() -> tuple[str, str, str]:
    """(the tool server's address or "", the system prompt, the message), read where the real program reads them."""
    if PROGRAM == "claude":
        need("--print", "--verbose", "--output-format=stream-json", "--tools=", "--strict-mcp-config")
        need("--allowedTools=mcp__shortlist__*", "--setting-sources=", "--disable-slash-commands")
        need("--no-session-persistence")
        if os.environ.get("CLAUDE_CODE_DISABLE_FILE_MENTIONS") != "1":
            refuse("@ in a message would read a file")
        servers = json.loads(Path(value("--mcp-config")).read_text())["mcpServers"]
        url = servers.get("shortlist", {}).get("url", "")
        return url, Path(value("--system-prompt-file")).read_text(), sys.stdin.read()
    if PROGRAM == "codex":
        need("exec", "--json", "--ephemeral", "--ignore-rules", "--skip-git-repo-check", "--sandbox=read-only")
        need("--web-search=disabled", "--no-subagents", "-")
        need(*(f"--disable={tool}" for tool in ("shell_tool", "code_mode_host", "apps", "plugins", "hooks")))
        settings = tomllib.loads((HOME / ".codex" / "config.toml").read_text())
        if settings["approval_policy"] != "never":
            refuse("it would wait for somebody to say yes")
        if settings["skills"]["bundled"]["enabled"]:
            refuse("$ in a message would load one of its skills")
        servers = settings.get("mcp_servers", {})
        system = Path(settings["model_instructions_file"]).read_text()
        return servers.get("shortlist", {}).get("url", ""), system, sys.stdin.read()
    if PROGRAM == "copilot":
        need("--output-format=json", "--available-tools=mcp:*", "--allow-tool=shortlist", "--no-ask-user")
        need("--disable-builtin-mcps", "--no-custom-instructions", "--no-auto-update")
        servers = json.loads(Path(value("--additional-mcp-config").removeprefix("@")).read_text())["mcpServers"]
        url = servers.get("shortlist", {}).get("url", "")
        return url, "", sys.stdin.read()
    if PROGRAM == "grok":
        need("--output-format=streaming-json", "--tools=search_tool,use_tool", "--allow=MCPTool(shortlist__*)")
        need("--deny=Read(**)", "--no-memory", "--no-subagents", "--no-plan", "--disable-web-search", "--verbatim")
        config = tomllib.loads((HOME / ".grok" / "config.toml").read_text())
        if config["cli"]["auto_update"] or config["features"]["telemetry"]:
            refuse("it would update itself or report home")
        url = config.get("mcp_servers", {}).get("shortlist", {}).get("url", "")
        system = Path(value("--system-prompt-file")).read_text()
        return url, system, Path(value("--prompt-file")).read_text()
    need("--no-server", "--disable-slash-commands", "--agent=shortlist", "--print=")
    need("--output-format=stream-json", "--input-format=stream-json")
    gemini = HOME / ".gemini"
    agent = (gemini / "config" / "agents" / "shortlist.md").read_text()
    if not re.search(r"^tools: \[\]$", agent.split("---")[1], re.MULTILINE):
        refuse("the agent does not leave out its own tools")
    permissions = json.loads((gemini / "antigravity-cli" / "settings.json").read_text())["permissions"]
    if not {"command(*)", "read_file(*)"} <= set(permissions["deny"]):
        refuse("commands and files are not denied")
    if permissions["allow"] != ["mcp(shortlist/*)"]:
        refuse("something besides Shortlist's tools is allowed")
    servers = json.loads((gemini / "config" / "mcp_config.json").read_text())["mcpServers"]
    message = json.loads(sys.stdin.readline())["message"]["content"]
    return servers.get("shortlist", {}).get("serverUrl", ""), agent, message


_direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def rpc(url: str, method: str, params: dict | None = None, *, number: int | None = 1) -> dict:
    body = {"jsonrpc": "2.0", "method": method, "params": params or {}}
    if number is not None:
        body["id"] = number
    headers = {"content-type": "application/json", "accept": "application/json, text/event-stream"}
    request = urllib.request.Request(url, json.dumps(body).encode(), headers)
    for attempt in range(100):
        try:
            with _direct.open(request, timeout=30) as response:
                said = response.read().decode()
            break
        except urllib.error.URLError as error:
            if not isinstance(error.reason, ConnectionError) or attempt == 99:
                raise
            time.sleep(0.02)
    if number is None:
        return {}
    data = [line[5:] for line in said.splitlines() if line.startswith("data:") and line[5:].strip()]
    answer = json.loads(data[-1] if data else said)
    if "error" in answer:
        log(rpc_error=answer["error"])
        sys.exit(70)
    return answer["result"]


def call(url: str, name: str, number: int) -> dict:
    result = rpc(
        url,
        "tools/call",
        {"name": name, "arguments": {"genre": steer().get("genre", "drama"), "n": number}},
        number=number,
    )
    return {"name": name, "text": result["content"][0]["text"], "is_error": bool(result.get("isError"))}


def fail(kind: str) -> None:
    words = FAILURES[kind]
    if steer().get("on_stderr"):
        print(words, file=sys.stderr, flush=True)
    elif PROGRAM == "claude":
        emit({"type": "result", "subtype": "error_during_execution", "is_error": True, "result": words})
    elif PROGRAM == "codex":
        emit({"type": "error", "message": words})
        emit({"type": "turn.failed", "error": {"message": words}})
    elif PROGRAM == "copilot":
        emit({"type": "session.error", "data": {"errorType": "query", "message": words}})
    elif PROGRAM == "grok":
        emit({"type": "error", "message": words})
    else:
        emit({"event": "result", "result": {"status": "ERROR", "error": words, "response": ""}})
    sys.exit(1)


class Replies:
    """This program's own output, reply by reply."""

    def __init__(self) -> None:
        self.count = 0

    def calling(self, names: list[str]) -> None:
        self.count += 1
        said = "Let me look."
        if PROGRAM == "claude":
            content = [{"type": "text", "text": said}]
            content += [{"type": "tool_use", "name": f"mcp__shortlist__{name}"} for name in names]
            usage = {"input_tokens": ALL - WRITTEN, "output_tokens": WRITTEN}
            # Like the real one, it prints each part on its own and repeats what the whole message used.
            for part in content:
                emit({"type": "assistant", "message": {"id": f"m{self.count}", "content": [part], "usage": usage}})
        elif PROGRAM == "codex":
            emit({"type": "item.completed", "item": {"type": "agent_message", "text": said}})
            for name in names:
                emit({"type": "item.started", "item": {"type": "mcp_tool_call", "server": "shortlist", "tool": name}})
        elif PROGRAM == "copilot":
            requests = [{"name": f"shortlist-{name}"} for name in names]
            data = {"content": said, "toolRequests": requests, "outputTokens": WRITTEN}
            emit({"type": "assistant.message", "data": data})
        elif PROGRAM == "grok":
            emit({"type": "text", "data": said})
            for name in names:
                emit({"type": "tool_call", "data": {"name": "use_tool", "tool": f"shortlist__{name}"}})
        else:
            emit({"event": "tool_call", "tool": "call_mcp_tool"})
        # The real ones report a reply before its tools run.
        time.sleep(0.05)

    def answer(self, text: str) -> None:
        self.count += 1
        usage = {"total_tokens": ALL * self.count, "output_tokens": WRITTEN * self.count}
        if PROGRAM == "claude":
            mine = {"input_tokens": ALL - WRITTEN, "output_tokens": WRITTEN}
            said = {"id": f"m{self.count}", "content": [{"type": "text", "text": text}], "usage": mine}
            emit({"type": "assistant", "message": said})
            whole = {
                "input_tokens": usage["total_tokens"] - usage["output_tokens"],
                "output_tokens": usage["output_tokens"],
            }
            emit({"type": "result", "subtype": "success", "is_error": False, "result": text, "usage": whole})
        elif PROGRAM == "codex":
            emit({"type": "item.completed", "item": {"type": "agent_message", "text": text}})
            used = {
                "input_tokens": usage["total_tokens"] - usage["output_tokens"],
                "output_tokens": usage["output_tokens"],
            }
            emit({"type": "turn.completed", "usage": used})
        elif PROGRAM == "copilot":
            emit({"type": "assistant.message", "data": {"content": text, "toolRequests": [], "outputTokens": WRITTEN}})
            used = {
                "inputTokens": usage["total_tokens"] - usage["output_tokens"],
                "outputTokens": usage["output_tokens"],
            }
            Path(value("--usage-output-file")).write_text(json.dumps({"modelMetrics": {"made-up": {"usage": used}}}))
            emit({"type": "result", "exitCode": 0})
        elif PROGRAM == "grok":
            emit({"type": "text", "data": text[:3]})
            emit({"type": "text", "data": text[3:]})
            emit({"type": "end", "stopReason": "EndTurn", "usage": usage})
        else:
            emit({"event": "result", "result": {"status": "SUCCESS", "response": text, "usage": usage}})


def run() -> None:
    if steer().get("run") == "DEAF":  # Hangs before it has read a word of its input.
        log(deaf=True)
        time.sleep(60)
    url, system, message = tool_server()
    log(args=ARGS, env=dict(os.environ), cwd=os.getcwd(), modes=modes(), system=system, message=message, url=url)
    told = steer()
    words = message if PROGRAM != "copilot" else message.partition("The request:")[2]
    asked = re.search(r"FAIL ([a-z-]+)|SILENT|IGNORE|SIGILL", words)
    how = told.get("run") or (asked[0] if asked else "")
    if VERSION in told.get("too_old", []):
        how = "FAIL unexplained"
    if how == "SIGILL":
        signal.signal(signal.SIGILL, signal.SIG_DFL)
        os.kill(os.getpid(), signal.SIGILL)
    if how == "SILENT":
        time.sleep(60)
    if how.startswith("FAIL "):
        fail(how.removeprefix("FAIL "))

    replies = Replies()
    if not url:
        replies.answer(told.get("answer", "ready"))
        return
    rpc(
        url,
        "initialize",
        {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": PROGRAM, "version": "1"}},
    )
    rpc(url, "notifications/initialized", number=None)
    names = [tool["name"] for tool in rpc(url, "tools/list")["tools"]]
    replies.calling(names[:1])
    log(results=[call(url, names[0], 1)])
    if how == "IGNORE":
        time.sleep(60)
    pair = [names[0], names[-1]]
    replies.calling(pair)
    results: list[dict] = [{}, {}]
    threads = [
        threading.Thread(target=lambda at=at: results.__setitem__(at, call(url, pair[at], at + 2))) for at in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    log(results=results)
    replies.answer("All done.")


def main() -> None:
    words = [arg for arg in ARGS if arg != "--no-auto-update"]
    for name in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "XAI_API_KEY", "GEMINI_API_KEY", "GH_TOKEN"):
        if name in os.environ:
            refuse(f"{name} would be used instead of the plan")
    if words[:2] == ["auth", "login"] or (words[:1] == ["login"] and not {"status", "--status"} & set(words)):
        log(command=words, env=dict(os.environ), cwd=os.getcwd(), modes=modes())
        login()
        return
    commands = {
        ("auth", "status"): status,
        ("login", "status"): status,
        ("login", "--status"): status,
        ("auth", "logout"): logout,
        ("logout",): logout,
        ("models",): models,
        ("debug", "models"): models,
        ("help", "config"): models,
    }
    if known := commands.get(tuple(words)):
        log(command=words)
        known()
        return
    run()


if __name__ == "__main__":
    main()
