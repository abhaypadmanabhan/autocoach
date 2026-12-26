-- Schema fingerprint of the `public` schema (plus triggers on auth.users).
-- One row, one jsonb column `schema`. Read-only. Column order is ignored on purpose.
-- Owned by the orchestrator: changing this file changes what "matches live" means.
with tbl as (
  select c.oid, c.relname, c.relrowsecurity, c.relforcerowsecurity, c.relacl
  from pg_class c join pg_namespace n on n.oid = c.relnamespace
  where n.nspname = 'public' and c.relkind in ('r', 'p')
)
select jsonb_build_object(
  'tables', (select coalesce(jsonb_agg(jsonb_build_object(
      'table', relname, 'rls', relrowsecurity, 'rls_forced', relforcerowsecurity) order by relname), '[]'::jsonb) from tbl),
  'columns', (select coalesce(jsonb_agg(jsonb_build_object(
      'table', t.relname, 'column', a.attname, 'type', format_type(a.atttypid, a.atttypmod),
      'not_null', a.attnotnull, 'default', pg_get_expr(d.adbin, d.adrelid),
      'identity', a.attidentity, 'generated', a.attgenerated) order by t.relname, a.attname), '[]'::jsonb)
    from tbl t
    join pg_attribute a on a.attrelid = t.oid and a.attnum > 0 and not a.attisdropped
    left join pg_attrdef d on d.adrelid = a.attrelid and d.adnum = a.attnum),
  'constraints', (select coalesce(jsonb_agg(jsonb_build_object(
      'table', t.relname, 'name', con.conname, 'type', con.contype,
      'def', pg_get_constraintdef(con.oid)) order by t.relname, con.conname), '[]'::jsonb)
    from pg_constraint con join tbl t on t.oid = con.conrelid),
  'indexes', (select coalesce(jsonb_agg(jsonb_build_object(
      'table', t.relname, 'name', ic.relname, 'def', pg_get_indexdef(i.indexrelid)) order by t.relname, ic.relname), '[]'::jsonb)
    from pg_index i join tbl t on t.oid = i.indrelid join pg_class ic on ic.oid = i.indexrelid),
  'enums', (select coalesce(jsonb_agg(jsonb_build_object(
      'name', ty.typname,
      'labels', (select jsonb_agg(e.enumlabel order by e.enumsortorder) from pg_enum e where e.enumtypid = ty.oid)) order by ty.typname), '[]'::jsonb)
    from pg_type ty join pg_namespace n on n.oid = ty.typnamespace
    where n.nspname = 'public' and ty.typtype = 'e'
      and not exists (select 1 from pg_depend dep where dep.objid = ty.oid and dep.deptype = 'e')),
  'functions', (select coalesce(jsonb_agg(jsonb_build_object(
      'name', p.proname, 'args', pg_get_function_identity_arguments(p.oid),
      'def', pg_get_functiondef(p.oid)) order by p.proname, pg_get_function_identity_arguments(p.oid)), '[]'::jsonb)
    from pg_proc p join pg_namespace n on n.oid = p.pronamespace
    where n.nspname = 'public' and p.prokind in ('f', 'p')
      and not exists (select 1 from pg_depend dep where dep.objid = p.oid and dep.deptype = 'e')),
  'triggers', (select coalesce(jsonb_agg(jsonb_build_object(
      'schema', n.nspname, 'table', c.relname, 'name', tg.tgname,
      'def', pg_get_triggerdef(tg.oid)) order by n.nspname, c.relname, tg.tgname), '[]'::jsonb)
    from pg_trigger tg join pg_class c on c.oid = tg.tgrelid join pg_namespace n on n.oid = c.relnamespace
    where not tg.tgisinternal
      and (n.nspname = 'public' or (n.nspname = 'auth' and c.relname = 'users'))),
  'policies', (select coalesce(jsonb_agg(jsonb_build_object(
      'table', tablename, 'name', policyname, 'permissive', permissive,
      'roles', (select jsonb_agg(r order by r) from unnest(roles) r),
      'cmd', cmd, 'using', qual, 'with_check', with_check) order by tablename, policyname), '[]'::jsonb)
    from pg_policies where schemaname = 'public'),
  'grants', (select coalesce(jsonb_agg(jsonb_build_object(
      'table', relname, 'grantee', grantee, 'privileges', privs) order by relname, grantee), '[]'::jsonb)
    from (select t.relname, coalesce(r.rolname, 'PUBLIC') as grantee,
                 jsonb_agg(a.privilege_type order by a.privilege_type) as privs
          from tbl t cross join lateral aclexplode(t.relacl) a
          left join pg_roles r on r.oid = a.grantee
          where coalesce(r.rolname, 'PUBLIC') in ('anon', 'authenticated', 'service_role', 'PUBLIC')
          group by t.relname, coalesce(r.rolname, 'PUBLIC')) g),
  'function_grants', (select coalesce(jsonb_agg(jsonb_build_object(
      'name', name, 'args', args, 'grantee', grantee, 'privileges', privs)
      order by name,args,grantee), '[]'::jsonb)
    from (select p.proname as name,pg_get_function_identity_arguments(p.oid) as args,
      coalesce(r.rolname,'PUBLIC') as grantee,jsonb_agg(a.privilege_type order by a.privilege_type) as privs
      from pg_proc p join pg_namespace n on n.oid=p.pronamespace
      cross join lateral aclexplode(coalesce(p.proacl,acldefault('f',p.proowner))) a
      left join pg_roles r on r.oid=a.grantee
      where n.nspname='public' and p.prokind in ('f','p')
        and coalesce(r.rolname,'PUBLIC') in ('PUBLIC','anon','authenticated','service_role')
      group by p.proname,pg_get_function_identity_arguments(p.oid),coalesce(r.rolname,'PUBLIC')) g),
  'sequence_grants', (select coalesce(jsonb_agg(jsonb_build_object(
      'name',name,'grantee',grantee,'privileges',privs) order by name,grantee),'[]'::jsonb)
    from (select c.relname as name,coalesce(r.rolname,'PUBLIC') as grantee,
      jsonb_agg(a.privilege_type order by a.privilege_type) as privs
      from pg_class c join pg_namespace n on n.oid=c.relnamespace
      cross join lateral aclexplode(coalesce(c.relacl,acldefault('S',c.relowner))) a
      left join pg_roles r on r.oid=a.grantee
      where n.nspname='public' and c.relkind='S'
      and coalesce(r.rolname,'PUBLIC') in ('PUBLIC','anon','authenticated','service_role')
      group by c.relname,coalesce(r.rolname,'PUBLIC')) g),
  'default_privileges', (select coalesce(jsonb_agg(jsonb_build_object(
      'owner',owner,'schema',schema,'kind',kind,'grantee',grantee,'privileges',privs)
      order by owner,schema,kind,grantee),'[]'::jsonb)
    from (select owner.rolname as owner,coalesce(n.nspname,'*') as schema,d.defaclobjtype as kind,
      coalesce(r.rolname,'PUBLIC') as grantee,jsonb_agg(a.privilege_type order by a.privilege_type) as privs
      from pg_default_acl d join pg_roles owner on owner.oid=d.defaclrole
      left join pg_namespace n on n.oid=d.defaclnamespace
      cross join lateral aclexplode(d.defaclacl) a left join pg_roles r on r.oid=a.grantee
      where d.defaclnamespace=0 or n.nspname='public'
      group by owner.rolname,n.nspname,d.defaclobjtype,coalesce(r.rolname,'PUBLIC')) g),
  'sequences', (select coalesce(jsonb_agg(c.relname order by c.relname), '[]'::jsonb)
    from pg_class c join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'public' and c.relkind = 'S'),
  'views', (select coalesce(jsonb_agg(jsonb_build_object(
      'name', c.relname, 'kind', c.relkind, 'def', pg_get_viewdef(c.oid)) order by c.relname), '[]'::jsonb)
    from pg_class c join pg_namespace n on n.oid = c.relnamespace
    where n.nspname = 'public' and c.relkind in ('v', 'm')),
  'extensions_used', (select coalesce(jsonb_agg(distinct e.extname order by e.extname), '[]'::jsonb)
    from pg_extension e
    where exists (
      select 1 from tbl t join pg_attribute a on a.attrelid = t.oid and a.attnum > 0 and not a.attisdropped
      join pg_depend dep on dep.objid = a.atttypid and dep.deptype = 'e' and dep.refobjid = e.oid))
) as schema;
