from functools import lru_cache

from fastapi import FastAPI

from app.agents.routing import RoutingAgent
from app.agents.duplicate import DuplicateAgent
from app.agents.location import LocationAgent
from app.agents.priority import PriorityAgent
from app.agents.severity import SeverityAgent
from app.config import Settings, get_settings
from app.db import get_repository
from app.llm import (
    GeminiDuplicateModel,
    GeminiLocationModel,
    GeminiRoutingModel,
    GeminiSeverityModel,
)
from app.pipeline import ReportPipeline
app = FastAPI(title="Nagar Seva AI", version="0.1.0")


@lru_cache
def get_pipeline() -> tuple[ReportPipeline, Settings]:
    settings = get_settings()
    repository = get_repository()
    routing_model = GeminiRoutingModel(
        api_key=settings.gemini_routing_api_key.get_secret_value(),
        model_name=settings.gemini_routing_model,
    )
    duplicate_model_key = (
        settings.gemini_duplicate_api_key.get_secret_value()
        if settings.gemini_duplicate_api_key
        else settings.gemini_routing_api_key.get_secret_value()
    )
    severity_model_key = (
        settings.gemini_severity_api_key.get_secret_value()
        if settings.gemini_severity_api_key
        else settings.gemini_routing_api_key.get_secret_value()
    )
    location_model_key = (
        settings.gemini_location_api_key.get_secret_value()
        if settings.gemini_location_api_key
        else settings.gemini_routing_api_key.get_secret_value()
    )
    routing_agent = RoutingAgent(
        repository=repository,
        model=routing_model,
        model_version=settings.routing_model_version,
        low_confidence_threshold=settings.routing_low_confidence_threshold,
        govt_report_wait_attempts=settings.govt_report_wait_attempts,
        govt_report_wait_seconds=settings.govt_report_wait_seconds,
    )
    duplicate_agent = DuplicateAgent(
        repository=repository,
        model=GeminiDuplicateModel(
            api_key=duplicate_model_key,
            model_name=settings.gemini_duplicate_model,
        ),
        radius_meters=settings.duplicate_radius_meters,
        window_days=settings.duplicate_window_days,
        confidence_threshold=settings.duplicate_threshold,
        max_candidates=settings.duplicate_max_candidates,
    )
    severity_agent = SeverityAgent(
        repository=repository,
        model=GeminiSeverityModel(
            api_key=severity_model_key,
            model_name=settings.gemini_severity_model,
        ),
    )
    priority_agent = PriorityAgent(
        repository=repository,
        model_version=settings.priority_model_version,
        age_horizon_days=settings.priority_age_horizon_days,
        weights={
            "severity": settings.priority_severity_weight,
            "age": settings.priority_age_weight,
            "reporters": settings.priority_reporter_weight,
            "issue_risk": settings.priority_issue_risk_weight,
            "reopened": settings.priority_reopened_weight,
        },
    )
    return (
        ReportPipeline(
            repository=repository,
            settings=settings,
            location_agent=LocationAgent(
                mismatch_threshold_meters=settings.location_mismatch_meters,
                model=GeminiLocationModel(
                    api_key=location_model_key,
                    model_name=settings.gemini_location_model,
                ),
            ),
            routing_agent=routing_agent,
            duplicate_agent=duplicate_agent,
            severity_agent=severity_agent,
            priority_agent=priority_agent,
        ),
        settings,
    )


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
