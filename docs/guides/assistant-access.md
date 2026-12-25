---
title: "Connect an AI assistant"
description: Enable Shortlist's MCP endpoint, approve one named assistant connection, and connect local or hosted clients without sharing the owner API token.
heading: Connect an assistant
updated: 2026-10-08
---

Assistant access lets an MCP client such as Claude, ChatGPT or Codex manage Shortlist for you. It is
off until you set `SHORTLIST_MCP_URL` (see [Before connecting](#before-connecting)). Each assistant
gets a named connection with its own expiry and disconnect switch, and you choose **View only** or
**Manage Shortlist** when you connect it.

This is separate from **Settings → System → API access**. That API token has the owner's full power.
Never put it in an MCP client. Assistant credentials begin with `shla_` and work only at the MCP
endpoint.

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
[assistant reference](../reference/assistant.md) for tool names and fields.

## Before connecting

Install Shortlist and sign in with Plex first. An assistant can't do that for you. After that, an
assistant can help finish setup. It starts by checking what is still missing (credentials, libraries,
people, wizard completion) and sends you to the browser step for anything it can't do, such as
entering the TMDB key. You review and approve the people sync and the final setup step.

Choose the one address that clients will use. It must end with `/mcp` and include the base path if
Shortlist has one:

```text
https://media.example.com/shortlist/mcp
```

Loopback HTTP is also accepted when the client and Shortlist run on the same machine:

```text
http://127.0.0.1:5959/mcp
```

Set that exact address as `SHORTLIST_MCP_URL` on the Shortlist container and restart it. Shortlist
does not infer this security-sensitive address from a request's `Host` or forwarding headers. Plain
HTTP on a LAN address is refused. Use HTTPS when the address is not loopback.

If the setup wizard is still open, start the OAuth connection from your MCP client. The consent page
is available once Plex ownership is linked. The browser names the client and lets you choose View
only or Manage Shortlist. A client that requests only reads doesn't gain management powers.

To add a connection, open **Settings → AI assistants** and choose **New connection**. The **System → AI
assistants** card should say **Enabled**, and its **Manage connections** button opens the same page.

## Approve a connection

An app that signs in through your browser shows a consent page first. Before you press **Allow
connection**, check where it says access will be sent: a web address, or **this computer** for an app running
on your own machine. The app chooses its own name, so deny a request whose address you don't recognise.

Give the connection a name, choose **View only** or **Manage Shortlist**, then press **Connect**.

- **View only** can read settings, rows, people and activity. It can't prepare or apply changes,
  start runs, cancel work or dispatch requests.
- **Manage Shortlist** covers supported changes and normal runs of saved rows for current and future
  people and libraries. Row audiences and Plex sharing rules still decide who sees each row.

Normal runs use Shortlist's configured services and may incur provider charges. Shortlist doesn't
set an app-wide spending cap for these runs. The assistant can't supply a prompt, model, service URL
or paid budget override to a configured run.

Service addresses and credentials stay owner-only. An assistant can open the browser handoff for a
connection but can't enter an API key, password or endpoint through MCP. Protected maintenance and
external effects still need their exact plan and your review.

**Disconnect** revokes local credentials and OAuth tokens immediately. If a client needs a newly
available permission, reconnect and consent again.

## Connect on the same machine

Press **New local credential** on the grant and copy the value before closing the dialog. Shortlist
stores only a verifier and cannot show it again. Keep it in the client's credential store when the
client has one. An environment variable is the fallback shown below; do not put the value in a URL,
command argument, chat message or log.

### Direct Streamable HTTP

A local MCP client that supports bearer credentials can connect straight to the canonical URL. For
Codex, export the one-time value in the environment that launches Codex, then add this to
`~/.codex/config.toml`:

```toml
[mcp_servers.shortlist]
url = "http://127.0.0.1:5959/mcp"
bearer_token_env_var = "SHORTLIST_MCP_CREDENTIAL"
```

```bash
read -rsp 'Shortlist assistant credential: ' SHORTLIST_MCP_CREDENTIAL
export SHORTLIST_MCP_CREDENTIAL
```

Codex's [MCP configuration reference](https://learn.chatgpt.com/docs/extend/mcp?surface=cli) covers
HTTP servers and environment-backed credentials.

### Optional stdio bridge

Some desktop clients launch a local process instead of making an HTTP MCP connection. Shortlist's
`shortlist-mcp-stdio` command is a transparent bridge: it forwards MCP messages to the same HTTP
endpoint. It has no second tool catalog, database access or authorization rules.

When Shortlist runs in Docker, the client can launch the command inside the existing container.
Replace `<container>` with its name:

```toml
[mcp_servers.shortlist]
command = "docker"
args = ["exec", "-i", "-e", "SHORTLIST_MCP_URL", "-e", "SHORTLIST_MCP_CREDENTIAL", "<container>", "shortlist-mcp-stdio"]
env_vars = ["SHORTLIST_MCP_URL", "SHORTLIST_MCP_CREDENTIAL"]
```

Export both values before launching the client. `SHORTLIST_MCP_URL` must be the same canonical URL
configured on the server. The bridge refuses URL credentials, a legacy `shl_` owner token, and
plain HTTP outside loopback. It writes protocol messages only to stdout and sends a redacted startup
error to stderr.

The canonical URL must also be reachable from inside the container. With a different host port or
an address reachable only from the host, run the bridge from a local Shortlist installation instead,
or use the canonical HTTPS address that both environments can reach.

Claude Code supports [environment references in `.mcp.json`](https://code.claude.com/docs/en/mcp).
Export the values in the shell that launches Claude Code:

```bash
export SHORTLIST_MCP_URL='http://127.0.0.1:5959/mcp'
read -rsp 'Shortlist assistant credential: ' SHORTLIST_MCP_CREDENTIAL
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

The JSON holds only references. The credential stays in the environment. Review project MCP
configuration before trusting it.

## Connect a hosted assistant

A hosted client uses the same canonical `/mcp` address and Shortlist's OAuth flow. Do not create a
local credential for it. Adding the connection opens Shortlist's owner login and a consent screen
that names the client, resource and requested permissions. Shortlist uses authorization code with
S256 PKCE and rotates refresh credentials; revoking the grant stops both current and refreshed
access.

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
The cards cover Plex, TMDB, AI providers and web search (including Exa and SearXNG), Tautulli,
Trakt, MDBList, Overseerr, Radarr, Sonarr and notification webhooks.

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
   exact approval in the browser. Fixed themes also receive AI top-ups unless AI is paused.
5. It previews the saved row with a dry run, then applies a live run and follows its run report. A
   preview writes nothing to Plex but can still spend on AI selection and search.

New assistant rows are inactive until you enable them. The assistant supplies only saved row and
person IDs, `dry_run` and `include_shared`. Everything else comes from your saved settings. The
[run reference](../reference/assistant.md#configured-runs) lists the report fields, including privacy
warnings: Plex restriction profiles can prevent hiding other people's rows even when the run
completed.

Google native Search may perform several billable searches inside one provider request, and
Shortlist can't cap that cost.

Sending acquisition requests uses a fixed, reviewed batch. An uncertain result isn't sent again
automatically. Open **Requests → Sends we couldn't confirm**, inspect the destination
service, and use **Allow retry** only if another send is appropriate. An assistant can't override its
own uncertain outcome.

Maintenance tools name their effects: a cache refresh is separate from removing delivered rows. Row
cleanup removes Shortlist-owned collections and needs your exact approval. An enabled row can create
them again on its next run. Uninstall stays an owner-browser action.

For the tool families, plan lifecycle and permission boundaries, see the
[assistant reference](../reference/assistant.md).

## Disconnect or stop ongoing work

Return to **AI assistants** and choose **Disconnect** on the named connection. Its local credentials,
OAuth access and refresh credentials stop working. The owner API token is a separate credential and is
unaffected.

Revocation doesn't delete or disable work the connection already created. A schedule can continue
after its connection expires or is revoked. Review **Activity → Jobs**, disable the schedule or row if
needed, and use Shortlist's normal undo or repair flow for completed changes.

A connection that has expired is already without access. Choose **Disconnect** on it first, then remove it.

After revocation, **Remove** clears the old connection record and its credentials from the list. It
doesn't erase Shortlist's activity history or audit record.
