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
2. In the Supabase SQL Editor, run the SQL files in `supabase/migrations/` in filename order. For the current production schema, the repository includes the initial schema, support-ticket index, CRM archive fields, and Resend delivery tracking migrations. The current production project has these migrations applied.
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
| `EMAIL_FROM` | No | Sender address on a domain you control, verified in Resend |
| `RESEND_WEBHOOK_SECRET` | No | Resend webhook signing secret; required to process delivery updates |
| `RESEND_VERIFIED_DOMAIN` | No | Exact domain manually verified in Resend; enables safe health checks when using a sending-only API key |
| `BACKUP_ENCRYPTION_KEY` | No | 64-character hex key for encrypted database backup artifacts; required by the backup workflow |

The deploy workflow creates a temporary, permission-restricted secrets file on the GitHub runner, uploads these values as encrypted Worker secrets with the deployment, then removes the temporary file. Secrets are not embedded in source code or the Worker bundle.

For the two new operational secrets, use the GitHub **production Environment** secrets (not repository variables):

- Generate a dedicated backup key locally with `python -c "import secrets; print(secrets.token_hex(32))"`. Save it in a password manager, then add it as `BACKUP_ENCRYPTION_KEY`. Do not paste the key into chat or commit it.
- Create a Resend webhook after deploying the endpoint described below. Copy its `whsec_...` signing secret into the GitHub production Environment as `RESEND_WEBHOOK_SECRET`, then rerun the Cloudflare deploy workflow so the Worker receives it.
- In Resend, create a **Sending access** API key restricted to your verified domain and replace `RESEND_API_KEY` with it. Add the exact verified domain (for example, `mail.example.com`) as `RESEND_VERIFIED_DOMAIN`. This lets AgencyOS check that your configured sender matches the approved domain without storing a Resend Full access key in the Worker.

The `BACKUP_ENCRYPTION_KEY` is used by GitHub Actions to encrypt backup artifacts. Keep your own copy: without it, the encrypted backup cannot be restored.

**Public-repository warning:** GitHub Actions artifacts can be downloaded by anyone who has read access to the repository. Because this repository is public, treat the encrypted archive and HMAC as publicly downloadable ciphertext. The plaintext and key are not uploaded, and a truly random 256-bit key is essential. For stricter access control, move backup storage to a private repository or private object-storage bucket before keeping sensitive customer data in production.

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

### Resend domain and delivery tracking

1. Use a sender such as `AgencyOS <hello@your-owned-domain.example>`. Do not use a personal Gmail/Yahoo/Outlook address for production sending.
2. Add the domain in the Resend Domains page and publish the SPF and DKIM records Resend supplies. Add a DMARC policy for the domain, then wait for Resend to show the domain as verified.
3. After the Worker is deployed with `RESEND_WEBHOOK_SECRET`, create a webhook in Resend pointing to:

   `https://agencyos.agencyos-36ixty.workers.dev/api/webhooks/resend`

4. Subscribe to the email events `email.sent`, `email.delivery_delayed`, `email.delivered`, `email.opened`, `email.clicked`, `email.bounced`, `email.complained`, `email.failed`, and `email.suppressed`.
5. Store the webhook's signing secret in the GitHub production Environment as `RESEND_WEBHOOK_SECRET`, then deploy again.

The Outreach screen's **Check setup** control calls `GET /api/email/health`. It reports whether the API key and sender are configured and whether the sender domain is verified. A sending-only key cannot read the domain list, so AgencyOS compares the sender against `RESEND_VERIFIED_DOMAIN`; restrict that key to the same domain in Resend. The Worker never returns the API key or webhook secret. A successful send records the Resend message ID; subsequent signed webhook events update delivery status.

## Security and operations

- Use separate Supabase projects for staging and production.
- Select a database region to meet user-latency and data-residency requirements.
- Use a strong unique admin password. Consider adding Cloudflare Access in front of the Worker.
- Supabase secret/service-role keys bypass Row Level Security; keep them server-side.
- Outreach drafts are **not sent until an authenticated admin approves and explicitly sends them**.
- Configure a verified sender domain with SPF, DKIM, and DMARC before production email. Follow privacy, direct-marketing, anti-spam, and data-retention requirements in the countries where you operate.
- The application sets security headers, disables interactive OpenAPI documentation in production, and uses atomic claims plus Resend idempotency keys to prevent concurrent duplicate sends.
- Configure a long, unique admin password and enable MFA on GitHub, Cloudflare, Supabase, and Resend accounts. Restrict production environment access to the people who operate the system.
- The app tables use server-side Supabase access only. Never add broad `anon` or `authenticated` grants or policies just to make a client-side request work.
- The OpenStreetMap integration is intended for modest, user-triggered prospect discovery. Respect attribution and public service use policies; do not bulk scrape.

## Automated backups and restore

The `.github/workflows/backup-supabase.yml` workflow can be run manually and is scheduled daily at 02:00 UTC. It exports the eight AgencyOS public application tables, verifies complete pagination, compresses and encrypts the data before artifact upload, and retains the encrypted GitHub Actions artifact for 90 days. The backup includes leads, clients, projects, proposals, outreach messages, activities, support tickets, and email events. It does not include Supabase Auth users, Storage objects, database roles, or the schema itself; schema migrations are retained in this repository.

Before the first run, add `BACKUP_ENCRYPTION_KEY` to the GitHub production Environment. The encrypted archive has a matching HMAC integrity file. Download and keep both files together. Store the decryption key separately in a password manager. A test run can be started from **Actions → AgencyOS encrypted Supabase backup → Run workflow**.

Restore is dry-run by default. After downloading both files and preparing a target Supabase project with the repository migrations applied, set `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, and `BACKUP_ENCRYPTION_KEY` in a protected local shell and run:

```bash
python scripts/restore_supabase.py path/to/agencyos-backup.json.gz.enc
python scripts/restore_supabase.py path/to/agencyos-backup.json.gz.enc --apply --confirm-project-ref YOUR_TARGET_PROJECT_REF
```

Restoration upserts by original record ID and never deletes rows. Restoring into the original source project is blocked unless `--allow-same-project` is explicitly added; prefer a separate recovery project and validate it before switching production traffic. Backups are encrypted, but they still contain sensitive client and prospect information.
 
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
| GET | `/api/email/health` | Check Resend configuration and sender-domain verification |
| POST | `/api/webhooks/resend` | Receive signed Resend delivery events |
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
