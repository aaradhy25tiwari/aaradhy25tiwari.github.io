-- ============================================================
-- InfraQuip — Supabase Security & Linter Remediation Script
-- Resolves:
--   - 0013_rls_disabled_in_public (all public app tables + spatial_ref_sys)
--   - 0023_sensitive_columns_exposed (password_reset_otps, account_reactivation_otps)
--   - 0011_function_search_path_mutable (machines_search_vector_update, update_updated_at_column)
--   - 0014_extension_in_public (postgis moved to extensions schema)
--   - 0028 / 0029_security_definer_function_executable (st_estimatedextent moved with postgis)
-- ============================================================

-- 1. Move PostGIS extension out of `public` into `extensions` schema
CREATE SCHEMA IF NOT EXISTS extensions;
GRANT USAGE ON SCHEMA extensions TO postgres, anon, authenticated, service_role;

DO $$
DECLARE
  ext_schema text;
BEGIN
  SELECT n.nspname INTO ext_schema
  FROM pg_extension e
  JOIN pg_namespace n ON n.oid = e.extnamespace
  WHERE e.extname = 'postgis';

  IF ext_schema = 'public' THEN
    -- Preserve any existing non-null geometry values before relocating PostGIS
    IF EXISTS (
      SELECT 1 FROM information_schema.columns
      WHERE table_schema = 'public' AND table_name = 'machines' AND column_name = 'location'
    ) THEN
      ALTER TABLE public.machines ADD COLUMN IF NOT EXISTS location_ewkt_bak text;
      UPDATE public.machines
      SET location_ewkt_bak = public.ST_AsEWKT(location)
      WHERE location IS NOT NULL;
    END IF;

    DROP EXTENSION postgis CASCADE;
    CREATE EXTENSION postgis SCHEMA extensions;

    ALTER TABLE public.machines
      ADD COLUMN IF NOT EXISTS location extensions.geometry(Point, 4326);

    IF EXISTS (
      SELECT 1 FROM information_schema.columns
      WHERE table_schema = 'public' AND table_name = 'machines' AND column_name = 'location_ewkt_bak'
    ) THEN
      UPDATE public.machines
      SET location = COALESCE(
        CASE WHEN location_ewkt_bak IS NOT NULL THEN extensions.ST_GeomFromEWKT(location_ewkt_bak) END,
        CASE WHEN latitude IS NOT NULL AND longitude IS NOT NULL
             THEN extensions.ST_SetSRID(extensions.ST_MakePoint(longitude, latitude), 4326) END
      )
      WHERE location_ewkt_bak IS NOT NULL
         OR (latitude IS NOT NULL AND longitude IS NOT NULL);

      ALTER TABLE public.machines DROP COLUMN IF EXISTS location_ewkt_bak;
    END IF;

    CREATE INDEX IF NOT EXISTS idx_machines_location
      ON public.machines USING gist (location);
  END IF;
END $$;

-- 2. Lock down mutable function search_path
ALTER FUNCTION public.machines_search_vector_update() SET search_path = public, pg_catalog;
ALTER FUNCTION public.update_updated_at_column() SET search_path = public, pg_catalog;

-- 3. Enable RLS across all application tables in `public`
--    (Backend FastAPI connects as `postgres` with BYPASSRLS;
--     default-deny blocks PostgREST anon/authenticated access unless explicitly permitted.)
DO $$
DECLARE
  tbl text;
  app_tables text[] := ARRAY[
    'account_reactivation_otps',
    'account_requests',
    'alembic_version',
    'audit_logs',
    'broker_profiles',
    'categories',
    'companies',
    'customer_profiles',
    'enquiries',
    'enquiry_messages',
    'equipment_master_catalog',
    'equipment_master_data',
    'machine_analytics',
    'machine_documents',
    'machine_images',
    'machines',
    'notifications',
    'password_reset_otps',
    'platform_analytics',
    'reviews',
    'sub_categories',
    'subscription_plans',
    'subscriptions',
    'users',
    'vendor_profiles',
    'wishlists'
  ];
BEGIN
  FOREACH tbl IN ARRAY app_tables LOOP
    IF to_regclass(format('public.%I', tbl)) IS NOT NULL THEN
      EXECUTE format('ALTER TABLE public.%I ENABLE ROW LEVEL SECURITY;', tbl);
      IF tbl <> 'users' THEN
        EXECUTE format('DROP POLICY IF EXISTS "Service role access" ON public.%I;', tbl);
        EXECUTE format(
          'CREATE POLICY "Service role access" ON public.%I FOR ALL TO service_role USING (true) WITH CHECK (true);',
          tbl
        );
      END IF;
    END IF;
  END LOOP;
END $$;

-- Defense in depth: revoke direct PostgREST table grants on OTP and internal tables
REVOKE ALL ON TABLE
  public.account_reactivation_otps,
  public.password_reset_otps,
  public.audit_logs,
  public.account_requests,
  public.companies,
  public.machine_documents,
  public.alembic_version
FROM anon, authenticated;

-- 4. Minimal RLS policy required by frontend SSR (`lib/auth/roles.ts`)
--    Authenticated users may read only their own user row; no anon access or direct writes.
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON TABLE public.users FROM anon, authenticated;
REVOKE SELECT ON TABLE public.users FROM anon;

DROP POLICY IF EXISTS "Users can view their own row" ON public.users;
CREATE POLICY "Users can view their own row"
  ON public.users
  FOR SELECT
  TO authenticated
  USING ((SELECT auth.uid()) = auth_uid OR (SELECT auth.uid()) = id);
