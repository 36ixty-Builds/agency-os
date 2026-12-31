-- AgencyOS initial schema.
-- All tables are protected by RLS and are intended to be accessed by the
-- private AgencyOS server using a service-role/secret key only.
-- Never expose the service key to a browser or public repository.

create extension if not exists pgcrypto;

create table if not exists public.leads (
  id uuid primary key default gen_random_uuid(),
  name text not null,
  company text,
  website text,
  website_status text not null default 'UNKNOWN'
    check (website_status in ('UNKNOWN','NO_WEBSITE','BROKEN','WEAK','OK')),
  email text,
  phone text,
  address text,
  city text,
  country text,
  category text,
  source text not null default 'manual',
  score integer not null default 0 check (score between 0 and 100),
  temperature text not null default 'LOW' check (temperature in ('HOT','WARM','LOW')),
  signals jsonb not null default '[]'::jsonb,
  notes text,
  created_at timestamptz not null default now()
);

create table if not exists public.clients (
  id uuid primary key default gen_random_uuid(),
  name text not null,
  company text,
  email text,
  phone text,
  status text not null default 'prospect',
  notes text,
  created_at timestamptz not null default now()
);

create table if not exists public.projects (
  id uuid primary key default gen_random_uuid(),
  client_id uuid references public.clients(id) on delete set null,
  name text not null,
  description text,
  status text not null default 'discovery',
  due_date date,
  created_at timestamptz not null default now()
);

create table if not exists public.proposals (
  id uuid primary key default gen_random_uuid(),
  client_id uuid references public.clients(id) on delete set null,
  title text not null,
  amount_cents bigint not null default 0,
  currency text not null default 'USD',
  status text not null default 'draft',
  scope text not null default '',
  content text not null default '',
  created_at timestamptz not null default now()
);

create table if not exists public.outreach_messages (
  id uuid primary key default gen_random_uuid(),
  lead_id uuid references public.leads(id) on delete set null,
  channel text not null default 'email',
  recipient text,
  subject text not null default '',
  body text not null,
  status text not null default 'pending_review'
    check (status in ('pending_review','approved','sent','failed')),
  scheduled_for timestamptz,
  sent_at timestamptz,
  created_at timestamptz not null default now()
);

create table if not exists public.activities (
  id uuid primary key default gen_random_uuid(),
  kind text not null,
  message text not null,
  entity_id uuid,
  created_at timestamptz not null default now()
);

create table if not exists public.support_tickets (
  id uuid primary key default gen_random_uuid(),
  client_id uuid references public.clients(id) on delete set null,
  title text not null,
  body text not null default '',
  status text not null default 'open',
  priority text not null default 'normal',
  created_at timestamptz not null default now()
);

create index if not exists leads_created_at_idx on public.leads (created_at desc);
create index if not exists leads_score_idx on public.leads (score desc);
create index if not exists leads_temperature_idx on public.leads (temperature);
create index if not exists clients_created_at_idx on public.clients (created_at desc);
create index if not exists projects_client_id_idx on public.projects (client_id);
create index if not exists projects_status_idx on public.projects (status);
create index if not exists proposals_client_id_idx on public.proposals (client_id);
create index if not exists outreach_lead_id_idx on public.outreach_messages (lead_id);
create index if not exists outreach_status_idx on public.outreach_messages (status);
create index if not exists activities_created_at_idx on public.activities (created_at desc);

alter table public.leads enable row level security;
alter table public.clients enable row level security;
alter table public.projects enable row level security;
alter table public.proposals enable row level security;
alter table public.outreach_messages enable row level security;
alter table public.activities enable row level security;
alter table public.support_tickets enable row level security;

revoke all on public.leads, public.clients, public.projects, public.proposals,
  public.outreach_messages, public.activities, public.support_tickets
  from anon, authenticated;

grant all on public.leads, public.clients, public.projects, public.proposals,
  public.outreach_messages, public.activities, public.support_tickets
  to service_role;
