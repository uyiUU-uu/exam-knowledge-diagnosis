"""Stable practice event identity for retrying a homework answer set."""
import hashlib
import json

from fastapi import HTTPException
from utils.student_id import parse_student_id


def homework_submission_id(hw_id, student_id, question_id, answers):
    """Same answers reuse evidence; an edited answer set starts new evidence.

    Duration is deliberately excluded: a network retry must not add study time.
    No answers or student identifiers are embedded in the resulting short ID.
    """
    try:
        student = str(parse_student_id(student_id))
    except HTTPException:
        student = str(student_id)
    identity = ["homework-v1", str(hw_id), student, str(question_id), answers]
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return "homework:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()
