-- App errors for the owner to review (payment link, payment check, report and delete failures).
-- No user identifier is stored: only the app, where the error happened, its type and a short message.
-- Read them in Supabase > Table Editor > app_errors. Run this once in Supabase > SQL Editor.
create table if not exists public.app_errors (
  id            bigint generated always as identity primary key,
  exam_family   text not null default 'mgmt_law',
  where_in_app  text not null,
  error_type    text not null,
  message       text,
  created_at    timestamptz not null default now()
);
create index if not exists app_errors_created_idx on public.app_errors (created_at desc);
alter table public.app_errors enable row level security;
revoke all on public.app_errors from anon, authenticated;
