# AgencyOS

**An open-source operating system for independent software agencies.** Discover prospects, qualify websites, draft human-reviewed outreach, onboard clients, manage delivery, and generate proposals and software requirements documents from one self-hosted workspace.

AgencyOS targets agencies serving both local and international markets. It is designed to run locally first, with an optional hosted deployment on Cloudflare Workers and Supabase Postgres.

> **Project status:** initial implementation. The core lead, CRM, outreach-approval, project, proposal, SRS, and dashboard workflows are included. Review the deployment checklist before using it with real client data.

## Features

- **Lead discovery:** search OpenStreetMap / Overpass business listings around a city and country. Respects the public service's need for a descriptive User-Agent and should be used at modest volumes.
- **Website qualification:** classify prospects as `NO_WEBSITE`, `BROKEN`, `WEAK`, or `OK`; calculate a transparent score and HOT / WARM / LOW temperature.
- **Human-reviewed outreach:** generate personalized email drafts, review and approve them, then explicitly send. Draft generation never sends mail. Follow-up dates are recorded as suggestions; no silent automated sending.
- **CRM:** track leads and clients.
- **Delivery workspace:** create projects and proposals, record status, scope, value and dates.
- **SRS generator:** turn a structured discovery brief into a Markdown software requirements document.
- **Activity log and dashboard:** see counts and recent actions.
- **Privacy-conscious defaults:** local SQLite by default; Supabase credentials stay server-side; admin HTTP Basic authentication protects the workspace; secrets are never committed.

## Architecture

```text
Browser
  |
  | HTTP Basic (admin)
  v
FastAPI application (Python 3.13+)
  |-- Local mode: SQLite database (./data/agencyos.db)
  |
  `-- Hosted mode: Supabase Postgres Data API (service key, server-side only)
          ^
          |
Cloudflare Python Worker (ASGI adapter + FastAPI)
          |
          +-- Supabase Postgres
          +-- Optional Resend API or SMTP for approved outreach
          +-- OpenStreetMap Nominatim + Overpass for discovery
```

The same FastAPI app runs locally with Uvicorn or on Cloudflare Workers using Cloudflare's Python ASGI adapter. SQLite is for local/single-instance development; use Supabase in the hosted environment. Do not point multiple production instances at a local SQLite file.

## Requirements

- Python 3.13+
- [uv](https://docs.astral.sh/uv/) (recommended) or pip
- For hosted mode: a Supabase project, URL and **server-side service-role/secret key**
- For Cloudflare deployment: Cloudflare account and a scoped API token stored as a GitHub Actions secret
- Optional: Resend API key or SMTP account for email delivery

## Run locally

### 1. Clone and install

```bash
git clone https://github.com/36ixty-Builds/agency-os.git
cd agency-os
uv sync --all-groups
```

With pip instead:

```bash
python -m venv .venv
# Windows: .venv\\Scripts\\activate
# macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
```

### 2. Configure environment

```bash
cp .env.example .env
```

Set a strong `AGENCYOS_PASSWORD`. The default example is a placeholder and must be replaced. Never commit `.env`.

### 3. Start

```bash
uv run uvicorn agencyos.app:app --reload --host 127.0.0.1 --port 8000
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). The browser will prompt for the Basic Auth username and password configured in `.env`.

Health check: `GET /health`.

## Hosted deployment: Supabase + Cloudflare

### Supabase database

1. Create a Supabase project in the organization and region you intend to use.
2. In Supabase SQL Editor, run [`supabase/migrations/202612310001_initial_schema.sql`](supabase/migrations/202612310001_initial_schema.sql).
3. Retrieve the project URL and a **server-side secret/service-role key** from the Supabase project settings.
4. Do not put the secret key in browser code, public variables, GitHub source, or a client-side `NEXT_PUBLIC_*` variable. AgencyOS uses it only from its protected server runtime.
5. Keep Row Level Security enabled. The migration revokes access from `anon` and `authenticated`; the private AgencyOS server authenticates with its service key. Do not expose these tables directly to untrusted clients.

