import logging
import time

from app.config import get_settings
from app.db import SupabaseRepository, get_repository
from app.main import get_pipeline
from app.pipeline import ReportPipeline

logger = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = 2
DATABASE_RETRY_SECONDS = 5


def process_next_job(
    repository: SupabaseRepository,
    pipeline: ReportPipeline,
) -> bool:
    job = repository.claim_next_ai_report_job()
    if job is None:
        return False

    report_id = str(job["report_id"])
    lease_token = str(job["lease_token"])
    try:
        result = pipeline.process(report_id)
        if result.status == "partial_failure":
            failed_stages = [
                stage
                for stage, outcome in result.agents.items()
                if outcome.get("status") == "failed"
            ]
            raise RuntimeError(
                "Pipeline stages failed: " + ",".join(failed_stages)
            )
    except Exception as exc:
        logger.exception(
            "AI report job failed report_id=%s error_type=%s",
            report_id,
            type(exc).__name__,
        )
        new_status = repository.fail_ai_report_job(
            report_id=report_id,
            lease_token=lease_token,
            error_type=type(exc).__name__,
        )
        logger.warning(
            "AI report job failure recorded report_id=%s status=%s",
            report_id,
            new_status or "lease_lost",
        )
        return True

    if not repository.complete_ai_report_job(report_id, lease_token):
        raise RuntimeError(
            f"Could not mark AI report job complete for {report_id}"
        )
    logger.info("AI report job completed report_id=%s", report_id)
    return True


def run_worker() -> None:
    get_settings()
    repository = get_repository()
    pipeline, _ = get_pipeline()
    logger.info("AI report worker started")
    while True:
        try:
            processed = process_next_job(repository, pipeline)
        except Exception as exc:
            logger.exception(
                "AI report worker database operation failed error_type=%s",
                type(exc).__name__,
            )
            time.sleep(DATABASE_RETRY_SECONDS)
            continue
        if not processed:
            time.sleep(POLL_INTERVAL_SECONDS)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    run_worker()
