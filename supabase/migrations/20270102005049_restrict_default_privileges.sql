-- Restrict default privileges for future objects created by the application
-- migration role. Existing objects, current grants, RLS policies, and rows are
-- intentionally unchanged. Supabase's platform-owned supabase_admin defaults
-- are not alterable by postgres and are a documented platform limitation.

BEGIN;

-- New public tables: remove all direct client-role privileges.
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
  REVOKE ALL PRIVILEGES ON TABLES FROM anon, authenticated;

-- New public sequences: remove all direct client-role privileges.
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
  REVOKE ALL PRIVILEGES ON SEQUENCES FROM anon, authenticated;

-- New public functions: remove direct client-role EXECUTE grants.
ALTER DEFAULT PRIVILEGES FOR ROLE postgres IN SCHEMA public
  REVOKE EXECUTE ON FUNCTIONS FROM anon, authenticated;

-- PostgreSQL grants EXECUTE on new functions to PUBLIC by default. That global
-- default must also be removed; existing functions are not affected.
ALTER DEFAULT PRIVILEGES FOR ROLE postgres
  REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

COMMIT;
