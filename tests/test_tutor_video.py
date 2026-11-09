"""tutor 数字人视频子系统单测：provider_video / video_jobs / stats"""
import os
import sys
import time

import pytest

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if PROJECT_ROOT not in sys.path:
    sys.path.insert(0, PROJECT_ROOT)

from tutor import provider_video, video_jobs


# ==================== provider_video ====================

class TestProviderVideo:
    def test_mock_provider_registered(self):
        providers = provider_video.list_providers()
        assert "mock" in providers

    def test_get_provider_default(self):
        p = provider_video.get_provider()
        assert p is not None
        assert p.name == "mock"

    def test_get_provider_by_name(self):
        p = provider_video.get_provider("mock")
        assert p is not None
        assert isinstance(p, provider_video.MockProvider)

    def test_get_provider_unknown_fallback(self):
        # 未注册的 provider 名称会回退到第一个可用 provider（不抛异常、不返回 None）
        p = provider_video.get_provider("nonexistent")
        assert p is not None
        assert p.name == "mock"

    def test_mock_generate_returns_url(self):
        p = provider_video.MockProvider()
        steps = [
            {"type": "intro", "script": "大家好，今天我们学习算术运算符。"},
            {"type": "summary", "script": "以上就是算术运算符的要点。"},
        ]
        url = p.generate(steps, kp_ids=[12], style="default")
        assert url
        # 占位返回的是 video-file 路径或 .html 路径
        assert "/api/tutor/video-file/" in url or url.endswith(".html")

    def test_mock_generate_progress_cb(self):
        p = provider_video.MockProvider()
        progresses = []
        steps = [{"type": "intro", "script": "测试步骤一"}, {"type": "summary", "script": "测试步骤二"}]
        p.generate(steps, kp_ids=[], progress_cb=lambda x: progresses.append(x))
        assert len(progresses) >= 1
        assert all(0.0 <= pr <= 1.0 for pr in progresses)


# ==================== video_jobs ====================

class TestVideoJobs:
    def test_submit_creates_job(self):
        steps = [{"type": "intro", "script": "你好"}]
        job = video_jobs.submit_video_job(steps, kp_ids=[1])
        assert job["job_id"]
        assert job["status"] in ("pending", "processing", "done", "failed")

    def test_get_job_returns_status(self):
        steps = [{"type": "intro", "script": "测试"}]
        job = video_jobs.submit_video_job(steps, kp_ids=[])
        fetched = video_jobs.get_job(job["job_id"])
        assert fetched is not None
        assert fetched["job_id"] == job["job_id"]

    def test_get_job_not_found(self):
        assert video_jobs.get_job("nonexistent_id_xyz") is None

    def test_job_reaches_done_or_failed(self):
        steps = [{"type": "intro", "script": "等待完成状态"}, {"type": "summary", "script": "结束"}]
        job = video_jobs.submit_video_job(steps, kp_ids=[])
        # 轮询最多 5 秒
        for _ in range(50):
            j = video_jobs.get_job(job["job_id"])
            if j["status"] in ("done", "failed"):
                break
            time.sleep(0.1)
        assert j["status"] in ("done", "failed")
        if j["status"] == "done":
            assert j["video_url"]

    def test_list_jobs(self):
        before = len(video_jobs.list_jobs())
        video_jobs.submit_video_job([{"type": "intro", "script": "列表测试"}], kp_ids=[])
        time.sleep(0.05)
        after = len(video_jobs.list_jobs())
        assert after >= before + 1

    def test_get_available_providers(self):
        providers = video_jobs.get_available_providers()
        assert isinstance(providers, list)
        assert "mock" in providers


# ==================== stats（路由级） ====================

class TestTutorStats:
    def test_stats_endpoint_via_router(self):
        """通过 FastAPI TestClient 验证 /stats 接口结构。"""
        from fastapi.testclient import TestClient
        from api.routers.tutor import router as tutor_router
        from fastapi import FastAPI

        app = FastAPI()
        app.include_router(tutor_router, prefix="/api/tutor")
        client = TestClient(app)

        r = client.get("/api/tutor/stats")
        assert r.status_code == 200
        data = r.json()
        for key in ("explanation_count", "exercise_attempted", "exercise_correct",
                    "exercise_accuracy", "video_requested", "video_done", "top_kp"):
            assert key in data
        assert isinstance(data["top_kp"], list)
        assert 0.0 <= data["exercise_accuracy"] <= 1.0
