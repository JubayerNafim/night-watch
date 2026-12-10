# Session Handoff

> **Rebuild notice (2026-12-09):** The setup was rebuilt after the competition start as `night-watch` with PostgreSQL. See [README.md](README.md) and [DEPLOYMENT.md](DEPLOYMENT.md) for the current state. This document records the earlier setup history.

_Last updated: 2026-12-09_

## Goal

Build and operate a complete CI/CD setup for the hackathon repository `hackatholone-project`:

1. Create the GitHub repository from the local project using `gh`.
2. Ship a backend API starter for the upcoming hackathon.
3. Set up CI/CD: GitHub Actions → GHCR → SSH deploy to EC2 → Caddy reverse proxy, with health checks and automatic rollback.
4. Serve the API on the custom domain `api.jubayernafim.me` (Cloudflare DNS, currently DNS-only).
5. Document all deployment commands and the server file layout.
6. Migrate the API from Node.js/TypeScript/Express to Python/FastAPI while preserving the pipeline (completed).

## Current state

### Repository

- URL: <https://github.com/JubayerNafim/hackatholone-project> (private)
- Default branch: `main`
- Remote: `git@github.com:JubayerNafim/hackatholone-project.git` (SSH)
- Latest commit: `d9db109` — "Migrate API from Express to FastAPI"
- Working tree: clean apart from this untracked `handoff.md`
- CI/CD: green. Latest CI built `linux/amd64` + `linux/arm64` and auto-deployed `sha-d9db109…`.

### Live service

- API base: <https://api.jubayernafim.me>
  - `GET /` → `{"service":"hackatholone-api","status":"ok"}`
  - `GET /health` → `{"status":"ok","uptime":...,"timestamp":"..."}` (HTTP 200; used by the deploy health check)
  - `GET /api` → `{"name":"hackatholone-api","version":"0.1.0","endpoints":["/health"]}`
  - `GET /docs`, `GET /openapi.json` → FastAPI-generated docs
- Transport: HTTP redirects to HTTPS with `308`
- TLS: Let's Encrypt certificate managed by Caddy (issued 2026-12-09, expires 2027-03-09, auto-renewed)
- Cloudflare: `A api` → `13.229.225.65`, proxy status **DNS only** (grey cloud)

### Server

- EC2 host: `13.229.225.65` (Ubuntu, ARM64), SSH user `ubuntu`
- Deployed files: `/home/ubuntu/hackatholone/`
  - `.env` (generated each deploy: `IMAGE=...`, `PUBLIC_DOMAIN=api.jubayernafim.me`)
  - `Caddyfile`
  - `deploy.sh`
  - `docker-compose.yml`
- Containers:
  - `hackatholone-api-1` — `ghcr.io/jubayernafim/hackatholone-project:sha-d9db109777d369f34f23d23cbd8ad7c09da2614f`, healthy, bound to `127.0.0.1:3000`, Python 3.12.16, `linux/arm64`
  - `hackatholone-caddy-1` — `caddy:2-alpine`, ports 80/443
- Volumes: `hackatholone_caddy_data`, `hackatholone_caddy_config`
- Certificates (inside Caddy): `/data/caddy/certificates/acme-v02.api.letsencrypt.org-directory/api.jubayernafim.me/`
- Docker 29.1.3; Docker Compose 2.40.3 (installed by `deploy.sh` on first deploy)
- System nginx: disabled and inactive so Caddy owns 80/443
- The repository is **not** cloned on the server; CI copies only the four deploy files above

### GitHub configuration

- Secrets: `EC2_HOST`, `EC2_USER`, `EC2_SSH_KEY`, `EC2_KNOWN_HOSTS`
- Variable: `PUBLIC_DOMAIN=api.jubayernafim.me`
- Environment: `production`
- Workflows: `.github/workflows/ci.yml`, `.github/workflows/deploy.yml`
- GitHub SSH: dedicated ed25519 key `~/.ssh/github_jubayer`, added to the account; `github.com` entry in `~/.ssh/config`

### Local machine

- Python virtualenv: `.venv/` (gitignored)
- Local `.env` (gitignored) contains `EC2_ssh_command=ssh -i "ec2 keys.pem" ubuntu@13.229.225.65`
- EC2 private key: `C:\Users\Jubayer\.ssh\ec2_keys.pem` (also at `C:\Users\Jubayer\ec2 keys.pem`)
- No Docker installed locally; image builds are verified by CI