Required runtime variables:
- `SUPABASE_URL`
- `SUPABASE_SERVICE_ROLE_KEY`
- `AGENCYOS_USERNAME`
- `AGENCYOS_PASSWORD`

Optional email variables:
- Resend: `RESEND_API_KEY`, `EMAIL_FROM`
- SMTP: `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_USE_TLS`, `EMAIL_FROM`

### Cloudflare Worker

This repository includes `wrangler.jsonc`, a Python Worker entrypoint and a GitHub Actions deployment workflow.

1. In GitHub repository settings, create an Actions secret named `CLOUDFLARE_API_TOKEN`. Use a narrowly scoped Cloudflare API token with permission to edit Workers Scripts for the target account.
2. Add repository Actions secrets:
   - `SUPABASE_URL`
   - `SUPABASE_SERVICE_ROLE_KEY`
   - `AGENCYOS_USERNAME`
   - `AGENCYOS_PASSWORD`
   - Optional email secrets described above.
3. Open **Actions → Deploy AgencyOS to Cloudflare → Run workflow**. The workflow installs the pinned Python Worker toolchain and runs `pywrangler deploy`.
4. The Worker is named `agencyos`; enable the `workers.dev` subdomain for the account if it is not already enabled.
5. After deployment, visit the Worker URL and authenticate using the AgencyOS admin credentials.

The deploy workflow is manual by default so a normal push does not unexpectedly publish. CI tests and compiles on every push and pull request.

### Environment and safety notes

- Use separate Supabase projects for staging and production.
- Choose a Supabase region based on the users and data residency requirements. Region choice cannot be changed casually after project creation.
- Use a strong, unique admin password and rotate it periodically.
- Add Cloudflare Access in front of the Worker for an additional identity layer when appropriate.
- Configure an email sender domain with SPF, DKIM and DMARC before production email. Follow local anti-spam, privacy and direct-marketing laws. Never send bulk campaigns without consent and review.
- Outreach is approval-gated. A draft is not sent until an authorized admin approves it and calls the send action.
- Set appropriate retention and backup policies before storing personal data.

## Tests and checks

```bash
uv run pytest
uv run python -m compileall -q src tests
```

GitHub Actions runs the same compilation and test checks on pushes and pull requests. The CI workflow does not need production secrets.

## API outline

- `GET /health` — public liveness check.
- `GET /api/dashboard` — aggregate counters.
- `GET /api/leads`, `POST /api/leads` — lead list and creation.
- `POST /api/leads/discover` — OpenStreetMap business discovery.
- `POST /api/leads/{id}/research` — website status and score.
- `POST /api/outreach/drafts` — create an unsent draft.
- `POST /api/outreach/{id}/approve` — approve a draft.
- `POST /api/outreach/{id}/send` — send an approved message, if email delivery is configured.
- `GET /api/clients`, `POST /api/clients` — CRM.
- `GET /api/projects`, `POST /api/projects` — project tracking.
- `GET /api/proposals`, `POST /api/proposals` — proposals.
- `POST /api/srs/generate` — generate a Markdown SRS.
- `GET /api/activity` — activity feed.

All endpoints except `GET /health` require HTTP Basic authentication.

## Free and open-source integrations

- [FastAPI](https://fastapi.tiangolo.com/) and [Uvicorn](https://www.uvicorn.org/) — web application.
- [SQLite](https://sqlite.org/) — local database.
- [Supabase](https://supabase.com/) — hosted PostgreSQL and optional auth/storage extensions.
- [OpenStreetMap](https://www.openstreetmap.org/) — open geographic and business data (observe service policies and attribution).
- [Cloudflare Workers](https://developers.cloudflare.com/workers/) — global application runtime.
- [Resend](https://resend.com/) or SMTP — optional outbound email. Provider accounts may have paid tiers; they are not required to run the app locally.

## License

MIT. See [LICENSE](LICENSE).
