---
title: "Single sign-on with Authentik, Authelia or another OIDC provider"
description: "Sign in to Shortlist through Authentik, Authelia, Keycloak or any OpenID Connect provider: what to create at the provider, how to connect your account, and how to fix a failed sign-in."
heading: Single sign-on
updated: 2026-12-26
unreleased: true
---

Single sign-on is not in a stable release yet. It is in the `:dev` image. See
[release channels](../getting-started.md#release-channels).

Single sign-on adds a second button to Shortlist's login page, so you can sign in through the login service you
already run. It works with any OpenID Connect (OIDC) provider, such as Authentik, Authelia, Keycloak or Pocket ID.

You connect one account, yours. Everyone else at the provider is refused. **Sign in with Plex** stays on the login
page, and you need it for first-time setup and to change these settings.

## Before you start

- Link your Plex server in Shortlist and sign in with Plex.
- Open Shortlist at the address you normally use. The callback address is built from it.
- Your provider must have an `https://` address that the Shortlist container can reach.

Go to **Settings → System → Single sign-on** and copy the **Callback address**. It looks like
`https://shortlist.example.com/api/auth/sso/callback`.

## Create the application at your provider

### Authentik

1. In the admin interface, open **Applications → Applications** and select **New Application**.
2. Name it Shortlist and note the slug. Select **Next**.
3. Choose **OAuth2/OpenID Provider**.
4. Pick an **Authorization Flow**. The implicit consent one skips an extra "allow" screen.
5. Under **Redirect URIs/Origins**, add the callback address and set it to **Strict**.
6. Choose a **Signing Key**. Shortlist refuses an application without one.
7. Copy the **Client ID** and **Client Secret**, then finish the wizard.

The provider address is `https://authentik.example.com/application/o/shortlist/`, with your own host and slug.

### Authelia

Create a client secret:

```bash
docker run --rm authelia/authelia:latest authelia crypto hash generate pbkdf2 --variant sha512 \
  --random --random.length 72 --random.charset rfc3986
```

Keep the **Random Password** for Shortlist and put the **Digest** in Authelia's configuration:

```yaml
identity_providers:
  oidc:
    clients:
      - client_id: shortlist
        client_name: Shortlist
        client_secret: '$pbkdf2-sha512$...'
        authorization_policy: two_factor
        require_pkce: true
        pkce_challenge_method: S256
        redirect_uris:
          - https://shortlist.example.com/api/auth/sso/callback
        scopes: [openid, profile]
        token_endpoint_auth_method: client_secret_basic
```

Authelia also needs its `hmac_secret` and `jwks` set once for all clients. See
[Authelia's OpenID Connect guide](https://www.authelia.com/configuration/identity-providers/openid-connect/provider/).
The provider address is Authelia's own, such as `https://auth.example.com`.

### Any other provider

Create a confidential client that uses the authorization code flow, with the callback address as its only redirect
URI and the scopes `openid` and `profile`. ID tokens must be signed with a key (RS256, for example), because
Shortlist refuses ones signed with the client secret. The provider address is the one its
`/.well-known/openid-configuration` page shows as `issuer`.

## Connect your account

1. In **Settings → System → Single sign-on**, select **Set up** and fill in the provider address, client ID and
   client secret. The button name is optional: "Authentik" gives you **Sign in with Authentik**, and blank gives you
   **Sign in with SSO**.
2. Select **Save and connect my account**, and sign in at your provider as yourself.
3. You come back to the same page, which now says who you are connected as.

The login page has the new button from then on.

## Disconnect

**Disconnect** removes the button and ends every sign-in made with it, on every device. Blocking your account at the
provider stops new sign-ins, but a browser that is already signed in stays signed in until you disconnect.

Changing the provider address, client ID or client secret, or restoring a backup, also disconnects your account.
Connect it again afterwards. After you replace `secret.key`, entering the client secret again keeps the connection.

Signing in this way gives full access to Shortlist, the same as Plex. If someone else got into your provider account,
also regenerate the API token and check your assistant connections, because those keep working after you disconnect.

## Troubleshooting

**"That account isn't connected to Shortlist."** You signed in at the provider as someone other than the connected
account. Sign out there, or sign in with Plex and connect the account you want.

**"Couldn't reach your provider."** The Shortlist container can't open the provider address. Check that it resolves
and connects from inside the container.

**"Shortlist doesn't trust your provider's certificate."** If your provider uses your own certificate authority,
give Shortlist one file that holds your certificate and the public ones. On a Debian or Ubuntu Docker host, run this
in the folder that holds `your-ca.crt`:

```bash
cat /etc/ssl/certs/ca-certificates.crt your-ca.crt > bundle.pem
```

Mount `bundle.pem` into the container, for example with the volume `./bundle.pem:/certs/bundle.pem:ro`, set the
`SSL_CERT_FILE` environment variable to `/certs/bundle.pem`, and recreate the container.

**"Your provider names a different address."** Copy the `issuer` value from the provider's
`/.well-known/openid-configuration` page.

**The provider says the redirect address doesn't match.** Compare it with the callback address in Shortlist,
including `http` or `https`. If Shortlist shows `http` behind an HTTPS proxy, the proxy isn't sending
`X-Forwarded-Proto`, or `FORWARDED_ALLOW_IPS` leaves the proxy out.

**"Single sign-on didn't work." or "Couldn't connect your account."** The reason is in the container log, on a line that says
`single sign-on`. In Authentik, check that the provider's **Grant Types** include **Authorization Code**.

**The log says "check the clock on this server".** The sign-in token's times don't fit. Set the clock on the Docker
host and on your provider's host to sync automatically, then try again.