## Files involved

### Active project files

| File | Purpose |
| --- | --- |
| `app/main.py` | FastAPI app and the `/`, `/health`, `/api` routes |
| `app/__main__.py` | `python -m app` entrypoint; binds `0.0.0.0:$PORT` (default 3000) |
| `app/__init__.py` | Package marker |
| `tests/test_main.py` | pytest + FastAPI `TestClient` tests (4 tests) |
| `requirements.txt` | `fastapi==0.166.0`, `uvicorn[standard]==0.56.0` |
| `requirements-dev.txt` | `httpx==0.29.0`, `mypy==2.4.1`, `pytest==9.2.0`, `ruff==0.17.6` |
| `pyproject.toml` | ruff, mypy (strict + pydantic plugin), and pytest config |
| `Dockerfile` | Python 3.12-slim multi-stage image, non-root user, port 3000, Python healthcheck |
| `.dockerignore`, `.gitignore`, `.gitattributes`, `.env.example` | Build/git/environment configuration |
| `.github/workflows/ci.yml` | ruff + mypy + pytest; multi-arch Docker build and GHCR push |
| `.github/workflows/deploy.yml` | `workflow_run` deploy over SSH (after CI success on `main`) |
| `deploy/docker-compose.yml` | `api` + `caddy` services; Python healthcheck |
| `deploy/Caddyfile` | Caddy site config using `{$PUBLIC_DOMAIN}` |
| `deploy/deploy.sh` | Compose install, nginx disable, GHCR login, pull/up, health check, rollback |
| `README.md` | Overview, stack, endpoints, CI/CD, domain |
| `DEPLOYMENT.md` | Full deployment command reference and server layout |
| `handoff.md` | This document |

### Removed during migration

- `package.json`, `package-lock.json`
- `tsconfig.json`, `tsconfig.build.json`, `eslint.config.mjs`
- `src/app.ts`, `src/server.ts`
- `test/app.test.ts`

## What changed

1. Initialized git in `D:\Hackatholone_project`, created the private GitHub repository, added the initial README/`.gitignore`, and renamed the branch to `main`.
2. Added the original Express/TypeScript API starter with `/`, `/health`, and `/api` endpoints plus Vitest tests.
3. Built the CI/CD pipeline:
   - **CI**: install, lint, typecheck, test, build; then build a multi-arch Docker image and push to GHCR with `sha-<full-commit>` and `latest` tags on `main`.
   - **Deploy**: triggered by `workflow_run` after CI succeeds on `main` (manual dispatch supported); configures SSH from secrets, copies `deploy/` to the server, runs `deploy/deploy.sh`, and relies on its health check + automatic rollback.
4. Provisioned the server through the pipeline:
   - Installed the Docker Compose plugin, disabled the preinstalled nginx, started `api` and `caddy` via Compose, app bound to `127.0.0.1:3000`, Caddy on 80/443.
5. Connected the domain:
   - Cloudflare `A` record `api` → `13.229.225.65` (DNS-only), repository variable `PUBLIC_DOMAIN=api.jubayernafim.me`; Caddy obtained a Let's Encrypt certificate and now redirects HTTP to HTTPS.
6. Fixed GitHub access by generating a dedicated ed25519 SSH key, adding it to the account, and switching the remote from HTTPS to SSH (the `gh` OAuth token lacked the `workflow` scope).
7. Added deployment documentation (`DEPLOYMENT.md`) and expanded the README with the server layout and operational commands.
8. Migrated the API to FastAPI (latest change):
   - Removed the Node/TypeScript/Express source, tests, and tooling.
   - Added `app/` (FastAPI), `tests/test_main.py`, pinned `requirements*.txt`, and `pyproject.toml`.
   - Rewrote the `Dockerfile` for Python 3.12-slim multi-stage, non-root, port 3000, and a `HEALTHCHECK`.
   - Updated `deploy/docker-compose.yml` to use a Python healthcheck (the only deploy-file change).
   - Updated `ci.yml` to Python 3.12 with pip caching, `ruff check`, `mypy`, and `pytest`; kept the multi-arch image build/push.
   - Updated `README.md` and `DEPLOYMENT.md`.
