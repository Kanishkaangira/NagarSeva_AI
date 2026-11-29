from app.config import Settings


def test_numbered_gemini_keys_map_to_duplicate_and_severity(monkeypatch) -> None:
    monkeypatch.setenv("SUPABASE_URL", "https://example.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_ROLE_KEY", "test-service-key")
    monkeypatch.setenv("GEMINI_ROUTING_API_KEY", "test-routing-key")
    monkeypatch.setenv("GEMINI_ROUTING_API_KEY2", "test-duplicate-key")
    monkeypatch.setenv("GEMINI_ROUTING_API_KEY3", "test-severity-key")
    monkeypatch.setenv("GEMINI_ROUTING_API_KEY4", "test-location-key")

    settings = Settings(_env_file=None)

    assert settings.gemini_routing_api_key.get_secret_value() == "test-routing-key"
    assert settings.gemini_duplicate_api_key.get_secret_value() == "test-duplicate-key"
    assert settings.gemini_severity_api_key.get_secret_value() == "test-severity-key"
    assert settings.gemini_location_api_key.get_secret_value() == "test-location-key"
