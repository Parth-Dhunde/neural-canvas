-- version: 0003
-- kind: expand
-- Image limits and recoverable worker outages. Every function keeps its signature, so code
-- written for 0002 keeps working against this schema.
--
-- * The image count per job is configurable instead of capped at 100: max_files_per_job may
--   now be set up to 100000 (default 2000). The per-file, per-job byte and storage limits are
--   unchanged and remain the real bounds on a job's size.
-- * min_files_per_job (default 6): submit_job refuses to queue a job with fewer committed
--   photos, so the API enforces the minimum whatever the client does.
-- * A lease that expired while nobody else took the job still belongs to its holder: the
--   job stays 'running' with the same token until requeue_expired_leases moves it, and both
--   take the job's row lock. A worker cut off by an API or network outage therefore keeps its
--   run when it reconnects instead of losing it.
-- * A lease expiry (the worker stopped responding) no longer uses up the job's attempts: the
--   job waits for a worker again, up to max_lease_expiries times (default 10, a guard against
--   a job that brings down every worker that takes it). Pipeline failures reported by the
--   worker still fail the job at once.
-- * retry_job queues a failed or cancelled job again; the worker resumes it from the stages
--   it already completed when its folder is still on the workstation.
-- * heartbeat also refreshes worker_status.last_seen, so a busy worker shows as online.
-- * claim_job runs at most one GPU job at a time across all workers and claims in a stable
--   order (queued_at, then id), the order the API reports queue positions in.

SET LOCAL ROLE neuralcanvas_migrator;

ALTER TABLE neuralcanvas.limits DROP CONSTRAINT limits_max_files_per_job_check;
ALTER TABLE neuralcanvas.limits ADD CONSTRAINT limits_max_files_per_job_check
  CHECK (max_files_per_job BETWEEN 1 AND 100000);
ALTER TABLE neuralcanvas.limits
  ADD COLUMN min_files_per_job integer NOT NULL DEFAULT 6
    CONSTRAINT limits_min_files_per_job_check CHECK (min_files_per_job BETWEEN 1 AND 1000),
  ADD COLUMN max_lease_expiries smallint NOT NULL DEFAULT 10
    CONSTRAINT limits_max_lease_expiries_check CHECK (max_lease_expiries BETWEEN 1 AND 100);
-- Raise only the value shipped by 0001; an operator's own setting is left alone.
UPDATE neuralcanvas.limits SET max_files_per_job = 2000 WHERE max_files_per_job = 100;
ALTER TABLE neuralcanvas.limits ADD CONSTRAINT limits_min_files_not_above_max
  CHECK (min_files_per_job <= max_files_per_job);

ALTER TABLE neuralcanvas.jobs
  ADD COLUMN lease_expiries smallint NOT NULL DEFAULT 0
    CONSTRAINT jobs_lease_expiries_check CHECK (lease_expiries >= 0);

CREATE OR REPLACE FUNCTION neuralcanvas_private._require_lease(p_job text, p_lease uuid) RETURNS neuralcanvas.jobs
LANGUAGE plpgsql SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE j neuralcanvas.jobs;
BEGIN
  SELECT * INTO j FROM neuralcanvas.jobs WHERE id = p_job FOR UPDATE;
  -- An expired lease that nobody has taken over (still running, same token) is still the
  -- holder's: requeue_expired_leases is the only way to end it, and it changes the token
  -- under this same row lock.
  IF NOT FOUND OR j.status <> 'running' OR j.lease_token IS DISTINCT FROM p_lease THEN
    RAISE EXCEPTION USING ERRCODE = 'NC030', MESSAGE = 'lease_lost';
  END IF;
  RETURN j;
END $$;

