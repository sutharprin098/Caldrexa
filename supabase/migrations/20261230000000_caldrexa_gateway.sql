-- Copyright © 2026 Caldrexa. All rights reserved.
-- Proprietary and confidential software.
-- Unauthorized copying, modification, or distribution is prohibited without written permission.

create table if not exists public.caldrexa_provider_credentials (
  user_id uuid not null references auth.users(id) on delete cascade,
  provider text not null check (provider ~ '^[a-z][a-z0-9_-]{1,47}$'),
  ciphertext text not null,
  nonce text not null,
  updated_at timestamptz not null default now(),
  primary key (user_id, provider)
);
alter table public.caldrexa_provider_credentials enable row level security;
revoke all on public.caldrexa_provider_credentials from public, anon, authenticated;
grant all on public.caldrexa_provider_credentials to service_role;

create table if not exists public.caldrexa_gateway_usage (
  scope text not null check (scope in ('user', 'platform')),
  owner_id text not null,
  provider text not null check (provider ~ '^[a-z][a-z0-9_-]{1,47}$'),
  window_kind text not null check (window_kind in ('minute', 'day', 'month')),
  window_start timestamptz not null,
  request_count bigint not null default 0 check (request_count >= 0),
  input_bytes bigint not null default 0 check (input_bytes >= 0),
  output_bytes bigint not null default 0 check (output_bytes >= 0),
  updated_at timestamptz not null default now(),
  primary key (scope, owner_id, provider, window_kind, window_start)
);
create index if not exists caldrexa_gateway_usage_user_month_idx
  on public.caldrexa_gateway_usage (owner_id, window_start desc)
  where scope = 'user' and window_kind = 'month';
alter table public.caldrexa_gateway_usage enable row level security;
revoke all on public.caldrexa_gateway_usage from public, anon, authenticated;
grant all on public.caldrexa_gateway_usage to service_role;

create or replace function public.consume_caldrexa_gateway_request(
  p_user_id uuid,
  p_provider text,
  p_monthly_user_limit integer default 1000,
  p_minute_user_limit integer default 30,
  p_monthly_platform_limit integer default 100000,
  p_daily_user_limit integer default 50,
  p_daily_platform_limit integer default 50
) returns jsonb
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_month timestamptz := date_trunc('month', now());
  v_minute timestamptz := date_trunc('minute', now());
  v_day timestamptz := date_trunc('day', now());
  v_count bigint;
begin
  if p_user_id is null or p_provider !~ '^[a-z][a-z0-9_-]{1,47}$' then
    raise exception using errcode = '22023', message = 'invalid gateway subject or provider';
  end if;
  if p_monthly_user_limit < 1 or p_minute_user_limit < 1 or p_monthly_platform_limit < 1
     or p_daily_user_limit < 1 or p_daily_platform_limit < 1 then
    raise exception using errcode = '22023', message = 'invalid gateway quota configuration';
  end if;

  insert into public.caldrexa_gateway_usage as usage
    (scope, owner_id, provider, window_kind, window_start, request_count)
  values ('user', p_user_id::text, p_provider, 'month', v_month, 1)
  on conflict (scope, owner_id, provider, window_kind, window_start)
  do update set request_count = usage.request_count + 1, updated_at = now()
    where usage.request_count < p_monthly_user_limit
  returning request_count into v_count;
  if not found then
    raise exception using errcode = 'P0001', message = 'user monthly quota exceeded';
  end if;

  insert into public.caldrexa_gateway_usage as usage
    (scope, owner_id, provider, window_kind, window_start, request_count)
  values ('user', p_user_id::text, p_provider, 'minute', v_minute, 1)
  on conflict (scope, owner_id, provider, window_kind, window_start)
  do update set request_count = usage.request_count + 1, updated_at = now()
    where usage.request_count < p_minute_user_limit
  returning request_count into v_count;
  if not found then
    raise exception using errcode = 'P0001', message = 'user rate limit exceeded';
  end if;

  insert into public.caldrexa_gateway_usage as usage
    (scope, owner_id, provider, window_kind, window_start, request_count)
  values ('user', p_user_id::text, p_provider, 'day', v_day, 1)
  on conflict (scope, owner_id, provider, window_kind, window_start)
  do update set request_count = usage.request_count + 1, updated_at = now()
    where usage.request_count < p_daily_user_limit
  returning request_count into v_count;
  if not found then
    raise exception using errcode = 'P0001', message = 'user daily quota exceeded';
  end if;

  insert into public.caldrexa_gateway_usage as usage
    (scope, owner_id, provider, window_kind, window_start, request_count)
  values ('platform', 'platform', p_provider, 'month', v_month, 1)
  on conflict (scope, owner_id, provider, window_kind, window_start)
  do update set request_count = usage.request_count + 1, updated_at = now()
    where usage.request_count < p_monthly_platform_limit
  returning request_count into v_count;
  if not found then
    raise exception using errcode = 'P0001', message = 'platform monthly quota exceeded';
  end if;

  insert into public.caldrexa_gateway_usage as usage
    (scope, owner_id, provider, window_kind, window_start, request_count)
  values ('platform', 'platform', p_provider, 'day', v_day, 1)
  on conflict (scope, owner_id, provider, window_kind, window_start)
  do update set request_count = usage.request_count + 1, updated_at = now()
    where usage.request_count < p_daily_platform_limit
  returning request_count into v_count;
  if not found then
    raise exception using errcode = 'P0001', message = 'platform daily quota exceeded';
  end if;
  return jsonb_build_object('allowed', true);
end;
$$;

create or replace function public.record_caldrexa_gateway_bytes(
  p_user_id uuid,
  p_provider text,
  p_input_bytes bigint,
  p_output_bytes bigint
) returns void
language plpgsql
security definer
set search_path = ''
as $$
declare
  v_month timestamptz := date_trunc('month', now());
begin
  if p_user_id is null or p_input_bytes < 0 or p_output_bytes < 0
     or p_input_bytes > 10485760 or p_output_bytes > 10485760 then
    raise exception using errcode = '22023', message = 'invalid gateway byte count';
  end if;
  update public.caldrexa_gateway_usage
     set input_bytes = input_bytes + p_input_bytes,
         output_bytes = output_bytes + p_output_bytes,
         updated_at = now()
   where scope = 'user' and owner_id = p_user_id::text
     and provider = p_provider and window_kind = 'month' and window_start = v_month;
  update public.caldrexa_gateway_usage
     set input_bytes = input_bytes + p_input_bytes,
         output_bytes = output_bytes + p_output_bytes,
         updated_at = now()
   where scope = 'platform' and owner_id = 'platform'
     and provider = p_provider and window_kind = 'month' and window_start = v_month;
end;
$$;

revoke all on function public.consume_caldrexa_gateway_request(uuid, text, integer, integer, integer, integer, integer) from public, anon, authenticated;
revoke all on function public.record_caldrexa_gateway_bytes(uuid, text, bigint, bigint) from public, anon, authenticated;
grant execute on function public.consume_caldrexa_gateway_request(uuid, text, integer, integer, integer, integer, integer) to service_role;
grant execute on function public.record_caldrexa_gateway_bytes(uuid, text, bigint, bigint) to service_role;
