# AgencyOS

**An open-source operating system for independent software agencies.** Discover prospects, qualify websites, draft human-reviewed outreach, manage clients and delivery, and generate software requirements documents from one self-hosted workspace.

AgencyOS is designed for agencies working in both local and international markets. It runs locally first and can be hosted on Cloudflare Workers with Supabase Postgres.

> **Status:** initial functional release. The first release includes lead discovery, website research and scoring, CRM, projects, proposals, human-reviewed email outreach, SRS generation, an activity feed, and a responsive dashboard. Review the deployment notes and test the app before storing production client data.

## Features

- **Lead discovery:** search OpenStreetMap / Overpass business listings around a city and country.
- **Website qualification:** classify prospects as `NO_WEBSITE`, `BROKEN`, `WEAK`, or `OK`; calculate a transparent 0–100 score and HOT / WARM / LOW priority.
- **Human-reviewed outreach:** draft tailored emails, approve them, then explicitly send through Resend or local SMTP. Creating a draft never sends an email.
- **CRM and delivery:** manage leads, clients, projects, proposals, support tickets, and activity.
- **Record management:** search and filter records, open record details, edit fields and workflow statuses, and reversibly archive or restore records.
- **SRS generator:** turn a structured discovery brief into a Markdown software requirements document.
- **Dashboard:** responsive web workspace for daily agency operations.
- **Local-first:** SQLite works without a hosted database; hosted mode uses Supabase Postgres.
- **Security-conscious defaults:** HTTP Basic authentication, server-side database keys, secret files excluded from Git, and approval required before sending outreach.

## Architecture

```text
Browser (HTTP Basic authentication)
            |
            v
FastAPI application (Python 3.13+)
    |                   |
    | local             | hosted
    v                   v
  SQLite          Cloudflare Python Worker
                         |
                         v
                  Supabase Postgres
                         |
              +----------+----------+
              |                     |
        OpenStreetMap           Resend API
     Nominatim / Overpass   approved emails only
```

The same FastAPI application runs locally with Uvicorn or on Cloudflare Workers through the Python ASGI adapter. SQLite is intended for local, single-instance use. Hosted deployments use Supabase; do not share a SQLite file between production instances.

## Requirements

