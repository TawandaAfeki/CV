create extension if not exists pgcrypto;
create table if not exists public.profiles (
 id uuid primary key references auth.users(id) on delete cascade,
 full_name text not null default '', phone text not null default '', location text not null default '',
 headline text not null default '', professional_summary text not null default '',
 years_experience numeric(4,1) not null default 0, skills text[] not null default '{}',
 qualifications jsonb not null default '[]', employment_history jsonb not null default '[]',
 certifications text[] not null default '{}', cv_storage_path text,
 created_at timestamptz not null default now(), updated_at timestamptz not null default now()
);
create table if not exists public.job_preferences (
 user_id uuid primary key references auth.users(id) on delete cascade,
 job_titles text[] not null default '{}', locations text[] not null default '{}',
 work_arrangements text[] not null default array['Remote','Hybrid','On-site'],
 employment_types text[] not null default array['Permanent','Contract'],
 industries text[] not null default '{}', min_salary numeric, currency text not null default 'ZAR',
 updated_at timestamptz not null default now()
);
create table if not exists public.saved_jobs (
 id uuid primary key default gen_random_uuid(), user_id uuid not null references auth.users(id) on delete cascade,
 source text not null default '', external_id text not null default '', title text not null,
 company text not null default '', location text not null default '', work_arrangement text not null default '',
 employment_type text not null default '', description text not null default '', url text not null,
 match_score numeric(5,2) not null default 0, matched_skills text[] not null default '{}',
 missing_skills text[] not null default '{}', created_at timestamptz not null default now(),
 unique(user_id, source, external_id)
);
create table if not exists public.search_runs (
 id uuid primary key default gen_random_uuid(), user_id uuid not null references auth.users(id) on delete cascade,
 search_terms text[] not null default '{}', results_count integer not null default 0,
 created_at timestamptz not null default now()
);
alter table public.profiles enable row level security;
alter table public.job_preferences enable row level security;
alter table public.saved_jobs enable row level security;
alter table public.search_runs enable row level security;
create policy "profile own select" on public.profiles for select using (auth.uid()=id);
create policy "profile own insert" on public.profiles for insert with check (auth.uid()=id);
create policy "profile own update" on public.profiles for update using (auth.uid()=id) with check (auth.uid()=id);
create policy "preferences own access" on public.job_preferences for all using (auth.uid()=user_id) with check (auth.uid()=user_id);
create policy "jobs own access" on public.saved_jobs for all using (auth.uid()=user_id) with check (auth.uid()=user_id);
create policy "search own select" on public.search_runs for select using (auth.uid()=user_id);
create policy "search own insert" on public.search_runs for insert with check (auth.uid()=user_id);
insert into storage.buckets (id,name,public,file_size_limit,allowed_mime_types)
values ('user-cvs','user-cvs',false,10485760,array['application/pdf'])
on conflict (id) do update set public=false;
create policy "private cv upload" on storage.objects for insert to authenticated
with check (bucket_id='user-cvs' and (storage.foldername(name))[1]=auth.uid()::text);
create policy "private cv read" on storage.objects for select to authenticated
using (bucket_id='user-cvs' and (storage.foldername(name))[1]=auth.uid()::text);
create policy "private cv update" on storage.objects for update to authenticated
using (bucket_id='user-cvs' and (storage.foldername(name))[1]=auth.uid()::text)
with check (bucket_id='user-cvs' and (storage.foldername(name))[1]=auth.uid()::text);
create policy "private cv delete" on storage.objects for delete to authenticated
using (bucket_id='user-cvs' and (storage.foldername(name))[1]=auth.uid()::text);
create or replace function public.new_user_defaults() returns trigger
language plpgsql security definer set search_path=public as $$
begin
 insert into public.profiles(id,full_name) values(new.id,coalesce(new.raw_user_meta_data->>'full_name',''));
 insert into public.job_preferences(user_id) values(new.id);
 return new;
end; $$;
drop trigger if exists on_auth_user_created on auth.users;
create trigger on_auth_user_created after insert on auth.users
for each row execute procedure public.new_user_defaults();
