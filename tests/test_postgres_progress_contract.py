from utils.postgres_progress_tracker import PostgresProgressTracker


def test_progress_tracker_contract_is_present():
    for name in ("add_practice", "add_snapshot", "get_progress", "get_wrongbook"):
        assert callable(getattr(PostgresProgressTracker, name))