CREATE OR REPLACE FUNCTION neuralcanvas_private.heartbeat(p_job text, p_lease uuid, p_job_view jsonb,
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
  UPDATE neuralcanvas.worker_status SET last_seen = now() WHERE worker_id = j.worker_id;
  cancel_requested := j.cancel_requested_at IS NOT NULL OR j.delete_requested_at IS NOT NULL;
  lease_expires_at := j.lease_expires_at;
  RETURN NEXT;
END $$;

CREATE OR REPLACE FUNCTION neuralcanvas_private.consume_token(p_hash bytea, p_audience text, p_lease uuid)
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
     -- Same lease rule as _require_lease: the current token, whether or not it has expired.
     OR (p_audience = 'worker' AND (j.status <> 'running' OR j.lease_token IS DISTINCT FROM p_lease)) THEN
    RAISE EXCEPTION USING ERRCODE = 'NC041', MESSAGE = 'object_not_receivable'; END IF;
  UPDATE neuralcanvas.transfer_tokens SET consumed_at = now() WHERE token_sha256 = p_hash;
  RETURN QUERY SELECT o.id, o.job_id, o.kind, o.display_name, o.content_type, o.declared_size,
                      o.declared_sha256;
END $$;

CREATE OR REPLACE FUNCTION neuralcanvas_private.requeue_expired_leases() RETURNS integer
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE j neuralcanvas.jobs; o record; n integer := 0; l neuralcanvas.limits := neuralcanvas_private._limits();
        v_stopped boolean; v_expiries smallint;
BEGIN
  FOR j IN SELECT * FROM neuralcanvas.jobs WHERE status = 'running' AND lease_expires_at < now()
            ORDER BY lease_expires_at FOR UPDATE SKIP LOCKED LOOP
    PERFORM neuralcanvas_private._end_run(j.id);
    FOR o IN SELECT id FROM neuralcanvas.objects
              WHERE job_id = j.id AND kind = 'output' AND job_attempt = j.attempt
                AND state IN ('pending', 'committed') ORDER BY id LOOP
      PERFORM neuralcanvas_private._delete_object(o.id, 'superseded_run');
    END LOOP;
    v_stopped := j.cancel_requested_at IS NOT NULL OR j.delete_requested_at IS NOT NULL;
    v_expiries := LEAST(j.lease_expiries + 1, 32767);
    UPDATE neuralcanvas.jobs
       SET status = CASE WHEN v_stopped THEN 'cancelled'
                         WHEN v_expiries <= l.max_lease_expiries THEN 'queued' ELSE 'failed' END,
           queued_at = CASE WHEN NOT v_stopped AND v_expiries <= l.max_lease_expiries THEN now() ELSE queued_at END,
           completed_at = CASE WHEN NOT v_stopped AND v_expiries <= l.max_lease_expiries THEN NULL ELSE now() END,
           lease_expiries = v_expiries,
           worker_id = NULL, lease_token = NULL, lease_expires_at = NULL,
           last_error = CASE
             WHEN v_stopped THEN 'The worker stopped responding (lease expired).'
             WHEN v_expiries <= l.max_lease_expiries THEN
               'Waiting for the workstation: the GPU worker stopped responding. The job continues when a worker reconnects.'
             ELSE 'The GPU worker stopped responding too many times while running this job.' END
     WHERE id = j.id;
    n := n + 1;
  END LOOP;
  RETURN n;
END $$;

CREATE OR REPLACE FUNCTION neuralcanvas_private.submit_job(p_job text) RETURNS neuralcanvas.jobs
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE j neuralcanvas.jobs; v_committed integer; v_pending integer;
        l neuralcanvas.limits := neuralcanvas_private._limits();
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
  IF v_committed < l.min_files_per_job THEN
    RAISE EXCEPTION USING ERRCODE = 'NC036', MESSAGE = 'too_few_images'; END IF;
  UPDATE neuralcanvas.jobs SET status = 'queued', queued_at = now(), uploads_locked_at = now(),
         last_error = NULL
   WHERE id = p_job RETURNING * INTO j;
  RETURN j;
END $$;

CREATE OR REPLACE FUNCTION neuralcanvas_private.claim_job(p_worker text, p_lease uuid)
RETURNS TABLE (job_id text, name text, attempt smallint, lease_expires_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE l neuralcanvas.limits := neuralcanvas_private._limits(); j neuralcanvas.jobs;
        v_month date := neuralcanvas_private._month(); v_bw bigint;
BEGIN
  -- One GPU job at a time, whatever the number of workers: claims are serialised by this
  -- lock, and nothing is claimed while a job is running (including one whose lease expired
  -- but has not been requeued yet). The order (queued_at, id) is the one queue positions use.
  PERFORM pg_advisory_xact_lock(1313036620);  -- "NCQL"
  IF EXISTS (SELECT 1 FROM neuralcanvas.jobs WHERE status = 'running') THEN RETURN; END IF;
  SELECT * INTO j FROM neuralcanvas.jobs
   WHERE status = 'queued' AND delete_requested_at IS NULL AND cancel_requested_at IS NULL
   ORDER BY queued_at, id FOR UPDATE SKIP LOCKED LIMIT 1;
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

CREATE FUNCTION neuralcanvas_private.retry_job(p_job text) RETURNS neuralcanvas.jobs
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
#variable_conflict use_column
DECLARE j neuralcanvas.jobs; v_committed integer; v_pending integer;
        l neuralcanvas.limits := neuralcanvas_private._limits();
BEGIN
  SELECT * INTO j FROM neuralcanvas.jobs WHERE id = p_job FOR UPDATE;
  IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE = 'NC020', MESSAGE = 'job_not_found'; END IF;
  IF j.delete_requested_at IS NOT NULL THEN
    RAISE EXCEPTION USING ERRCODE = 'NC061', MESSAGE = 'job_deleting'; END IF;
  IF j.status IN ('queued', 'running') THEN RETURN j; END IF;
  IF j.status NOT IN ('failed', 'cancelled') THEN
    RAISE EXCEPTION USING ERRCODE = 'NC037', MESSAGE = 'job_not_retryable'; END IF;
  SELECT count(*) FILTER (WHERE state = 'committed'), count(*) FILTER (WHERE state = 'pending')
    INTO v_committed, v_pending
    FROM neuralcanvas.objects WHERE job_id = p_job AND kind = 'original';
  IF v_pending > 0 THEN
    RAISE EXCEPTION USING ERRCODE = 'NC034', MESSAGE = 'uploads_incomplete'; END IF;
  IF v_committed < l.min_files_per_job THEN
    RAISE EXCEPTION USING ERRCODE = 'NC036', MESSAGE = 'too_few_images'; END IF;
  UPDATE neuralcanvas.jobs
     SET status = 'queued', queued_at = now(), uploads_locked_at = COALESCE(uploads_locked_at, now()),
         completed_at = NULL, cancel_requested_at = NULL, lease_expiries = 0, last_error = NULL
   WHERE id = p_job RETURNING * INTO j;
  RETURN j;
END $$;

REVOKE ALL ON FUNCTION neuralcanvas_private.retry_job(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION neuralcanvas_private.retry_job(text) TO neuralcanvas_app;
RESET ROLE;
