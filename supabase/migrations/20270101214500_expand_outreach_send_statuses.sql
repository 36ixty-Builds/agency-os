-- Allow the atomic send claim and retry states used by the Gmail API workflow.
-- The original constraint predates the hosted provider send state machine.

alter table public.outreach_messages
  drop constraint if exists outreach_messages_status_check;

update public.outreach_messages
set status = 'send_failed'
where status = 'failed';

alter table public.outreach_messages
  add constraint outreach_messages_status_check
  check (status in ('pending_review', 'approved', 'sending', 'sent', 'send_failed'));
