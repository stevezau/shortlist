---
title: "Connect an AI assistant"
description: Let Claude Code, Codex or another AI app manage Shortlist. Turn it on in Settings, connect each app and choose what it may do.
heading: Connect an assistant
updated: 2026-12-30
---

An AI app such as Claude Code or Codex can manage Shortlist for you: add rows, change settings and start runs. It
connects over MCP, the standard way for AI apps to use other software.

1. Open **Settings → Connections** and find **AI assistants**.
2. Check **Shortlist's address** and press **Turn on**. No restart is needed.
3. Press **Connect an app**, choose the app and paste what it shows you.

You choose **View only** or **Manage Shortlist** for each app, and you can disconnect one at any time. The
[Ask Shortlist](ai.md#ask-shortlist) panel works without any of this.

This is separate from **Settings → System → API access**. That API token has the owner's full power.
Never put it in an AI app. An assistant's key begins with `shla_` and works only at the MCP address.

## What an assistant can do

An assistant can help with:

- Assisted setup once Plex ownership is linked.
- Non-secret settings, people and their row overrides, saved themes, rows, audiences, seasons and
  schedules.
- Recommendation previews, authorized runs, requests and supported maintenance.

A configured integration still needs a successful service test, and a saved row still needs a
successful run and delivery check.

Only you can do these, and a Manage Shortlist connection doesn't change that:

- Install Shortlist, set the deployment timezone and URL, link Plex ownership, enter secrets and
  approve connection permissions and exact plans.
- Upload custom posters, back up and restore, transfer or undo the watching account, send
  notification tests, run support diagnostics and uninstall.
- Release an uncertain acquisition for retry, because a retry could repeat a request.

An assistant can explain those steps and continue after you complete them. See the
[assistant reference](../reference/assistant.md) for tool names, fields and permission boundaries.

## Choose the address

Shortlist fills in the address your browser has open. What that address is decides which apps can connect:

- **`https://`**: any app. Claude and ChatGPT on the web also need it to open away from home.
- **`http://` on your home network**, such as `http://192.168.1.20:5959`: apps on your network, each with a key. The
  key is sent without encryption, as your Shortlist sign-in already is at that address. Private IP addresses,
  Tailscale addresses, names with no dot and names ending in `.local`, `.lan`, `.home`, `.internal` or
  `.home.arpa` count as your home network.
- **`http://localhost`**: apps on the same machine.

Plain `http://` at any other address is refused. If Shortlist runs under a subpath, the address ends with it.

Shortlist answers apps only at this address. **Change address** moves it, and each connected app then needs the new
one: a key keeps working, and an app that signed in through the browser signs in again. After **Turn off** no app
can reach Shortlist, though what one is doing at that moment may still finish. Your connections are kept.

### Set it on the container

`SHORTLIST_MCP_URL` sets the address from outside the app, with `/mcp` on the end:

```text
https://media.example.com/shortlist/mcp
```

It wins over the address in Settings, and you change it by restarting the container. Use it to let an assistant help
finish setup, before Settings is open to you. Sign in with Plex first, then connect the app. It checks what is missing
and sends you to the browser for anything it can't do, such as entering the TMDB key. You review and approve the
people sync and the final setup step.

## Connect an app

### Claude Code

At an `https://` or `localhost` address, run these and allow the connection in your browser:

```bash
claude mcp add --transport http --scope user shortlist "https://media.example.com/mcp"
claude mcp login shortlist
```

At an `http://` home network address, press **Create key** and run the command it shows. For a new key later, run
`claude mcp remove shortlist` first.

### Codex

At an `https://` or `localhost` address, run this and allow the connection in your browser:

```bash
codex mcp add shortlist --url "https://media.example.com/mcp"
```

At an `http://` home network address, press **Create key**, add what it shows to `~/.codex/config.toml` and restart
Codex.

### Another app

Give it the address. If it asks how to sign in, choose OAuth. If it only takes a key, press **Use a key instead** and
enter the key as its bearer token. At an `http://` home network address it always needs a key: press **Create key**.

## Approve a connection

An app that signs in through your browser shows a consent page first. Choose its access, and check where
the page says access will be sent: a web address, or **this computer** for an app running on your own
machine. The app chooses its own name, so deny a request whose address you don't recognise. Otherwise
press **Allow connection**. A connection lasts 90 days.

- **View only** can read settings, rows, people and activity. It can't prepare or apply changes,
  start runs, cancel work or dispatch requests.
- **Manage Shortlist** covers supported changes and normal runs of saved rows for current and future
  people and libraries. Row audiences and Plex sharing rules still decide who sees each row.

A client that asks for limited permissions gets only those, whichever you choose. If a client needs a
newly available permission, reconnect and consent again.

Normal runs use Shortlist's configured services and may incur provider charges. Shortlist doesn't
set an app-wide spending cap for these runs. The assistant can't supply a prompt, model, service URL
or paid budget override to a configured run.

With an [AI plan](ai.md#use-an-ai-plan), the assistant can't start a paid run that needs AI web search, AI names
similar titles or a new AI row list.

## Look after a key

Shortlist shows a key once and can't show it again. The app keeps it in its own settings file, and a command you paste
can stay in your terminal's history. Never put a key in a web address or a chat message. A key stops working after
90 days, or as soon as you press **Disconnect** on its connection. **New key** on a connection makes another.

## Apps that start a local program

Some desktop apps can only start a local program, not open an address. Shortlist's `shortlist-mcp-stdio` command is
that program: it forwards the app's messages to the same address. It needs a key.

When Shortlist runs in Docker, the client can launch the command inside the existing container.
Replace `<container>` with its name:

```toml
[mcp_servers.shortlist]
command = "docker"
args = ["exec", "-i", "-e", "SHORTLIST_MCP_URL", "-e", "SHORTLIST_MCP_CREDENTIAL", "<container>", "shortlist-mcp-stdio"]
env_vars = ["SHORTLIST_MCP_URL", "SHORTLIST_MCP_CREDENTIAL"]
```

Export both values before launching the client. `SHORTLIST_MCP_URL` must be the address on the **AI assistants** page,
with its `/mcp`. The bridge refuses URL credentials, the owner's API token (`shl_`), and plain HTTP outside your home
network. It writes protocol messages only to stdout and sends a redacted startup
error to stderr.

The canonical URL must also be reachable from inside the container. With a different host port or
an address reachable only from the host, run the bridge from a local Shortlist installation instead,
or use the canonical HTTPS address that both environments can reach.

Claude Code supports [environment references in `.mcp.json`](https://code.claude.com/docs/en/mcp).
Export the values in the shell that launches Claude Code:

```bash
export SHORTLIST_MCP_URL='http://127.0.0.1:5959/mcp'
read -rsp 'Shortlist key: ' SHORTLIST_MCP_CREDENTIAL
export SHORTLIST_MCP_CREDENTIAL
```

Then add this server to `.mcp.json`, preserving the literal `${...}` references:

```json
{
  "mcpServers": {
    "shortlist": {
      "command": "docker",
      "args": ["exec", "-i", "-e", "SHORTLIST_MCP_URL", "-e", "SHORTLIST_MCP_CREDENTIAL", "<container>", "shortlist-mcp-stdio"],
      "env": {
        "SHORTLIST_MCP_URL": "${SHORTLIST_MCP_URL}",
        "SHORTLIST_MCP_CREDENTIAL": "${SHORTLIST_MCP_CREDENTIAL}"
      }
    }
  }
}
```

The JSON holds only references. Review project MCP configuration before trusting it.

## Connect a hosted assistant

Claude and ChatGPT on the web use the same `/mcp` address and Shortlist's OAuth flow. Do not create a key for them. Adding the connection opens Shortlist's owner login and then the
[consent page](#approve-a-connection). Shortlist uses authorization code with S256 PKCE and rotates
refresh credentials.

The network path depends on the host:

- ChatGPT developer connections need public HTTPS or a supported
  [Secure MCP Tunnel](https://developers.openai.com/api/docs/guides/secure-mcp-tunnels). Tunnel access
  depends on your OpenAI account, workspace and organization permissions. The browser-facing OAuth
  server may still need its own reachable route.
- Claude custom connectors connect from Anthropic's cloud, including when configured in Claude
  Desktop. Anthropic's [remote connector guide](https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp)
  says the endpoint must be reachable from its published IP ranges. A local Claude Desktop stdio
  server is a different connection mode.

Enter the canonical `/mcp` URL in the host's custom MCP connection screen and choose OAuth when it
offers authentication choices. Account plan and workspace policy can control whether that screen is
available.

For ChatGPT, open **Plugins → + → Add custom MCP server**, enter the canonical URL and choose
OAuth. Shortlist advertises dynamic client registration (DCR); select DCR if the client asks for
the registration method. Complete Shortlist's owner consent, then install the resulting plugin
and select it in a conversation. Ask it to call `shortlist_get_instance` and
`shortlist_get_setup_status` before making changes. See OpenAI's
[custom MCP connection guide](https://developers.openai.com/api/docs/guides/custom-mcp-server)
for the current client controls.

The ChatGPT and Claude hosted flows are untested against a release. Treat them as experimental until
the release notes name a verified host and version.

## Reverse proxy routes

With `APP_BASE_PATH=/shortlist` and this resource URL:

```text
https://media.example.com/shortlist/mcp
```

the proxy must forward `/shortlist/` as usual. OAuth clients also look up two RFC discovery URLs at
the origin root, so forward these to the same Shortlist container too:

```text
/.well-known/oauth-protected-resource/shortlist/mcp
/.well-known/oauth-authorization-server/shortlist/assistant/oauth
```

Those paths sit outside `/shortlist/`. Test the MCP endpoint, both discovery documents,
the owner login/consent page and the client's callback through the public address. Do not rewrite the
canonical resource or issuer to an internal container address. See
[Serving from a subpath](../reference/environment.md#serving-from-a-subpath) for the normal proxy
configuration.

## Secrets and owner handoffs

Assistant tools never accept or return Plex tokens, API keys or passwords. When a connection needs
one, Shortlist opens the exact card under **Settings → Connections** and you enter the secret there.
The cards cover Plex, TMDB, AI providers and web search (including Exa, SearXNG and Keenable), Tautulli,
Trakt, MDBList, Overseerr, Radarr, Sonarr and notification webhooks. An assistant can't enter an API key,
password or service address through MCP.

A handoff status says only that it is waiting, changed, configured or expired. Configured does not
prove that the provider accepted the credential or that it is reachable. Use the card's Test action
where available. Some tests make a real external request and can use a provider quota, and a
notification test sends a real webhook.

For a change outside a connection's standing authority, Shortlist gives the assistant a link such as
`/assistant/changes/<id>`. That page says in everyday words what will change, what the change can touch
and what happens next. Your approval covers that exact plan once.

## Build rows with an assistant

Ask the assistant to inspect your installation: libraries, people, row templates and settings. Then:

1. Describe the rows, audience and schedule you want. The assistant discovers your installation and
   resolves title names to TMDB IDs.
2. It prepares a theme and an inactive row together. The theme can contain picks written by ChatGPT
   or Claude, and saving those picks makes no Shortlist provider call.
3. Review the resolved plan and apply it.
4. It configures audience, libraries and automation in a separate plan. Paid recurring work needs your
   exact approval in the browser. A themed row built per person also gets paid AI top-ups unless you
   pause AI on it.
5. It previews the saved row with a dry run, then applies a live run and follows its run report. A
   preview writes nothing to Plex but can still spend on AI selection and search.

New assistant rows are inactive until you enable them. The assistant supplies only saved row and
person IDs, `dry_run` and `include_shared`. Everything else comes from your saved settings. The
[run reference](../reference/assistant.md#configured-runs) lists the report fields, including privacy
warnings: Plex restriction profiles can prevent hiding other people's rows even when the run
completed.

With Gemini, your AI provider's own search may perform several billable searches inside one provider request, and
Shortlist can't cap that cost.

Sending acquisition requests uses a fixed, reviewed batch. An uncertain result isn't sent again
automatically. Open **Requests → Sends we couldn't confirm**, inspect the destination
service, and use **Allow retry** only if another send is appropriate. An assistant can't override its
own uncertain outcome.

Maintenance tools name their effects: a cache refresh is separate from removing delivered rows. Row
cleanup removes Shortlist-owned collections and needs your exact approval. An enabled row can create
them again on its next run.

## Disconnect or stop ongoing work

Return to **AI assistants** and choose **Disconnect** on the named connection. Its keys,
OAuth access and refresh credentials stop working. The owner API token is a separate credential and is
unaffected.

Revocation doesn't delete or disable work the connection already created. A schedule can continue
after its connection expires or is revoked. Review **Activity → Jobs**, disable the schedule or row if
needed, and use Shortlist's normal undo or repair flow for completed changes.

A connection that has expired is already without access. Choose **Disconnect** on it first, then remove it.

After revocation, **Remove** clears the old connection record and its credentials from the list. It
doesn't erase Shortlist's activity history or audit record.
