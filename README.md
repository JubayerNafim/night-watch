# Night Watch

Backend API starter for the upcoming hackathon. Replace the placeholder `/api` routes with the real solution — the CI/CD pipeline tests, containerizes, and deploys every change automatically.

## Stack

- Python 3.12, FastAPI, Uvicorn, Pydantic
- In-memory session/ledger state, single uvicorn worker (no database in the app)
- PostgreSQL 16 remains provisioned on the server but is **not used** by the application
- pytest + httpx (FastAPI `TestClient`)
- ruff (linting) and mypy (type checking)
- Docker (multi-arch: `linux/amd64`, `linux/arm64`)
- GitHub Actions for CI/CD
- GitHub Container Registry (GHCR) for images
- Caddy as reverse proxy (automatic HTTPS)
- AWS EC2 (Ubuntu, ARM64) as the deployment target

## Endpoints

| Method | Path      | Description  |
| ------ | --------- | ------------ |
| GET    | `/`       | Service info |
| GET    | `/health` | Health check — body exactly `{"status": "ok"}` |
| GET    | `/api`    | API index    |
| POST   | `/decide` | Fraud decision endpoint (one JSON event per request) |

The grader contract lives in [`docs/CONTRACT.md`](docs/CONTRACT.md). Current endpoint: `https://api.jubayernafim.me/health`

FastAPI also serves interactive docs at `/docs` and the OpenAPI schema at `/openapi.json`.

## Local development

```bash
python -m venv .venv
source .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
cp .env.example .env             # Windows: Copy-Item .env.example .env
uvicorn app.main:app --reload --host 0.0.0.0 --port 3000
```

| Command                                                          | Description                              |
| ---------------------------------------------------------------- | ---------------------------------------- |
| `uvicorn app.main:app --reload --host 0.0.0.0 --port 3000`        | Development server with reload           |
| `ruff check .`                                                    | Lint                                     |
| `mypy app tests`                                                  | Type check                               |
| `pytest`                                                          | Run tests                                |
| `python -m app`                                                   | Run without reload, using `PORT` (3000)  |

The local `.env` is ignored by git; deployments do not use it. The app does not require PostgreSQL for local development yet.

## Database

- Service: `db` (`postgres:16-alpine`) in `deploy/docker-compose.yml`
- Data: named volume `postgres_data` (`/var/lib/postgresql/data` in the container)
- Network exposure: `127.0.0.1:5432` on the server only — not publicly reachable
- Credentials: `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` GitHub secrets, written to the server `.env` (mode `600`)
- The API container receives `DATABASE_URL=postgresql://<user>:<password>@db:5432/<db>`

Access the database on the server:

```bash
cd ~/night-watch
sudo docker compose exec db psql -U nightwatch -d nightwatch
```

Backup and restore:

```bash
sudo docker compose exec -T db pg_dump -U nightwatch -d nightwatch > backup.sql
sudo docker compose exec -T db psql -U nightwatch -d nightwatch < backup.sql
```

Changing `POSTGRES_PASSWORD` after the volume is initialized does not change the existing role password; update it with `ALTER ROLE` as well.

## CI/CD

1. **CI** (`.github/workflows/ci.yml`) runs on every push to `main` and every pull request: `ruff check`, `mypy`, and `pytest`.
2. On `main`, CI also builds a multi-arch image and pushes it to GHCR as `ghcr.io/jubayernafim/night-watch:sha-<commit>` and `:latest`.
3. **Deploy** (`.github/workflows/deploy.yml`) runs after CI succeeds on `main` (or manually):
   - copies `deploy/` to `~/night-watch` on EC2
   - runs `deploy/deploy.sh`, which installs the Compose plugin if needed, stops the stock nginx, logs into GHCR, pulls the image, starts PostgreSQL + the API + Caddy, and waits for `/health`
   - rolls back to the previous API image if the health check fails

![pipeline](https://img.shields.io/badge/pipeline-CI%20%2B%20CD-blue)

### Repository secrets

| Secret              | Description                              |
| ------------------- | ---------------------------------------- |
| `EC2_HOST`          | Server IP (`13.229.225.65`)              |
| `EC2_USER`          | SSH user (`ubuntu`)                      |
| `EC2_SSH_KEY`       | Private key contents (`ec2 keys.pem`)    |
| `EC2_KNOWN_HOSTS`   | `ssh-keyscan` output for the server      |
| `POSTGRES_USER`     | Database user (`nightwatch`)             |
| `POSTGRES_PASSWORD` | Database password                        |
| `POSTGRES_DB`       | Database name (`nightwatch`)             |

### Repository variable

| Variable        | Purpose                                                              |
| --------------- | -------------------------------------------------------------------- |
| `PUBLIC_DOMAIN` | Domain Caddy serves with automatic HTTPS (`api.jubayernafim.me`).    |

## Server layout

The repo is not cloned on the server; CI uploads only the deployment files.

```text
/home/ubuntu/night-watch/
├── .env                # generated: IMAGE, PUBLIC_DOMAIN, POSTGRES_* (mode 600)
├── Caddyfile           # reverse proxy + automatic HTTPS
├── deploy.sh           # deploy logic run over SSH
└── docker-compose.yml  # api + db + caddy
```

- API container `night-watch-api-1` serves `127.0.0.1:3000`
- Database container `night-watch-db-1` serves `127.0.0.1:5432`
- Caddy container `night-watch-caddy-1` binds `80/443`
- Volumes: `night-watch_caddy_data`, `night-watch_caddy_config`, `night-watch_postgres_data`
- The preinstalled nginx is disabled
- Docker Compose is installed by the deploy script if missing

## Domain (Cloudflare)

`api.jubayernafim.me` is connected to the server:

- Cloudflare DNS: `A` record `api` → `13.229.225.65`, proxy status `DNS only`
- Repository variable: `PUBLIC_DOMAIN=api.jubayernafim.me`
- Caddy obtains and renews the Let's Encrypt certificate automatically and redirects HTTP to HTTPS

To enable the Cloudflare proxy later, switch the record to proxied (orange cloud) and set SSL/TLS mode to `Full (strict)`; Caddy serves a publicly trusted certificate, so strict mode works.

Ensure the EC2 security group allows inbound TCP `22`, `80`, and `443`.

## Deployment & operations

Full command reference: [DEPLOYMENT.md](DEPLOYMENT.md).

Quick reference:

```bash
gh workflow run Deploy                     # manual deploy
gh run list --workflow Deploy              # deploy history
ssh -i "ec2 keys.pem" ubuntu@13.229.225.65 # server access
cd ~/night-watch && sudo docker compose logs -f
```

All deployed files live in `/home/ubuntu/night-watch` on the EC2 server.
