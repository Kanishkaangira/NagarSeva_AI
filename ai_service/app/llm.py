import json
import re
import time
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from typing import Protocol

from google import genai
from google.genai import errors, types
from PIL import Image, UnidentifiedImageError

from app.schemas import (
    DepartmentOption,
    DuplicateCandidate,
    DuplicateModelOutput,
    LocationModelOutput,
    ReportForRouting,
    RoutingModelOutput,
    SeverityModelOutput,
)

_EMAIL_PATTERN = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
_PHONE_PATTERN = re.compile(r"(?<!\w)(?:\+?\d[\d\s().-]{8,}\d)(?!\w)")
_TRANSIENT_API_CODES = {429, 500, 502, 503, 504}
_PROMPT_DIRECTORY = Path(__file__).resolve().parent / "prompts"


class RoutingModel(Protocol):
    def classify(
        self,
        report: ReportForRouting,
        district_name: str | None,
        departments: list[DepartmentOption],
    ) -> RoutingModelOutput: ...


class LocationModel(Protocol):
    def extract(
        self,
        report: ReportForRouting,
        image_data: list[bytes],
    ) -> LocationModelOutput: ...


def _structured_response(
    client: genai.Client,
    model_name: str,
    prompt: str,
    output_schema: type[RoutingModelOutput]
    | type[DuplicateModelOutput]
    | type[SeverityModelOutput]
    | type[LocationModelOutput],
    image_data: list[bytes] | None = None,
) -> (
    RoutingModelOutput
    | DuplicateModelOutput
    | SeverityModelOutput
    | LocationModelOutput
):
    contents: list[str | types.Part] = [prompt]
    for data in image_data or []:
        contents.append(types.Part.from_bytes(data=data, mime_type="image/jpeg"))

    for attempt in range(3):
        try:
            response = client.models.generate_content(
                model=model_name,
                contents=contents,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=output_schema,
                    temperature=0,
                ),
            )
            if isinstance(response.parsed, output_schema):
                return response.parsed
            if isinstance(response.parsed, dict):
                return output_schema.model_validate(response.parsed)
            if response.text:
                return output_schema.model_validate_json(response.text)
            raise ValueError("Gemini returned no structured result")
        except errors.APIError as exc:
            if exc.code not in _TRANSIENT_API_CODES or attempt == 2:
                raise
            time.sleep(0.5 * (2**attempt))
    raise RuntimeError("Gemini retries exhausted")


def _prepare_image(data: bytes) -> bytes | None:
    try:
        with Image.open(BytesIO(data)) as image:
            image_format = image.format
            width, height = image.size
            if width <= 0 or height <= 0 or width * height > 20_000_000:
                return None
            if image_format not in {"JPEG", "PNG", "WEBP"}:
                return None
            image.thumbnail((1024, 1024))
            prepared = image.convert("RGB")
    except (OSError, UnidentifiedImageError, Image.DecompressionBombError):
        return None
    output = BytesIO()
    prepared.save(output, format="JPEG", quality=85, optimize=True)
    return output.getvalue()


@lru_cache
def _prompt_template(name: str) -> str:
    return (_PROMPT_DIRECTORY / name).read_text(encoding="utf-8")


def _redact_contact_details(value: str | None) -> str:
    if not value:
        return ""
    without_emails = _EMAIL_PATTERN.sub("[redacted email]", value)
    return _PHONE_PATTERN.sub("[redacted phone]", without_emails)


def _make_prompt(
    report: ReportForRouting,
    district_name: str | None,
    departments: list[DepartmentOption],
) -> str:
    department_data = [
        {
            "code": department.code,
            "name": department.name,
            "external": department.is_external,
        }
        for department in departments
    ]
    report_data = {
        "issue_type": _redact_contact_details(report.issue_type),
        "description": _redact_contact_details(report.description),
        "more_detail": _redact_contact_details(report.more_detail),
        "district": district_name,
    }
    return _prompt_template("router-v1.txt").format(
        departments=json.dumps(department_data, ensure_ascii=False),
        complaint=json.dumps(report_data, ensure_ascii=False),
    )


