-- Rollback of 0003: the 0001 function bodies, no retry_job, the 1..100 image-count range.
-- A job counts as having more than 100 images only in development databases (down is refused
-- elsewhere); the limit is lowered back to at most 100 before the old CHECK is restored.
SET LOCAL ROLE neuralcanvas_migrator;
DROP FUNCTION neuralcanvas_private.retry_job(text);

CREATE OR REPLACE FUNCTION neuralcanvas_private._require_lease(p_job text, p_lease uuid) RETURNS neuralcanvas.jobs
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
     OR (p_audience = 'worker' AND (j.status <> 'running' OR j.lease_token IS DISTINCT FROM p_lease
                                   OR j.lease_expires_at <= now())) THEN
    RAISE EXCEPTION USING ERRCODE = 'NC041', MESSAGE = 'object_not_receivable'; END IF;
  UPDATE neuralcanvas.transfer_tokens SET consumed_at = now() WHERE token_sha256 = p_hash;
  RETURN QUERY SELECT o.id, o.job_id, o.kind, o.display_name, o.content_type, o.declared_size,
                      o.declared_sha256;
END $$;

CREATE OR REPLACE FUNCTION neuralcanvas_private.requeue_expired_leases() RETURNS integer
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

CREATE OR REPLACE FUNCTION neuralcanvas_private.submit_job(p_job text) RETURNS neuralcanvas.jobs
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

CREATE OR REPLACE FUNCTION neuralcanvas_private.claim_job(p_worker text, p_lease uuid)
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

ALTER TABLE neuralcanvas.jobs DROP COLUMN lease_expiries;
ALTER TABLE neuralcanvas.limits DROP CONSTRAINT limits_min_files_not_above_max;
ALTER TABLE neuralcanvas.limits DROP COLUMN min_files_per_job, DROP COLUMN max_lease_expiries;
UPDATE neuralcanvas.limits SET max_files_per_job = LEAST(max_files_per_job, 100);
ALTER TABLE neuralcanvas.limits DROP CONSTRAINT limits_max_files_per_job_check;
ALTER TABLE neuralcanvas.limits ADD CONSTRAINT limits_max_files_per_job_check
  CHECK (max_files_per_job BETWEEN 1 AND 100);
RESET ROLE;