9. Verified end-to-end:
   - Locally: `ruff check .` pass, `mypy app tests` pass, `pytest` 4 passed, real Uvicorn smoke test returned 200 for all endpoints.
   - CI: checks green; multi-arch image built successfully.
   - Deploy: automatic; container healthy on ARM64 running Python 3.12.16; all public HTTPS endpoints verified.

## What failed and why

| Issue | Root cause | Resolution |
| --- | --- | --- |
| `gh ssh-key add` returned HTTP 404 mentioning `admin:public_key` | The `gh` OAuth token lacked the required scope | Added the generated public key manually at GitHub → Settings → SSH keys |
| Pushing workflows over HTTPS would be rejected | `gh` token scopes were only `gist`, `read:org`, `repo` — no `workflow` scope | Configured SSH auth and changed `origin` to `git@github.com:...` |
| `npm install --save-dev ...` installed no dev dependencies | Shell environment had `NODE_ENV=production`, so npm skipped dev deps | Used `npm install --include=dev` (obsolete after the Python migration) |
| `npm run lint; npm test; ...` failed with `Missing script: "lint;"` | `shell_command` runs via `cmd.exe`, where `;` is not a command separator | Chained commands with `&&` |
| Could not build the Docker image locally | Docker is not installed on the Windows host | Verified the image through the CI multi-arch build and the live deploy |
| `git push` over SSH timed out once | Transient network path issue | Retried; push succeeded |
| External HTTP/HTTPS checks timed out intermittently | Transient local network, not the server (server-side checks were healthy) | Retries returned `200`/`308` |
| OpenSSL reported `unable to get local issuer certificate` | Local OpenSSL CA bundle lacks the ISRG Root X2 trust anchor; the served chain is valid | curl, `Invoke-WebRequest`, and browsers validated the certificate normally |
| A .NET `HttpClient` certificate-callback test failed | Test-harness quirk; the standard `Invoke-WebRequest` path succeeded | Not a TLS issue |
| pytest emits a Starlette deprecation warning about `httpx` (suggests `httpx2`) | Upstream ecosystem deprecation | Harmless; all 4 tests pass. Revisit when adopting `httpx2` |

## Operational quick reference

```bash
# Deploy (automatic on push to main; manual option)
git push origin main
gh workflow run Deploy

# Monitor
gh run list --workflow Deploy --limit 5
gh run watch <run-id> --exit-status
gh run view <run-id> --log

# SSH to the server
ssh -i "C:\Users\Jubayer\.ssh\ec2_keys.pem" ubuntu@13.229.225.65

# Server status / logs
cd ~/hackatholone
sudo docker compose ps
sudo docker compose logs -f api
sudo docker compose logs -f caddy

# Health
curl -sS https://api.jubayernafim.me/health
curl -sS http://127.0.0.1:3000/health        # on the server

# Local checks (Windows venv)
.\.venv\Scripts\ruff.exe check .
.\.venv\Scripts\mypy.exe app tests
.\.venv\Scripts\pytest.exe

# Rollback (server): pick a cached tag, point .env at it, recreate
sudo docker images ghcr.io/jubayernafim/hackatholone-project --format '{{.Tag}}'
sudo sed -i 's|^IMAGE=.*|IMAGE=ghcr.io/jubayernafim/hackatholone-project:sha-<previous-sha>|' .env
sudo docker compose up -d
```

Full details: `DEPLOYMENT.md`.

## Probable next steps

1. Replace the placeholder `/api` routes in `app/main.py` with the actual hackathon solution and extend `tests/test_main.py`; push to `main` to test and deploy automatically.
2. Optionally enable the Cloudflare proxy (orange cloud) and set SSL/TLS mode to `Full (strict)`; confirm certificate renewal still works (Caddy uses HTTP-01, so port 80 must stay reachable).
3. Optionally delete the stale remote `master` branch (it only contains the initial commit; `main` is the default).
4. Optionally add branch protection/required checks and an approval rule on the `production` environment.
5. Revisit the Starlette `httpx2` deprecation warning when the dependency ecosystem settles.
6. Harden the API for production: CORS, security headers, request limits, structured logging, and rate limiting as needed.
7. Consider uptime monitoring/alerting for `https://api.jubayernafim.me/health` and a staging environment if the hackathon needs one.
8. Rotate the EC2 SSH key and GitHub deploy secrets if they are ever shared beyond the current owner.
