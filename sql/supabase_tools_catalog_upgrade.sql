alter table public.tools
add column if not exists version text,
add column if not exists status text,
add column if not exists transport_type text,
add column if not exists endpoint_url text,
add column if not exists repository_source text,
add column if not exists repository_subfolder text,
add column if not exists requires_auth boolean not null default false,
add column if not exists auth_hint text,
add column if not exists source text,
add column if not exists catalog_source text,
add column if not exists catalog_status text,
add column if not exists last_registry_sync_at timestamptz,
add column if not exists last_seen_in_registry_at timestamptz,
add column if not exists metadata jsonb not null default '{}'::jsonb;

create index if not exists idx_tools_catalog_source on public.tools(catalog_source);
create index if not exists idx_tools_catalog_status on public.tools(catalog_status);
create index if not exists idx_tools_last_seen_in_registry_at on public.tools(last_seen_in_registry_at);

drop policy if exists "authenticated users can insert tools" on public.tools;
drop policy if exists "authenticated users can update tools" on public.tools;

create policy "authenticated users can read tools"
on public.tools
for select
to authenticated
using (true);
