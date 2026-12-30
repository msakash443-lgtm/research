from pathlib import Path

import pytest
import yaml

# X.4.4: the dev compose file must not expose Postgres beyond this machine, and must not fall back to a
# known password. Docker isn't available in the test environment, so this checks the file itself.

COMPOSE = Path(__file__).resolve().parents[2] / "docker-compose.yml"


def _compose() -> dict:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "service,ports",
    [
        pytest.param("db", ["127.0.0.1:5432:5432"], id="postgres"),
        pytest.param("web", ["127.0.0.1:8000:8080"], id="web"),
    ],
)
def test_a_published_service_port_is_bound_to_loopback_only(service, ports):
    assert _compose()["services"][service]["ports"] == ports


def test_password_has_no_known_fallback():
    text = COMPOSE.read_text(encoding="utf-8")
    assert "change-me" not in text
    assert "POSTGRES_PASSWORD:?" in text


def test_every_service_that_uses_a_database_password_requires_it():
    services = _compose()["services"]
    assert services["db"]["environment"]["POSTGRES_PASSWORD"].startswith("${POSTGRES_PASSWORD:?")
    assert "${POSTGRES_PASSWORD:?" in services["migrate"]["environment"]["DATABASE_URL"]
    for name in ("web", "worker"):
        assert "${POSTGRES_RUNTIME_PASSWORD:?" in services[name]["environment"]["DATABASE_URL"], name


def test_web_and_worker_never_receive_the_schema_owner_password():
    # X.301.1: `env_file: .env` would hand them POSTGRES_PASSWORD, so it is blanked.
    services = _compose()["services"]
    for name in ("web", "worker"):
        env = dict(services[name]["environment"])
        assert env.pop("POSTGRES_PASSWORD") == "", name
        assert not [value for value in env.values() if "${POSTGRES_PASSWORD" in str(value)], name


def test_web_and_worker_wait_for_the_migration_that_grants_their_role():
    services = _compose()["services"]
    for name in ("web", "worker"):
        assert services[name]["depends_on"]["migrate"] == {"condition": "service_completed_successfully"}, name
        role = services["migrate"]["environment"]["DATABASE_RUNTIME_ROLE"]
        assert f"//{role}:" in services[name]["environment"]["DATABASE_URL"], name


LOCAL_COMPOSE = Path(__file__).resolve().parents[2] / "docker-compose.local.yml"


def test_local_compose_routes_web_and_worker_to_owner_selected_ollama_model():
    lines = LOCAL_COMPOSE.read_text(encoding="utf-8").splitlines()
    assert lines.count("      LOCAL_LLM_API_BASE_URL: http://host.docker.internal:11434/v1") == 2
    assert lines.count("      LOCAL_LLM_MODEL: qwen2.5:latest") == 2
    assert lines.count("      EXTRACTION_LOCAL_LLM_MODEL: qwen2.5:latest") == 2


def test_a_worker_that_refuses_to_start_is_restarted():
    # The worker exits while the schema is missing or behind; without this it stays down after the migration.
    assert _compose()["services"]["worker"]["restart"] == "unless-stopped"
