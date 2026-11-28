from io import BytesIO

from PIL import Image

from app.llm import _make_prompt, _prepare_image
from app.schemas import DepartmentOption, ReportForRouting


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
