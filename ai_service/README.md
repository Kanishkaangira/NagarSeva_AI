# Nagar Seva AI service

The worker processes new `UserReport` rows in this order:

1. Route to an active department and copy the existing `district_id` into
   `GovtReport` only when it is missing.
2. Verify submitted coordinates against image EXIF; when EXIF is unavailable,
   extract only explicitly printed location text/coordinates from report images.
   Never infer a location from scenery. Fill `GovtReport` location and
   coordinates only when those fields are missing. GPS-only photos store a
   clearly labeled coordinate string; no street address is inferred.
3. Detect and conservatively link duplicates.
4. Classify severity from report text and available images, replacing a
   database-default level when no AI confidence has been saved. Store the AI
   result in `severity_score`, `severity_level`, and `severity_confidence`.
5. Recalculate priority scores and confidence for the open,
   severity-assessed reports in the affected department and district.
   Save a plain-language explanation beside each numerical breakdown. The
   priority score remains formula-based; its explanation combines the severity
   agent's evidence summary with the same weighted factors used for the score.

Severity assessment uses report text and available photos. The model's brief
evidence summary, photo quality, and text/photo mismatch flag are stored inside
the existing `priority_breakdown` JSON value; no report table or column is
added. The prompt requires cautious, evidence-supported impact descriptions and
forbids inventing hazards or location details.

Existing report columns, policies, and triggers are not redesigned. A private
`ai_report_jobs` queue table, restricted RPC functions, and one insert trigger
are added so a new report and its job are committed in the same database
transaction. The queue stores report IDs and processing metadata only.

## Configuration and local run

1. Use Python 3.11 or newer.
2. From the repository root, create and activate `ai_service\.venv`.
3. Install dependencies with
   `python -m pip install -r ai_service\requirements.txt`.
4. Put the required settings from `ai_service\.env.example` in the
   repository-root `.env`. Use `GEMINI_ROUTING_API_KEY` for routing. Optional
   `GEMINI_DUPLICATE_API_KEY`, `GEMINI_SEVERITY_API_KEY`, and
   `GEMINI_LOCATION_API_KEY` provide separate credentials;
   `GEMINI_ROUTING_API_KEY2`, `GEMINI_ROUTING_API_KEY3`, and
   `GEMINI_ROUTING_API_KEY4` are accepted aliases, respectively. If omitted,
   the routing key is reused. Key 5 is unused. Never commit `.env`;
   `SUPABASE_SERVICE_ROLE_KEY` must remain server-side.
5. After applying the queue migration, start the worker from the `ai_service`
   directory with `python -m app.worker`.

The database trigger queues each newly inserted report atomically. The worker
claims one job at a time, leases it for 15 minutes, and reclaims it if the
worker stops unexpectedly. Failed processing is retried up to five total
attempts with increasing delays. Exhausted jobs are marked `failed` for
inspection and can be manually requeued:

```powershell
python -m app.requeue_failed_job <REPORT_UUID>
```

The Gemini free tier is intended for synthetic/test reports only. Do not send
real citizens' reports or photos to it until the provider's data terms and an
appropriate production plan have been reviewed.

## Supabase setup

Apply the new migration at
`supabase/migrations/20261128231000_transactional_ai_report_queue.sql` before
starting the worker. It creates a private queue table and service-role-only
RPCs, then replaces the old temporary-tunnel HTTP trigger with a database
trigger. This means no Supabase HTTP webhook, Cloudflare tunnel, Redis service,
or `WEBHOOK_SECRET` is needed for report processing.

If a report insert commits, its queue job is committed with it. If the queue
insert fails, the report transaction fails too rather than silently losing its
job. The worker retries processing errors five times total; failures after
that remain in the private queue table until inspected/requeued. Queue metadata
does not store complaint text, images, or model reasoning.

Routing never overwrites an existing department or assigns an individual
officer. Before agent processing, the pipeline fills a missing self-referential
`UserReport.issue_id`; duplicate linking then relies on the existing database
trigger to maintain `reporter_count` and remove the duplicate's redundant
`GovtReport`. Priority weights and the 90-day age horizon remain provisional
test defaults.

PostGIS and district boundary polygons are not currently available. Location
verification uses submitted coordinates, image EXIF, and explicit text visible
in images; image-extracted coordinates are marked unverified by the agent. It
does not reverse-geocode or infer a district. The district ID is copied from
the existing `UserReport` record, not guessed by the AI.

## Hosting

For the AI service, deploy one always-on **Render Background Worker** from the
private repository:

- Root directory: `ai_service`
- Build command: `pip install -r requirements.txt`
- Start command: `python -m app.worker`
- Environment variables: the required Supabase and Gemini settings from
  `.env.example`

No public API service is needed for report intake: Supabase records jobs
directly through the trigger. Keep the worker running and the Supabase
service-role key private. The free Gemini tier, provisional priority rules,
and lack of a full AI audit trail still make this unsuitable for real citizen
reports.

## Tests

Run `python -m pytest` from the repository root.
