"""
数字人视频任务调度（独立任务表，不复用 _training_jobs）
================================
状态机：pending -> processing -> done / failed
后台线程异步执行 provider.generate()，前端通过 job_id 轮询进度。
"""
import threading
import time
import uuid
from typing import Dict, Optional, List, Any

from tutor.provider_video import get_provider, list_providers

# 任务表：{job_id: {status, progress, video_url, error, created_at, finished_at}}
_video_jobs: Dict[str, Dict[str, Any]] = {}
_jobs_lock = threading.Lock()


def _new_job_id() -> str:
    return uuid.uuid4().hex[:16]


def submit_video_job(script_steps: List[Dict], kp_ids: List[int],
                     style: str = "default", provider_name: Optional[str] = None) -> Dict[str, Any]:
    """
    提交视频生成任务（立即返回 job_id，后台异步执行）。

    Returns:
        {job_id, status, provider}
    """
    provider = get_provider(provider_name)
    job_id = _new_job_id()
    job = {
        "job_id": job_id,
        "status": "pending",
        "progress": 0.0,
        "video_url": None,
        "error": None,
        "provider": provider.name if provider else None,
        "created_at": time.time(),
        "finished_at": None,
    }
    with _jobs_lock:
        _video_jobs[job_id] = job

    if provider is None:
        job["status"] = "failed"
        job["error"] = "未配置可用的数字人视频 Provider"
        job["finished_at"] = time.time()
        return job

    # 后台线程执行
    t = threading.Thread(target=_run_job, args=(job_id, script_steps, kp_ids, style, provider),
                         daemon=True)
    t.start()
    return job


def _run_job(job_id: str, script_steps: List[Dict], kp_ids: List[int],
             style: str, provider):
    """后台执行视频生成。"""
    with _jobs_lock:
        _video_jobs[job_id]["status"] = "processing"

    def progress_cb(p: float):
        with _jobs_lock:
            if job_id in _video_jobs:
                _video_jobs[job_id]["progress"] = max(0.0, min(1.0, p))

    try:
        video_url = provider.generate(script_steps, kp_ids, style, progress_cb)
        with _jobs_lock:
            _video_jobs[job_id]["status"] = "done"
            _video_jobs[job_id]["progress"] = 1.0
            _video_jobs[job_id]["video_url"] = video_url
            _video_jobs[job_id]["finished_at"] = time.time()
    except Exception as e:
        with _jobs_lock:
            _video_jobs[job_id]["status"] = "failed"
            _video_jobs[job_id]["error"] = str(e)
            _video_jobs[job_id]["finished_at"] = time.time()


def get_job(job_id: str) -> Optional[Dict[str, Any]]:
    """查询任务状态。"""
    with _jobs_lock:
        job = _video_jobs.get(job_id)
        if job is None:
            return None
        # 返回浅拷贝，避免外部修改内部状态
        return dict(job)


def list_jobs() -> List[Dict[str, Any]]:
    """列出所有任务（调试用）。"""
    with _jobs_lock:
        return [dict(j) for j in _video_jobs.values()]


def get_available_providers() -> List[str]:
    """列出可用的视频 Provider。"""
    return list_providers()