- Python 3.13+
- [uv](https://docs.astral.sh/uv/) (recommended) or pip
- Hosted deployment: Supabase project URL and a server-side secret/service-role key
- Cloudflare deployment: Cloudflare account and a scoped Workers API token
- Optional: Resend API key (hosted email) or SMTP account (local/self-hosted email)

## Run locally

### 1. Clone and install

```bash
git clone https://github.com/36ixty-Builds/agency-os.git
cd agency-os
uv sync --all-groups
```

With pip:

```bash
python -m venv .venv
# Windows PowerShell: .venv\\Scripts\\Activate.ps1
# macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
```

### 2. Configure the environment

Copy `.env.example` to `.env` and replace the example admin password with a strong unique value. Leave Supabase variables blank to use local SQLite.

Never commit `.env` or any real credentials.

### 3. Start the app

```bash
uv run uvicorn agencyos.app:app --reload --host 127.0.0.1 --port 8000
```

Open [http://127.0.0.1:8000](http://127.0.0.1:8000). Your browser will prompt for the HTTP Basic username and password. The public liveness endpoint is `GET /health`.

## Hosted deployment: Supabase + Cloudflare

### 1. Set up Supabase

1. Create a Supabase project in the organization and region you intend to use.
2. In the Supabase SQL Editor, run the SQL files in `supabase/migrations/` in filename order. The initial schema is `202612310001_initial_schema.sql`; the follow-up index migration is `20270101110000_index_support_ticket_client_fk.sql`.
3. Retrieve the project URL and a **server-side secret/service-role key** from the project settings.
4. Do not expose this key in browser code, public environment variables, source control, or client-side `NEXT_PUBLIC_*` values.
5. Keep Row Level Security enabled. The migration enables RLS and revokes access from `anon` and `authenticated`; the AgencyOS server accesses these tables with its protected server-side key.

### 2. Add GitHub Actions secrets

In **GitHub → Settings → Secrets and variables → Actions**, add:

| Secret | Required | Purpose |
|---|---:|---|
| `CLOUDFLARE_API_TOKEN` | Yes | API token scoped to edit Workers Scripts |
| `CLOUDFLARE_ACCOUNT_ID` | Yes | Target Cloudflare account ID |
| `SUPABASE_URL` | Yes | Supabase project URL |
| `SUPABASE_SERVICE_ROLE_KEY` | Yes | Server-only Supabase secret/service-role key |
| `AGENCYOS_USERNAME` | Yes | Admin username for the workspace |
| `AGENCYOS_PASSWORD` | Yes | Strong admin password |
| `RESEND_API_KEY` | No | Enable hosted email sending |
| `EMAIL_FROM` | No | Verified sender identity |

The deploy workflow creates a temporary, permission-restricted secrets file on the GitHub runner, uploads these values as encrypted Worker secrets with the deployment, then removes the temporary file. Secrets are not embedded in source code or the Worker bundle.

### 3. Deploy to Cloudflare

1. Apply the Supabase migration first.
2. Open **Actions → Deploy AgencyOS to Cloudflare → Run workflow** in this repository.
3. The workflow installs Python 3.13, Node.js 22, `uv`, and the Python Worker tooling, then deploys the `agencyos` Worker.
4. Enable the account's `workers.dev` subdomain in Cloudflare if it is not already enabled.
5. Open the Worker's URL and sign in using the AgencyOS admin credentials.

Deployment is manual by default. Pushes and pull requests run CI but do not automatically replace the production Worker.

### Configuration

For local mode, set these values in `.env` as required:

- `AGENCYOS_USERNAME`, `AGENCYOS_PASSWORD`
- `AGENCYOS_DB_PATH` (defaults to `./data/agencyos.db`)
- `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY` (leave blank for SQLite)
- Optional Resend: `RESEND_API_KEY`, `EMAIL_FROM`
- Optional SMTP for self-hosted runs: `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_USE_TLS`

The Cloudflare Worker uses the Supabase Data API and Resend HTTP API. SMTP mode is intended for local/self-hosted deployment.

## Security and operations

- Use separate Supabase projects for staging and production.
- Select a database region to meet user-latency and data-residency requirements.
- Use a strong unique admin password. Consider adding Cloudflare Access in front of the Worker.
- Supabase secret/service-role keys bypass Row Level Security; keep them server-side.
- Outreach drafts are **not sent until an authenticated admin approves and explicitly sends them**.
- Configure a verified sender domain with SPF, DKIM, and DMARC before production email. Follow privacy, direct-marketing, anti-spam, and data-retention requirements in the countries where you operate.
- The OpenStreetMap integration is intended for modest, user-triggered prospect discovery. Respect attribution and public service use policies; do not bulk scrape.

## Tests and CI

Run locally:

```bash
uv run python -m compileall -q src tests
uv run pytest
```

GitHub Actions runs Python compilation and route/workflow integration tests on every push and pull request. Production deployment is a separate manual workflow.

## API outline

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/health` | Public liveness check |
| GET | `/api/dashboard` | Workspace counters |
| GET / POST | `/api/leads` | List and add leads |
| POST | `/api/leads/discover` | OpenStreetMap discovery |
| POST | `/api/leads/{id}/research` | Website status and score |
| GET | `/api/outreach` | List outreach drafts |
| POST | `/api/outreach/drafts?lead_id=...` | Create unsent draft |
| POST | `/api/outreach/{id}/approve` | Approve draft |
| POST | `/api/outreach/{id}/send` | Send approved message |
| GET / POST | `/api/clients` | Client CRM |
| GET / POST | `/api/projects` | Project tracking |
| GET / POST | `/api/proposals` | Proposal tracking |
| PATCH | `/api/leads/{id}` | Edit a lead |
| POST | `/api/leads/{id}/archive` or `/restore` | Soft-archive or restore a lead |
| PATCH | `/api/clients/{id}` | Edit client details and account status |
| POST | `/api/clients/{id}/archive` or `/restore` | Soft-archive or restore a client |
| PATCH | `/api/projects/{id}` | Edit project details and delivery status |
| POST | `/api/projects/{id}/archive` or `/restore` | Soft-archive or restore a project |
| PATCH | `/api/proposals/{id}` | Edit proposal details and commercial status |
| POST | `/api/proposals/{id}/archive` or `/restore` | Soft-archive or restore a proposal |
| PATCH | `/api/tickets/{id}` | Edit ticket details, priority and status |
| POST | `/api/tickets/{id}/archive` or `/restore` | Soft-archive or restore a ticket |
| PATCH | `/api/outreach/{id}` | Edit a draft awaiting review |
| POST | `/api/outreach/{id}/archive` or `/restore` | Soft-archive or restore an unsent draft |
| POST | `/api/srs/generate` | Generate Markdown SRS |
| GET / POST | `/api/tickets` | Support ticket tracking |
| GET | `/api/activity` | Activity feed |

List endpoints for managed records accept `q` for text search, `limit` for result size, and `archived=true` to view archived records. The default list view returns active records only. Archive operations are reversible and retain the underlying rows; hard deletion is not exposed through the application.

All endpoints except `GET /health` require HTTP Basic authentication.

## Open-source integrations

- [FastAPI](https://fastapi.tiangolo.com/) and [Uvicorn](https://www.uvicorn.org/) — application.
- [SQLite](https://sqlite.org/) — local database.
- [Supabase](https://supabase.com/) — hosted PostgreSQL.
- [OpenStreetMap](https://www.openstreetmap.org/) — open geographic and business data.
- [Cloudflare Workers](https://developers.cloudflare.com/workers/) — application runtime.
- [Resend](https://resend.com/) or SMTP — optional email delivery. Provider free tiers and limits vary.

## License

MIT. See [LICENSE](LICENSE).
