# Minimal grading.py with only essential functions
"""
Grading & Exam routes
"""
from typing import Optional, List, Dict, Any
from fastapi import APIRouter, Depends, Path, HTTPException, Body, File, UploadFile, Query, Request
from pydantic import BaseModel
import numpy as np
from datetime import datetime
import json
import io
import csv
import uuid
import threading
import re
import os

router = APIRouter(prefix="/api", tags=["Grading & Exam"])

# Dependencies
def get_kg(request): return request.app.state.kg
def get_model(request): return request.app.state.model
def get_data_processor(request): return request.app.state.data_processor
def get_device(request): return request.app.state.device
def get_grader(request): return request.app.state.grader
def get_grade_store(request): return request.app.state.grade_store
def get_exam_sessions(request): return request.app.state.exam_sessions
def get_tracker(request): return request.app.state.tracker
def get_hw_manager(request): return request.app.state.hw_manager
def get_item_master(request): return request.app.state.item_master
def get_item_stats(request): return request.app.state.item_stats
def get_exposure_log(request): return request.app.state.exposure_log
def get_recommender(request): return request.app.state.recommender
def get_review_queue(request): return request.app.state.review_queue
def get_paper_bank(request): return request.app.state.paper_bank
def get_exam_bank(request): return request.app.state.exam_bank

from utils.student_id import resolve_sid

# Placeholder functions for server.py compatibility
def _parse_batch_csv(csv_text: str):
    raise NotImplementedError()

def _grade_batch_sync(sid_col, qid_cols, rows, submit_to_diagnosis: bool,
                      progress_cb=None, session_id: Optional[str] = None, request=None):
    return {}

def _grade_job_update(job_id: str, **fields): pass

def _run_grade_batch_job(job_id: str, sid_col, qid_cols, rows, submit_to_diagnosis: bool,
                         session_id: Optional[str] = None, request=None): pass

def _build_class_excel(per_student, class_summary, common_wrong_list, qid_cols, matrix):
    return "dummy.xlsx"

def _esc_html(s: str) -> str:
    return s

def _safe_filename(s: str, limit: int = 64) -> str:
    import re
    t = re.sub(r"[^A-Za-z0-9_.\-]", "_", str(s or "")).strip("._-")[:limit]
    return t or "unknown"

def _gen_grade_report_html(report: Dict) -> str:
    return "dummy.html"