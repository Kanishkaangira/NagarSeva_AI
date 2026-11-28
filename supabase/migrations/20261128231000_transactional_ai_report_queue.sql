BEGIN;

CREATE SCHEMA IF NOT EXISTS private;

REVOKE ALL ON SCHEMA private FROM PUBLIC, anon, authenticated;

CREATE TABLE IF NOT EXISTS private.ai_report_jobs (
  report_id uuid PRIMARY KEY
    REFERENCES public."UserReport" (id) ON DELETE CASCADE,
  status text NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending', 'processing', 'completed', 'failed')),
  attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
  available_at timestamp with time zone NOT NULL DEFAULT pg_catalog.now(),
  lease_expires_at timestamp with time zone,
  lease_token uuid,
  last_error text,
  created_at timestamp with time zone NOT NULL DEFAULT pg_catalog.now(),
  updated_at timestamp with time zone NOT NULL DEFAULT pg_catalog.now(),
  completed_at timestamp with time zone
);

ALTER TABLE private.ai_report_jobs ENABLE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE private.ai_report_jobs FROM PUBLIC, anon, authenticated, service_role;

CREATE INDEX IF NOT EXISTS ai_report_jobs_pending_idx
  ON private.ai_report_jobs (available_at, created_at)
  WHERE status IN ('pending', 'processing');

CREATE OR REPLACE FUNCTION private.enqueue_ai_report_job()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $function$
BEGIN
  INSERT INTO private.ai_report_jobs (report_id)
  VALUES (NEW.id)
  ON CONFLICT (report_id) DO NOTHING;

  RETURN NEW;
END;
$function$;

CREATE OR REPLACE FUNCTION public.claim_ai_report_job()
RETURNS TABLE (report_id uuid, attempts integer, lease_token uuid)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $function$
BEGIN
  UPDATE private.ai_report_jobs AS jobs
  SET status = 'failed',
      lease_expires_at = NULL,
      lease_token = NULL,
      last_error = COALESCE(
        jobs.last_error,
        'Worker lease expired after maximum attempts'
      ),
      updated_at = pg_catalog.now()
  WHERE jobs.status = 'processing'
    AND jobs.lease_expires_at <= pg_catalog.now()
    AND jobs.attempts >= 5;

  RETURN QUERY
  WITH next_job AS (
    SELECT jobs.report_id
    FROM private.ai_report_jobs AS jobs
    WHERE (
        jobs.status = 'pending'
        AND jobs.available_at <= pg_catalog.now()
      )
      OR (
        jobs.status = 'processing'
        AND jobs.lease_expires_at <= pg_catalog.now()
        AND jobs.attempts < 5
      )
    ORDER BY jobs.available_at, jobs.created_at, jobs.report_id
    FOR UPDATE SKIP LOCKED
    LIMIT 1
  )
  UPDATE private.ai_report_jobs AS jobs
  SET status = 'processing',
      attempts = jobs.attempts + 1,
      lease_expires_at = pg_catalog.now() + interval '15 minutes',
      lease_token = pg_catalog.gen_random_uuid(),
      updated_at = pg_catalog.now()
  FROM next_job
  WHERE jobs.report_id = next_job.report_id
  RETURNING jobs.report_id, jobs.attempts, jobs.lease_token;
END;
$function$;

CREATE OR REPLACE FUNCTION public.complete_ai_report_job(
  p_report_id uuid,
  p_lease_token uuid
)
RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $function$
DECLARE
  affected_rows integer;
BEGIN
  UPDATE private.ai_report_jobs
  SET status = 'completed',
      lease_expires_at = NULL,
      lease_token = NULL,
      last_error = NULL,
      completed_at = pg_catalog.now(),
      updated_at = pg_catalog.now()
  WHERE report_id = p_report_id
    AND status = 'processing'
    AND lease_token = p_lease_token;

  GET DIAGNOSTICS affected_rows = ROW_COUNT;
  RETURN affected_rows = 1;
END;
$function$;

CREATE OR REPLACE FUNCTION public.fail_ai_report_job(
  p_report_id uuid,
  p_lease_token uuid,
  p_error text
)
RETURNS text
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $function$
DECLARE
  new_status text;
BEGIN
  UPDATE private.ai_report_jobs
  SET status = CASE WHEN attempts >= 5 THEN 'failed' ELSE 'pending' END,
      available_at = CASE
        WHEN attempts >= 5 THEN available_at
        ELSE pg_catalog.now() + pg_catalog.make_interval(
          secs => LEAST(
            300,
            (
              30 * pg_catalog.power(2, GREATEST(attempts - 1, 0))
            )::integer
          )
        )
      END,
      lease_expires_at = NULL,
      lease_token = NULL,
      last_error = pg_catalog.left(p_error, 1000),
      updated_at = pg_catalog.now()
  WHERE report_id = p_report_id
    AND status = 'processing'
    AND lease_token = p_lease_token
  RETURNING status INTO new_status;

  RETURN new_status;
END;
$function$;

CREATE OR REPLACE FUNCTION public.requeue_failed_ai_report_job(
  p_report_id uuid
)
RETURNS boolean
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ''
AS $function$
DECLARE
  affected_rows integer;
BEGIN
  UPDATE private.ai_report_jobs
  SET status = 'pending',
      attempts = 0,
      available_at = pg_catalog.now(),
      lease_expires_at = NULL,
      lease_token = NULL,
      last_error = NULL,
      completed_at = NULL,
      updated_at = pg_catalog.now()
  WHERE report_id = p_report_id
    AND status = 'failed';

  GET DIAGNOSTICS affected_rows = ROW_COUNT;
  RETURN affected_rows = 1;
END;
$function$;

REVOKE ALL ON FUNCTION public.claim_ai_report_job()
  FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.complete_ai_report_job(uuid, uuid)
  FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.fail_ai_report_job(uuid, uuid, text)
  FROM PUBLIC, anon, authenticated;
REVOKE ALL ON FUNCTION public.requeue_failed_ai_report_job(uuid)
  FROM PUBLIC, anon, authenticated;

GRANT EXECUTE ON FUNCTION public.claim_ai_report_job() TO service_role;
GRANT EXECUTE ON FUNCTION public.complete_ai_report_job(uuid, uuid) TO service_role;
GRANT EXECUTE ON FUNCTION public.fail_ai_report_job(uuid, uuid, text) TO service_role;
GRANT EXECUTE ON FUNCTION public.requeue_failed_ai_report_job(uuid) TO service_role;

DROP TRIGGER IF EXISTS nagar_seva_ai_route_new_report
  ON public."UserReport";

DROP TRIGGER IF EXISTS user_report_enqueue_ai_report_job
  ON public."UserReport";

CREATE TRIGGER user_report_enqueue_ai_report_job
  AFTER INSERT ON public."UserReport"
  FOR EACH ROW
  EXECUTE FUNCTION private.enqueue_ai_report_job();

COMMIT;
