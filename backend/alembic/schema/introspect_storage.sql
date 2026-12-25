-- Supabase-only: storage buckets and the row policies on storage.objects.
-- Fails on a Postgres without the `storage` schema; callers skip it there.
select jsonb_build_object(
  'buckets', (select coalesce(jsonb_agg(jsonb_build_object(
      'id', id, 'public', public, 'file_size_limit', file_size_limit,
      'allowed_mime_types', allowed_mime_types) order by id), '[]'::jsonb) from storage.buckets),
  'object_policies', (select coalesce(jsonb_agg(jsonb_build_object(
      'table', tablename, 'name', policyname, 'permissive', permissive,
      'roles', (select jsonb_agg(r order by r) from unnest(roles) r),
      'cmd', cmd, 'using', qual, 'with_check', with_check) order by tablename, policyname), '[]'::jsonb)
    from pg_policies where schemaname = 'storage')
) as storage;
