-- WildTrack — Supabase free-project keep-alive.
--
-- Creates a one-row table and an RPC the Edge Function calls. Running this
-- once is enough; it is idempotent so it can be re-run safely.
--
-- Apply in: Supabase → SQL Editor → paste → Run.

create table if not exists public.keepalive (
  id          int primary key default 1 check (id = 1),  -- single row, always id = 1
  pings       int not null default 0,
  last_ping   timestamptz not null default now(),
  created_at  timestamptz not null default now()
);

insert into public.keepalive (id, pings) values (1, 0)
on conflict (id) do nothing;

-- Called by supabase/functions/keep-alive as the service role.
-- Incrementing the counter and bumping last_ping is the whole mechanism:
-- the row write is real database activity, which resets Supabase's
-- 7-day inactivity timer.
create or replace function public.keepalive_ping()
returns int
language sql
security definer
set search_path = public
as $$
  with bumped as (
    update public.keepalive
       set pings = pings + 1,
           last_ping = now()
     where id = 1
    returning pings
  )
  select pings from bumped;
$$;

grant execute on function public.keepalive_ping() to service_role;

-- The table is server-side only: no anon/authenticated access, so the public
-- cannot read or write the ping counter.
revoke all on public.keepalive from anon, authenticated;
grant all on public.keepalive to service_role;

-- Verify it is alive:
--   select pings, last_ping from public.keepalive;
