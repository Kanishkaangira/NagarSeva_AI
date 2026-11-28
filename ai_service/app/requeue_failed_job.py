import argparse
from uuid import UUID

from app.db import get_repository


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Requeue one failed AI report job by report UUID."
    )
    parser.add_argument("report_id")
    args = parser.parse_args()
    try:
        report_id = str(UUID(args.report_id))
    except ValueError:
        parser.error("report_id must be a UUID")

    if not get_repository().requeue_failed_ai_report_job(report_id):
        parser.error("No failed AI job found for that report id")
    print(f"Requeued AI job for report {report_id}")


if __name__ == "__main__":
    main()
