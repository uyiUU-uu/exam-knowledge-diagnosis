"""用于重试作业作答集的稳定练习事件标识。"""
import hashlib
import json

from fastapi import HTTPException
from utils.student_id import parse_student_id


def homework_submission_id(hw_id, student_id, question_id, answers):
    """相同作答复用同一证据；修改作答则开启新证据，时长不参与标识。"""
    try:
        student = str(parse_student_id(student_id))
    except HTTPException:
        student = str(student_id)
    identity = ["homework-v1", str(hw_id), student, str(question_id), answers]
    encoded = json.dumps(identity, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)
    return "homework:" + hashlib.sha256(encoded.encode("utf-8")).hexdigest()