class GeminiRoutingModel:
    def __init__(self, api_key: str, model_name: str) -> None:
        self._client = genai.Client(api_key=api_key)
        self._model_name = model_name

    def classify(
        self,
        report: ReportForRouting,
        district_name: str | None,
        departments: list[DepartmentOption],
    ) -> RoutingModelOutput:
        prompt = _make_prompt(report, district_name, departments)
        result = _structured_response(
            self._client,
            self._model_name,
            prompt,
            RoutingModelOutput,
        )
        if not isinstance(result, RoutingModelOutput):
            raise TypeError("Gemini returned the wrong routing response type")
        return result


class GeminiLocationModel:
    def __init__(self, api_key: str, model_name: str) -> None:
        self._client = genai.Client(api_key=api_key)
        self._model_name = model_name

    def extract(
        self,
        report: ReportForRouting,
        image_data: list[bytes],
    ) -> LocationModelOutput:
        prepared_images = [
            prepared
            for image in image_data
            if (prepared := _prepare_image(image)) is not None
        ]
        if not prepared_images:
            return LocationModelOutput(
                location_text="",
                latitude="",
                longitude="",
                confidence=0,
            )
        prompt = _prompt_template("location-v1.txt").format(
            complaint=json.dumps(
                {
                    "issue_type": _redact_contact_details(report.issue_type),
                    "description": _redact_contact_details(report.description),
                    "district_id": report.district_id,
                },
                ensure_ascii=False,
            )
        )
        result = _structured_response(
            self._client,
            self._model_name,
            prompt,
            LocationModelOutput,
            prepared_images,
        )
        if not isinstance(result, LocationModelOutput):
            raise TypeError("Gemini returned the wrong location response type")
        return result


class GeminiDuplicateModel:
    def __init__(self, api_key: str, model_name: str) -> None:
        self._client = genai.Client(api_key=api_key)
        self._model_name = model_name

    def compare(
        self,
        report: ReportForRouting,
        candidates: list[DuplicateCandidate],
    ) -> DuplicateModelOutput:
        candidate_data = [
            {
                "report_id": candidate.report_id,
                "issue_type": _redact_contact_details(candidate.issue_type),
                "description": _redact_contact_details(candidate.description),
                "more_detail": _redact_contact_details(candidate.more_detail),
                "created_at": candidate.created_at.isoformat(),
            }
            for candidate in candidates
        ]
        prompt = _prompt_template("duplicate-v1.txt").format(
            complaint=json.dumps(
                {
                    "issue_type": _redact_contact_details(report.issue_type),
                    "description": _redact_contact_details(report.description),
                    "more_detail": _redact_contact_details(report.more_detail),
                    "district_id": report.district_id,
                },
                ensure_ascii=False,
            ),
            candidates=json.dumps(candidate_data, ensure_ascii=False),
        )
        result = _structured_response(
            self._client,
            self._model_name,
            prompt,
            DuplicateModelOutput,
        )
        if not isinstance(result, DuplicateModelOutput):
            raise TypeError("Gemini returned the wrong duplicate response type")
        return result


class GeminiSeverityModel:
    def __init__(self, api_key: str, model_name: str) -> None:
        self._client = genai.Client(api_key=api_key)
        self._model_name = model_name

    def assess(
        self,
        report: ReportForRouting,
        category: str | None,
        image_data: list[bytes],
    ) -> SeverityModelOutput:
        prepared_images = [
            prepared
            for image in image_data
            if (prepared := _prepare_image(image)) is not None
        ]
        prompt = _prompt_template("severity-v2.txt").format(
            complaint=json.dumps(
                {
                    "issue_type": _redact_contact_details(report.issue_type),
                    "category": category or "unknown",
                    "description": _redact_contact_details(report.description),
                    "more_detail": _redact_contact_details(report.more_detail),
                    "district_id": report.district_id,
                    "has_images": bool(prepared_images),
                },
                ensure_ascii=False,
            )
        )
        result = _structured_response(
            self._client,
            self._model_name,
            prompt,
            SeverityModelOutput,
            prepared_images,
        )
        if not isinstance(result, SeverityModelOutput):
            raise TypeError("Gemini returned the wrong severity response type")
        return result
