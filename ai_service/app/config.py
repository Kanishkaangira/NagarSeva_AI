from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, AnyHttpUrl, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPOSITORY_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=REPOSITORY_ROOT / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    supabase_url: AnyHttpUrl
    supabase_service_role_key: SecretStr
    gemini_routing_api_key: SecretStr
    gemini_duplicate_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "GEMINI_DUPLICATE_API_KEY",
            "GEMINI_ROUTING_API_KEY2",
        ),
    )
    gemini_severity_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "GEMINI_SEVERITY_API_KEY",
            "GEMINI_ROUTING_API_KEY3",
        ),
    )
    gemini_location_api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices(
            "GEMINI_LOCATION_API_KEY",
            "GEMINI_ROUTING_API_KEY4",
        ),
    )
    gemini_routing_model: str = "gemini-3.8-flash"
    gemini_duplicate_model: str = "gemini-3.8-flash"
    gemini_severity_model: str = "gemini-3.8-flash"
    gemini_location_model: str = "gemini-3.8-flash"
    routing_model_version: str = "router-v1.0"
    duplicate_model_version: str = "duplicate-v1.0"
    severity_model_version: str = "severity-v2.0"
    priority_model_version: str = "priority-v1.0"
    routing_low_confidence_threshold: float = Field(default=0.70, ge=0, le=1)
    duplicate_threshold: float = Field(default=0.90, ge=0, le=1)
    duplicate_radius_meters: float = Field(default=50, gt=0, le=500)
    duplicate_window_days: int = Field(default=90, ge=1, le=730)
    duplicate_max_candidates: int = Field(default=250, ge=1, le=2000)
    location_mismatch_meters: float = Field(default=20, gt=0, le=5000)
    max_images: int = Field(default=3, ge=0, le=10)
    report_image_bucket: str = "user-reports"
    priority_age_horizon_days: int = Field(default=90, ge=1, le=3650)
    priority_severity_weight: float = Field(default=0.55, ge=0, le=1)
    priority_age_weight: float = Field(default=0.20, ge=0, le=1)
    priority_reporter_weight: float = Field(default=0.15, ge=0, le=1)
    priority_issue_risk_weight: float = Field(default=0.05, ge=0, le=1)
    priority_reopened_weight: float = Field(default=0.05, ge=0, le=1)
    govt_report_wait_attempts: int = Field(default=5, ge=1, le=20)
    govt_report_wait_seconds: float = Field(default=0.5, gt=0, le=5)

    @model_validator(mode="after")
    def validate_priority_weights(self) -> "Settings":
        weights = (
            self.priority_severity_weight,
            self.priority_age_weight,
            self.priority_reporter_weight,
            self.priority_issue_risk_weight,
            self.priority_reopened_weight,
        )
        if abs(sum(weights) - 1.0) > 0.0001:
            raise ValueError("Priority weights must add up to 1.0")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
