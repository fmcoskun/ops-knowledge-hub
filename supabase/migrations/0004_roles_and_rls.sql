create table agent_roles (
  user_id     uuid primary key references auth.users(id) on delete cascade,
  departments text[] not null,
  clearance   int    not null check (clearance between 0 and 2)  -- 0 public, 1 internal, 2 confidential
);

-- Supabase grants ALL on every table in `public` to anon and authenticated, so
-- without this block an agent's JWT could read public.personnel over REST, or
-- raise its own clearance in agent_roles. Start from nothing, then grant back
-- the three tables agents need.
revoke all on all tables    in schema public from anon, authenticated;
revoke all on all sequences in schema public from anon, authenticated;
alter default privileges in schema public revoke all on tables    from anon, authenticated;
alter default privileges in schema public revoke all on sequences from anon, authenticated;

grant select on documents, chunks, agent_roles to authenticated;

-- Second layer: RLS on every table in public. No policy = no rows.
do $$
declare t regclass;
begin
  for t in
    select c.oid::regclass from pg_class c
    where c.relnamespace = 'public'::regnamespace and c.relkind = 'r'
      and not exists (select 1 from pg_depend d where d.objid = c.oid and d.deptype = 'e')
  loop
    execute format('alter table %s enable row level security', t);
  end loop;
end $$;

create policy agent_role_read_own on agent_roles for select to authenticated
using (user_id = (select auth.uid()));

create policy chunk_read on chunks for select to authenticated using (
  exists (
    select 1 from agent_roles r
    where r.user_id = (select auth.uid())
      and chunks.department = any (r.departments)
      and (case chunks.sensitivity when 'public' then 0 when 'internal' then 1 else 2 end) <= r.clearance
  )
);

create policy document_read on documents for select to authenticated using (
  exists (
    select 1 from agent_roles r
    where r.user_id = (select auth.uid())
      and documents.department = any (r.departments)
      and (case documents.sensitivity when 'public' then 0 when 'internal' then 1 else 2 end) <= r.clearance
  )
);
