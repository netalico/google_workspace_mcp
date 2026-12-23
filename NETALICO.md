# Netalico fork notes

This is Netalico's fork of [taylorwilsdon/google_workspace_mcp](https://github.com/taylorwilsdon/google_workspace_mcp).
It runs the team's shared, multi-user Google Workspace MCP server at
https://workspace-mcp.netalico.com, which claude.ai uses as the "Netalico Google Workspace" connector.
This file does not exist upstream, so upstream merges never conflict on it.

## Where things stand

| | |
|---|---|
| Upstream release merged | **v2.10.0** (released 2026-12-08, merged in the `mcp-sweep/upstream-v2.10` PR, 2026-12-09) |
| Previous base | v2.0.0 |
| Deployed branch | `netalico-deploy` on the `netalico` remote (`git@github.com:netalico/google_workspace_mcp.git`) |
| Upstream remote | `origin`. Read-only: never push to it |
| Deploy | Push to `netalico-deploy` runs `.github/workflows/netalico-deploy.yml`, which builds a Cloudflare Container from `Dockerfile` and runs `wrangler deploy` in `cloudflare/`. **Merging a PR ships to production.** |
| Runtime config | `cloudflare/src/index.ts` (`envVars`) and `cloudflare/wrangler.jsonc`. Secrets: `GOOGLE_OAUTH_CLIENT_ID`, `GOOGLE_OAUTH_CLIENT_SECRET`, `GCP_SA_KEY_JSON` |

## Patches Netalico carries

