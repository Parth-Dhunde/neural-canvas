-- Rollback of 0001 (development and test databases). Refuses when any job data exists.
DO $$ BEGIN
  IF EXISTS (SELECT 1 FROM neuralcanvas.jobs) OR EXISTS (SELECT 1 FROM neuralcanvas.objects)
     OR (SELECT accounted_bytes + unexplained_bytes FROM neuralcanvas.storage_usage) <> 0 THEN
    RAISE EXCEPTION 'refusing to roll back 0001: the cloud schema still holds data';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
              WHERE n.nspname IN ('neuralcanvas', 'neuralcanvas_private')
                AND c.relowner <> 'neuralcanvas_migrator'::regrole)
     OR EXISTS (SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
              WHERE n.nspname IN ('neuralcanvas', 'neuralcanvas_private')
                AND p.proowner <> 'neuralcanvas_migrator'::regrole) THEN
    RAISE EXCEPTION 'refusing to roll back 0001: unexpected objects in the cloud schemas';
  END IF;
END $$;
SET LOCAL ROLE neuralcanvas_migrator;
DROP SCHEMA neuralcanvas_private CASCADE;
DROP SCHEMA neuralcanvas CASCADE;
-- Granting the default back removes the migrator's default-privilege row.
ALTER DEFAULT PRIVILEGES FOR ROLE neuralcanvas_migrator GRANT EXECUTE ON FUNCTIONS TO PUBLIC;
RESET ROLE;
