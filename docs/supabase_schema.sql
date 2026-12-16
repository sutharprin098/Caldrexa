-- Caldrexa Web Portal Supabase Schema
create table if not exists public.caldrexa_users (
  email text primary key,
  name text,
  picture text,
  plan text not null default 'free',
  role text not null default 'user',
  is_banned boolean not null default false,
  banned_at timestamptz,
  ban_reason text,
  cookie_consent text,
  cookie_consent_at timestamptz,
  terms_accepted_at timestamptz,
  last_login_at timestamptz default now(),
  created_at timestamptz default now()
);

alter table public.caldrexa_users add column if not exists role text not null default 'user';
alter table public.caldrexa_users add column if not exists is_banned boolean not null default false;
alter table public.caldrexa_users add column if not exists banned_at timestamptz;
alter table public.caldrexa_users add column if not exists ban_reason text;

create table if not exists public.caldrexa_downloads (
  id bigint generated always as identity primary key,
  asset text not null,
  platform text,
  source text,
  version text,
  user_email text,
  downloaded_at timestamptz default now()
);

create table if not exists public.caldrexa_contacts (
  id bigint generated always as identity primary key,
  name text not null,
  email text not null,
  organization text,
  topic text,
  message text not null,
  submitted_at timestamptz default now()
);

create table if not exists public.caldrexa_preregistrations (
  email text primary key,
  name text,
  os_preference text,
  registered_at timestamptz default now()
);

create table if not exists public.caldrexa_consent_logs (
  id bigint generated always as identity primary key,
  email text,
  consent_type text not null,
  policy_version text,
  accepted_at timestamptz default now(),
  user_agent text
);

create table if not exists public.caldrexa_desktop_codes (
  code text primary key,
  email text not null,
  name text,
  picture text,
  plan text default 'free',
  created_at timestamptz default now(),
  viewed_at timestamptz
);

create table if not exists public.caldrexa_chat_logs (
  id bigint generated always as identity primary key,
  user_email text,
  project_id text,
  role text not null,
  mode text,
  model text,
  message text not null,
  created_at timestamptz default now()
);
