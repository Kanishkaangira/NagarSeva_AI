from io import BytesIO

from PIL import Image

from app import llm
from app.llm import GeminiSeverityModel, _make_prompt, _prepare_image
from app.schemas import (
    DepartmentOption,
    DuplicateModelOutput,
    LocationModelOutput,
    ReportForRouting,
    RoutingModelOutput,
    SeverityModelOutput,
)


def test_prompt_redacts_contact_details() -> None:
    report = ReportForRouting(
        id="report-1",
        **{
            "Issue Type": "Road damage",
            "Description": "Contact test@example.invalid or 555-010-0000.",
        },
    )
    department = DepartmentOption(
        id=1,
        code="PWD_BR",
        name="Public Works Department",
        is_external=False,
    )

    prompt = _make_prompt(report, "Rewari", [department])

    assert "test@example.invalid" not in prompt
    assert "555-010-0000" not in prompt
    assert "[redacted email]" in prompt
    assert "[redacted phone]" in prompt


def test_prepare_image_resizes_and_normalizes_supported_image() -> None:
    source = BytesIO()
    Image.new("RGB", (1600, 800), color="red").save(source, format="PNG")

    prepared = _prepare_image(source.getvalue())

    assert prepared is not None
    with Image.open(BytesIO(prepared)) as image:
        assert image.format == "JPEG"
        assert image.size == (1024, 512)


def test_prepare_image_skips_invalid_image() -> None:
    assert _prepare_image(b"not an image") is None


def test_severity_model_uses_report_text_and_photo_in_its_assessment(monkeypatch) -> None:
    source = BytesIO()
    Image.new("RGB", (64, 64), color="red").save(source, format="PNG")
    report = ReportForRouting(
        id="report-1",
        **{
            "Issue Type": "Road damage",
            "Description": "A deep pothole is blocking part of the road.",
        },
    )
    captured: dict[str, object] = {}

    monkeypatch.setattr(llm.genai, "Client", lambda **_: object())

    def capture_request(client, model_name, prompt, output_schema, image_data):
        captured["prompt"] = prompt
        captured["image_data"] = image_data
        return SeverityModelOutput(
            severity_score=75,
            confidence=0.9,
            reason="The photo shows a deep pothole.",
            mismatch=False,
            image_quality="ok",
        )

    monkeypatch.setattr(llm, "_structured_response", capture_request)
    model = GeminiSeverityModel("test-key", "test-model")

    result = model.assess(report, "Road damage", [source.getvalue()])

    assert result.severity_score == 75
    assert "A deep pothole is blocking part of the road." in captured["prompt"]
    assert "Do not invent damage details" in captured["prompt"]
    assert len(captured["image_data"]) == 1


def test_gemini_response_schemas_omit_unsupported_additional_properties() -> None:
    schemas = (
        RoutingModelOutput,
        DuplicateModelOutput,
        SeverityModelOutput,
        LocationModelOutput,
    )

    for model in schemas:
        assert "additionalProperties" not in model.model_json_schema()
    assert set(LocationModelOutput.model_json_schema()["required"]) == {
        "location_text",
        "latitude",
        "longitude",
        "confidence",
    }
