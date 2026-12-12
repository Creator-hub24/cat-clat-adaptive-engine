-- Campaign source tracking (?utm_source=whatsapp etc.). Safe to re-run. Run once in Supabase > SQL Editor.
-- 1) First-touch source on the signed-in user's profile (only utm tags, no extra personal data).
alter table public.profiles add column if not exists utm_source   text;
alter table public.profiles add column if not exists utm_medium   text;
alter table public.profiles add column if not exists utm_campaign text;

-- 2) Anonymous landing visits by source. No user identifier, no cookie, no IP: only the app and the tags.
-- Read them in Supabase > Table Editor > utm_visits.
create table if not exists public.utm_visits (
  id            bigserial primary key,
  exam_family   text not null default 'mgmt_law',
  utm_source    text not null,
  utm_medium    text,
  utm_campaign  text,
  created_at    timestamptz not null default now()
);
create index if not exists utm_visits_source_idx on public.utm_visits (exam_family, utm_source, created_at desc);
alter table public.utm_visits enable row level security;
revoke all on public.utm_visits from anon, authenticated;
