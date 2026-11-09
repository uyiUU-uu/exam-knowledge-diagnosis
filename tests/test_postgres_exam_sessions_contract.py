from utils.postgres_exam_sessions import PostgresExamSessionStore


def test_exam_session_store_contract_is_present():
    for name in ("create", "get", "list", "set_status"):
        assert callable(getattr(PostgresExamSessionStore, name))
