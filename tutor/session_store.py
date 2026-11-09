"""Private, durable tutoring conversations for the single-process deployment."""
import copy
import json
import os
import re
import threading
import uuid
from datetime import datetime, timezone

from tutor.board import ensure_script_board
from tutor.worked_solution import build_worked_solution


def _with_board(session):
    """Adapt saved lessons without rewriting their narration or exam evidence."""
    result = copy.deepcopy(session)
    script = result.get("script")
    if not isinstance(script, dict):
        return result
    steps = script.get("steps", [])
    # Older rule-based lessons already have verified arithmetic. Reuse its
    # board only when the original spoken step matches exactly; never replace
    # a saved lecture or infer a new answer from an unrelated step.
    if (script.get("source") in {"local_rule", "offline_evidence"}
            and isinstance(steps, list)
            and any(isinstance(step, dict) and "board_items" not in step for step in steps)):
        context = result.get("context") or {}
        worked = build_worked_solution({**context, "kp_ids": script.get("kp_ids") or context.get("kp_ids") or []})
        if worked:
            by_script = {step["script"]: step for step in worked["steps"]}
            for step in steps:
                if not isinstance(step, dict) or "board_items" in step:
                    continue
                verified = by_script.get(step.get("script"))
                if verified:
                    step["board_title"] = verified.get("board_title", "")
                    step["board_items"] = copy.deepcopy(verified.get("board_items", []))
    result["script"] = ensure_script_board(script)
    return result


class TutorSessions:
    def __init__(self, directory):
        self.directory = directory
        self.lock = threading.RLock()
        self.busy = set()

    def _path(self, session_id):
        if not re.fullmatch(r"[a-f0-9]{32}", session_id):
            raise ValueError("无效的讲解会话编号")
        return os.path.join(self.directory, session_id + ".json")

    def get(self, session_id):
        with self.lock:
            try:
                with open(self._path(session_id), encoding="utf-8") as source:
                    return _with_board(json.load(source))
            except FileNotFoundError:
                return None

    def save(self, session):
        with self.lock:
            session = _with_board(session)
            os.makedirs(self.directory, exist_ok=True)
            path = self._path(session["id"])
            temporary = path + ".tmp"
            with open(temporary, "w", encoding="utf-8") as target:
                json.dump(session, target, ensure_ascii=False)
            os.replace(temporary, path)

    def create(self, owner, context, script, exercises=None):
        session = {"id": uuid.uuid4().hex, "owner": str(owner),
                   "created_at": datetime.now(timezone.utc).isoformat(),
                   "context": copy.deepcopy(context), "script": script,
                   "exercises": copy.deepcopy(exercises or []), "messages": []}
        session = _with_board(session)
        self.save(session)
        return session

    def list_for(self, owner):
        with self.lock:
            if not os.path.isdir(self.directory):
                return []
            sessions = []
            for filename in os.listdir(self.directory):
                if not re.fullmatch(r"[a-f0-9]{32}\.json", filename):
                    continue
                try:
                    item = self.get(filename[:-5])
                    if item and item["owner"] == str(owner):
                        context = item["context"]
                        sessions.append({"id": item["id"], "created_at": item["created_at"],
                                         "question_text": context["question_text"][:100],
                                         "student_id": context.get("student_id"),
                                         "message_count": len(item["messages"])})
                except (OSError, ValueError, KeyError):
                    continue
            return sorted(sessions, key=lambda x: x["created_at"], reverse=True)[:30]

    def begin(self, session_id):
        with self.lock:
            if session_id in self.busy:
                return False
            self.busy.add(session_id)
            return True

    def end(self, session_id):
        with self.lock:
            self.busy.discard(session_id)


sessions = TutorSessions(os.environ.get("TUTOR_SESSION_DIR") or os.path.join(
    os.path.dirname(os.path.dirname(__file__)), "data", "tutor_sessions"))
