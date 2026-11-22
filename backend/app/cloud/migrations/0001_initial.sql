-- version: 0001
-- kind: expand
-- NeuralCanvas cloud schema. Run as the database owner by app.cloud.migrate (one transaction).
-- Objects are created as the NOLOGIN role neuralcanvas_migrator, so SECURITY DEFINER functions
-- run with only that role's rights. The roles are created beforehand by bootstrap_roles.sql.

DO $$ BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'neuralcanvas_migrator')
     OR NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'neuralcanvas_app') THEN
    RAISE EXCEPTION 'bootstrap roles missing: run bootstrap_roles.sql first';
  END IF;
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname IN ('neuralcanvas_migrator', 'neuralcanvas_app')
              AND (rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls OR rolreplication)) THEN
    RAISE EXCEPTION 'bootstrap roles have excess attributes';
  END IF;
  EXECUTE format('GRANT CREATE ON DATABASE %I TO neuralcanvas_migrator', current_database());
END $$;

SET LOCAL ROLE neuralcanvas_migrator;
ALTER DEFAULT PRIVILEGES FOR ROLE neuralcanvas_migrator REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;
CREATE SCHEMA neuralcanvas;
CREATE SCHEMA neuralcanvas_private;

-- ---------------------------------------------------------------- limits (owner-controlled)
CREATE TABLE neuralcanvas.limits (
  singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
  storage_budget_bytes bigint NOT NULL CHECK (storage_budget_bytes BETWEEN 0 AND 8589934592),
  max_original_bytes bigint NOT NULL CHECK (max_original_bytes BETWEEN 1 AND 52428800),
  max_output_bytes bigint NOT NULL CHECK (max_output_bytes BETWEEN 1 AND 104857600),
  job_original_cap_bytes bigint NOT NULL CHECK (job_original_cap_bytes BETWEEN 1 AND 524288000),
  job_output_cap_bytes bigint NOT NULL CHECK (job_output_cap_bytes BETWEEN 1 AND 209715200),
  max_files_per_job integer NOT NULL CHECK (max_files_per_job BETWEEN 1 AND 100),
  max_tokens_per_object smallint NOT NULL CHECK (max_tokens_per_object BETWEEN 1 AND 3),
  max_job_rejections smallint NOT NULL CHECK (max_job_rejections BETWEEN 1 AND 20),
  upload_token_ttl interval NOT NULL CHECK (upload_token_ttl BETWEEN '1 minute' AND '30 minutes'),
  pending_object_ttl interval NOT NULL CHECK (pending_object_ttl BETWEEN '10 minutes' AND '7 days'),
  write_deadline_interval interval NOT NULL
    CHECK (write_deadline_interval BETWEEN '3 minutes' AND '30 minutes'),
  finalisation_margin interval NOT NULL
    CHECK (finalisation_margin BETWEEN '15 minutes' AND '2 hours'),
  lease_interval interval NOT NULL CHECK (lease_interval BETWEEN '1 minute' AND '30 minutes'),
  max_job_attempts smallint NOT NULL CHECK (max_job_attempts BETWEEN 1 AND 5),
  bandwidth_limit_bytes bigint NOT NULL,
  bandwidth_max_bytes bigint NOT NULL CHECK (bandwidth_max_bytes BETWEEN 0 AND 4294967296),
  bandwidth_meter_stop_bytes bigint NOT NULL
    CHECK (bandwidth_meter_stop_bytes BETWEEN 0 AND 4500000000),
  bandwidth_overhead numeric(4,2) NOT NULL CHECK (bandwidth_overhead BETWEEN 1.00 AND 1.50),
  api_allowance_bytes bigint NOT NULL CHECK (api_allowance_bytes >= 0),
  max_log_lines_per_job integer NOT NULL CHECK (max_log_lines_per_job BETWEEN 100 AND 20000),
  CONSTRAINT bandwidth_limit_in_range CHECK (bandwidth_limit_bytes BETWEEN 0 AND bandwidth_max_bytes)
);
INSERT INTO neuralcanvas.limits VALUES (
  true, 6442450944, 52428800, 104857600, 524288000, 209715200, 100, 3, 5,
  '10 minutes', '24 hours', '695 seconds', '15 minutes', '5 minutes', 2,
  3758096384, 4294967296, 4500000000, 1.10, 268435456, 5000);

-- ---------------------------------------------------------------- jobs
CREATE SEQUENCE neuralcanvas.job_number_seq AS integer MINVALUE 1 MAXVALUE 999999 NO CYCLE;
CREATE TABLE neuralcanvas.jobs (
  id text PRIMARY KEY CHECK (id ~ '^job_[0-9]{6}$'),
  name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 200),
  engine text NOT NULL CHECK (engine = 'Instant-NGP'),
  status text NOT NULL DEFAULT 'waiting'
    CHECK (status IN ('waiting', 'queued', 'running', 'cancelled', 'failed', 'completed')),
  idempotency_key text UNIQUE CHECK (idempotency_key ~ '^[A-Za-z0-9_-]{16,128}$'),
  attempt smallint NOT NULL DEFAULT 0 CHECK (attempt >= 0),
  max_attempts smallint NOT NULL CHECK (max_attempts BETWEEN 1 AND 5),
  worker_id text CHECK (worker_id ~ '^[a-z0-9_-]{1,64}$'),
  lease_token uuid,
  lease_expires_at timestamptz,
  cancel_requested_at timestamptz,
  delete_requested_at timestamptz,
  uploads_locked_at timestamptz,
  upload_rejections smallint NOT NULL DEFAULT 0 CHECK (upload_rejections >= 0),
  output_pool_bytes bigint NOT NULL DEFAULT 0 CHECK (output_pool_bytes >= 0),
  output_bw_month date,
  output_bw_bytes bigint NOT NULL DEFAULT 0 CHECK (output_bw_bytes >= 0),
  job_view jsonb CHECK (job_view IS NULL OR jsonb_typeof(job_view) = 'object'),
  pipeline_view jsonb CHECK (pipeline_view IS NULL OR jsonb_typeof(pipeline_view) = 'object'),
  exports_view jsonb CHECK (exports_view IS NULL OR jsonb_typeof(exports_view) = 'object'),
  last_error text CHECK (char_length(last_error) <= 2000),
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  queued_at timestamptz,
  started_at timestamptz,
  completed_at timestamptz,
  CONSTRAINT running_has_lease CHECK (status <> 'running'
    OR (worker_id IS NOT NULL AND lease_token IS NOT NULL AND lease_expires_at IS NOT NULL)),
  CONSTRAINT lease_only_when_running CHECK (status = 'running'
    OR (lease_token IS NULL AND output_pool_bytes = 0 AND output_bw_bytes = 0))
);
ALTER SEQUENCE neuralcanvas.job_number_seq OWNED BY neuralcanvas.jobs.id;
CREATE INDEX jobs_created ON neuralcanvas.jobs (created_at DESC);
CREATE INDEX jobs_queue ON neuralcanvas.jobs (queued_at) WHERE status = 'queued';
CREATE INDEX jobs_leases ON neuralcanvas.jobs (lease_expires_at) WHERE status = 'running';

-- ---------------------------------------------------------------- objects and write attempts
CREATE SEQUENCE neuralcanvas.object_number_seq AS bigint MINVALUE 1 NO CYCLE;
CREATE TABLE neuralcanvas.objects (
  id bigint PRIMARY KEY,
  job_id text NOT NULL REFERENCES neuralcanvas.jobs (id) ON DELETE RESTRICT,
  kind text NOT NULL CHECK (kind IN ('original', 'output')),
  role text NOT NULL CHECK (role ~ '^[a-z0-9:_.-]{1,64}$'),
  job_attempt smallint NOT NULL DEFAULT 0,
  display_name text NOT NULL CHECK (display_name ~ '^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$'),
  content_type text NOT NULL CHECK (content_type IN ('image/jpeg', 'image/png',
    'model/gltf-binary', 'model/obj', 'application/octet-stream', 'application/json', 'text/plain')),
  declared_size bigint NOT NULL CHECK (declared_size >= 1),
  declared_sha256 text NOT NULL CHECK (declared_sha256 ~ '^[0-9a-f]{64}$'),
  state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'committed', 'deleting', 'released')),
  charged_bytes bigint NOT NULL DEFAULT 0 CHECK (charged_bytes >= 0),
  tokens_issued smallint NOT NULL DEFAULT 0 CHECK (tokens_issued >= 0),
  canonical_attempt uuid,
  canonical_key text,
  canonical_version text,
  expires_at timestamptz NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  committed_at timestamptz,
  released_at timestamptz,
  release_reason text CHECK (release_reason IN ('expired', 'rejected', 'deleted', 'superseded_run')),
  CONSTRAINT canonical_matches_state CHECK (state = 'released'
    OR (state IN ('committed', 'deleting')) = (canonical_attempt IS NOT NULL)),
  CONSTRAINT canonical_fields_together CHECK ((canonical_attempt IS NULL) = (canonical_key IS NULL)
    AND (canonical_attempt IS NULL) = (canonical_version IS NULL)),
  CONSTRAINT released_shape CHECK ((state = 'released') = (released_at IS NOT NULL AND release_reason IS NOT NULL)),
  CONSTRAINT released_uncharged CHECK (state <> 'released' OR charged_bytes = 0)
);
CREATE UNIQUE INDEX objects_original_name ON neuralcanvas.objects (job_id, display_name)
  WHERE kind = 'original' AND state <> 'released';
CREATE UNIQUE INDEX objects_output_role ON neuralcanvas.objects (job_id, job_attempt, role)
  WHERE kind = 'output' AND state <> 'released';
CREATE INDEX objects_by_job ON neuralcanvas.objects (job_id, kind, state);
CREATE INDEX objects_pending ON neuralcanvas.objects (expires_at) WHERE state = 'pending';

CREATE TABLE neuralcanvas.attempts (
  id uuid PRIMARY KEY,
  object_id bigint NOT NULL REFERENCES neuralcanvas.objects (id) ON DELETE RESTRICT,
  object_key text NOT NULL UNIQUE,
  state text NOT NULL DEFAULT 'reserved' CHECK (state IN ('reserved', 'writing', 'committed',
    'failed_unsent', 'failed_definite', 'superseded', 'deleting', 'released')),
  sent boolean NOT NULL DEFAULT false,
  version_id text CHECK (char_length(version_id) BETWEEN 1 AND 256),
  write_deadline timestamptz,
  safe_after timestamptz,
  deleting_since timestamptz,
  recovery_lease_until timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  released_at timestamptz,
  CONSTRAINT sent_has_deadlines CHECK (sent = (write_deadline IS NOT NULL) AND sent = (safe_after IS NOT NULL)),
  CONSTRAINT safe_after_follows CHECK (safe_after IS NULL OR safe_after > write_deadline),
  CONSTRAINT committed_has_version CHECK (state <> 'committed' OR version_id IS NOT NULL),
  CONSTRAINT unsent_states CHECK (sent OR state IN ('reserved', 'failed_unsent', 'deleting', 'released')),
  CONSTRAINT deleting_has_time CHECK (state NOT IN ('deleting', 'released') OR deleting_since IS NOT NULL),
  CONSTRAINT released_has_time CHECK ((state = 'released') = (released_at IS NOT NULL))
);
CREATE UNIQUE INDEX attempts_one_active ON neuralcanvas.attempts (object_id)
  WHERE state IN ('reserved', 'writing');
