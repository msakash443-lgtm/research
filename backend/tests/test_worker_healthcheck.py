import pytest

import app.worker_healthcheck as worker_healthcheck


@pytest.mark.parametrize(
    ("worker_alive", "database_ready", "expected"),
    [(True, True, 0), (False, True, 1), (True, False, 1), (False, False, 1)],
)
def test_worker_health_requires_a_live_worker_process_and_database(
    monkeypatch, worker_alive, database_ready, expected
):
    monkeypatch.setattr(worker_healthcheck, "worker_process_alive", lambda: worker_alive)
    monkeypatch.setattr(worker_healthcheck, "database_available", lambda: database_ready)

    assert worker_healthcheck.main() == expected
