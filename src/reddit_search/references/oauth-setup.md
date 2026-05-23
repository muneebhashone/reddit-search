# OAuth setup (optional)

`reddit-search` works fully unauthenticated. Enable OAuth only if you want:

- **~100 req/min** instead of ~60 (faster `research` / `pain-points` / `trending`)
- **Comment-stub auto-expansion** so `post` / `comments` return full threads instead of `expandable_stubs` markers
- (Tier 2 only) user-context endpoints like `/api/v1/me`, private subreddits the user belongs to

Two tiers:

| Tier | Setup | Needs |
|---|---|---|
| 1. App-only | One Reddit app + env vars | `REDDIT_CLIENT_ID`, `REDDIT_CLIENT_SECRET` |
| 2. User-context | Tier 1 + a one-time browser login | `reddit-search auth login` (interactive) |

## Step 1 - Create a Reddit OAuth app

1. Open <https://www.reddit.com/prefs/apps>.
2. Click **"create another app..."** at the bottom.
3. Fill in:
   - **name**: anything (e.g. `reddit-search-cli`).
   - **app type**: select **`script`**. (Script type works for both tiers.)
   - **description**: optional.
   - **about url**: optional.
   - **redirect uri**: paste **exactly** this value:
     ```
     http://127.0.0.1:65010/callback
     ```
     The CLI binds this exact port for the Tier 2 login flow. (If port 65010 is occupied on your machine, the flow fails - kill the conflicting process or skip Tier 2.)
4. Click **"create app"**.
5. The page now shows your app. Copy two values:
   - The **string under your app name** (just below "personal use script"). That's your **client ID**.
   - The **`secret`** field. That's your **client secret**.

## Step 2 - Set the env vars (Tier 1)

Add to your shell config (or set them in your CI / agent environment):

```bash
# bash / zsh
export REDDIT_CLIENT_ID="your_client_id_here"
export REDDIT_CLIENT_SECRET="your_client_secret_here"
```

```powershell
# PowerShell (one session)
$env:REDDIT_CLIENT_ID = "your_client_id_here"
$env:REDDIT_CLIENT_SECRET = "your_client_secret_here"

# PowerShell (persistent, current user)
[Environment]::SetEnvironmentVariable("REDDIT_CLIENT_ID", "your_client_id_here", "User")
[Environment]::SetEnvironmentVariable("REDDIT_CLIENT_SECRET", "your_client_secret_here", "User")
```

Verify Tier 1 is active:

```bash
reddit-search auth status
# tier should be "app_only"

reddit-search auth test
# should report ok: true with a trending_subreddits_sample
```

## Step 3 - (Optional) Tier 2 user-context login

After Tier 1 is working, run:

```bash
reddit-search auth login
```

This:
1. Starts a one-shot HTTP server on `http://127.0.0.1:65010/callback`.
2. Opens your browser to Reddit's OAuth consent page.
3. You click **"Allow"**.
4. Reddit redirects to the local callback; the CLI captures the code, exchanges it for an access token + a permanent refresh token, and stores the refresh token in your OS keyring (Keychain / Credential Manager / libsecret). On systems without a keyring, it falls back to `~/.config/reddit-search/refresh-token.json` chmod-0600.

Verify Tier 2 is active:

```bash
reddit-search auth status
# tier should be "user"

reddit-search auth test
# should report ok: true and your Reddit username in `me.name`
```

To revoke locally:

```bash
reddit-search auth logout
# deletes the refresh token from keyring / fallback file
```

## How auth tier is auto-detected

Every CLI invocation runs this precedence check:

1. If `REDDIT_CLIENT_ID` is set AND a refresh token exists for that client ID in keyring -> **Tier 2 (user)**.
2. Else if `REDDIT_CLIENT_ID` + `REDDIT_CLIENT_SECRET` are set -> **Tier 1 (app-only)**.
3. Else -> **Tier 0 (none, unauth)**.

If a higher tier is attempted but the token fetch fails (bad credentials, network), the CLI **silently falls back to unauth** for regular commands and surfaces the failure on `auth status` / `auth test`.

## Scopes requested in the user flow

The Tier 2 login flow requests these OAuth scopes:

- `read` - read content (posts, comments, user profiles).
- `identity` - learn the authed user's name for `/api/v1/me`.
- `history` - access the user's own post / comment history.

We do **not** request write scopes (`submit`, `vote`, `edit`, etc.). `reddit-search` is read-only.

## Troubleshooting

**`auth status` says `tier: none` and `client_id_present: true`** - your `REDDIT_CLIENT_SECRET` is missing or contains the wrong value. The secret is the string labeled `secret` on the app page, not your account password.

**`auth login` fails with "Port 65010 is in use"** - another process is bound to that port. Find it (`netstat -ano | grep :65010` on Linux/Mac, `netstat -ano | findstr :65010` on Windows) and stop it.

**Login flow hangs in the browser, then times out** - the redirect URI on your Reddit app does not match `http://127.0.0.1:65010/callback` exactly. Edit the app at <https://www.reddit.com/prefs/apps>, click **edit** under your app, paste the URI exactly, save.

**Reddit shows "invalid_grant" or "401"** - your client secret is wrong, or the script app was deleted / reset. Re-copy the secret from the app page; run `reddit-search auth logout` then `auth login` again to refresh.

**Calls suddenly start returning 401 after working for a while** - your refresh token may have been revoked (e.g. you changed your Reddit password). Run `auth logout` then `auth login` again.

**`auth status` shows `fallback_used: true`** - the CLI tried Tier 1/2 but the token fetch failed; it fell back to unauth. The `warning` field has the reason. Re-check your env vars, run `auth test` to see the full error.

## Security notes

- The refresh token grants long-lived access to your Reddit account at the scopes shown above. Keep it confidential. Storing in the OS keyring (default) is preferred over the file fallback.
- The client secret is also long-lived and tied to your script app. Treat it like a password.
- Never commit `.env` files containing these values. The repo's `.gitignore` excludes `.env` by default.
- If you suspect compromise: revoke the app at <https://www.reddit.com/prefs/apps>, create a new one, update env vars, run `auth login` again.
