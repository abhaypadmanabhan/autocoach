-- Database-only Auth fixture for the disposable Supabase Postgres image.
-- Its bundled auth.users is the 2018 shape; the Auth service owns subsequent
-- migrations, including separate email confirmation. No hosted Auth is called.
ALTER TABLE auth.users ADD COLUMN IF NOT EXISTS email_confirmed_at timestamptz;
