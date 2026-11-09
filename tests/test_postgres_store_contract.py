"""不连接真实数据库；保证生产仓储暴露 JSON 版所需的核心业务契约。"""
from utils.postgres_grade_store import PostgresGradeStore


def test_grade_store_contract_is_present():
    for name in ("save_exam", "get_exam", "get_session_exams", "apply_review_decision"):
        assert callable(getattr(PostgresGradeStore, name))


def test_two_regrades_in_same_second_do_not_conflict_with_timestamp_unique_key(monkeypatch):
    import sys
    from datetime import datetime
    from types import SimpleNamespace
    from utils import postgres_grade_store
    stamps = iter((datetime(2026, 10, 9, 12, 0, 0, 100000), datetime(2026, 10, 9, 12, 0, 0, 200000)))
    monkeypatch.setattr(postgres_grade_store, 'datetime', SimpleNamespace(now=lambda: next(stamps)))
    keys = set()
    class Cursor:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def execute(self, query, args):
            if query.startswith('INSERT INTO grade_reports'):
                key = tuple(args[:3])
                if key in keys:
                    raise RuntimeError('duplicate student/session/created_at')
                keys.add(key)
    connection = SimpleNamespace(cursor=Cursor, commit=lambda: None, rollback=lambda: None)
    monkeypatch.setitem(sys.modules, 'psycopg', SimpleNamespace(connect=lambda url: connection))
    store = PostgresGradeStore('isolated-test')
    first = store.save_exam('S001', {'objective': {'results': []}}, 'same-exam')
    second = store.save_exam('S001', {'objective': {'results': []}}, 'same-exam')
    assert len(keys) == 2
    assert first['timestamp'] < second['timestamp']
