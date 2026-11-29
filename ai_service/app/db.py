from functools import lru_cache
import logging
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote, urlsplit

from httpx import HTTPError
from storage3.exceptions import StorageException
from supabase import Client, create_client

from app.config import get_settings
from app.schemas import (
    DepartmentOption,
    DuplicateCandidate,
    GovtReportForRouting,
    PriorityAssessment,
    ReportForRouting,
)

logger = logging.getLogger(__name__)

_PRIORITY_PAGE_SIZE = 500
_PRIORITY_USER_ID_BATCH_SIZE = 100


class SupabaseRepository:
    def __init__(self, client: Client) -> None:
        self._client = client

    def claim_next_ai_report_job(self) -> dict[str, object] | None:
        response = self._client.rpc("claim_ai_report_job", {}).execute()
        if not response.data:
            return None
        job = response.data[0]
        required_fields = ("report_id", "attempts", "lease_token")
        if any(field not in job for field in required_fields):
            raise RuntimeError("AI queue returned an invalid job")
        return job

    def complete_ai_report_job(
        self,
        report_id: str,
        lease_token: str,
    ) -> bool:
        response = self._client.rpc(
            "complete_ai_report_job",
            {
                "p_report_id": report_id,
                "p_lease_token": lease_token,
            },
        ).execute()
        return response.data is True

    def fail_ai_report_job(
        self,
        report_id: str,
        lease_token: str,
        error_type: str,
    ) -> str | None:
        response = self._client.rpc(
            "fail_ai_report_job",
            {
                "p_report_id": report_id,
                "p_lease_token": lease_token,
                "p_error": error_type,
            },
        ).execute()
        return response.data if isinstance(response.data, str) else None

    def requeue_failed_ai_report_job(self, report_id: str) -> bool:
        response = self._client.rpc(
            "requeue_failed_ai_report_job",
            {"p_report_id": report_id},
        ).execute()
        return response.data is True

    def get_report(self, report_id: str) -> ReportForRouting | None:
        response = (
            self._client.table("UserReport")
            .select(
                'id, "Issue Type", "Description", "MoreDetail", district_id, '
                "location_address, issue_id, image_urls, latitude, longitude, "
                "created_at, status"
            )
            .eq("id", report_id)
            .limit(1)
            .execute()
        )
        if not response.data:
            return None
        return ReportForRouting.model_validate(response.data[0])

    def get_govt_report(self, issue_id: str) -> GovtReportForRouting | None:
        response = (
            self._client.table("GovtReport")
            .select(
                "report_id, department_id, department_confidence, "
                "department_model_version, district_id, latitude, longitude, "
                "location, status, reporter_count, severity_score, severity_level, "
                "severity_confidence, priority_breakdown, priority_score_state, "
                "priority_score_district, priority_confidence_state, "
                "priority_confidence_district, priority_model_version_state, "
                "priority_model_version_district, priority_calculated_at"
            )
            .eq("report_id", issue_id)
            .limit(1)
            .execute()
        )
        if not response.data:
            return None
        return GovtReportForRouting.model_validate(response.data[0])

    def set_missing_district(
        self,
        issue_id: str,
        district_id: int | None,
    ) -> None:
        if district_id is None:
            return
        (
            self._client.table("GovtReport")
            .update({"district_id": district_id})
            .eq("report_id", issue_id)
            .is_("district_id", "null")
            .execute()
        )

    def set_missing_issue_id(self, report_id: str) -> bool:
        response = (
            self._client.table("UserReport")
            .update({"issue_id": report_id})
            .eq("id", report_id)
            .is_("issue_id", "null")
            .select("id")
            .execute()
        )
        return bool(response.data)

    def get_department_options(self) -> list[DepartmentOption]:
        response = (
            self._client.table("departments")
            .select("id, code, name, is_external")
            .eq("is_active", True)
            .order("code")
            .execute()
        )
        return [
            DepartmentOption.model_validate(row)
            for row in response.data
        ]

    def get_district_name(self, district_id: int | None) -> str | None:
        if district_id is None:
            return None
        response = (
            self._client.table("districts")
            .select("name")
            .eq("id", district_id)
            .limit(1)
            .execute()
        )
        if not response.data:
            return None
        return str(response.data[0]["name"])

    def assign_department(
        self,
        issue_id: str,
        department_id: int,
        confidence: float,
        model_version: str,
    ) -> bool:
        response = (
            self._client.table("GovtReport")
            .update(
                {
                    "department_id": department_id,
                    "department_confidence": confidence,
                    "department_model_version": model_version,
                }
            )
            .eq("report_id", issue_id)
            .is_("department_id", "null")
            .select("report_id")
            .execute()
        )
        return bool(response.data)

    def download_report_images(
        self,
        report_id: str,
        image_urls: list[str],
        limit: int,
    ) -> list[bytes]:
        settings = get_settings()
        bucket_name = settings.report_image_bucket
        image_data: list[bytes] = []
        for image_url in image_urls[:limit]:
            object_path = self._storage_object_path(image_url, bucket_name)
            if object_path is None:
                logger.warning(
                    "Skipped unsupported image reference report_id=%s",
                    report_id,
                )
                continue
            try:
                data = self._client.storage.from_(bucket_name).download(object_path)
            except (StorageException, HTTPError):
                logger.warning(
                    "Could not download report image report_id=%s",
                    report_id,
                )
                continue
            if isinstance(data, bytes):
                image_data.append(data)
        return image_data

    def update_missing_location(
        self,
        report_id: str,
        latitude: float | None,
        longitude: float | None,
    ) -> bool:
        updated = False
        for column, value in (("latitude", latitude), ("longitude", longitude)):
            if value is None:
                continue
            response = (
                self._client.table("GovtReport")
                .update({column: value})
                .eq("report_id", report_id)
                .is_(column, "null")
                .select("report_id")
                .execute()
            )
            updated = updated or bool(response.data)
        return updated

    def update_missing_location_text(
        self,
        report_id: str,
        location: str,
    ) -> bool:
        value = location.strip()[:250]
        if not value:
            return False
        updated = (
            self._client.table("GovtReport")
            .update({"location": value})
            .eq("report_id", report_id)
            .is_("location", "null")
            .select("report_id")
            .execute()
        )
        if updated.data:
            return True
        updated = (
            self._client.table("GovtReport")
            .update({"location": value})
            .eq("report_id", report_id)
            .eq("location", "")
            .select("report_id")
            .execute()
        )
        return bool(updated.data)

    def get_duplicate_candidates(
        self,
        report: ReportForRouting,
        department_id: int,
        window_days: int,
        limit: int,
    ) -> list[DuplicateCandidate]:
        if report.district_id is None:
            return []
        cutoff = datetime.now(timezone.utc) - timedelta(days=window_days)
        user_response = (
            self._client.table("UserReport")
            .select(
                'id, "Issue Type", "Description", "MoreDetail", latitude, '
                "longitude, created_at"
            )
            .eq("district_id", report.district_id)
            .neq("id", report.id)
            .gte("created_at", cutoff.isoformat())
            .order("created_at", desc=True)
            .limit(1000)
            .execute()
        )
        report_ids = [row["id"] for row in user_response.data]
        if not report_ids:
            return []
        govt_response = (
            self._client.table("GovtReport")
            .select("report_id, latitude, longitude")
            .eq("department_id", department_id)
            .eq("district_id", report.district_id)
            .neq("status", "Completed")
            .in_("report_id", report_ids)
            .execute()
        )
        open_issues = {
            row["report_id"]: row for row in govt_response.data
        }
        return [
            DuplicateCandidate(
                report_id=row["id"],
                issue_type=row["Issue Type"],
                description=row["Description"],
                more_detail=row["MoreDetail"],
                latitude=open_issues[row["id"]]["latitude"],
                longitude=open_issues[row["id"]]["longitude"],
                created_at=row["created_at"],
            )
            for row in user_response.data
            if row["id"] in open_issues
        ][:limit]

    def link_duplicate(self, report_id: str, master_issue_id: str) -> bool:
        response = (
            self._client.table("UserReport")
            .update({"issue_id": master_issue_id})
            .eq("id", report_id)
            .eq("issue_id", report_id)
            .select("id")
            .execute()
        )
        return bool(response.data)

    def save_severity(
        self,
        report_id: str,
        severity_score: int,
        severity_level: str,
        confidence: float,
        reason: str,
        mismatch: bool,
        image_quality: str,
    ) -> bool:
        existing = (
            self._client.table("GovtReport")
            .select("priority_breakdown")
            .eq("report_id", report_id)
            .execute()
        )
        if not existing.data:
            return False
        breakdown = existing.data[0].get("priority_breakdown")
        if breakdown is None:
            breakdown = {}
        elif not isinstance(breakdown, dict):
            raise ValueError("Stored priority breakdown must be a JSON object")
        else:
            breakdown = dict(breakdown)
        breakdown["severity_evidence"] = {
            "reason": reason,
            "mismatch": mismatch,
            "image_quality": image_quality,
        }
        response = (
            self._client.table("GovtReport")
            .update(
                {
                    "severity_score": severity_score,
                    "severity_level": severity_level,
                    "severity_confidence": confidence,
                    "priority_breakdown": breakdown,
                }
            )
            .eq("report_id", report_id)
            .is_("severity_confidence", "null")
            .select("report_id")
            .execute()
        )
        return bool(response.data)

    def get_priority_population(
        self,
        department_id: int,
        district_id: int,
    ) -> list[tuple[ReportForRouting, GovtReportForRouting]]:
        govt_rows = []
        offset = 0
        while True:
            govt_response = (
                self._client.table("GovtReport")
                .select(
                    "report_id, department_id, department_confidence, "
                    "department_model_version, district_id, latitude, longitude, "
                    "location, status, reporter_count, severity_score, severity_level, "
                    "severity_confidence, priority_breakdown, priority_score_state, "
                    "priority_score_district, priority_confidence_state, "
                    "priority_confidence_district, priority_model_version_state, "
                    "priority_model_version_district, priority_calculated_at"
                )
                .eq("department_id", department_id)
                .eq("district_id", district_id)
                .neq("status", "Completed")
                .order("report_id")
                .range(offset, offset + _PRIORITY_PAGE_SIZE - 1)
                .execute()
            )
            govt_rows.extend(govt_response.data)
            if len(govt_response.data) < _PRIORITY_PAGE_SIZE:
                break
            offset += _PRIORITY_PAGE_SIZE

        govt_by_id = {
            row["report_id"]: GovtReportForRouting.model_validate(row)
            for row in govt_rows
        }
        if not govt_by_id:
            return []
        user_by_id = {}
        report_ids = list(govt_by_id)
        for offset in range(0, len(report_ids), _PRIORITY_USER_ID_BATCH_SIZE):
            user_response = (
                self._client.table("UserReport")
                .select(
                    'id, "Issue Type", "Description", "MoreDetail", district_id, '
                    "location_address, issue_id, image_urls, latitude, longitude, "
                    "created_at, status"
                )
                .in_(
                    "id",
                    report_ids[
                        offset : offset + _PRIORITY_USER_ID_BATCH_SIZE
                    ],
                )
                .execute()
            )
            user_by_id.update(
                {
                    row["id"]: ReportForRouting.model_validate(row)
                    for row in user_response.data
                }
            )
        return [
            (
                user_by_id[report_id],
                govt_report,
            )
            for report_id, govt_report in govt_by_id.items()
            if report_id in user_by_id
        ]

    def save_priority(
        self,
        report_id: str,
        assessment: PriorityAssessment,
        model_version: str,
    ) -> bool:
        breakdown = {
            **(
                {
                    "severity_evidence": assessment.severity_evidence.model_dump(
                        mode="json"
                    )
                }
                if assessment.severity_evidence is not None
                else {}
            ),
            "state": {
                "score": assessment.state_score,
                "explanation": assessment.state_explanation,
                "factors": [
                    factor.model_dump(mode="json")
                    for factor in assessment.state_factors
                ],
            },
            "district": {
                "score": assessment.district_score,
                "rank": assessment.district_rank,
                "count": assessment.district_count,
                "explanation": assessment.district_explanation,
            },
        }
        response = (
            self._client.table("GovtReport")
            .update(
                {
                    "priority_score_state": assessment.state_score,
                    "priority_score_district": assessment.district_score,
                    "priority_confidence_state": assessment.state_confidence,
                    "priority_confidence_district": assessment.district_confidence,
                    "priority_model_version_state": model_version,
                    "priority_model_version_district": model_version,
                    "priority_breakdown": breakdown,
                    "priority_calculated_at": datetime.now(timezone.utc).isoformat(),
                }
            )
            .eq("report_id", report_id)
            .select("report_id")
            .execute()
        )
        return bool(response.data)

    @staticmethod
    def _storage_object_path(image_url: str, bucket_name: str) -> str | None:
        parsed = urlsplit(image_url)
        if parsed.scheme:
            settings = get_settings()
            project_host = urlsplit(str(settings.supabase_url)).netloc
            if parsed.netloc != project_host:
                return None
            marker = "/storage/v1/object/"
            if marker not in parsed.path:
                return None
            storage_path = parsed.path.split(marker, maxsplit=1)[1]
            parts = storage_path.split("/", maxsplit=2)
            if len(parts) != 3 or parts[1] != bucket_name:
                return None
            return unquote(parts[2])

        path = unquote(image_url).lstrip("/")
        if path.startswith(f"{bucket_name}/"):
            path = path[len(bucket_name) + 1 :]
        return path or None

@lru_cache
def get_repository() -> SupabaseRepository:
    settings = get_settings()
    client = create_client(
        str(settings.supabase_url),
        settings.supabase_service_role_key.get_secret_value(),
    )
    return SupabaseRepository(client)
