alter table public.outreach_messages add column if not exists provider_message_id text;
alter table public.outreach_messages add column if not exists delivery_status text not null default 'not_tracked';
alter table public.outreach_messages add column if not exists delivery_updated_at timestamptz;
alter table public.outreach_messages add column if not exists delivery_error text;
create unique index if not exists outreach_provider_message_id_uidx on public.outreach_messages (provider_message_id) where provider_message_id is not null;
create table if not exists public.email_events (
  id text primary key,
  outreach_message_id uuid references public.outreach_messages(id) on delete set null,
  provider_message_id text not null,
  event_type text not null,
  payload jsonb not null,
  received_at timestamptz not null default now(),
  created_at timestamptz not null default now()
);
alter table public.email_events enable row level security;
revoke all on table public.email_events from anon, authenticated;
create index if not exists email_events_provider_message_idx on public.email_events (provider_message_id, received_at desc);
create index if not exists email_events_message_idx on public.email_events (outreach_message_id, received_at desc);