CREATE INDEX attempts_by_object ON neuralcanvas.attempts (object_id);
CREATE INDEX attempts_open ON neuralcanvas.attempts (created_at)
  WHERE state NOT IN ('committed', 'released');

CREATE TABLE neuralcanvas.transfer_tokens (
  token_sha256 bytea PRIMARY KEY CHECK (octet_length(token_sha256) = 32),
  object_id bigint NOT NULL REFERENCES neuralcanvas.objects (id) ON DELETE RESTRICT,
  audience text NOT NULL CHECK (audience IN ('owner', 'worker')),
  lease_token uuid,
  attempt_id uuid,
  bw_month date NOT NULL,
  bw_bytes bigint NOT NULL CHECK (bw_bytes >= 0),
  bw_state text NOT NULL DEFAULT 'held' CHECK (bw_state IN ('held', 'refunded', 'charged')),
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  consumed_at timestamptz,
  CONSTRAINT worker_binding CHECK ((audience = 'worker') = (lease_token IS NOT NULL))
);
CREATE INDEX tokens_by_object ON neuralcanvas.transfer_tokens (object_id);
CREATE INDEX tokens_held ON neuralcanvas.transfer_tokens (expires_at) WHERE bw_state = 'held';

-- ---------------------------------------------------------------- storage ledger and scans
CREATE TABLE neuralcanvas.storage_usage (
  singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
  accounted_bytes bigint NOT NULL DEFAULT 0 CHECK (accounted_bytes >= 0),
  unexplained_bytes bigint NOT NULL DEFAULT 0 CHECK (unexplained_bytes >= 0),
  observed_bytes bigint NOT NULL DEFAULT 0 CHECK (observed_bytes >= 0),
  last_committed_scan bigint,
  scanned_at timestamptz,
  changes_since_scan boolean NOT NULL DEFAULT false
);
INSERT INTO neuralcanvas.storage_usage DEFAULT VALUES;

CREATE TABLE neuralcanvas.storage_scans (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  state text NOT NULL DEFAULT 'running' CHECK (state IN ('running', 'committed', 'superseded', 'abandoned')),
  started_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  version_count integer,
  observed_bytes bigint,
  unexplained_bytes bigint,
  CONSTRAINT finished_shape CHECK ((state = 'running') = (finished_at IS NULL))
);
CREATE UNIQUE INDEX one_running_scan ON neuralcanvas.storage_scans ((true)) WHERE state = 'running';

CREATE TABLE neuralcanvas.storage_scan_orphans (
  scan_id bigint NOT NULL REFERENCES neuralcanvas.storage_scans (id) ON DELETE RESTRICT,
  object_key text NOT NULL,
  version_id text NOT NULL,
  size_bytes bigint NOT NULL CHECK (size_bytes >= 0),
  attributable boolean NOT NULL,
  deleted_at timestamptz,
  PRIMARY KEY (scan_id, object_key, version_id)
);

CREATE TABLE neuralcanvas.incidents (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  at timestamptz NOT NULL DEFAULT now(),
  kind text NOT NULL CHECK (kind ~ '^[a-z_]{1,40}$'),
  detail jsonb NOT NULL DEFAULT '{}'
);

-- ---------------------------------------------------------------- bandwidth budget
CREATE TABLE neuralcanvas.bandwidth_months (
  month date PRIMARY KEY CHECK (month = date_trunc('month', month)::date),
  held_bytes bigint NOT NULL DEFAULT 0 CHECK (held_bytes >= 0),
  charged_bytes bigint NOT NULL DEFAULT 0 CHECK (charged_bytes >= 0),
  api_bytes bigint NOT NULL DEFAULT 0 CHECK (api_bytes >= 0),
  neon_estimate_bytes bigint NOT NULL DEFAULT 0 CHECK (neon_estimate_bytes >= 0),
  meter_bytes bigint CHECK (meter_bytes >= 0),
  meter_read_at timestamptz,
  overhead numeric(4,2) NOT NULL CHECK (overhead BETWEEN 1.00 AND 1.50),
  limit_bytes bigint NOT NULL CHECK (limit_bytes >= 0)
);
CREATE TABLE neuralcanvas.budget_events (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  at timestamptz NOT NULL DEFAULT now(),
  kind text NOT NULL CHECK (kind IN ('meter_reading', 'limit_changed', 'overhead_raised')),
  detail jsonb NOT NULL DEFAULT '{}'
);
CREATE TABLE neuralcanvas.egress_issued (
  day date PRIMARY KEY,
  bytes bigint NOT NULL DEFAULT 0,
  urls integer NOT NULL DEFAULT 0
);

