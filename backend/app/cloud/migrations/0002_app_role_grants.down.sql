-- Rollback of 0002: revoke exactly what 0002 granted. PUBLIC privileges were never changed.
REVOKE SELECT ON neuralcanvas_meta.schema_migrations FROM neuralcanvas_app;
REVOKE USAGE ON SCHEMA neuralcanvas_meta FROM neuralcanvas_app;
SET LOCAL ROLE neuralcanvas_migrator;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA neuralcanvas_private FROM neuralcanvas_app;
REVOKE ALL ON ALL TABLES IN SCHEMA neuralcanvas FROM neuralcanvas_app;
REVOKE USAGE ON SCHEMA neuralcanvas, neuralcanvas_private FROM neuralcanvas_app;
RESET ROLE;
