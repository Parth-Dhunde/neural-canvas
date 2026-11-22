-- One-time role setup, run by the database owner before the first migration.
-- Not a migration (it creates roles). Run it with `python -m app.cloud.bootstrap`, which
-- generates the app role's password and never prints it.
-- The bootstrap tool substitutes the password literal below; nothing else is templated.
DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'neuralcanvas_migrator') THEN
    CREATE ROLE neuralcanvas_migrator NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT
      NOREPLICATION NOBYPASSRLS;
  END IF;
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'neuralcanvas_app') THEN
    CREATE ROLE neuralcanvas_app LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT
      NOREPLICATION NOBYPASSRLS CONNECTION LIMIT 5;
  END IF;
END $$;
ALTER ROLE neuralcanvas_app WITH LOGIN PASSWORD {app_password_literal};
GRANT neuralcanvas_migrator TO CURRENT_USER WITH INHERIT FALSE, SET TRUE;
DO $$ BEGIN
  EXECUTE format('GRANT CONNECT ON DATABASE %I TO neuralcanvas_app', current_database());
END $$;
ALTER ROLE neuralcanvas_app SET statement_timeout = '15s';
ALTER ROLE neuralcanvas_app SET lock_timeout = '5s';
ALTER ROLE neuralcanvas_app SET idle_in_transaction_session_timeout = '30s';
