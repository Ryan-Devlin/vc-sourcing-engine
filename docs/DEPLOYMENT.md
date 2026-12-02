# Deployment

The platform is one container image plus one Postgres database. Every
service runs the same image with a different start command, and everything
durable lives in Postgres, so it runs the same way on Railway, Render, Fly.io,
a VPS with Docker, or a laptop.

Nothing is hosted today. This is the checklist for when a host is chosen.

## What you need

- **Postgres 14+** (16 is what CI and `docker-compose.yml` use). One database
  is enough: each part of the app keeps its own schema (`public` for
  screening, `pipeline`, `ai_search`, `zone_universe`, `runtime`, `intel`).
- **The image**, built from the `Dockerfile` (the frontend is prebuilt in
  `webapp/dist`, so no Node step).
- **Settings** (environment variables):

| Setting | Needed | What it does |
|---|---|---|
| `DATABASE_URL` | yes | Postgres connection string. Every store uses it unless it has its own `*_DATABASE_URL`. |
| `GLASSWING_ADMIN_PASSWORD` | yes | System admin login. A deployed server refuses the built-in local default, so admin login stays off until this is set. |
| `INTEL_SESSION_SECRET` | recommended | Signs workspace member sessions. Falls back to the admin password; set a separate long random value so changing the password does not sign everyone out. |
| `ANTHROPIC_API_KEY` | optional | Claude diligence and LLM review. Without it the platform screens with Python only. |
| `GITHUB_TOKEN` | optional | Founder signals (talent monitor) collection. |
| `LEGACY_RETENTION_APPLY` | later | Turns screening-store deletion on after you have read the report (see OPERATIONS.md). |

Everything else has a working default; the full list is in `.env.example`.
`GLASSWING_RUNTIME_MODE=cloud` is already set in the image: each worker runs
as its own service, and the web app does not spawn workers itself.

## Services

| Service | Start command | Run it when |
|---|---|---|
| web | default (`uvicorn web_api:app --port $PORT`) | Always. Public port, health check `GET /api/healthz`. |
| intel-worker | `python -m intel.worker` | Always: scoring, crawls, the weekly list, retention. |
| pipeline-worker | `python continuous_pipeline.py` | To screen newly registered domains (CertStream). |
| zone-worker | `python -m zone_universe.worker` | To screen the CZDS zone files (needs CZDS credentials and disk for the files). |
| ai-worker | `python -m ai_search.worker` | To crawl and screen `.ai` domains. |
| founder-signals | `python founder_signals_worker.py` | For the talent monitor (needs `GITHUB_TOKEN`). |
| digest | `python daily_digest.py` | Once a day, from the host's scheduler (`0 13 * * *` UTC), if email digests are configured. |

Run **one replica of each**. The web app also runs small background loops
(the LLM review queue, Form D, founder-signal scheduling, daily retention),
and the pipeline worker is not built for concurrent copies, so scaling out
would duplicate that work.

Database migrations run automatically when a service starts.

**Connections.** Each process keeps a small pool per store it uses (up to
`GLASSWING_DB_POOL_SIZE`=8 per store, plus `INTEL_DB_POOL_SIZE`=4 for the intel
layer), opened on demand and closed after five idle minutes. On a small
managed Postgres (100 connections or fewer) running every service, set
`GLASSWING_DB_POOL_SIZE=4` and `INTEL_DB_POOL_SIZE=2`.

## Disk

Nothing on local disk is needed to keep data: an ephemeral filesystem is
fine. `/app/data` and `/app/logs` hold status files, caches, competitive
landscape downloads and exported label CSVs. Mount a volume there if you want
those to survive a redeploy. The zone worker downloads large zone files;
give it a volume (several GB) if you run it.

The in-flight Claude batch record and the pipeline's runtime controls are
kept in Postgres, so a redeploy never strands paid results.

## Docker Compose (laptop or a single server)

```bash
echo "GLASSWING_ADMIN_PASSWORD=choose-a-long-password" > .env   # plus API keys, if any
docker compose up -d            # Postgres, web on http://localhost:8000, intel worker
docker compose --profile discovery up -d   # add the discovery crawlers
docker compose run --rm digest  # the daily digest; schedule it with cron
```

Keep `.env` to deployment settings; don't copy `.env.example` into it (it
holds local-development paths). Data lives in the `db-data` volume. `docker compose down` keeps it;
`docker compose down -v` deletes it.

## Railway

1. Create a project with a Postgres database.
2. Add one service per row of the table above, all from this repository.
   Each config file sets the `Dockerfile` builder. Point each service at its config file
   (`railway.json` for web, `railway.intel-worker.json`,
   `railway.pipeline-worker.json`, `railway.zone-worker.json`,
   `railway.ai-worker.json`, `railway.founder-signals.json`,
   `railway.digest.json` for the daily cron). They hold the start commands,
   health check and restart policy.
3. On every service set `DATABASE_URL=${{Postgres.DATABASE_URL}}`, and on web
   set `GLASSWING_ADMIN_PASSWORD` and `INTEL_SESSION_SECRET`.

## Render, Fly.io and other hosts

- **Web service** from the `Dockerfile` with the default command; health
  check `/api/healthz`; the app listens on `$PORT` (default 8000).
- **Background workers** from the same image, each with its start command.
- **Cron job** for the digest.
- A managed Postgres, with its URL as `DATABASE_URL` on every service.

## Without Docker (Heroku-style buildpacks)

`Procfile` lists every process (`web`, `intel`, `pipeline`, `zone`, `ai`,
`founders`) with the import path and `GLASSWING_RUNTIME_MODE=cloud` set, and
`.python-version` pins Python 3.12. Install with
`pip install -r requirements.txt`; the frontend is already built.

## Keeping it deployable

CI's `image` job builds the Dockerfile, starts the web app against an empty
Postgres, checks that the health check and the main dashboards answer, and
starts the intel worker. If a change breaks a fresh deployment, CI fails.

## After the first deploy

1. Sign in as admin, then set your firm's branding: Settings → Branding.
2. Watch database size while the intel worker imports the screening history
   (500 rows per scheduler hour).
3. Read More → Operations → Data retention, then decide on
   `LEGACY_RETENTION_APPLY=true`.
4. Take a backup: your host's Postgres backups, or `python backup_database.py`.

## Upgrading an older installation

An installation set up before single-database mode whose search corpora
still live in SQLite next to a Postgres screening store should set
`GLASSWING_SEPARATE_DATABASES=true` until those corpora are migrated
(`migrate_ai_search_to_postgres.py`, `migrate_zone_universe_to_postgres.py`,
`migrate_pipeline_to_postgres.py`); otherwise they would read empty
Postgres tables.
