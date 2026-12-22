-- ============================================================================
-- Supabase pgvector Migration for Agentic Job AI
-- Shared Bounded Job Cache with HNSW Vector Index, 7-Day TTL & LRU Eviction
-- ============================================================================

-- 1. Enable the pgvector extension for high-performance vector operations
create extension if not exists vector;
set local search_path = public, extensions, pg_catalog, pg_temp;

-- 2. Create the shared public public.cached_jobs table
create table if not exists public.cached_jobs (
  id uuid primary key default gen_random_uuid(),
  fingerprint text unique not null,          -- md5(lower(title) + lower(company) + lower(location))
  title text not null,
  company text not null,
  location text,
  description text not null,
  apply_link text,
  source text not null,
  embedding vector(768),                     -- 768-dimensional dense vector (Gemini)
  created_at timestamptz not null default now(),
  last_accessed_at timestamptz not null default now()
);

-- 3. Create high-speed HNSW index for cosine similarity search
create index if not exists idx_cached_jobs_embedding 
  on public.cached_jobs using hnsw (embedding vector_cosine_ops);

-- Index for fixed freshness window and LRU access sorting
create index if not exists idx_cached_jobs_created_at on public.cached_jobs (created_at desc);
create index if not exists idx_cached_jobs_last_accessed on public.cached_jobs (last_accessed_at desc);

-- 4. Vector Match Procedure (Filters for fresh jobs within max_age_days and updates LRU timestamp)
create or replace function public.match_cached_jobs (
  query_embedding vector(768),
  match_threshold float default 0.60,
  match_count int default 5,
  max_age_days int default 7
)
returns table (
  id uuid,
  title text,
  company text,
  location text,
  description text,
  apply_link text,
  source text,
  similarity float
)
language plpgsql
security invoker
set search_path = pg_catalog, public, extensions, pg_temp
as $$
begin
  -- Freshness follows the last live upsert. Reads only affect eviction order.
  return query
  with hits as materialized (
    select c.id, c.embedding <=> query_embedding as distance
    from public.cached_jobs c
    where c.created_at >= now() - make_interval(days => max_age_days)
      and c.embedding <=> query_embedding <= 1 - match_threshold
    order by c.embedding <=> query_embedding
    limit match_count
  ), touched as (
    update public.cached_jobs as j set last_accessed_at = now()
    from hits h where j.id = h.id
    returning j.id, j.title, j.company, j.location, j.description,
              j.apply_link, j.source, h.distance
  )
  select t.id, t.title, t.company, t.location, t.description,
         t.apply_link, t.source, 1 - t.distance
  from touched t order by t.distance, t.id;
end;
$$;

-- 5. Bounded Cache Pruning: Strict 7-Day Purge & LRU Eviction (Cap: 5,000 jobs = ~20MB)
create or replace function public.prune_cached_jobs (
  max_capacity int default 5000,
  max_age_days int default 7
)
returns int
language plpgsql
security invoker
set search_path = pg_catalog, public, extensions, pg_temp
as $$
declare
  purged_count int := 0;
  excess_count int := 0;
begin
  -- Step 1: Purge stale jobs older than max_age_days (Default: 7 days)
  delete from public.cached_jobs
  where created_at < now() - (max_age_days || ' days')::interval;
  get diagnostics purged_count = row_count;

  -- Step 2: LRU Eviction - If capacity exceeds max_capacity, prune least recently accessed
  select count(*) - max_capacity into excess_count from public.cached_jobs;
  if excess_count > 0 then
    delete from public.cached_jobs
    where id in (
      select id from public.cached_jobs
      order by last_accessed_at asc
      limit excess_count
    );
  end if;

  return purged_count;
end;
$$;


-- Called by the FastAPI service, never by browser clients.
alter table public.cached_jobs enable row level security;
revoke all on table public.cached_jobs from public, anon, authenticated;
grant select, insert, update, delete on public.cached_jobs to service_role;
revoke execute on function public.match_cached_jobs(vector, double precision, integer, integer) from public, anon, authenticated;
revoke execute on function public.prune_cached_jobs(integer, integer) from public, anon, authenticated;
grant execute on function public.match_cached_jobs(vector, double precision, integer, integer) to service_role;
grant execute on function public.prune_cached_jobs(integer, integer) to service_role;
notify pgrst, 'reload schema';
