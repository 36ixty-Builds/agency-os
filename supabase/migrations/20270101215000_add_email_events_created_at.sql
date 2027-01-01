-- Keep the production email_events schema aligned with the original migration.
-- The hosted table predates the created_at column, which the Worker uses for
-- chronological reconciliation after a provider accepts a message.

alter table public.email_events
  add column if not exists created_at timestamptz not null default now();

create index if not exists email_events_created_at_idx
  on public.email_events (created_at desc);
