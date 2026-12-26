-- Database-only storage fixture for db-check's disposable Supabase Postgres.
-- The pinned postgres image creates the storage schema and roles, but the
-- Storage API normally creates these tables and foldername(). This fixture
-- proves PostgreSQL grants/RLS; it does not emulate signed links or file IO.
CREATE TABLE IF NOT EXISTS storage.buckets (
  id text PRIMARY KEY, name text NOT NULL, public boolean NOT NULL DEFAULT false,
  file_size_limit bigint, allowed_mime_types text[]
);
CREATE TABLE IF NOT EXISTS storage.objects (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  bucket_id text REFERENCES storage.buckets(id), name text NOT NULL,
  owner uuid, metadata jsonb, UNIQUE(bucket_id,name)
);
ALTER TABLE storage.objects ENABLE ROW LEVEL SECURITY;
GRANT ALL ON storage.buckets,storage.objects TO postgres,service_role,anon,authenticated;
CREATE OR REPLACE FUNCTION storage.foldername(name text)
RETURNS text[] LANGUAGE sql IMMUTABLE SET search_path = pg_catalog AS $$
  SELECT (string_to_array(name,'/'))[1:array_length(string_to_array(name,'/'),1)-1]
$$;
GRANT EXECUTE ON FUNCTION storage.foldername(text) TO postgres,service_role,anon,authenticated;
