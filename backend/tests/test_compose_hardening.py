from pathlib import Path

import yaml

# X.4.4: the dev compose file must not expose Postgres beyond this machine, and must not fall back to a
# known password. Docker isn't available in the test environment, so this checks the file itself.

COMPOSE = Path(__file__).resolve().parents[2] / "docker-compose.yml"


def _compose() -> dict:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))


def test_postgres_is_published_on_loopback_only():
    ports = _compose()["services"]["db"]["ports"]
    assert ports == ["127.0.0.1:5432:5432"]


def test_password_has_no_known_fallback():
    text = COMPOSE.read_text(encoding="utf-8")
    assert "change-me" not in text
    assert "POSTGRES_PASSWORD:?" in text


def test_every_service_that_uses_the_password_requires_it():
    services = _compose()["services"]
    for name in ("db", "web", "worker"):
        env = services[name].get("environment", {})
        password_entries = [value for value in env.values() if "POSTGRES_PASSWORD" in str(value)]
        if name == "db":
            assert env["POSTGRES_PASSWORD"].startswith("${POSTGRES_PASSWORD:?")
        else:
            assert password_entries, f"{name} should build its DATABASE_URL from POSTGRES_PASSWORD"
            assert all(":?" in str(value) for value in password_entries), name


def test_web_is_published_on_loopback_only():
    ports = _compose()["services"]["web"]["ports"]
    assert ports == ["127.0.0.1:8000:8080"]

LOCAL_COMPOSE = Path(__file__).resolve().parents[2] / "docker-compose.local.yml"


def test_local_compose_routes_web_and_worker_to_owner_selected_ollama_model():
    lines = LOCAL_COMPOSE.read_text(encoding="utf-8").splitlines()
    assert lines.count("      LOCAL_LLM_API_BASE_URL: http://host.docker.internal:11434/v1") == 2
    assert lines.count("      LOCAL_LLM_MODEL: qwen2.5:latest") == 2
    assert lines.count("      EXTRACTION_LOCAL_LLM_MODEL: qwen2.5:latest") == 2


def test_a_worker_that_refuses_to_start_is_restarted():
    # The worker exits while the schema is missing or behind; without this it stays down after the migration.
    assert _compose()["services"]["worker"]["restart"] == "unless-stopped"
