"""PostgreSQL 版批改记录仓储，与 GradeStore 的核心读写接口兼容。"""
from __future__ import annotations
import json
import threading
from functools import wraps
from datetime import datetime


def _serialized(method):
    @wraps(method)
    def call(self, *args, **kwargs):
        with self._lock:
            try:
                return method(self, *args, **kwargs)
            except Exception:
                self._conn.rollback()
                raise
    return call


class PostgresGradeStore:
    def __init__(self, database_url: str):
        import psycopg
        self._conn = psycopg.connect(database_url)
        self._lock = threading.RLock()

    def _student(self, sid: str):
        with self._conn.cursor() as cur:
            cur.execute("INSERT INTO students(student_id) VALUES (%s) ON CONFLICT(student_id) DO NOTHING", (str(sid),))

    def _lock_exam(self, student_id, session_id):
        # Serializes the logical exam even before a report row exists. All
        # writers use this key so a new regrade cannot replace a row mid-update.
        key = json.dumps(['grade-report', str(student_id), session_id])
        with self._conn.cursor() as cur:
            cur.execute('SELECT pg_advisory_xact_lock(hashtextextended(current_schema() || %s,0))', (key,))

    def _mutation_entry(self, student_id, session_id):
        return self._exact_entry(student_id, session_id, for_update=True)

    def _exact_entry(self, student_id, session_id, *, for_update=False):
        with self._conn.cursor() as cur:
            cur.execute('SELECT report FROM grade_reports WHERE student_id=%s '
                        'AND session_id IS NOT DISTINCT FROM %s ORDER BY created_at DESC,id DESC LIMIT 1'
                        + (' FOR UPDATE' if for_update else ''),
                        (str(student_id), session_id))
            row = cur.fetchone()
        return row[0] if row else None

    @_serialized
    def get_exam_exact(self, student_id, session_id):
        """Read one exact session; None selects only legacy no-session reports."""
        return self._exact_entry(student_id, session_id)

    @_serialized
    def save_exam(self, student_id, raw, session_id=None):
        self._lock_exam(student_id, session_id)
        entry = dict(raw)
        entry.update({"student_id": str(student_id), "session_id": session_id,
                      "timestamp": datetime.now().isoformat(timespec="microseconds")})
        self._student(student_id)
        with self._conn.cursor() as cur:
            cur.execute("INSERT INTO grade_reports(student_id,session_id,created_at,llm_available,report) VALUES (%s,%s,%s,%s,%s)",
                        (str(student_id), session_id, entry["timestamp"], bool(raw.get("llm_available")), json.dumps(entry, ensure_ascii=False)))
        self._conn.commit(); return entry

    @_serialized
    def get_exam(self, student_id, session_id=None):
        query = "SELECT report FROM grade_reports WHERE student_id=%s"
        args = [str(student_id)]
        if session_id is not None: query += " AND session_id=%s"; args.append(session_id)
        query += " ORDER BY created_at DESC,id DESC LIMIT 1"
        with self._conn.cursor() as cur:
            cur.execute(query, args); row = cur.fetchone()
        return row[0] if row else None

    @_serialized
    def get_session_exams(self, session_id):
        with self._conn.cursor() as cur:
            cur.execute("SELECT student_id,report FROM grade_reports WHERE session_id=%s ORDER BY created_at DESC,id DESC", (session_id,))
            rows = cur.fetchall()
        result = {}
        for sid, report in rows: result.setdefault(str(sid), report)
        return result

    @_serialized
    def list_all(self):
        with self._conn.cursor() as cur:
            cur.execute('SELECT student_id,report FROM grade_reports ORDER BY created_at,id')
            rows = cur.fetchall()
        result = {}
        for sid, report in rows:
            result.setdefault(str(sid), []).append(report)
        return result

    def list_student_sessions(self, student_id):
        from utils.student_id import parse_student_id
        result = {}
        for sid, entries in self.list_all().items():
            try:
                same = parse_student_id(sid) == parse_student_id(student_id)
            except Exception:
                same = str(sid) == str(student_id)
            if same:
                for entry in reversed(entries):
                    if entry.get('session_id'):
                        result.setdefault(entry['session_id'], entry)
        return list(result.values())

    @_serialized
    def _replace_latest(self, student_id, session_id, entry):
        with self._conn.cursor() as cur:
            cur.execute('UPDATE grade_reports SET report=%s WHERE id=(SELECT id FROM grade_reports '
                        'WHERE student_id=%s AND session_id IS NOT DISTINCT FROM %s '
                        'ORDER BY created_at DESC,id DESC LIMIT 1)',
                        (json.dumps(entry, ensure_ascii=False), str(student_id), session_id))
        self._conn.commit()

    @_serialized
    def record_reassessment(self, student_id, session_id, snapshot):
        self._lock_exam(student_id, session_id)
        entry = self._mutation_entry(student_id, session_id)
        if not entry:
            self._conn.commit()
            return False
        entry.setdefault('reassessments', []).append(snapshot)
        entry['reassessed_at'] = snapshot['created_at']
        self._replace_latest(student_id, session_id, entry)
        return True

    @_serialized
    def apply_practice_result(self, session_id, student_id, kp_id, correct, question_id=None, submission_id=None):
        self._lock_exam(student_id, session_id)
        entry = self._mutation_entry(student_id, session_id)
        if not entry:
            self._conn.commit()
            return None
        if submission_id and submission_id in entry.setdefault('practice_submission_ids', []):
            self._conn.commit()
            return {'duplicate': True, 'kp_id': int(kp_id)}
        slot = entry.setdefault('kp_mastery', {}).setdefault(str(kp_id), {'score': 0.0})
        old = float(slot.get('score', 0.0))
        slot.setdefault('baseline_score', old)
        count = int(slot.get('practice_count', 0))
        alpha = max(0.18, 0.35 / (count + 1))
        slot['score'] = round(old * (1 - alpha) + float(bool(correct)) * alpha, 4)
        slot['practice_count'] = count + 1
        slot['practice_correct'] = int(slot.get('practice_correct', 0)) + int(bool(correct))
        entry['practice_updated_at'] = datetime.now().isoformat(timespec='seconds')
        slot['last_practice'] = {'question_id': question_id, 'correct': bool(correct), 'timestamp': entry['practice_updated_at']}
        if submission_id:
            entry['practice_submission_ids'].append(submission_id)
        self._replace_latest(student_id, session_id, entry)
        return {'kp_id': int(kp_id), 'old_score': old, 'new_score': slot['score'],
                'delta': round(slot['score']-old, 4), 'baseline_score': slot['baseline_score'],
                'practice_count': slot['practice_count'], 'practice_correct': slot['practice_correct']}

    def class_code_failure_stats(self, student_ids=None, session_id=None):
        from utils.grade_store import GradeStore
        proxy = object.__new__(GradeStore)
        proxy.data = {'exams': self.list_all()}
        return GradeStore.class_code_failure_stats(proxy, student_ids, session_id)

    @_serialized
    def apply_review_decision(self, student_id, question_id, verdict, score=None, session_id=None):
        self._lock_exam(student_id, session_id)
        entry = self._mutation_entry(student_id, session_id)
        if not entry:
            self._conn.commit(); return False
        ratio = 1.0 if verdict == "correct" else 0.0 if verdict == "wrong" else float(score or 0)
        hit = False
        for group, field in ((entry.get("objective", {}).get("results", []), "score"), (entry.get("programming", []), "overall"), (entry.get("short_answer", []), "overall")):
            for item in group:
                if item.get("question_id") == question_id:
                    item[field] = ratio * float(item.get("max_score", 1) or 1) if field == "score" else ratio
                    if field == "score": item["correct"] = int(ratio >= .6)
                    item["pending"] = False; item["needs_review"] = False; hit = True
        entry["needs_review"] = [x for x in entry.get("needs_review", []) if x.get("question_id") != question_id]
        if not hit:
            self._conn.commit(); return False
        from utils.grade_store import GradeStore
        GradeStore._refresh_review_mastery(entry, question_id, ratio)
        self._replace_latest(student_id, session_id, entry); return True


def create_grade_store(database_url: str):
    return PostgresGradeStore(database_url)