-- ---------------------------------------------------------------- logs, instances, maintenance
CREATE TABLE neuralcanvas.job_logs (
  job_id text NOT NULL REFERENCES neuralcanvas.jobs (id) ON DELETE RESTRICT,
  seq integer NOT NULL CHECK (seq >= 1),
  time timestamptz NOT NULL,
  level text NOT NULL CHECK (level IN ('debug', 'info', 'ok', 'warn', 'error')),
  stage_id smallint CHECK (stage_id BETWEEN 1 AND 7),
  message text NOT NULL CHECK (char_length(message) <= 2000),
  PRIMARY KEY (job_id, seq)
);
CREATE TABLE neuralcanvas.app_instances (
  instance_id text PRIMARY KEY CHECK (instance_id ~ '^[A-Za-z0-9_-]{1,64}$'),
  code_version text NOT NULL CHECK (code_version ~ '^[0-9]+\.[0-9]+\.[0-9]+$'),
  started_at timestamptz NOT NULL DEFAULT now(),
  last_seen timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE neuralcanvas.maintenance_lease (
  singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
  holder uuid,
  lease_until timestamptz
);
INSERT INTO neuralcanvas.maintenance_lease DEFAULT VALUES;
CREATE TABLE neuralcanvas.worker_status (
  worker_id text PRIMARY KEY CHECK (worker_id ~ '^[a-z0-9_-]{1,64}$'),
  worker_version text NOT NULL,
  system_view jsonb,
  last_seen timestamptz NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- transition guards
CREATE FUNCTION neuralcanvas_private.attempts_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.state <> 'released' THEN
      RAISE EXCEPTION USING ERRCODE = 'NC090', MESSAGE = 'only released attempts can be deleted';
    END IF;
    RETURN OLD;
  END IF;
  IF NEW.id <> OLD.id OR NEW.object_id <> OLD.object_id OR NEW.object_key <> OLD.object_key
     OR (OLD.version_id IS NOT NULL AND NEW.version_id IS DISTINCT FROM OLD.version_id)
     OR (OLD.sent AND NOT NEW.sent) OR OLD.state = 'released' THEN
    RAISE EXCEPTION USING ERRCODE = 'NC090', MESSAGE = 'immutable attempt field or released attempt';
  END IF;
  IF NEW.state <> OLD.state AND (OLD.state, NEW.state) NOT IN (
       ('reserved', 'writing'), ('reserved', 'failed_unsent'),
       ('writing', 'committed'), ('writing', 'failed_definite'), ('writing', 'superseded'),
       ('writing', 'deleting'), ('committed', 'deleting'),
       ('failed_unsent', 'deleting'), ('failed_definite', 'deleting'), ('superseded', 'deleting'),
       ('deleting', 'released')) THEN
    RAISE EXCEPTION USING ERRCODE = 'NC091',
      MESSAGE = format('illegal attempt transition %s -> %s', OLD.state, NEW.state);
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER attempts_guard BEFORE UPDATE OR DELETE ON neuralcanvas.attempts
  FOR EACH ROW EXECUTE FUNCTION neuralcanvas_private.attempts_guard();

CREATE FUNCTION neuralcanvas_private.objects_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF OLD.state <> 'released' THEN
      RAISE EXCEPTION USING ERRCODE = 'NC090', MESSAGE = 'only released objects can be deleted';
    END IF;
    RETURN OLD;
  END IF;
  IF NEW.id <> OLD.id OR NEW.job_id <> OLD.job_id OR NEW.kind <> OLD.kind OR NEW.role <> OLD.role
     OR NEW.job_attempt <> OLD.job_attempt OR NEW.display_name <> OLD.display_name
     OR NEW.declared_size <> OLD.declared_size OR NEW.declared_sha256 <> OLD.declared_sha256
     OR NEW.content_type <> OLD.content_type
     OR (OLD.canonical_attempt IS NOT NULL AND NEW.canonical_attempt IS DISTINCT FROM OLD.canonical_attempt)
     OR (OLD.state = 'released' AND NEW.state = 'released' AND NEW IS DISTINCT FROM OLD) THEN
    RAISE EXCEPTION USING ERRCODE = 'NC090', MESSAGE = 'immutable object field or released object';
  END IF;
  IF NEW.state <> OLD.state AND (OLD.state, NEW.state) NOT IN (
       ('pending', 'committed'), ('pending', 'released'), ('committed', 'deleting'),
       ('deleting', 'released')) THEN
    RAISE EXCEPTION USING ERRCODE = 'NC091',
      MESSAGE = format('illegal object transition %s -> %s', OLD.state, NEW.state);
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER objects_guard BEFORE UPDATE OR DELETE ON neuralcanvas.objects
  FOR EACH ROW EXECUTE FUNCTION neuralcanvas_private.objects_guard();

CREATE FUNCTION neuralcanvas_private.set_updated_at() RETURNS trigger
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS
$$ BEGIN NEW.updated_at := now(); RETURN NEW; END $$;
CREATE TRIGGER jobs_updated_at BEFORE UPDATE ON neuralcanvas.jobs
  FOR EACH ROW EXECUTE FUNCTION neuralcanvas_private.set_updated_at();

-- ---------------------------------------------------------------- internal helpers
-- Lock order everywhere: jobs → objects → attempts → transfer_tokens → storage_usage →
-- bandwidth_months → (scans, orphans, incidents, logs).

CREATE FUNCTION neuralcanvas_private._limits() RETURNS neuralcanvas.limits
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS
$$ SELECT * FROM neuralcanvas.limits $$;

CREATE FUNCTION neuralcanvas_private._month() RETURNS date
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS
$$ SELECT date_trunc('month', now() AT TIME ZONE 'UTC')::date $$;

-- Change the logical quota L. Increases are refused when they would exceed the budget.
CREATE FUNCTION neuralcanvas_private._storage_add(p_delta bigint, p_enforce boolean) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE l neuralcanvas.limits := neuralcanvas_private._limits();
BEGIN
  IF p_delta = 0 THEN RETURN; END IF;
  IF p_delta > 0 AND p_enforce THEN
    UPDATE neuralcanvas.storage_usage
       SET accounted_bytes = accounted_bytes + p_delta, changes_since_scan = true
     WHERE accounted_bytes + unexplained_bytes + p_delta <= l.storage_budget_bytes;
    IF NOT FOUND THEN
      RAISE EXCEPTION USING ERRCODE = 'NC004', MESSAGE = 'storage_budget';
    END IF;
  ELSE
    UPDATE neuralcanvas.storage_usage
       SET accounted_bytes = accounted_bytes + p_delta, changes_since_scan = true;
  END IF;
END $$;

-- charge(o) = D × max(n, 1) while pending, else D × n, where n = attempts not yet released.
-- Caller holds the object's row lock.
CREATE FUNCTION neuralcanvas_private._recharge(p_object bigint) RETURNS bigint
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE o neuralcanvas.objects; n bigint; v_charge bigint;
BEGIN
  SELECT * INTO STRICT o FROM neuralcanvas.objects WHERE id = p_object;
  SELECT count(*) INTO n FROM neuralcanvas.attempts WHERE object_id = p_object AND state <> 'released';
  v_charge := CASE WHEN o.state = 'pending' THEN o.declared_size * GREATEST(n, 1)
                   WHEN o.state = 'released' THEN 0
                   ELSE o.declared_size * n END;
  IF v_charge <> o.charged_bytes THEN
    PERFORM neuralcanvas_private._storage_add(v_charge - o.charged_bytes, v_charge > o.charged_bytes);
    UPDATE neuralcanvas.objects SET charged_bytes = v_charge WHERE id = p_object;
  END IF;
  RETURN v_charge;
END $$;

CREATE FUNCTION neuralcanvas_private._bw_row(p_month date) RETURNS neuralcanvas.bandwidth_months
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE l neuralcanvas.limits := neuralcanvas_private._limits(); r neuralcanvas.bandwidth_months;
BEGIN
  INSERT INTO neuralcanvas.bandwidth_months (month, overhead, limit_bytes)
  VALUES (p_month, l.bandwidth_overhead, l.bandwidth_limit_bytes) ON CONFLICT DO NOTHING;
  SELECT * INTO STRICT r FROM neuralcanvas.bandwidth_months WHERE month = p_month FOR UPDATE;
  RETURN r;
END $$;

-- effective_used = max(app estimate, meter × (1 + 2 % per day since the reading))
CREATE FUNCTION neuralcanvas_private._bw_effective(r neuralcanvas.bandwidth_months) RETURNS bigint
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
  SELECT GREATEST(
    r.held_bytes + r.charged_bytes + ceil(r.api_bytes * 1.10)::bigint + r.neon_estimate_bytes,
    COALESCE(ceil(r.meter_bytes * (1 + 0.02 * GREATEST(0,
      extract(epoch FROM now() - r.meter_read_at) / 86400)))::bigint, 0))
$$;

CREATE FUNCTION neuralcanvas_private._bw_reserve(p_month date, p_bytes bigint) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE l neuralcanvas.limits := neuralcanvas_private._limits(); r neuralcanvas.bandwidth_months;
BEGIN
  IF p_bytes <= 0 THEN RETURN; END IF;
  r := neuralcanvas_private._bw_row(p_month);
  IF COALESCE(r.meter_bytes, 0) >= l.bandwidth_meter_stop_bytes THEN
    RAISE EXCEPTION USING ERRCODE = 'NC012', MESSAGE = 'bandwidth_meter_stop';
  END IF;
  IF neuralcanvas_private._bw_effective(r) + p_bytes > r.limit_bytes THEN
    RAISE EXCEPTION USING ERRCODE = 'NC011', MESSAGE = 'bandwidth_budget';
  END IF;
  UPDATE neuralcanvas.bandwidth_months SET held_bytes = held_bytes + p_bytes WHERE month = p_month;
END $$;

CREATE FUNCTION neuralcanvas_private._bw_release(p_month date, p_bytes bigint, p_charge boolean)
RETURNS void LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
BEGIN
  IF p_bytes <= 0 THEN RETURN; END IF;
  PERFORM neuralcanvas_private._bw_row(p_month);
  UPDATE neuralcanvas.bandwidth_months
     SET held_bytes = held_bytes - p_bytes,
         charged_bytes = charged_bytes + CASE WHEN p_charge THEN p_bytes ELSE 0 END
   WHERE month = p_month;
END $$;

CREATE FUNCTION neuralcanvas_private._bw_bytes(p_size bigint) RETURNS bigint
LANGUAGE sql STABLE SET search_path = pg_catalog, pg_temp AS $$
  SELECT ceil(p_size * COALESCE((SELECT overhead FROM neuralcanvas.bandwidth_months
                                  WHERE month = neuralcanvas_private._month()),
                                 (SELECT bandwidth_overhead FROM neuralcanvas.limits)))::bigint
$$;

-- Return a token's held bandwidth: to its job's output pool while that run still holds the
-- lease, otherwise to the month. Caller holds the job and token locks.
CREATE FUNCTION neuralcanvas_private._token_refund(p_hash bytea) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE t neuralcanvas.transfer_tokens; v_job text;
BEGIN
  SELECT * INTO t FROM neuralcanvas.transfer_tokens WHERE token_sha256 = p_hash FOR UPDATE;
  IF NOT FOUND OR t.bw_state <> 'held' THEN RETURN; END IF;
  UPDATE neuralcanvas.transfer_tokens SET bw_state = 'refunded' WHERE token_sha256 = p_hash;
  IF t.audience = 'worker' THEN
    SELECT o.job_id INTO v_job FROM neuralcanvas.objects o WHERE o.id = t.object_id;
    UPDATE neuralcanvas.jobs SET output_bw_bytes = output_bw_bytes + t.bw_bytes
     WHERE id = v_job AND status = 'running' AND lease_token = t.lease_token
       AND output_bw_month = t.bw_month;
    IF FOUND THEN RETURN; END IF;
  END IF;
  PERFORM neuralcanvas_private._bw_release(t.bw_month, t.bw_bytes, false);
END $$;

-- Revoke every unconsumed token of an object (refunding its bandwidth).
CREATE FUNCTION neuralcanvas_private._revoke_tokens(p_object bigint) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE t record;
BEGIN
  FOR t IN SELECT token_sha256 FROM neuralcanvas.transfer_tokens
            WHERE object_id = p_object AND consumed_at IS NULL ORDER BY token_sha256 FOR UPDATE LOOP
    UPDATE neuralcanvas.transfer_tokens SET consumed_at = now() WHERE token_sha256 = t.token_sha256;
    PERFORM neuralcanvas_private._token_refund(t.token_sha256);
  END LOOP;
END $$;

-- Release an object that has no unreleased attempts (pending → released, or deleting → released).
CREATE FUNCTION neuralcanvas_private._release_object_if_idle(p_object bigint, p_reason text)
RETURNS boolean LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE o neuralcanvas.objects;
BEGIN
  SELECT * INTO STRICT o FROM neuralcanvas.objects WHERE id = p_object FOR UPDATE;
  IF o.state NOT IN ('pending', 'deleting') THEN RETURN false; END IF;
  IF EXISTS (SELECT 1 FROM neuralcanvas.attempts WHERE object_id = p_object AND state <> 'released') THEN
    RETURN false;
  END IF;
  PERFORM neuralcanvas_private._revoke_tokens(p_object);
  PERFORM neuralcanvas_private._storage_add(-o.charged_bytes, false);
  UPDATE neuralcanvas.objects SET state = 'released', released_at = now(), release_reason = p_reason,
         charged_bytes = 0
   WHERE id = p_object;
  RETURN true;
END $$;

-- Start deleting a committed object: the object and its canonical attempt move to 'deleting'.
CREATE FUNCTION neuralcanvas_private._delete_object(p_object bigint, p_reason text) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE o neuralcanvas.objects;
BEGIN
  SELECT * INTO STRICT o FROM neuralcanvas.objects WHERE id = p_object FOR UPDATE;
  IF o.state = 'pending' THEN
    PERFORM neuralcanvas_private._revoke_tokens(p_object);
    PERFORM neuralcanvas_private._release_object_if_idle(p_object, p_reason);
  ELSIF o.state = 'committed' THEN
    UPDATE neuralcanvas.objects SET state = 'deleting' WHERE id = p_object;
    UPDATE neuralcanvas.attempts SET state = 'deleting', deleting_since = now()
     WHERE id = o.canonical_attempt AND state = 'committed';
  END IF;
END $$;

CREATE FUNCTION neuralcanvas_private._require_lease(p_job text, p_lease uuid) RETURNS neuralcanvas.jobs
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE j neuralcanvas.jobs;
BEGIN
  SELECT * INTO j FROM neuralcanvas.jobs WHERE id = p_job FOR UPDATE;
  IF NOT FOUND OR j.status <> 'running' OR j.lease_token IS DISTINCT FROM p_lease
     OR j.lease_expires_at <= now() THEN
    RAISE EXCEPTION USING ERRCODE = 'NC030', MESSAGE = 'lease_lost';
  END IF;
  RETURN j;
END $$;

-- Release a running job's output reservations (storage pool and bandwidth).
CREATE FUNCTION neuralcanvas_private._end_run(p_job text) RETURNS void
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE j neuralcanvas.jobs; o record;
BEGIN
  SELECT * INTO STRICT j FROM neuralcanvas.jobs WHERE id = p_job FOR UPDATE;
  FOR o IN SELECT id FROM neuralcanvas.objects
            WHERE job_id = p_job AND kind = 'output' AND state = 'pending' ORDER BY id LOOP
    PERFORM neuralcanvas_private._revoke_tokens(o.id);
    PERFORM neuralcanvas_private._release_object_if_idle(o.id, 'expired');
  END LOOP;
  PERFORM neuralcanvas_private._storage_add(-j.output_pool_bytes, false);
  IF j.output_bw_month IS NOT NULL THEN
    PERFORM neuralcanvas_private._bw_release(j.output_bw_month, j.output_bw_bytes, false);
  END IF;
  -- The caller changes the status and clears the lease in its own UPDATE.
  UPDATE neuralcanvas.jobs SET output_pool_bytes = 0, output_bw_bytes = 0, output_bw_month = NULL
   WHERE id = p_job;
END $$;

-- ---------------------------------------------------------------- owner: jobs
CREATE FUNCTION neuralcanvas_private.create_job(p_name text, p_engine text, p_idempotency_key text)
RETURNS neuralcanvas.jobs LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE r neuralcanvas.jobs; v_id text; l neuralcanvas.limits := neuralcanvas_private._limits();
BEGIN
  IF p_idempotency_key IS NOT NULL THEN
    SELECT * INTO r FROM neuralcanvas.jobs WHERE idempotency_key = p_idempotency_key;
    IF FOUND THEN RETURN r; END IF;
  END IF;
  v_id := 'job_' || lpad(nextval('neuralcanvas.job_number_seq')::text, 6, '0');
  INSERT INTO neuralcanvas.jobs (id, name, engine, idempotency_key, max_attempts)
  VALUES (v_id, COALESCE(NULLIF(btrim(p_name), ''), v_id), p_engine, p_idempotency_key, l.max_job_attempts)
  RETURNING * INTO r;
  RETURN r;
END $$;

CREATE FUNCTION neuralcanvas_private.submit_job(p_job text) RETURNS neuralcanvas.jobs
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE j neuralcanvas.jobs; v_committed integer; v_pending integer;
BEGIN
  SELECT * INTO j FROM neuralcanvas.jobs WHERE id = p_job FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = 'NC020', MESSAGE = 'job_not_found'; END IF;
  IF j.delete_requested_at IS NOT NULL THEN
    RAISE EXCEPTION USING ERRCODE = 'NC061', MESSAGE = 'job_deleting'; END IF;
  IF j.status IN ('queued', 'running') THEN RETURN j; END IF;
  IF j.status <> 'waiting' THEN
    RAISE EXCEPTION USING ERRCODE = 'NC032', MESSAGE = 'job_not_waiting'; END IF;
  SELECT count(*) FILTER (WHERE state = 'committed'), count(*) FILTER (WHERE state = 'pending')
    INTO v_committed, v_pending
    FROM neuralcanvas.objects WHERE job_id = p_job AND kind = 'original';
  IF v_committed = 0 THEN
    RAISE EXCEPTION USING ERRCODE = 'NC033', MESSAGE = 'no_images'; END IF;
  IF v_pending > 0 THEN
    RAISE EXCEPTION USING ERRCODE = 'NC034', MESSAGE = 'uploads_incomplete'; END IF;
  UPDATE neuralcanvas.jobs SET status = 'queued', queued_at = now(), uploads_locked_at = now(),
         last_error = NULL
   WHERE id = p_job RETURNING * INTO j;
  RETURN j;
END $$;

CREATE FUNCTION neuralcanvas_private.cancel_job(p_job text) RETURNS neuralcanvas.jobs
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE j neuralcanvas.jobs;
BEGIN
  SELECT * INTO j FROM neuralcanvas.jobs WHERE id = p_job FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = 'NC020', MESSAGE = 'job_not_found'; END IF;
  IF j.status IN ('waiting', 'queued') THEN
    UPDATE neuralcanvas.jobs SET status = 'cancelled', completed_at = now(), cancel_requested_at = now()
     WHERE id = p_job RETURNING * INTO j;
  ELSIF j.status = 'running' THEN
    UPDATE neuralcanvas.jobs SET cancel_requested_at = COALESCE(cancel_requested_at, now())
     WHERE id = p_job RETURNING * INTO j;
  END IF;
  RETURN j;
END $$;

-- Delete a job: refused while running (cancel first). Committed objects start deleting; the
-- reconciler finishes once every attempt is released, then purge_deleted_jobs removes rows.
CREATE FUNCTION neuralcanvas_private.request_delete(p_job text) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE j neuralcanvas.jobs; o record;
BEGIN
  SELECT * INTO j FROM neuralcanvas.jobs WHERE id = p_job FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = 'NC020', MESSAGE = 'job_not_found'; END IF;
  IF j.delete_requested_at IS NOT NULL THEN RETURN 'deleting'; END IF;
  IF j.status = 'running' THEN
    RAISE EXCEPTION USING ERRCODE = 'NC060', MESSAGE = 'job_running'; END IF;
  UPDATE neuralcanvas.jobs
     SET delete_requested_at = now(),
         status = CASE WHEN status IN ('waiting', 'queued') THEN 'cancelled' ELSE status END,
         completed_at = COALESCE(completed_at, now())
   WHERE id = p_job;
  FOR o IN SELECT id FROM neuralcanvas.objects WHERE job_id = p_job AND state IN ('pending', 'committed')
            ORDER BY id FOR UPDATE LOOP
    PERFORM neuralcanvas_private._delete_object(o.id, 'deleted');
  END LOOP;
  RETURN 'deleting';
END $$;

-- ---------------------------------------------------------------- uploads (owner and worker)
-- Shared by both audiences; caller has validated and locked the job.
CREATE FUNCTION neuralcanvas_private._issue_token(p_object bigint, p_audience text, p_lease uuid,
  p_token_hash bytea, p_bw_bytes bigint, p_bw_month date)
RETURNS timestamptz LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE l neuralcanvas.limits := neuralcanvas_private._limits(); v_exp timestamptz;
BEGIN
  IF p_token_hash IS NULL OR octet_length(p_token_hash) <> 32 THEN
    RAISE EXCEPTION USING ERRCODE = 'NC000', MESSAGE = 'invalid_request'; END IF;
  v_exp := now() + l.upload_token_ttl;
  INSERT INTO neuralcanvas.transfer_tokens (token_sha256, object_id, audience, lease_token,
         bw_month, bw_bytes, expires_at)
  VALUES (p_token_hash, p_object, p_audience, p_lease, p_bw_month, p_bw_bytes, v_exp);
  UPDATE neuralcanvas.objects SET tokens_issued = tokens_issued + 1 WHERE id = p_object;
  RETURN v_exp;
END $$;

-- Reuse a pending object for a retry, or return NULL when none exists.
CREATE FUNCTION neuralcanvas_private._retry_object(p_existing neuralcanvas.objects, p_size bigint,
  p_sha256 text) RETURNS bigint
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE l neuralcanvas.limits := neuralcanvas_private._limits();
BEGIN
  IF p_existing.id IS NULL THEN RETURN NULL; END IF;
  IF p_existing.state = 'committed' THEN
    RAISE EXCEPTION USING ERRCODE = 'NC021', MESSAGE = 'already_uploaded'; END IF;
  IF p_existing.declared_size <> p_size OR p_existing.declared_sha256 <> p_sha256 THEN
    RAISE EXCEPTION USING ERRCODE = 'NC022', MESSAGE = 'different_file_same_name'; END IF;
  IF EXISTS (SELECT 1 FROM neuralcanvas.attempts WHERE object_id = p_existing.id
              AND state IN ('reserved', 'writing')) THEN
    RAISE EXCEPTION USING ERRCODE = 'NC023', MESSAGE = 'upload_in_progress'; END IF;
  IF p_existing.tokens_issued >= l.max_tokens_per_object THEN
    RAISE EXCEPTION USING ERRCODE = 'NC024', MESSAGE = 'too_many_attempts'; END IF;
  PERFORM neuralcanvas_private._revoke_tokens(p_existing.id);
  UPDATE neuralcanvas.objects SET expires_at = now() + l.pending_object_ttl WHERE id = p_existing.id;
  RETURN p_existing.id;
END $$;

CREATE FUNCTION neuralcanvas_private.request_upload(p_job text, p_name text, p_content_type text,
  p_size bigint, p_sha256 text, p_token_hash bytea)
RETURNS TABLE (object_id bigint, expires_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE l neuralcanvas.limits := neuralcanvas_private._limits(); j neuralcanvas.jobs;
        existing neuralcanvas.objects; v_obj bigint; v_count integer; v_bytes bigint;
        v_bw bigint; v_month date := neuralcanvas_private._month();
BEGIN
  IF p_content_type NOT IN ('image/jpeg', 'image/png') OR p_size IS NULL OR p_size < 1
     OR p_size > l.max_original_bytes THEN
    RAISE EXCEPTION USING ERRCODE = 'NC000', MESSAGE = 'invalid_request'; END IF;
  SELECT * INTO j FROM neuralcanvas.jobs WHERE id = p_job FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = 'NC020', MESSAGE = 'job_not_found'; END IF;
  IF j.delete_requested_at IS NOT NULL THEN
    RAISE EXCEPTION USING ERRCODE = 'NC061', MESSAGE = 'job_deleting'; END IF;
  IF j.status <> 'waiting' OR j.uploads_locked_at IS NOT NULL THEN
    RAISE EXCEPTION USING ERRCODE = 'NC032', MESSAGE = 'job_not_waiting'; END IF;
  IF j.upload_rejections >= l.max_job_rejections THEN
    RAISE EXCEPTION USING ERRCODE = 'NC025', MESSAGE = 'too_many_rejections'; END IF;
  SELECT * INTO existing FROM neuralcanvas.objects o
   WHERE o.job_id = p_job AND o.kind = 'original' AND o.display_name = p_name AND o.state <> 'released'
   FOR UPDATE;
  v_obj := neuralcanvas_private._retry_object(existing, p_size, p_sha256);
  IF v_obj IS NULL THEN
    SELECT count(*), COALESCE(sum(declared_size), 0) INTO v_count, v_bytes
      FROM neuralcanvas.objects o WHERE o.job_id = p_job AND o.kind = 'original' AND o.state <> 'released';
    IF v_count >= l.max_files_per_job THEN
      RAISE EXCEPTION USING ERRCODE = 'NC001', MESSAGE = 'too_many_files'; END IF;
    IF v_bytes + p_size > l.job_original_cap_bytes THEN
      RAISE EXCEPTION USING ERRCODE = 'NC002', MESSAGE = 'job_bytes'; END IF;
    v_obj := nextval('neuralcanvas.object_number_seq');
    INSERT INTO neuralcanvas.objects (id, job_id, kind, role, display_name, content_type,
           declared_size, declared_sha256, expires_at)
    VALUES (v_obj, p_job, 'original', 'original', p_name, p_content_type, p_size, p_sha256,
            now() + l.pending_object_ttl);
    PERFORM neuralcanvas_private._recharge(v_obj);
  END IF;
  v_bw := neuralcanvas_private._bw_bytes(p_size);
  PERFORM neuralcanvas_private._bw_reserve(v_month, v_bw);
  object_id := v_obj;
  expires_at := neuralcanvas_private._issue_token(v_obj, 'owner', NULL, p_token_hash, v_bw, v_month);
  RETURN NEXT;
END $$;

CREATE FUNCTION neuralcanvas_private.request_output_upload(p_job text, p_lease uuid, p_role text,
  p_name text, p_content_type text, p_size bigint, p_sha256 text, p_token_hash bytea)
RETURNS TABLE (object_id bigint, expires_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE l neuralcanvas.limits := neuralcanvas_private._limits(); j neuralcanvas.jobs;
        existing neuralcanvas.objects; v_obj bigint; v_bw bigint; v_from_job bigint;
        v_from_pool bigint;
BEGIN
  IF p_size IS NULL OR p_size < 1 OR p_size > l.max_output_bytes THEN
    RAISE EXCEPTION USING ERRCODE = 'NC000', MESSAGE = 'invalid_request'; END IF;
  j := neuralcanvas_private._require_lease(p_job, p_lease);
  IF j.delete_requested_at IS NOT NULL THEN
    RAISE EXCEPTION USING ERRCODE = 'NC061', MESSAGE = 'job_deleting'; END IF;
  SELECT * INTO existing FROM neuralcanvas.objects o
   WHERE o.job_id = p_job AND o.kind = 'output' AND o.job_attempt = j.attempt AND o.role = p_role
     AND o.state <> 'released' FOR UPDATE;
  v_obj := neuralcanvas_private._retry_object(existing, p_size, p_sha256);
  IF v_obj IS NULL THEN
    v_obj := nextval('neuralcanvas.object_number_seq');
    -- The first charge moves from the run's output pool (no change to L); any shortfall is
    -- reserved against the global budget.
    v_from_pool := LEAST(j.output_pool_bytes, p_size);
    UPDATE neuralcanvas.jobs SET output_pool_bytes = output_pool_bytes - v_from_pool WHERE id = p_job;
    INSERT INTO neuralcanvas.objects (id, job_id, kind, role, job_attempt, display_name, content_type,
           declared_size, declared_sha256, expires_at, charged_bytes)
    VALUES (v_obj, p_job, 'output', p_role, j.attempt, p_name, p_content_type, p_size, p_sha256,
            now() + l.pending_object_ttl, v_from_pool);
    PERFORM neuralcanvas_private._recharge(v_obj);
  END IF;
  v_bw := neuralcanvas_private._bw_bytes(p_size);
  SELECT output_bw_bytes INTO v_from_job FROM neuralcanvas.jobs WHERE id = p_job;
  v_from_job := LEAST(v_from_job, v_bw);
  UPDATE neuralcanvas.jobs SET output_bw_bytes = output_bw_bytes - v_from_job WHERE id = p_job;
  PERFORM neuralcanvas_private._bw_reserve(j.output_bw_month, v_bw - v_from_job);
  object_id := v_obj;
  expires_at := neuralcanvas_private._issue_token(v_obj, 'worker', p_lease, p_token_hash, v_bw,
                                                  j.output_bw_month);
  RETURN NEXT;
END $$;

-- Consume a single-use transfer token before any body is read.
CREATE FUNCTION neuralcanvas_private.consume_token(p_hash bytea, p_audience text, p_lease uuid)
RETURNS TABLE (object_id bigint, job_id text, kind text, display_name text, content_type text,
               declared_size bigint, declared_sha256 text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE t neuralcanvas.transfer_tokens; o neuralcanvas.objects; j neuralcanvas.jobs;
BEGIN
  SELECT * INTO t FROM neuralcanvas.transfer_tokens WHERE token_sha256 = p_hash;
  IF NOT FOUND OR t.audience <> p_audience OR t.lease_token IS DISTINCT FROM p_lease THEN
    RAISE EXCEPTION USING ERRCODE = 'NC040', MESSAGE = 'token_invalid'; END IF;
  SELECT * INTO o FROM neuralcanvas.objects WHERE id = t.object_id;
  SELECT * INTO STRICT j FROM neuralcanvas.jobs WHERE id = o.job_id FOR UPDATE;
  SELECT * INTO STRICT o FROM neuralcanvas.objects WHERE id = t.object_id FOR UPDATE;
  SELECT * INTO STRICT t FROM neuralcanvas.transfer_tokens WHERE token_sha256 = p_hash FOR UPDATE;
  IF t.consumed_at IS NOT NULL OR t.expires_at <= now() THEN
    RAISE EXCEPTION USING ERRCODE = 'NC040', MESSAGE = 'token_invalid'; END IF;
  IF o.state <> 'pending' OR j.delete_requested_at IS NOT NULL
     OR EXISTS (SELECT 1 FROM neuralcanvas.attempts a WHERE a.object_id = o.id
                 AND a.state IN ('reserved', 'writing'))
     OR (o.kind = 'original' AND (j.status <> 'waiting' OR j.uploads_locked_at IS NOT NULL))
     OR (p_audience = 'worker' AND (j.status <> 'running' OR j.lease_token IS DISTINCT FROM p_lease
                                   OR j.lease_expires_at <= now())) THEN
    RAISE EXCEPTION USING ERRCODE = 'NC041', MESSAGE = 'object_not_receivable'; END IF;
  UPDATE neuralcanvas.transfer_tokens SET consumed_at = now() WHERE token_sha256 = p_hash;
  RETURN QUERY SELECT o.id, o.job_id, o.kind, o.display_name, o.content_type, o.declared_size,
                      o.declared_sha256;
END $$;

-- The body never arrived completely (timeout, disconnect, disk full): refund the bandwidth.
-- The object stays pending so a new token can be requested.
CREATE FUNCTION neuralcanvas_private.receive_failed(p_hash bytea) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE t neuralcanvas.transfer_tokens; v_job text;
BEGIN
  SELECT * INTO t FROM neuralcanvas.transfer_tokens WHERE token_sha256 = p_hash;
  IF NOT FOUND OR t.attempt_id IS NOT NULL THEN RETURN; END IF;
  SELECT o.job_id INTO v_job FROM neuralcanvas.objects o WHERE o.id = t.object_id;
  PERFORM 1 FROM neuralcanvas.jobs WHERE id = v_job FOR UPDATE;
  PERFORM neuralcanvas_private._token_refund(p_hash);
END $$;

-- The body was complete but failed validation (size, SHA-256, file type). Nothing reached B2.
CREATE FUNCTION neuralcanvas_private.reject_upload(p_hash bytea, p_detail text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE t neuralcanvas.transfer_tokens; o neuralcanvas.objects; l neuralcanvas.limits := neuralcanvas_private._limits();
BEGIN
  SELECT * INTO t FROM neuralcanvas.transfer_tokens WHERE token_sha256 = p_hash;
  IF NOT FOUND OR t.attempt_id IS NOT NULL THEN RETURN; END IF;
  SELECT * INTO o FROM neuralcanvas.objects WHERE id = t.object_id;
  PERFORM 1 FROM neuralcanvas.jobs WHERE id = o.job_id FOR UPDATE;
  PERFORM 1 FROM neuralcanvas.objects WHERE id = o.id FOR UPDATE;
  PERFORM neuralcanvas_private._token_refund(p_hash);
  PERFORM neuralcanvas_private._release_object_if_idle(o.id, 'rejected');
  IF o.kind = 'original' THEN
    UPDATE neuralcanvas.jobs
       SET upload_rejections = upload_rejections + 1,
           last_error = left('Upload rejected: ' || COALESCE(p_detail, 'invalid file'), 2000)
     WHERE id = o.job_id;
  END IF;
  INSERT INTO neuralcanvas.incidents (kind, detail)
  VALUES ('upload_rejected', jsonb_build_object('object_id', o.id, 'detail', left(p_detail, 200)));
END $$;

-- ---------------------------------------------------------------- write attempts
-- reserved: the reservation moves from the pending object to this attempt (charge unchanged
-- when no other attempt is unreleased). Nothing has been sent to B2.
CREATE FUNCTION neuralcanvas_private.begin_attempt(p_hash bytea)
RETURNS TABLE (attempt_id uuid, object_key text, object_id bigint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE t neuralcanvas.transfer_tokens; o neuralcanvas.objects; j neuralcanvas.jobs; v_id uuid;
        v_key text;
BEGIN
  SELECT * INTO t FROM neuralcanvas.transfer_tokens WHERE token_sha256 = p_hash;
  IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = 'NC040', MESSAGE = 'token_invalid'; END IF;
  SELECT * INTO o FROM neuralcanvas.objects WHERE id = t.object_id;
  SELECT * INTO STRICT j FROM neuralcanvas.jobs WHERE id = o.job_id FOR UPDATE;
  SELECT * INTO STRICT o FROM neuralcanvas.objects WHERE id = t.object_id FOR UPDATE;
  SELECT * INTO STRICT t FROM neuralcanvas.transfer_tokens WHERE token_sha256 = p_hash FOR UPDATE;
  IF t.consumed_at IS NULL OR t.attempt_id IS NOT NULL OR t.bw_state <> 'held' THEN
    RAISE EXCEPTION USING ERRCODE = 'NC040', MESSAGE = 'token_invalid'; END IF;
  IF o.state <> 'pending' OR j.delete_requested_at IS NOT NULL
     OR (t.audience = 'worker' AND (j.status <> 'running' OR j.lease_token IS DISTINCT FROM t.lease_token
                                   OR j.lease_expires_at <= now())) THEN
    RAISE EXCEPTION USING ERRCODE = 'NC041', MESSAGE = 'object_not_receivable'; END IF;
  v_id := gen_random_uuid();
  v_key := 'jobs/' || o.job_id || '/' || o.id::text || '/attempts/' || v_id::text || '/' || o.display_name;
  INSERT INTO neuralcanvas.attempts (id, object_id, object_key) VALUES (v_id, o.id, v_key);
  UPDATE neuralcanvas.transfer_tokens SET attempt_id = v_id WHERE token_sha256 = p_hash;
  PERFORM neuralcanvas_private._recharge(o.id);
  attempt_id := v_id; object_key := v_key; object_id := o.id;
  RETURN NEXT;
END $$;

-- writing: committed before the first byte is sent. Bandwidth is now charged (never refunded).
CREATE FUNCTION neuralcanvas_private.mark_sending(p_attempt uuid) RETURNS neuralcanvas.attempts
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE a neuralcanvas.attempts; t neuralcanvas.transfer_tokens; l neuralcanvas.limits := neuralcanvas_private._limits();
BEGIN
  SELECT * INTO a FROM neuralcanvas.attempts WHERE id = p_attempt FOR UPDATE;
  IF NOT FOUND OR a.state <> 'reserved' THEN
    RAISE EXCEPTION USING ERRCODE = 'NC050', MESSAGE = 'attempt_not_reserved'; END IF;
  SELECT * INTO STRICT t FROM neuralcanvas.transfer_tokens WHERE attempt_id = p_attempt FOR UPDATE;
  UPDATE neuralcanvas.attempts
     SET state = 'writing', sent = true, write_deadline = now() + l.write_deadline_interval,
         safe_after = now() + l.write_deadline_interval + l.finalisation_margin
   WHERE id = p_attempt RETURNING * INTO a;
  IF t.bw_state = 'held' THEN
    UPDATE neuralcanvas.transfer_tokens SET bw_state = 'charged' WHERE token_sha256 = t.token_sha256;
    PERFORM neuralcanvas_private._bw_release(t.bw_month, t.bw_bytes, true);
  END IF;
  RETURN a;
END $$;

-- The handler stopped before sending anything (proven: mark_sending never committed).
CREATE FUNCTION neuralcanvas_private.mark_unsent(p_attempt uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE a neuralcanvas.attempts; t neuralcanvas.transfer_tokens;
BEGIN
  SELECT * INTO a FROM neuralcanvas.attempts WHERE id = p_attempt FOR UPDATE;
  IF NOT FOUND OR a.state <> 'reserved' THEN RETURN; END IF;
  UPDATE neuralcanvas.attempts SET state = 'failed_unsent' WHERE id = p_attempt;
  SELECT * INTO t FROM neuralcanvas.transfer_tokens WHERE attempt_id = p_attempt;
  IF FOUND THEN PERFORM neuralcanvas_private._token_refund(t.token_sha256); END IF;
END $$;

-- writing → committed (object pending) or superseded (object already has a canonical attempt).
-- Idempotent for the same version. p_by is 'handler' or 'reconciler'.
CREATE FUNCTION neuralcanvas_private.commit_attempt(p_attempt uuid, p_version text, p_size bigint)
RETURNS text LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE a neuralcanvas.attempts; o neuralcanvas.objects; v_job text;
BEGIN
  SELECT o2.job_id INTO v_job FROM neuralcanvas.attempts a2 JOIN neuralcanvas.objects o2
      ON o2.id = a2.object_id WHERE a2.id = p_attempt;
  IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = 'NC050', MESSAGE = 'attempt_not_found'; END IF;
  PERFORM 1 FROM neuralcanvas.jobs WHERE id = v_job FOR UPDATE;
  SELECT * INTO STRICT a FROM neuralcanvas.attempts WHERE id = p_attempt;
  SELECT * INTO STRICT o FROM neuralcanvas.objects WHERE id = a.object_id FOR UPDATE;
  SELECT * INTO STRICT a FROM neuralcanvas.attempts WHERE id = p_attempt FOR UPDATE;
  IF a.state = 'committed' AND a.version_id = p_version THEN RETURN 'committed'; END IF;
  IF a.state = 'superseded' AND a.version_id = p_version THEN RETURN 'superseded'; END IF;
  IF a.state <> 'writing' OR p_version IS NULL THEN
    RAISE EXCEPTION USING ERRCODE = 'NC052', MESSAGE = 'commit_refused'; END IF;
  IF p_size IS DISTINCT FROM o.declared_size THEN
    RAISE EXCEPTION USING ERRCODE = 'NC053', MESSAGE = 'size_mismatch'; END IF;
  IF o.state = 'pending' THEN
    UPDATE neuralcanvas.attempts SET state = 'committed', version_id = p_version WHERE id = p_attempt;
    UPDATE neuralcanvas.objects
       SET state = 'committed', canonical_attempt = a.id, canonical_key = a.object_key,
           canonical_version = p_version, committed_at = now()
     WHERE id = o.id;
    PERFORM neuralcanvas_private._recharge(o.id);
    UPDATE neuralcanvas.storage_usage SET changes_since_scan = true;
    RETURN 'committed';
  END IF;
  UPDATE neuralcanvas.attempts SET state = 'superseded', version_id = p_version WHERE id = p_attempt;
  RETURN 'superseded';
END $$;

-- B2 answered with a definite client error (4xx): the reconciler still confirms by listing.
CREATE FUNCTION neuralcanvas_private.fail_definite(p_attempt uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
BEGIN
  UPDATE neuralcanvas.attempts SET state = 'failed_definite' WHERE id = p_attempt AND state = 'writing';
END $$;

-- ---------------------------------------------------------------- reconciler
CREATE FUNCTION neuralcanvas_private.claim_maintenance(p_holder uuid, p_seconds integer)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
BEGIN
  UPDATE neuralcanvas.maintenance_lease
     SET holder = p_holder, lease_until = now() + make_interval(secs => LEAST(GREATEST(p_seconds, 10), 900))
   WHERE holder IS NULL OR holder = p_holder OR lease_until < now();
  RETURN FOUND;
END $$;

-- Attempts the reconciler must look at, oldest first.
CREATE FUNCTION neuralcanvas_private.due_attempts(p_limit integer)
RETURNS TABLE (attempt_id uuid, state text, object_key text, object_id bigint, declared_size bigint,
               sent boolean, write_deadline timestamptz, safe_after timestamptz,
               deleting_since timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
  SELECT a.id, a.state, a.object_key, a.object_id, o.declared_size, a.sent, a.write_deadline,
         a.safe_after, a.deleting_since
    FROM neuralcanvas.attempts a JOIN neuralcanvas.objects o ON o.id = a.object_id
   WHERE (a.state = 'reserved' AND a.created_at < now() - interval '5 minutes')
      OR (a.state = 'writing' AND a.write_deadline < now())
      OR a.state IN ('failed_unsent', 'failed_definite', 'superseded', 'deleting')
   ORDER BY a.created_at
   LIMIT LEAST(GREATEST(p_limit, 1), 500)
$$;

-- An attempt stuck in 'reserved' (handler died before mark_sending): nothing was sent.
CREATE FUNCTION neuralcanvas_private.reconcile_unsent(p_attempt uuid) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE a neuralcanvas.attempts;
BEGIN
  SELECT * INTO a FROM neuralcanvas.attempts WHERE id = p_attempt FOR UPDATE;
  IF NOT FOUND OR a.state <> 'reserved' OR a.created_at >= now() - interval '5 minutes' THEN
    RETURN false; END IF;
  PERFORM neuralcanvas_private.mark_unsent(p_attempt);
  RETURN true;
END $$;

-- Move an attempt to 'deleting'. A 'writing' attempt qualifies only after safe_after, and only
-- when a listing started after safe_after found no version (p_found = false).
CREATE FUNCTION neuralcanvas_private.attempt_to_deleting(p_attempt uuid,
  p_listing_started_at timestamptz, p_found boolean) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE a neuralcanvas.attempts;
BEGIN
  SELECT * INTO a FROM neuralcanvas.attempts WHERE id = p_attempt FOR UPDATE;
  IF NOT FOUND THEN RETURN false; END IF;
  IF a.state IN ('failed_unsent', 'failed_definite', 'superseded') THEN
    UPDATE neuralcanvas.attempts SET state = 'deleting', deleting_since = now() WHERE id = p_attempt;
    RETURN true;
  END IF;
  IF a.state = 'writing' AND NOT p_found AND now() >= a.safe_after
     AND p_listing_started_at >= a.safe_after AND p_listing_started_at <= now() THEN
    UPDATE neuralcanvas.attempts SET state = 'deleting', deleting_since = now() WHERE id = p_attempt;
    RETURN true;
  END IF;
  RETURN false;
END $$;

-- deleting → released, only with a confirming listing (started after the deletes and, for an
-- attempt that may have sent bytes, after safe_after) that showed no version at the key.
CREATE FUNCTION neuralcanvas_private.release_attempt(p_attempt uuid, p_listing_started_at timestamptz)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE a neuralcanvas.attempts; o neuralcanvas.objects;
BEGIN
  SELECT * INTO a FROM neuralcanvas.attempts WHERE id = p_attempt;
  IF NOT FOUND THEN RETURN false; END IF;
  SELECT * INTO STRICT o FROM neuralcanvas.objects WHERE id = a.object_id;
  PERFORM 1 FROM neuralcanvas.jobs WHERE id = o.job_id FOR UPDATE;
  SELECT * INTO STRICT o FROM neuralcanvas.objects WHERE id = a.object_id FOR UPDATE;
  SELECT * INTO STRICT a FROM neuralcanvas.attempts WHERE id = p_attempt FOR UPDATE;
  IF a.state <> 'deleting' OR p_listing_started_at IS NULL OR p_listing_started_at > now()
     OR p_listing_started_at < a.deleting_since THEN RETURN false; END IF;
  -- An attempt with a known version finished its single PutObject (no SDK retries), so no
  -- further version can appear; any other attempt that may have sent bytes waits for safe_after.
  IF a.sent AND a.version_id IS NULL
     AND (now() < a.safe_after OR p_listing_started_at < a.safe_after) THEN RETURN false; END IF;
  UPDATE neuralcanvas.attempts SET state = 'released', released_at = now() WHERE id = p_attempt;
  PERFORM neuralcanvas_private._recharge(o.id);
  IF o.state = 'deleting' THEN
    PERFORM neuralcanvas_private._release_object_if_idle(o.id, 'deleted');
  END IF;
  UPDATE neuralcanvas.storage_usage SET changes_since_scan = true;
  RETURN true;
END $$;

-- Expire unused tokens (refund their bandwidth) and pending objects with no attempts left.
CREATE FUNCTION neuralcanvas_private.expire_stale() RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE t record; o record; n integer := 0; v_job text;
BEGIN
  FOR t IN SELECT token_sha256, object_id FROM neuralcanvas.transfer_tokens
            WHERE bw_state = 'held' AND consumed_at IS NULL AND expires_at < now()
            ORDER BY expires_at LIMIT 500 LOOP
    SELECT job_id INTO v_job FROM neuralcanvas.objects WHERE id = t.object_id;
    PERFORM 1 FROM neuralcanvas.jobs WHERE id = v_job FOR UPDATE;
    PERFORM 1 FROM neuralcanvas.objects WHERE id = t.object_id FOR UPDATE;
    UPDATE neuralcanvas.transfer_tokens SET consumed_at = now() WHERE token_sha256 = t.token_sha256;
    PERFORM neuralcanvas_private._token_refund(t.token_sha256);
    n := n + 1;
  END LOOP;
  -- A token consumed but never followed by an attempt (receive died with the process).
  FOR t IN SELECT token_sha256, object_id FROM neuralcanvas.transfer_tokens
            WHERE bw_state = 'held' AND consumed_at IS NOT NULL AND attempt_id IS NULL
              AND consumed_at < now() - interval '20 minutes'
            ORDER BY consumed_at LIMIT 500 LOOP
    SELECT job_id INTO v_job FROM neuralcanvas.objects WHERE id = t.object_id;
    PERFORM 1 FROM neuralcanvas.jobs WHERE id = v_job FOR UPDATE;
    PERFORM 1 FROM neuralcanvas.objects WHERE id = t.object_id FOR UPDATE;
    PERFORM neuralcanvas_private._token_refund(t.token_sha256);
    n := n + 1;
  END LOOP;
  FOR o IN SELECT id, job_id FROM neuralcanvas.objects WHERE state = 'pending' AND expires_at < now()
            ORDER BY expires_at LIMIT 500 LOOP
    PERFORM 1 FROM neuralcanvas.jobs WHERE id = o.job_id FOR UPDATE;
    IF neuralcanvas_private._release_object_if_idle(o.id, 'expired') THEN n := n + 1; END IF;
  END LOOP;
  RETURN n;
END $$;

-- Running jobs whose lease expired: release the run's reservations, discard that run's outputs,
-- then requeue (attempts left) or fail.
CREATE FUNCTION neuralcanvas_private.requeue_expired_leases() RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE j neuralcanvas.jobs; o record; n integer := 0;
BEGIN
  FOR j IN SELECT * FROM neuralcanvas.jobs WHERE status = 'running' AND lease_expires_at < now()
            ORDER BY lease_expires_at FOR UPDATE SKIP LOCKED LOOP
    PERFORM neuralcanvas_private._end_run(j.id);
    FOR o IN SELECT id FROM neuralcanvas.objects
              WHERE job_id = j.id AND kind = 'output' AND job_attempt = j.attempt
                AND state IN ('pending', 'committed') ORDER BY id LOOP
      PERFORM neuralcanvas_private._delete_object(o.id, 'superseded_run');
    END LOOP;
    UPDATE neuralcanvas.jobs
       SET status = CASE WHEN cancel_requested_at IS NOT NULL OR delete_requested_at IS NOT NULL THEN 'cancelled'
                         WHEN attempt < max_attempts THEN 'queued' ELSE 'failed' END,
           queued_at = CASE WHEN attempt < max_attempts THEN now() ELSE queued_at END,
           completed_at = CASE WHEN attempt < max_attempts AND cancel_requested_at IS NULL
                                    AND delete_requested_at IS NULL THEN NULL ELSE now() END,
           worker_id = NULL, lease_token = NULL, lease_expires_at = NULL,
           last_error = 'The worker stopped responding (lease expired).'
     WHERE id = j.id;
    n := n + 1;
  END LOOP;
  RETURN n;
END $$;

-- Remove rows of deleted jobs once every object has been released.
CREATE FUNCTION neuralcanvas_private.purge_deleted_jobs() RETURNS SETOF text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE j record;
BEGIN
  FOR j IN SELECT id FROM neuralcanvas.jobs jj WHERE delete_requested_at IS NOT NULL
              AND status <> 'running'
              AND NOT EXISTS (SELECT 1 FROM neuralcanvas.objects o WHERE o.job_id = jj.id AND o.state <> 'released')
            ORDER BY id FOR UPDATE SKIP LOCKED LOOP
    DELETE FROM neuralcanvas.transfer_tokens
     WHERE object_id IN (SELECT id FROM neuralcanvas.objects WHERE job_id = j.id);
    DELETE FROM neuralcanvas.attempts
     WHERE object_id IN (SELECT id FROM neuralcanvas.objects WHERE job_id = j.id);
    DELETE FROM neuralcanvas.objects WHERE job_id = j.id;
    DELETE FROM neuralcanvas.job_logs WHERE job_id = j.id;
    DELETE FROM neuralcanvas.jobs WHERE id = j.id;
    RETURN NEXT j.id;
  END LOOP;
END $$;

-- ---------------------------------------------------------------- storage scans
CREATE FUNCTION neuralcanvas_private.begin_scan() RETURNS bigint
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE v_id bigint;
BEGIN
  UPDATE neuralcanvas.storage_scans SET state = 'abandoned', finished_at = now()
   WHERE state = 'running' AND started_at < now() - interval '2 hours';
  INSERT INTO neuralcanvas.storage_scans DEFAULT VALUES RETURNING id INTO v_id;
  RETURN v_id;
END $$;

-- p_versions: [{"key", "version_id", "size", "last_modified"}] for the whole bucket, plus
-- multipart parts as {"key": "multipart:<key>", ...}. Returns the orphans to delete.
CREATE FUNCTION neuralcanvas_private.commit_scan(p_scan bigint, p_versions jsonb)
RETURNS TABLE (object_key text, version_id text, size_bytes bigint, attributable boolean)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE u neuralcanvas.storage_usage; s neuralcanvas.storage_scans; v_count integer;
        v_observed bigint; v_unexplained bigint; v_lateness interval;
BEGIN
  IF p_versions IS NULL OR jsonb_typeof(p_versions) <> 'array' THEN
    RAISE EXCEPTION USING ERRCODE = 'NC000', MESSAGE = 'invalid_request'; END IF;
  SELECT * INTO STRICT u FROM neuralcanvas.storage_usage FOR UPDATE;
  SELECT * INTO s FROM neuralcanvas.storage_scans WHERE id = p_scan FOR UPDATE;
  IF NOT FOUND OR s.state <> 'running' THEN
    RAISE EXCEPTION USING ERRCODE = 'NC070', MESSAGE = 'scan_not_running'; END IF;
  IF p_scan <= COALESCE(u.last_committed_scan, 0) THEN
    UPDATE neuralcanvas.storage_scans SET state = 'superseded', finished_at = now() WHERE id = p_scan;
    RETURN;
  END IF;
  -- A version is explained only by a non-released attempt at the same key, with the declared
  -- size, and only one version per attempt (the pinned one when the attempt has committed).
  WITH v AS (
    SELECT x->>'key' AS key, x->>'version_id' AS vid, (x->>'size')::bigint AS size,
           (x->>'last_modified')::timestamptz AS lm
      FROM jsonb_array_elements(p_versions) x),
  ranked AS (
    SELECT v.*, a.id AS aid, a.state AS astate, a.version_id AS pinned, a.safe_after AS asafe,
           o.declared_size,
           row_number() OVER (PARTITION BY a.id
             ORDER BY (v.vid = a.version_id) DESC NULLS LAST, v.lm ASC) AS rn
      FROM v LEFT JOIN neuralcanvas.attempts a ON a.object_key = v.key
             LEFT JOIN neuralcanvas.objects o ON o.id = a.object_id),
  classified AS (
    SELECT key, vid, size, lm, asafe,
           (aid IS NOT NULL AND astate <> 'released' AND size = declared_size AND rn = 1
            AND (pinned IS NULL OR pinned = vid)) AS explained,
           aid IS NOT NULL AS attributable,
           (aid IS NOT NULL AND astate = 'released') AS released_attempt
      FROM ranked),
  -- Orphans to delete: versions of released attempts at once (a write that finished after its
  -- reservation was released); other unexplained versions under jobs/ after an hour.
  orphans AS (
    INSERT INTO neuralcanvas.storage_scan_orphans (scan_id, object_key, version_id, size_bytes, attributable)
    SELECT p_scan, c.key, c.vid, c.size, c.attributable FROM classified c
     WHERE NOT c.explained AND c.key LIKE 'jobs/%'
       AND (c.released_attempt OR c.lm < now() - interval '1 hour')
    RETURNING 1),
  late AS (
    INSERT INTO neuralcanvas.incidents (kind, detail)
    SELECT 'late_write', jsonb_build_object('key', c.key, 'version_id', c.vid, 'size', c.size,
           'lateness_seconds', extract(epoch FROM c.lm - c.asafe))
      FROM classified c WHERE c.released_attempt
    RETURNING (detail->>'lateness_seconds')::numeric AS lateness)
  SELECT (SELECT count(*) FROM classified), (SELECT COALESCE(sum(size), 0) FROM classified),
         (SELECT COALESCE(sum(size) FILTER (WHERE NOT explained), 0) FROM classified),
         (SELECT make_interval(secs => max(lateness)) FROM late WHERE lateness > 0)
    INTO v_count, v_observed, v_unexplained, v_lateness;
  -- Widen the finalisation margin after a late write (never beyond 2 hours).
  IF v_lateness IS NOT NULL THEN
    UPDATE neuralcanvas.limits
       SET finalisation_margin = LEAST(interval '2 hours', GREATEST(finalisation_margin, 2 * v_lateness));
  END IF;
  UPDATE neuralcanvas.storage_usage
     SET unexplained_bytes = v_unexplained, observed_bytes = v_observed, last_committed_scan = p_scan,
         scanned_at = now(), changes_since_scan = false;
  UPDATE neuralcanvas.storage_scans
     SET state = 'committed', finished_at = now(), version_count = v_count,
         observed_bytes = v_observed, unexplained_bytes = v_unexplained
   WHERE id = p_scan;
  RETURN QUERY SELECT o.object_key, o.version_id, o.size_bytes, o.attributable
                 FROM neuralcanvas.storage_scan_orphans o WHERE o.scan_id = p_scan;
END $$;

-- After deleting an orphan version and confirming it is gone.
CREATE FUNCTION neuralcanvas_private.apply_orphan_deletion(p_scan bigint, p_key text, p_version text)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE u neuralcanvas.storage_usage; v_size bigint;
BEGIN
  SELECT * INTO STRICT u FROM neuralcanvas.storage_usage FOR UPDATE;
  UPDATE neuralcanvas.storage_scan_orphans SET deleted_at = now()
   WHERE scan_id = p_scan AND object_key = p_key AND version_id = p_version AND deleted_at IS NULL
  RETURNING size_bytes INTO v_size;
  IF FOUND AND u.last_committed_scan = p_scan THEN
    UPDATE neuralcanvas.storage_usage SET unexplained_bytes = GREATEST(0, unexplained_bytes - v_size);
  END IF;
END $$;

-- ---------------------------------------------------------------- worker
CREATE FUNCTION neuralcanvas_private.worker_seen(p_worker text, p_version text, p_system_view jsonb)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
BEGIN
  INSERT INTO neuralcanvas.worker_status (worker_id, worker_version, system_view, last_seen)
  VALUES (p_worker, left(p_version, 32), p_system_view, now())
  ON CONFLICT (worker_id) DO UPDATE
     SET worker_version = EXCLUDED.worker_version, last_seen = now(),
         system_view = COALESCE(EXCLUDED.system_view, neuralcanvas.worker_status.system_view);
END $$;

-- Claim the oldest queued job. Reserves the run's output storage pool and output bandwidth;
-- returns no row when nothing is queued. Budget refusals raise NC004 / NC011 / NC012.
CREATE FUNCTION neuralcanvas_private.claim_job(p_worker text, p_lease uuid)
RETURNS TABLE (job_id text, name text, attempt smallint, lease_expires_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE l neuralcanvas.limits := neuralcanvas_private._limits(); j neuralcanvas.jobs;
        v_month date := neuralcanvas_private._month(); v_bw bigint;
BEGIN
  SELECT * INTO j FROM neuralcanvas.jobs
   WHERE status = 'queued' AND delete_requested_at IS NULL AND cancel_requested_at IS NULL
   ORDER BY queued_at FOR UPDATE SKIP LOCKED LIMIT 1;
  IF NOT FOUND THEN RETURN; END IF;
  PERFORM neuralcanvas_private._storage_add(l.job_output_cap_bytes, true);
  v_bw := neuralcanvas_private._bw_bytes(l.job_output_cap_bytes);
  PERFORM neuralcanvas_private._bw_reserve(v_month, v_bw);
  UPDATE neuralcanvas.jobs
     SET status = 'running', worker_id = p_worker, lease_token = p_lease,
         lease_expires_at = now() + l.lease_interval, attempt = attempt + 1,
         started_at = COALESCE(started_at, now()), output_pool_bytes = l.job_output_cap_bytes,
         output_bw_month = v_month, output_bw_bytes = v_bw, last_error = NULL
   WHERE id = j.id RETURNING * INTO j;
  job_id := j.id; name := j.name; attempt := j.attempt; lease_expires_at := j.lease_expires_at;
  RETURN NEXT;
END $$;

CREATE FUNCTION neuralcanvas_private.heartbeat(p_job text, p_lease uuid, p_job_view jsonb,
  p_pipeline_view jsonb) RETURNS TABLE (cancel_requested boolean, lease_expires_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE j neuralcanvas.jobs; l neuralcanvas.limits := neuralcanvas_private._limits();
BEGIN
  j := neuralcanvas_private._require_lease(p_job, p_lease);
  UPDATE neuralcanvas.jobs
     SET lease_expires_at = now() + l.lease_interval,
         job_view = COALESCE(p_job_view, job_view),
         pipeline_view = COALESCE(p_pipeline_view, pipeline_view)
   WHERE id = p_job RETURNING * INTO j;
  cancel_requested := j.cancel_requested_at IS NOT NULL OR j.delete_requested_at IS NOT NULL;
  lease_expires_at := j.lease_expires_at;
  RETURN NEXT;
END $$;

CREATE FUNCTION neuralcanvas_private.append_logs(p_job text, p_lease uuid, p_entries jsonb)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE v_max integer; v_n integer; l neuralcanvas.limits := neuralcanvas_private._limits();
BEGIN
  PERFORM neuralcanvas_private._require_lease(p_job, p_lease);
  IF p_entries IS NULL OR jsonb_typeof(p_entries) <> 'array' OR jsonb_array_length(p_entries) > 1000 THEN
    RAISE EXCEPTION USING ERRCODE = 'NC000', MESSAGE = 'invalid_request'; END IF;
  SELECT COALESCE(max(seq), 0) INTO v_max FROM neuralcanvas.job_logs WHERE job_id = p_job;
  INSERT INTO neuralcanvas.job_logs (job_id, seq, time, level, stage_id, message)
  SELECT p_job, v_max + e.ord::integer,
         COALESCE((e.x->>'time')::timestamptz, now()),
         CASE WHEN e.x->>'level' IN ('debug', 'info', 'ok', 'warn', 'error') THEN e.x->>'level' ELSE 'info' END,
         CASE WHEN (e.x->>'stage_id') ~ '^[1-7]$' THEN (e.x->>'stage_id')::smallint END,
         left(COALESCE(e.x->>'message', ''), 2000)
    FROM jsonb_array_elements(p_entries) WITH ORDINALITY AS e(x, ord);
  GET DIAGNOSTICS v_n = ROW_COUNT;
  DELETE FROM neuralcanvas.job_logs WHERE job_id = p_job AND seq <= v_max + v_n - l.max_log_lines_per_job;
  RETURN v_n;
END $$;

-- Committed originals of a job, for the lease holder (presigned GETs pin these versions).
CREATE FUNCTION neuralcanvas_private.job_inputs(p_job text, p_lease uuid)
RETURNS TABLE (object_id bigint, display_name text, declared_size bigint, declared_sha256 text,
               object_key text, version_id text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
BEGIN
  PERFORM neuralcanvas_private._require_lease(p_job, p_lease);
  RETURN QUERY SELECT o.id, o.display_name, o.declared_size, o.declared_sha256, o.canonical_key,
                      o.canonical_version
                 FROM neuralcanvas.objects o
                WHERE o.job_id = p_job AND o.kind = 'original' AND o.state = 'committed'
                ORDER BY o.display_name;
END $$;

CREATE FUNCTION neuralcanvas_private.finish_job(p_job text, p_lease uuid, p_outcome text,
  p_error text, p_job_view jsonb, p_pipeline_view jsonb, p_exports_view jsonb) RETURNS text
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE j neuralcanvas.jobs;
BEGIN
  IF p_outcome NOT IN ('completed', 'failed', 'cancelled') THEN
    RAISE EXCEPTION USING ERRCODE = 'NC000', MESSAGE = 'invalid_request'; END IF;
  j := neuralcanvas_private._require_lease(p_job, p_lease);
  IF p_outcome = 'completed' AND EXISTS (SELECT 1 FROM neuralcanvas.objects WHERE job_id = p_job
       AND kind = 'output' AND job_attempt = j.attempt AND state = 'pending') THEN
    RAISE EXCEPTION USING ERRCODE = 'NC035', MESSAGE = 'outputs_incomplete'; END IF;
  PERFORM neuralcanvas_private._end_run(p_job);
  UPDATE neuralcanvas.jobs
     SET status = p_outcome, completed_at = now(), worker_id = NULL, lease_token = NULL,
         lease_expires_at = NULL,
         last_error = CASE WHEN p_outcome = 'completed' THEN NULL ELSE left(p_error, 2000) END,
         job_view = COALESCE(p_job_view, job_view),
         pipeline_view = COALESCE(p_pipeline_view, pipeline_view),
         exports_view = COALESCE(p_exports_view, exports_view)
   WHERE id = p_job;
  RETURN p_outcome;
END $$;

-- ---------------------------------------------------------------- downloads (estimates only)
CREATE FUNCTION neuralcanvas_private.download_target(p_job text, p_kind text, p_selector text)
RETURNS TABLE (object_key text, version_id text, declared_size bigint, content_type text,
               display_name text)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE o neuralcanvas.objects;
BEGIN
  IF p_kind = 'original' THEN
    SELECT * INTO o FROM neuralcanvas.objects
     WHERE job_id = p_job AND kind = 'original' AND display_name = p_selector AND state = 'committed';
  ELSE
    SELECT * INTO o FROM neuralcanvas.objects
     WHERE job_id = p_job AND kind = 'output' AND role = p_selector AND state = 'committed'
     ORDER BY job_attempt DESC LIMIT 1;
  END IF;
  IF NOT FOUND OR EXISTS (SELECT 1 FROM neuralcanvas.jobs WHERE id = p_job AND delete_requested_at IS NOT NULL) THEN
    RAISE EXCEPTION USING ERRCODE = 'NC020', MESSAGE = 'object_not_found'; END IF;
  INSERT INTO neuralcanvas.egress_issued (day, bytes, urls)
  VALUES ((now() AT TIME ZONE 'UTC')::date, o.declared_size, 1)
  ON CONFLICT (day) DO UPDATE SET bytes = neuralcanvas.egress_issued.bytes + EXCLUDED.bytes,
                                  urls = neuralcanvas.egress_issued.urls + 1;
  RETURN QUERY SELECT o.canonical_key, o.canonical_version, o.declared_size, o.content_type, o.display_name;
END $$;

-- ---------------------------------------------------------------- budget administration
CREATE FUNCTION neuralcanvas_private.budget_status()
RETURNS TABLE (month date, held_bytes bigint, charged_bytes bigint, api_bytes bigint,
               neon_estimate_bytes bigint, app_estimate_bytes bigint, meter_bytes bigint,
               meter_read_at timestamptz, effective_used_bytes bigint, limit_bytes bigint,
               max_limit_bytes bigint, meter_stop_bytes bigint, overhead numeric, remaining_bytes bigint,
               blocked boolean, resets_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE r neuralcanvas.bandwidth_months; l neuralcanvas.limits := neuralcanvas_private._limits();
        m date := neuralcanvas_private._month(); v_eff bigint;
BEGIN
  r := neuralcanvas_private._bw_row(m);
  v_eff := neuralcanvas_private._bw_effective(r);
  RETURN QUERY SELECT r.month, r.held_bytes, r.charged_bytes, r.api_bytes, r.neon_estimate_bytes,
    r.held_bytes + r.charged_bytes + ceil(r.api_bytes * 1.10)::bigint + r.neon_estimate_bytes,
    r.meter_bytes, r.meter_read_at, v_eff, r.limit_bytes, l.bandwidth_max_bytes,
    l.bandwidth_meter_stop_bytes, r.overhead, GREATEST(0, r.limit_bytes - v_eff),
    v_eff >= r.limit_bytes OR COALESCE(r.meter_bytes, 0) >= l.bandwidth_meter_stop_bytes,
    ((m + interval '1 month')::timestamp AT TIME ZONE 'UTC');
END $$;

-- Enter Render's dashboard figure. Effective usage takes the larger value; when the meter runs
-- more than 10 % above the app's estimate, the overhead for the rest of the month is raised.
CREATE FUNCTION neuralcanvas_private.record_meter(p_bytes bigint) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE r neuralcanvas.bandwidth_months; v_app bigint; v_ratio numeric; m date := neuralcanvas_private._month();
BEGIN
  IF p_bytes IS NULL OR p_bytes < 0 OR p_bytes > 100000000000 THEN
    RAISE EXCEPTION USING ERRCODE = 'NC000', MESSAGE = 'invalid_request'; END IF;
  r := neuralcanvas_private._bw_row(m);
  IF r.meter_bytes IS NOT NULL AND p_bytes < r.meter_bytes THEN
    RAISE EXCEPTION USING ERRCODE = 'NC013', MESSAGE = 'meter_cannot_decrease'; END IF;
  UPDATE neuralcanvas.bandwidth_months SET meter_bytes = p_bytes, meter_read_at = now() WHERE month = m;
  INSERT INTO neuralcanvas.budget_events (kind, detail)
  VALUES ('meter_reading', jsonb_build_object('month', m, 'bytes', p_bytes));
  v_app := r.charged_bytes + ceil(r.api_bytes * 1.10)::bigint + r.neon_estimate_bytes;
  IF v_app > 0 THEN
    v_ratio := p_bytes::numeric / v_app;
    IF v_ratio > 1.10 AND LEAST(1.50, round(v_ratio, 2)) > r.overhead THEN
      UPDATE neuralcanvas.bandwidth_months SET overhead = LEAST(1.50, round(v_ratio, 2)) WHERE month = m;
      INSERT INTO neuralcanvas.budget_events (kind, detail)
      VALUES ('overhead_raised', jsonb_build_object('month', m, 'overhead', LEAST(1.50, round(v_ratio, 2))));
    END IF;
  END IF;
END $$;

CREATE FUNCTION neuralcanvas_private.set_bandwidth_limit(p_bytes bigint) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE l neuralcanvas.limits := neuralcanvas_private._limits(); m date := neuralcanvas_private._month();
BEGIN
  IF p_bytes IS NULL OR p_bytes < 0 OR p_bytes > l.bandwidth_max_bytes THEN
    RAISE EXCEPTION USING ERRCODE = 'NC014', MESSAGE = 'limit_out_of_range'; END IF;
  PERFORM neuralcanvas_private._bw_row(m);
  UPDATE neuralcanvas.bandwidth_months SET limit_bytes = p_bytes WHERE month = m;
  UPDATE neuralcanvas.limits SET bandwidth_limit_bytes = p_bytes;
  INSERT INTO neuralcanvas.budget_events (kind, detail)
  VALUES ('limit_changed', jsonb_build_object('month', m, 'bytes', p_bytes));
END $$;

-- Response bytes counted by the API middleware, flushed periodically (estimate, not the meter).
CREATE FUNCTION neuralcanvas_private.add_api_bytes(p_api bigint, p_neon bigint) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE m date := neuralcanvas_private._month();
BEGIN
  IF p_api < 0 OR p_neon < 0 OR p_api > 1073741824 OR p_neon > 1073741824 THEN
    RAISE EXCEPTION USING ERRCODE = 'NC000', MESSAGE = 'invalid_request'; END IF;
  PERFORM neuralcanvas_private._bw_row(m);
  UPDATE neuralcanvas.bandwidth_months
     SET api_bytes = api_bytes + p_api, neon_estimate_bytes = neon_estimate_bytes + p_neon
   WHERE month = m;
END $$;

CREATE FUNCTION neuralcanvas_private.register_instance(p_instance text, p_version text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
BEGIN
  INSERT INTO neuralcanvas.app_instances (instance_id, code_version) VALUES (p_instance, p_version)
  ON CONFLICT (instance_id) DO UPDATE SET last_seen = now(), code_version = EXCLUDED.code_version;
  DELETE FROM neuralcanvas.app_instances WHERE last_seen < now() - interval '30 days';
END $$;

-- Every function in the NeuralCanvas schemas: no PUBLIC execute (defaults above also apply).
DO $$ DECLARE f record; BEGIN
  FOR f IN SELECT p.oid::regprocedure AS sig FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
            WHERE n.nspname IN ('neuralcanvas', 'neuralcanvas_private') LOOP
    EXECUTE format('REVOKE ALL ON FUNCTION %s FROM PUBLIC', f.sig);
  END LOOP;
END $$;

RESET ROLE;
DO $$ BEGIN
  EXECUTE format('REVOKE CREATE ON DATABASE %I FROM neuralcanvas_migrator', current_database());
END $$;