| Patch | Files | Why |
|---|---|---|
| Firestore backend for the OAuth proxy store (`WORKSPACE_MCP_OAUTH_PROXY_STORAGE_BACKEND=firestore`), Fernet-encrypted | `core/server.py` (`use_firestore` branch), `pyproject.toml` (`firestore` extra) | Client registrations and issued tokens survive container restarts and redeploys, so the team doesn't have to reconnect after every deploy. |
| Firestore key/collection sanitization + `MissingOnInvalidKeyWrapper` | `core/server.py`, `core/storage.py` | URL-shaped client IDs (CIMD) caused a 500 on `/authorize`. Keys Firestore cannot store now read as "not registered" (400), not 500. |
| `WORKSPACE_MCP_OAUTH_PROXY_ENABLE_CIMD` (set to `false` in deployment) | `core/server.py` | claude.ai prefers CIMD whenever it is advertised, and that path was never verified here. With CIMD off, Claude uses DCR (`/register`), which works. |
| `_MAX_SESSION_TIME` raised from 24h to 30 days | `auth/external_oauth_provider.py` | Hourly re-auth was the team's top complaint. **Caveat:** this only affects `ExternalOAuthProvider`. The deployment uses the standard `GoogleProvider` proxy, whose lifetimes come from `WORKSPACE_MCP_OAUTH_PROXY_ACCESS_TOKEN_EXPIRY_SECONDS` / `..._REFRESH_TOKEN_EXPIRY_SECONDS` (neither is set yet). |
| Dockerfile: `--extra gcs --extra firestore`, no `valkey`; `GCP_SA_KEY_JSON` shim in `CMD` | `Dockerfile` | GCS credential store and Firestore need their extras. The shim writes the service-account JSON secret to a file and points `GOOGLE_APPLICATION_CREDENTIALS` at it. |
| Cloudflare Worker + Container | `cloudflare/` | One shared container instance (`getContainer(..., "main")`), because MCP streamable-HTTP sessions are in-process. A 30-minute cron keeps it warm, because a cold boot outlasts claude.ai's connector timeout. |
| Refresh Google tokens with no `scope` parameter (`WorkspaceGoogleProvider._prepare_scopes_for_upstream_refresh` returns `[]`) | `core/server.py`, test in `tests/core/test_http_oauth_scope_config.py` | Added 2026-12-09 after the v2.10.0 merge, when stored token scopes were found narrowed to `userinfo.email openid` and every tool failed with "lack required scopes". What first narrowed them is not confirmed (the relaxed protocol scopes, #733, and FastMCP's refresh logic look unchanged from the pre-merge build), but a refresh that names scopes lets Google downscope the token. With no `scope`, Google returns the full original grant and the stored scopes are rewritten from it. Keep this through every upstream merge unless upstream fixes it. |
| Identity-only Google grants are treated as signed out (`WorkspaceGoogleProvider.load_access_token` returns None; `exchange_refresh_token` raises `invalid_grant`) | `core/server.py`, tests in `tests/core/test_http_oauth_scope_config.py` | Added 2026-12-10. Connections made before v2.10.0 granted only `userinfo.email openid`, because sign-ins without an explicit scope fell back to the protocol scopes. Every tool then failed with "lack required scopes". A 401 makes Claude ask the person to reconnect, and v2.10's `authorize` override now requests every tool scope. Refusing the refresh stops a 401/refresh loop. A grant with any non-identity scope still passes, so someone who declines one service keeps the rest. |
| `/health` reports `commit` | `core/server.py` (`deployed_commit`), test in `tests/core/test_netalico_fork_patches.py` | Added 2026-12-23. `netalico-deploy.yml` writes `DEPLOYED_COMMIT` into the image; the deploy waits for that commit to answer, and the weekly drift check compares it with this branch. `null` means someone deployed from a laptop. |
| Netalico workflows | `.github/workflows/netalico-*.yml` | `netalico-deploy` (deploy and smoke check), `netalico-pr-image` (builds the image on PRs), `netalico-npm-audit` (weekly audit of `cloudflare/` deps), `netalico-upstream-drift` (weekly drift and last-deploy check; on `main` only, see below). |
| Fork-patch tests | `tests/core/test_netalico_fork_patches.py` | Fails CI if a merge drops the CIMD switch, the invalid-key guard or the 30-day cap. |

## Doing the next upstream merge

```bash
git fetch origin --tags && git fetch netalico
git checkout -b upgrade/upstream-vX.Y.Z netalico/netalico-deploy
git merge --no-ff vX.Y.Z          # a merge commit, never a rebase
```

Conflict hotspots, from experience:

- **`Dockerfile`**: the `uv sync` line. Keep `--extra disk --extra otel --extra gcs --extra firestore` and the `GCP_SA_KEY_JSON` shim in `CMD`. Take upstream's other changes.
- **`core/server.py`**: the `GoogleProvider(...)` construction in `configure_server_for_http()` (upstream renamed it to `WorkspaceGoogleProvider` in v2.x). Keep the `enable_cimd` block and the `enable_cimd=enable_cimd` kwarg, and keep the `elif use_firestore:` branch in the storage-backend chain.
- **`uv.lock`**: don't hand-merge. Run `git checkout --theirs uv.lock`, then `uv lock`. Check that `fastmcp` didn't jump past the version upstream's lock uses: `py-key-value-aio>=0.4.5` (firestore extra) can pull a newer fastmcp. If it does, pin `fastmcp==<upstream's>` in `pyproject.toml` for a moment, run `uv lock`, restore the pin, and run `uv lock` again.

Then:

```bash
uv sync --extra test --extra firestore --extra disk
uv run pytest
uvx ruff@<RUFF_VERSION from .github/workflows/ruff.yml> check
uvx ruff@<RUFF_VERSION> format --check
```

Before opening the PR, read the upstream release notes (`gh release view vX.Y.Z -R taylorwilsdon/google_workspace_mcp`) for breaking changes. Check removed or renamed tools and env vars against `cloudflare/src/index.ts`. The `managing-google-workspace` skill lives in `skills/` and changes with upstream; `~/.claude/skills/managing-google-workspace` symlinks to the local checkout.

Open the PR against `netalico-deploy` on the `netalico` remote. CI builds the image. Merging deploys.

**Drift check:** `netalico-upstream-drift.yml` lives on `main` only, because GitHub fires schedules from the default branch. On Mondays it fails (GitHub emails whoever last edited the schedule) when the last deploy did not succeed, when the commit `/health` reports lacks code that is on this branch (docs, `.github/` and `**.md` changes do not count, since they never deploy), or when this branch is more than one minor release behind upstream. It also re-enables itself and `netalico-npm-audit.yml`, which GitHub switches off after 60 days without activity. If `main` is ever reset to upstream, put both files back.

## Post-deploy checks

1. `curl -s https://workspace-mcp.netalico.com/health`: `"status":"healthy"` the expected `"version"`, and `"commit"` equal to the merged commit.
2. `curl -s https://workspace-mcp.netalico.com/.well-known/oauth-authorization-server`: 200 with `registration_endpoint`. While CIMD is off, `client_id_metadata_document_supported` must not appear.
3. One authenticated tool call from claude.ai's Netalico Google Workspace connector (for example `list_calendars`), without reconnecting. Firestore-backed state means existing sessions should survive the deploy.
4. Container logs show `Using FirestoreStore for FastMCP OAuth proxy client_storage`. An ERROR saying Firestore is unavailable means sessions will not survive restarts.

Rollback: revert the merge commit on `netalico-deploy` and push, which redeploys the previous version.
