-- version: 0002
-- kind: expand
-- Grants for the restricted application role. PUBLIC privileges are deliberately left
-- unchanged (approved decision), so rolling this back is exact by construction: it revokes
-- only what this file grants, on objects created by 0001.

DO $$ BEGIN
  IF NOT has_database_privilege('neuralcanvas_app', current_database(), 'CONNECT') THEN
    RAISE EXCEPTION 'preflight: neuralcanvas_app lacks CONNECT (granted by bootstrap_roles.sql)';
  END IF;
  IF has_database_privilege('neuralcanvas_app', current_database(), 'CREATE')
     OR has_schema_privilege('neuralcanvas_app', 'public', 'CREATE')
     OR has_schema_privilege('public', 'public', 'CREATE') THEN
    RAISE EXCEPTION 'preflight: CREATE is available to the app role or PUBLIC; fix that manually first';
  END IF;
END $$;

-- Grants on migrator-owned objects are made as their owner.
SET LOCAL ROLE neuralcanvas_migrator;
GRANT USAGE ON SCHEMA neuralcanvas, neuralcanvas_private TO neuralcanvas_app;
GRANT SELECT ON neuralcanvas.jobs, neuralcanvas.objects, neuralcanvas.attempts, neuralcanvas.job_logs,
                neuralcanvas.limits, neuralcanvas.storage_usage, neuralcanvas.storage_scans,
                neuralcanvas.bandwidth_months, neuralcanvas.budget_events, neuralcanvas.egress_issued,
                neuralcanvas.incidents, neuralcanvas.worker_status, neuralcanvas.app_instances
  TO neuralcanvas_app;   -- not transfer_tokens (token hashes)
GRANT EXECUTE ON FUNCTION
  neuralcanvas_private.create_job(text, text, text),
  neuralcanvas_private.submit_job(text),
  neuralcanvas_private.cancel_job(text),
  neuralcanvas_private.request_delete(text),
  neuralcanvas_private.request_upload(text, text, text, bigint, text, bytea),
  neuralcanvas_private.request_output_upload(text, uuid, text, text, text, bigint, text, bytea),
  neuralcanvas_private.consume_token(bytea, text, uuid),
  neuralcanvas_private.receive_failed(bytea),
  neuralcanvas_private.reject_upload(bytea, text),
  neuralcanvas_private.begin_attempt(bytea),
  neuralcanvas_private.mark_sending(uuid),
  neuralcanvas_private.mark_unsent(uuid),
  neuralcanvas_private.commit_attempt(uuid, text, bigint),
  neuralcanvas_private.fail_definite(uuid),
  neuralcanvas_private.claim_maintenance(uuid, integer),
  neuralcanvas_private.due_attempts(integer),
  neuralcanvas_private.reconcile_unsent(uuid),
  neuralcanvas_private.attempt_to_deleting(uuid, timestamptz, boolean),
  neuralcanvas_private.release_attempt(uuid, timestamptz),
  neuralcanvas_private.expire_stale(),
  neuralcanvas_private.requeue_expired_leases(),
  neuralcanvas_private.purge_deleted_jobs(),
  neuralcanvas_private.begin_scan(),
  neuralcanvas_private.commit_scan(bigint, jsonb),
  neuralcanvas_private.apply_orphan_deletion(bigint, text, text),
  neuralcanvas_private.worker_seen(text, text, jsonb),
  neuralcanvas_private.claim_job(text, uuid),
  neuralcanvas_private.heartbeat(text, uuid, jsonb, jsonb),
  neuralcanvas_private.append_logs(text, uuid, jsonb),
  neuralcanvas_private.job_inputs(text, uuid),
  neuralcanvas_private.finish_job(text, uuid, text, text, jsonb, jsonb, jsonb),
  neuralcanvas_private.download_target(text, text, text),
  neuralcanvas_private.budget_status(),
  neuralcanvas_private.record_meter(bigint),
  neuralcanvas_private.set_bandwidth_limit(bigint),
  neuralcanvas_private.add_api_bytes(bigint, bigint),
  neuralcanvas_private.register_instance(text, text)
  TO neuralcanvas_app;
RESET ROLE;
-- The bookkeeping schema belongs to the database owner.
GRANT USAGE ON SCHEMA neuralcanvas_meta TO neuralcanvas_app;
GRANT SELECT ON neuralcanvas_meta.schema_migrations TO neuralcanvas_app;
