"""The live verifier must opt in to a disposable target before any connection."""
import copy
import threading
from types import SimpleNamespace

import pytest

from tools.verify_postgres import cleanup_owned_schema, isolated_url, main, validate_test_url
from utils.postgres_exam_sessions import PostgresExamSessionStore
from utils.postgres_homework_manager import PostgresHomeworkManager
from utils.postgres_progress_tracker import PostgresProgressTracker


@pytest.mark.parametrize("url", [
    "", "postgresql://tester:secret@127.0.0.1:5432/production",
    "postgresql://tester:secret@127.0.0.1:5432/postgres",
    "postgresql://tester:secret@db.example:5432/c_exam_test_abcdefgh",
    "postgresql://tester:secret@192.168.1.10:5432/c_exam_test_abcdefgh",
    "postgresql://tester:secret@127.0.0.1/c_exam_test_abcdefgh",
    "postgresql://127.0.0.1:5432/c_exam_test_abcdefgh",
    "postgresql://tester:secret@127.0.0.1:5432/c_exam_test_short",
    "postgresql://tester:secret@127.0.0.1:5432/c_exam_test_abcdefgh?options=-csearch_path=public",
    "postgresql://tester:secret@127.0.0.1:5432/c_exam_test_abcdefgh#public",
    "postgresql://tester:secret@127.0.0.1:5432/c_exam_test_abcdefgh%2fpublic",
    "postgresql://tester:secret@127.0.0.1:invalid/c_exam_test_abcdefgh",
    "sqlite:///c_exam_test_abcdefgh",
])
def test_verifier_rejects_non_dedicated_or_user_controlled_targets(url):
    with pytest.raises(ValueError):
        validate_test_url(url)


def test_verifier_requires_explicit_url_even_with_production_environment(monkeypatch):
    monkeypatch.setenv("DATABASE_URL", "postgresql://production@127.0.0.1:5432/production")
    with pytest.raises(SystemExit) as error:
        main([])
    assert error.value.code == 2


def test_verifier_generated_search_path_excludes_public():
    from urllib.parse import parse_qs, urlsplit
    schema = "codex_verify_" + "a" * 32
    url = isolated_url("postgresql://tester:secret@127.0.0.1:55432/c_exam_test_abcdefgh", schema)
    options = parse_qs(urlsplit(url).query)["options"][0]
    assert f"search_path={schema},pg_catalog" in options
    assert "public" not in options
    assert "statement_timeout=30000" in options


@pytest.mark.parametrize("schema", ["public", "student_data", "codex_verify_abc", "codex_verify_" + "a" * 32 + ";DROP SCHEMA public"])
def test_schema_cannot_be_supplied_or_injected(schema):
    with pytest.raises(ValueError):
        isolated_url("postgresql://tester:secret@127.0.0.1:55432/c_exam_test_abcdefgh", schema)


@pytest.mark.parametrize("schema,marker,created", [
    ("public", "codex-postgres-acceptance:public", True),
    ("codex_verify_" + "a" * 32, "wrong marker", True),
    ("codex_verify_" + "a" * 32, "codex-postgres-acceptance:codex_verify_" + "a" * 32, False),
])
def test_cleanup_refuses_schema_not_created_by_this_invocation(schema, marker, created):
    class NoConnection:
        def rollback(self):
            raise AssertionError("Must reject before touching the connection")
    with pytest.raises(ValueError):
        cleanup_owned_schema(NoConnection(), schema, marker, created=created)


class Cursor:
    def __init__(self, connection):
        self.connection = connection
    def __enter__(self):
        return self
    def __exit__(self, *args):
        pass
    def execute(self, query, args=()):
        self.connection.queries.append(query)
        if self.connection.fail:
            self.connection.fail = False
            raise RuntimeError("synthetic SQL failure")
        if query.startswith("UPDATE homeworks"):
            import json
            self.connection.row = json.loads(args[0])
    def fetchone(self):
        return (copy.deepcopy(self.connection.row),)
    def fetchall(self):
        return []


class Connection:
    def __init__(self, row=None):
        self.row = row
        self.fail = False
        self.queries = []
        self.commits = self.rollbacks = 0
    def cursor(self):
        return Cursor(self)
    def commit(self):
        self.commits += 1
    def rollback(self):
        self.rollbacks += 1


def test_exam_failed_sql_rolls_back_and_subsequent_create_commits():
    repo = object.__new__(PostgresExamSessionStore)
    repo._lock = threading.RLock()
    repo._conn = Connection()
    repo._conn.fail = True
    with pytest.raises(RuntimeError):
        repo.create("synthetic failed create")
    assert repo._conn.rollbacks == 1 and repo._conn.commits == 0
    assert repo.create("synthetic recovered create", owner_id="tester")["owner_id"] == "tester"
    assert repo._conn.commits == 1


def test_homework_locks_database_row_and_rolls_back_failed_submission():
    repo = object.__new__(PostgresHomeworkManager)
    repo._lock = threading.RLock()
    row = {"id": "HW_acceptance", "question_ids": ["Q001"], "target": "all", "submissions": {}}
    repo.conn = Connection(row)
    def fail_tracker(*args, **kwargs):
        raise RuntimeError("synthetic tracker failure")
    with pytest.raises(RuntimeError):
        repo.submit(row["id"], "S001", {"Q001": "A"}, SimpleNamespace(add_practice=fail_tracker))
    assert repo.conn.rollbacks == 1 and repo.conn.commits == 0
    assert any(query.endswith("FOR UPDATE") for query in repo.conn.queries)
    assert not any(query.startswith("UPDATE homeworks") for query in repo.conn.queries)
    result = repo.submit(row["id"], "S001", {"Q001": "A"}, SimpleNamespace(add_practice=lambda *a, **k: None))
    assert result["score"] == 1 and repo.conn.commits == 1
    assert repo.conn.row["submissions"]["S001"]["score"] == 1


def test_homework_rejects_unserializable_answers_before_recording_practice():
    repo = object.__new__(PostgresHomeworkManager)
    repo._lock = threading.RLock()
    repo.conn = Connection({"id": "HW_acceptance", "question_ids": ["Q001"], "target": "all", "submissions": {}})
    def forbidden_tracker(*args, **kwargs):
        raise AssertionError("Invalid answers must not write practice")
    with pytest.raises(TypeError):
        repo.submit("HW_acceptance", "S001", {"Q001": object()}, SimpleNamespace(add_practice=forbidden_tracker))
    assert repo.conn.rollbacks == 1


def test_wrongbook_query_breaks_same_second_ties_with_inserted_row_id():
    repo = object.__new__(PostgresProgressTracker)
    repo._lock = threading.RLock()
    repo.conn = Connection()
    assert repo.get_wrongbook("S001")["wrong_count"] == 0
    assert "ORDER BY question_id,answered_at DESC,id DESC" in repo.conn.queries[0]
