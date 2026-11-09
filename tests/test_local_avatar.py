"""Local-avatar bridge contracts with fake workers; no GPU or paid API calls."""
import asyncio
import json

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.routers import auth, tutor
from tutor import local_avatar
from tutor.local_avatar import AvatarError, LocalAvatarBridge
from tutor.session_store import TutorSessions
from utils.auth import issue_token


SECRET = "synthetic-local-avatar-test-secret"


@pytest.fixture(autouse=True)
def isolate_setup_status(tmp_path, monkeypatch):
    """Tests must never inspect the actual workstation installation marker."""
    monkeypatch.setattr(local_avatar, "SETUP_STATUS_PATH", tmp_path / "setup-status.json")


def headers(owner="teacher1", role="teacher"):
    return {"Authorization": "Bearer " + issue_token(owner, role, SECRET)}


class Worker:
    def __init__(self):
        self.calls = []
        self.client_options = []
        self.generation = 0
        self.ready = True
        self.state = {"speaking": False, "generation": 0, "utterance_id": None,
                      "status": "idle", "duration_ms": 0, "event_seq": 0}
        self.override = {}

    def handle(self, request):
        payload = json.loads(request.content) if request.content else None
        self.calls.append((request.url.path, payload, str(request.url), request.method))
        if request.url.path in self.override:
            value = self.override[request.url.path]
            if isinstance(value, httpx.Response):
                return value
            return httpx.Response(200, json=value)
        if request.url.path == "/local/health":
            result = {"protocol": local_avatar.PROTOCOL, "provider": "musetalk",
                      "ready": self.ready, "local_only": True}
        elif request.url.path == "/offer":
            result = {"sessionid": "worker-uuid", "type": "answer", "sdp": "v=0\r\nanswer"}
        elif request.url.path == "/local/status":
            result = self.state
        elif request.url.path == "/local/interrupt":
            self.generation = payload["generation"]
            self.state.update(generation=self.generation, status="interrupted", utterance_id=None)
            result = {"ok": True}
        else:
            result = {"ok": True}
        return httpx.Response(200, json=result)

    def client(self, **kwargs):
        self.client_options.append(kwargs)
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handle), **kwargs)


@pytest.fixture
def fixture(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTH_REQUIRED", "true")
    monkeypatch.setenv("AUTH_TOKEN_SECRET", SECRET)
    monkeypatch.setattr(auth, "student_is_approved", lambda sid: True)
    monkeypatch.setattr(auth, "teacher_can_access_student", lambda teacher, sid: sid == "2")
    app = FastAPI()
    app.include_router(tutor.router, prefix="/api/tutor")
    app.state.tutor_sessions = TutorSessions(str(tmp_path / "sessions"))
    session = app.state.tutor_sessions.create("teacher1", {"student_id": "2"}, {"steps": []})
    worker = Worker()
    clock = [100.0]
    bridge = LocalAvatarBridge(clock=lambda: clock[0], client_factory=worker.client)
    app.state.local_avatar_bridge = bridge
    # No TestClient context manager: this suite must never start app lifespan.
    client = TestClient(app)
    client.headers.update(headers())
    yield client, worker, bridge, session["id"], clock
    client.close()


def connect(fixture):
    client, _, _, session, _ = fixture
    response = client.post("/api/tutor/avatar/connect", json={
        "tutor_session_id": session, "sdp": "v=0\r\no=synthetic", "type": "offer"})
    assert response.status_code == 200
    return response.json()["avatar_session_id"]


def test_capabilities_reports_real_health_without_leaking_details(fixture):
    client, worker, _, _, _ = fixture
    result = client.get("/api/tutor/avatar/capabilities").json()
    assert result == {"ready": True, "provider": "musetalk", "local_only": True,
                      "max_sessions": 1, "idle_timeout_seconds": 120, "max_session_seconds": 1800}
    worker.ready = False
    assert client.get("/api/tutor/avatar/capabilities").json()["ready"] is False
    worker.override["/local/health"] = {"protocol": "other", "ready": True,
                                         "private": "do-not-expose-config"}
    response = client.get("/api/tutor/avatar/capabilities")
    assert response.json()["ready"] is False
    assert "do-not-expose" not in response.text


def prepared_profile(**updates):
    return {"profile_id": "teacher_video_v1", "voice": "personal-gpt-sovits",
            "layout": "rgb-alpha-side-by-side-v1", "width": 540, "height": 720,
            "frame_count": 280, "source_fps": 25, **updates}


def profile_health(profile):
    return {"protocol": local_avatar.PROTOCOL, "provider": "musetalk",
            "ready": True, "local_only": True, "profile": profile}


def test_public_profile_contains_geometry_and_voice_only_and_is_detached(fixture):
    client, worker, _, session, _ = fixture
    public = prepared_profile()
    private = {**public, "source_video": "D:/synthetic-private-reference/original.mp4",
               "voice_reference": "private-voice-file", "token": "private-worker-key"}
    worker.override["/local/health"] = profile_health(private)
    worker.override["/offer"] = {"sessionid": "prepared-worker", "type": "answer",
                                  "sdp": "v=0\r\nsynthetic", "profile": private}
    health = client.get("/api/tutor/avatar/capabilities")
    assert health.status_code == 200 and health.json()["profile"] == public
    answer = client.post("/api/tutor/avatar/connect", json={"tutor_session_id": session, "sdp": "v=0\r\n"})
    assert answer.status_code == 200 and answer.json()["profile"] == public
    for response in (health, answer):
        assert all(secret not in response.text for secret in (
            "synthetic-private-reference", "private-voice-file", "private-worker-key", "source_video"))
    result = local_avatar.public_profile(private)
    result["width"] = 240
    assert private["width"] == 540
    client.post(f"/api/tutor/avatar/{answer.json()['avatar_session_id']}/close", json={})


@pytest.mark.parametrize("changes", [
    {"profile_id": []}, {"voice": {}}, {"layout": []}, {"profile_id": "../../private"},
    {"voice": "remote-voice"}, {"layout": "rgb-video-v1"}, {"width": True},
    {"height": 720.0}, {"width": 541}, {"height": 721}, {"width": 722},
    {"frame_count": 1}, {"frame_count": True}, {"frame_count": 301},
    {"source_fps": 25.0}, {"source_fps": True},
])
def test_malformed_public_profile_marks_capability_unready_without_diagnostics(fixture, changes):
    client, worker, _, session, _ = fixture
    value = {**prepared_profile(**changes), "path": "D:/synthetic-private-reference"}
    worker.override["/local/health"] = profile_health(value)
    response = client.get("/api/tutor/avatar/capabilities")
    assert response.status_code == 200 and response.json()["ready"] is False
    assert "profile" not in response.json() and "synthetic-private-reference" not in response.text
    answer = client.post("/api/tutor/avatar/connect", json={"tutor_session_id": session, "sdp": "v=0\r\n"})
    assert answer.status_code == 503 and all(call[0] != "/offer" for call in worker.calls)
    assert "synthetic-private-reference" not in answer.text


@pytest.mark.parametrize("value", [[], "profile", True, 17])
def test_nondictionary_profile_is_not_reported_ready(fixture, value):
    client, worker, _, _, _ = fixture
    worker.override["/local/health"] = profile_health(value)
    result = client.get("/api/tutor/avatar/capabilities")
    assert result.status_code == 200 and result.json()["ready"] is False


@pytest.mark.parametrize("answer_profile", [None, prepared_profile(voice="windows"),
    prepared_profile(frame_count=279), prepared_profile(profile_id=[]),
    {"profile_id": "teacher_photo_v1", "voice": "windows", "layout": "rgb-video-v1",
     "width": 540, "height": 720, "frame_count": 1, "source_fps": 25}])
def test_offer_profile_change_or_malformed_answer_releases_the_known_worker(fixture, answer_profile):
    client, worker, bridge, session, _ = fixture
    worker.override["/local/health"] = profile_health(prepared_profile())
    worker.override["/offer"] = {"sessionid": "known-profile-worker", "type": "answer",
                                  "sdp": "v=0\r\nsynthetic", "profile": answer_profile,
                                  "path": "D:/synthetic-private-reference"}
    response = client.post("/api/tutor/avatar/connect", json={"tutor_session_id": session, "sdp": "v=0\r\n"})
    assert response.status_code == 502 and not bridge.bindings
    assert worker.calls[-1][:2] == ("/local/close", {"sessionid": "known-profile-worker"})
    assert "synthetic-private-reference" not in response.text


def test_browser_cannot_select_a_personal_profile_or_voice(fixture):
    client, worker, _, session, _ = fixture
    response = client.post("/api/tutor/avatar/connect", json={"tutor_session_id": session,
        "sdp": "v=0\r\n", "profile": prepared_profile(), "voice": "personal-gpt-sovits"})
    assert response.status_code == 422 and worker.calls == []


@pytest.mark.parametrize("stage,expected", [
    ("cuda-download", "正在下载 CUDA 运行组件"),
    ("model-download-and-verification", "正在下载并校验数字人模型"),
    ("media-dependencies", "正在准备音视频与推理组件"),
    ("prepare-own-avatar", "正在本机准备你的照片形象"),
    ("failed", "检查本地安装日志并继续安装"),
])
def test_unavailable_worker_has_only_localized_setup_hint(fixture, stage, expected):
    client, worker, _, _, _ = fixture
    local_avatar.SETUP_STATUS_PATH.write_text(json.dumps({
        "stage": stage, "ready": True, "path": "D:/private-test-directory",
        "error": "synthetic-credential-and-student-data", "detail": "do-not-forward"}), encoding="utf-8")
    worker.override["/local/health"] = httpx.Response(503, text="private-worker-error")
    response = client.get("/api/tutor/avatar/capabilities")
    data = response.json()
    assert data["ready"] is False and expected in data["reason"]
    assert set(data) == {"ready", "provider", "local_only", "max_sessions",
                         "idle_timeout_seconds", "max_session_seconds", "reason"}
    assert all(text not in response.text for text in ["private-test-directory", "synthetic-credential",
                                                      "do-not-forward", "private-worker-error"])
    if stage in {"cuda-download", "model-download-and-verification"}:
        assert "自动安装流程已启动" in data["reason"]


@pytest.mark.parametrize("content", [None, b'{"stage":"unknown"}', b'[]', b'null',
    b'{"stage":true}', b'{"stage":["failed"]}', b'{broken', b'\xff',
    b'{"stage":"cuda-download"}' + b' ' * 4096, b'[' * 1500 + b'0' + b']' * 1500])
def test_unknown_missing_malformed_or_oversize_setup_uses_fixed_fallback(fixture, content):
    client, worker, _, _, _ = fixture
    if content is not None:
        local_avatar.SETUP_STATUS_PATH.write_bytes(content)
    worker.override["/local/health"] = httpx.Response(503, text="private-worker-error")
    data = client.get("/api/tutor/avatar/capabilities").json()
    assert data["ready"] is False and data["reason"] == AvatarError().message


def test_setup_marker_accepts_exact_four_kibibytes(fixture):
    client, worker, _, _, _ = fixture
    value = b'{"stage":"model-download-and-verification"}'
    local_avatar.SETUP_STATUS_PATH.write_bytes(value + b' ' * (4096 - len(value)))
    worker.override["/local/health"] = httpx.Response(503)
    data = client.get("/api/tutor/avatar/capabilities").json()
    assert data["ready"] is False and "正在下载并校验数字人模型" in data["reason"]


def test_real_health_is_authoritative_over_setup_and_acceptance_is_never_inferred(fixture):
    client, worker, _, _, _ = fixture
    local_avatar.SETUP_STATUS_PATH.write_text('{"stage":"failed"}', encoding="utf-8")
    data = client.get("/api/tutor/avatar/capabilities").json()
    assert data["ready"] is True and "reason" not in data
    worker.ready = False
    local_avatar.SETUP_STATUS_PATH.write_text('{"stage":"cuda-download"}', encoding="utf-8")
    data = client.get("/api/tutor/avatar/capabilities").json()
    assert data["ready"] is False and data["reason"] == "本地数字人正在准备模型或形象，请稍后重试。"
    assert "验收通过" not in json.dumps(data, ensure_ascii=False)


def test_restart_required_health_has_fixed_friendly_hint_and_blocks_offer(fixture):
    client, worker, _, session, _ = fixture
    local_avatar.SETUP_STATUS_PATH.write_text('{"stage":"cuda-download"}', encoding="utf-8")
    worker.override["/local/health"] = {
        "ready": False, "protocol": local_avatar.PROTOCOL, "provider": "musetalk", "local_only": True,
        "reason_code": "restart_required", "reason": "synthetic-secret-or-student-data",
        "path": "D:/private-runtime-diagnostics", "exception": "private-worker-exception",
    }
    expected = "本地数字人上次会话清理未完成，请停止并重新启动数字人服务；文字讲解仍可使用。"
    response = client.get("/api/tutor/avatar/capabilities")
    assert response.status_code == 200
    data = response.json()
    assert data["ready"] is False and data["reason"] == expected
    assert set(data) == {"ready", "provider", "local_only", "max_sessions",
                         "idle_timeout_seconds", "max_session_seconds", "reason"}
    failed_connect = client.post("/api/tutor/avatar/connect", json={
        "tutor_session_id": session, "sdp": "v=0\r\n"})
    assert failed_connect.status_code == 503 and failed_connect.json()["detail"] == expected
    for text in (response.text, failed_connect.text):
        assert all(value not in text for value in (
            "synthetic-secret", "private-runtime", "private-worker-exception", "restart_required", "CUDA"))
    assert all(call[0] != "/offer" for call in worker.calls)


@pytest.mark.parametrize("reason_code", [None, "", "unknown_fault", "RESTART_REQUIRED", "restart_required ",
                                        "<script>private-code</script>", True, 1, [], {"private": "code"}])
def test_unknown_fault_codes_and_arbitrary_worker_reasons_stay_private(fixture, reason_code):
    client, worker, _, _, _ = fixture
    worker.override["/local/health"] = {
        "ready": False, "protocol": local_avatar.PROTOCOL, "provider": "musetalk", "local_only": True,
        "reason_code": reason_code, "reason": {"private": "synthetic-secret-or-student-data"},
        "message": "private-worker-diagnostic", "detail": "D:/private-runtime-diagnostics",
    }
    response = client.get("/api/tutor/avatar/capabilities")
    data = response.json()
    assert data["ready"] is False and data["reason"] == "本地数字人正在准备模型或形象，请稍后重试。"
    assert all(value not in response.text for value in (
        "synthetic-secret", "private-worker", "private-runtime", "private-code", "unknown_fault"))
    assert "reason_code" not in data and "message" not in data and "detail" not in data


def test_ready_health_never_exposes_optional_fault_or_arbitrary_reason(fixture):
    client, worker, _, _, _ = fixture
    worker.override["/local/health"] = {
        "ready": True, "protocol": local_avatar.PROTOCOL, "provider": "musetalk", "local_only": True,
        "reason_code": "restart_required", "reason": "synthetic-secret-or-student-data",
    }
    response = client.get("/api/tutor/avatar/capabilities")
    data = response.json()
    assert data["ready"] is True and "reason" not in data and "reason_code" not in data
    assert "synthetic-secret" not in response.text and "restart_required" not in response.text


def test_protocol_error_does_not_get_masked_by_setup_status(fixture):
    client, worker, _, _, _ = fixture
    local_avatar.SETUP_STATUS_PATH.write_text('{"stage":"cuda-download"}', encoding="utf-8")
    worker.override["/local/health"] = {"protocol": "wrong", "ready": True}
    data = client.get("/api/tutor/avatar/capabilities").json()
    assert data["ready"] is False and "协议不匹配" in data["reason"]
    assert "下载" not in data["reason"]


def test_fixed_marker_path_cannot_be_overridden_by_client_query_or_environment(fixture, monkeypatch, tmp_path):
    client, worker, _, _, _ = fixture
    alternate = tmp_path / "ignored-marker.json"
    alternate.write_text('{"stage":"failed"}', encoding="utf-8")
    monkeypatch.setenv("LOCAL_AVATAR_SETUP_STATUS", str(alternate))
    local_avatar.SETUP_STATUS_PATH.write_text('{"stage":"media-dependencies"}', encoding="utf-8")
    worker.override["/local/health"] = httpx.Response(503)
    data = client.get("/api/tutor/avatar/capabilities", params={"path": str(alternate)}).json()
    assert "正在准备音视频与推理组件" in data["reason"] and "继续安装" not in data["reason"]


def test_no_auth_means_no_worker_requests(fixture):
    client, worker, _, session, _ = fixture
    client.headers.clear()
    assert client.get("/api/tutor/avatar/capabilities").status_code == 401
    assert client.post("/api/tutor/avatar/connect", json={
        "tutor_session_id": session, "sdp": "v=0\r\n"}).status_code == 401
    assert client.get("/api/tutor/avatar/invalid/status").status_code == 401
    assert worker.calls == []


def test_video_offer_only_forwards_fixed_whitelisted_sdp_and_hides_worker_id(fixture):
    client, worker, _, _, _ = fixture
    binding = connect(fixture)
    assert len(binding) == 32 and binding != "worker-uuid"
    offer = next(call for call in worker.calls if call[0] == "/offer")
    assert offer[1] == {"sdp": "v=0\r\no=synthetic", "type": "offer"}
    assert all(call[2].startswith("http://127.0.0.1:8010/") for call in worker.calls)
    assert all(option["trust_env"] is False and option["follow_redirects"] is False
               for option in worker.client_options)
    assert client.get(f"/api/tutor/avatar/{binding}/status").json()["avatar_session_id"] == binding


@pytest.mark.parametrize("extras", [{"url": "https://attacker.test"}, {"avatar": "../../private"},
                                     {"refaudio": "voice"}, {"custom_config": "{}"}])
def test_connect_rejects_provider_and_resource_injection(fixture, extras):
    client, worker, _, session, _ = fixture
    response = client.post("/api/tutor/avatar/connect", json={
        "tutor_session_id": session, "sdp": "v=0\r\n", **extras})
    assert response.status_code == 422 and worker.calls == []


def test_only_one_active_connection_and_expiry_releases_worker(fixture):
    client, worker, bridge, session, clock = fixture
    first = connect(fixture)
    assert client.post("/api/tutor/avatar/connect", json={
        "tutor_session_id": session, "sdp": "v=0\r\n"}).status_code == 409
    clock[0] += 120
    assert client.get(f"/api/tutor/avatar/{first}/status").status_code == 410
    assert bridge.bindings == {}
    assert any(call[0] == "/local/close" for call in worker.calls)
    assert connect(fixture) != first


def test_absolute_timeout_despite_regular_status_reads(fixture):
    client, _, _, _, clock = fixture
    binding = connect(fixture)
    for _ in range(17):
        clock[0] += 100
        assert client.get(f"/api/tutor/avatar/{binding}/status").status_code == 200
    clock[0] += 100
    assert client.get(f"/api/tutor/avatar/{binding}/status").status_code == 410


def test_other_users_cannot_open_or_control_lesson(fixture):
    client, worker, _, session, _ = fixture
    binding = connect(fixture)
    calls = len(worker.calls)
    client.headers.update(headers("teacher2"))
    assert client.post("/api/tutor/avatar/connect", json={
        "tutor_session_id": session, "sdp": "v=0\r\n"}).status_code == 403
    for method, tail, payload in [("get", "status", None), ("post", "close", {}),
        ("post", "speak", {"text": "read", "utterance_id": "u", "generation": 0}),
        ("post", "prepare", {"text": "read", "utterance_id": "u", "generation": 0}),
        ("post", "interrupt", {"generation": 1})]:
        response = getattr(client, method)(f"/api/tutor/avatar/{binding}/{tail}",
                                            **({"json": payload} if payload is not None else {}))
        assert response.status_code == 403
    assert len(worker.calls) == calls


def test_rechecks_class_authorization_on_every_control(fixture, monkeypatch):
    client, worker, _, _, _ = fixture
    binding = connect(fixture)
    calls = len(worker.calls)
    monkeypatch.setattr(auth, "teacher_can_access_student", lambda teacher, sid: False)
    assert client.get(f"/api/tutor/avatar/{binding}/status").status_code == 403
    assert len(worker.calls) == calls


def test_deleted_lesson_cannot_be_controlled(fixture):
    client, worker, _, session, _ = fixture
    binding = connect(fixture)
    client.app.state.tutor_sessions.get = lambda sid: None
    calls = len(worker.calls)
    assert client.post(f"/api/tutor/avatar/{binding}/close").status_code == 404
    assert len(worker.calls) == calls


def test_speak_is_echo_only_and_idempotent_with_raw_operator_text(fixture):
    client, worker, _, _, _ = fixture
    binding = connect(fixture)
    payload = {"text": "25 除以 3 的整数商是 8；8 对 3 取余，答案是 2。", "utterance_id": "u1", "generation": 0}
    path = f"/api/tutor/avatar/{binding}/speak"
    assert client.post(path, json=payload).status_code == 200
    assert client.post(path, json=payload).json()["duplicate"] is True
    calls = [call for call in worker.calls if call[0] == "/local/speak"]
    assert len(calls) == 1
    assert calls[0][1] == {"sessionid": "worker-uuid", **payload}
    assert "type" not in calls[0][1] and all("chat" not in call[0] for call in worker.calls)
    assert client.post(path, json={**payload, "text": "different"}).status_code == 409
    assert client.post(path, json={**payload, "type": "chat"}).status_code == 422


@pytest.mark.parametrize("payload", [{"text": " "}, {"text": "a" * 4001}, {"generation": True},
                                      {"generation": -1}, {"utterance_id": "../../private"}])
def test_invalid_speech_payload_never_reaches_worker(fixture, payload):
    client, worker, _, _, _ = fixture
    binding = connect(fixture)
    calls = len(worker.calls)
    assert client.post(f"/api/tutor/avatar/{binding}/speak", json={
        "text": "speak", "utterance_id": "u1", "generation": 0, **payload}).status_code == 422
    assert len(worker.calls) == calls


def test_interrupt_invalidates_old_speech_and_old_events(fixture):
    client, worker, _, _, _ = fixture
    binding = connect(fixture)
    base = f"/api/tutor/avatar/{binding}"
    assert client.post(base + "/interrupt", json={"generation": 1}).json() == {"ok": True, "generation": 1}
    assert client.post(base + "/speak", json={"text": "old", "utterance_id": "u1", "generation": 0}).status_code == 409
    worker.state.update(generation=0, status="ended", utterance_id="u1", event_seq=1)
    assert client.get(base + "/status").status_code == 409
    worker.state.update(generation=1, status="preparing", utterance_id="u2", event_seq=2)
    status = client.get(base + "/status").json()
    assert status["status"] == "preparing" and status["speaking"] is False
    worker.state.update(status="speaking", speaking=True, duration_ms=500, event_seq=3)
    assert client.get(base + "/status").json()["speaking"] is True
    worker.state.update(status="ended", speaking=False, event_seq=4)
    assert client.get(base + "/status").json()["status"] == "ended"


def test_interrupt_retry_is_idempotent_and_zero_cannot_interrupt(fixture):
    client, worker, _, _, _ = fixture
    binding = connect(fixture)
    path = f"/api/tutor/avatar/{binding}/interrupt"
    assert client.post(path, json={"generation": 0}).status_code == 409
    assert client.post(path, json={"generation": 1}).status_code == 200
    assert client.post(path, json={"generation": 1}).json()["duplicate"] is True
    assert len([call for call in worker.calls if call[0] == "/local/interrupt"]) == 1


def test_idle_empty_utterance_id_is_normalized(fixture):
    client, worker, _, _, _ = fixture
    binding = connect(fixture)
    worker.state["utterance_id"] = ""
    assert client.get(f"/api/tutor/avatar/{binding}/status").json()["utterance_id"] is None


def test_voice_boundaries_forward_only_numeric_timing_and_whitelisted_fields(fixture):
    client,worker,_,_,_=fixture
    binding=connect(fixture)
    timing={"name":"sentence","char_index":4,"length":4,"audio_offset_ms":800}
    worker.state.update(duration_ms=1500,speech_boundaries=[{**timing,"text":"must-stay-private"}])
    result=client.get(f"/api/tutor/avatar/{binding}/status")
    assert result.status_code==200
    assert result.json()["speech_boundaries"]==[timing]
    assert "must-stay-private" not in result.text


def test_personal_voice_sentence_end_allows_zero_length_without_exposing_reference(fixture):
    client, worker, _, _, _ = fixture
    binding = connect(fixture)
    end = {"name": "sentence-end", "char_index": 8, "length": 0, "audio_offset_ms": 1200}
    worker.state.update(duration_ms=1500, speech_boundaries=[{**end, "reference_audio": "private-voice-file"}])
    response = client.get(f"/api/tutor/avatar/{binding}/status")
    assert response.status_code == 200 and response.json()["speech_boundaries"] == [end]
    assert "private-voice-file" not in response.text


def test_personal_phrase_span_forwards_only_numeric_cue_and_no_voice_source(fixture):
    client, worker, _, _, _ = fixture
    binding = connect(fixture)
    start = {"name": "phrase-start", "char_index": 0, "char_end": 8, "length": 0, "audio_offset_ms": 400}
    end = {"name": "phrase-end", "char_index": 8, "length": 0, "audio_offset_ms": 1200}
    worker.state.update(duration_ms=1500, speech_boundaries=[{**start, "text": "private-reference"}, end])
    response = client.get(f"/api/tutor/avatar/{binding}/status")
    assert response.status_code == 200 and response.json()["speech_boundaries"] == [start, end]
    assert "private-reference" not in response.text


@pytest.mark.parametrize("end", [None, True, 0, 8001, -1, "8"])
def test_invalid_personal_phrase_span_is_not_forwarded(fixture, end):
    client, worker, _, _, _ = fixture
    binding = connect(fixture)
    worker.state.update(duration_ms=1500, speech_boundaries=[{
        "name": "phrase-start", "char_index": 0, "char_end": end, "length": 0, "audio_offset_ms": 400}])
    assert client.get(f"/api/tutor/avatar/{binding}/status").status_code == 502


@pytest.mark.parametrize("change", [{"length": 1}, {"length": True}, {"name": []}, {"char_index": -1}])
def test_malformed_personal_sentence_end_is_controlled_and_never_forwarded(fixture, change):
    client, worker, _, _, _ = fixture
    binding = connect(fixture)
    worker.state.update(duration_ms=1500, speech_boundaries=[{
        "name": "sentence-end", "char_index": 8, "length": 0, "audio_offset_ms": 1200, **change}])
    response = client.get(f"/api/tutor/avatar/{binding}/status")
    assert response.status_code == 502


@pytest.mark.parametrize("boundaries",[None,{},[{"name":"word","char_index":True,"length":1,"audio_offset_ms":0}],
    [{"name":"word","char_index":0,"length":1,"audio_offset_ms":-1}],
    [{"name":"word","char_index":0,"length":1,"audio_offset_ms":1600}],
    [{"name":"word","char_index":0,"length":1,"audio_offset_ms":900},
     {"name":"word","char_index":1,"length":1,"audio_offset_ms":800}]])
def test_invalid_voice_boundaries_fail_without_forwarding(fixture,boundaries):
    client,worker,_,_,_=fixture
    binding=connect(fixture)
    worker.state.update(duration_ms=1500,speech_boundaries=boundaries)
    assert client.get(f"/api/tutor/avatar/{binding}/status").status_code==502


@pytest.mark.parametrize("bad", [{"speaking": "yes"}, {"generation": True}, {"status": "private-info"},
                                  {"duration_ms": -1}, {"event_seq": "4"}, {"utterance_id": "../secret"}])
def test_invalid_status_is_not_forwarded(fixture, bad):
    client, worker, _, _, _ = fixture
    binding = connect(fixture)
    worker.state.update(bad)
    response = client.get(f"/api/tutor/avatar/{binding}/status")
    assert response.status_code == 502 and "private-info" not in response.text


def test_close_releases_worker_and_no_controls_survive(fixture):
    client, worker, bridge, _, _ = fixture
    binding = connect(fixture)
    assert client.post(f"/api/tutor/avatar/{binding}/close").json() == {"ok": True}
    assert not bridge.bindings and worker.calls[-1][:2] == ("/local/close", {"sessionid": "worker-uuid"})
    assert client.get(f"/api/tutor/avatar/{binding}/status").status_code == 404


def test_invalid_answer_closes_known_worker_binding(fixture):
    client, worker, bridge, session, _ = fixture
    worker.override["/offer"] = {"sessionid": "known-worker", "type": "answer", "sdp": "bad"}
    response = client.post("/api/tutor/avatar/connect", json={"tutor_session_id": session, "sdp": "v=0\r\n"})
    assert response.status_code == 502 and not bridge.bindings
    assert worker.calls[-1][:2] == ("/local/close", {"sessionid": "known-worker"})


@pytest.mark.parametrize("status", [301, 401, 500])
def test_worker_errors_redirects_and_bodies_stay_private(fixture, status):
    client, worker, _, _, _ = fixture
    worker.override["/local/health"] = httpx.Response(status,
        text="fake-secret-do-not-forward", headers={"location": "https://attacker.test"})
    response = client.get("/api/tutor/avatar/capabilities")
    assert response.json()["ready"] is False and "fake-secret" not in response.text
    assert len(worker.calls) == 1


def test_transport_timeout_and_bounded_response_are_static():
    async def run():
        async def slow(request):
            await asyncio.sleep(1)
            return httpx.Response(200, json={"ok": True})
        def client(**kwargs):
            return httpx.AsyncClient(transport=httpx.MockTransport(slow), **kwargs)
        bridge = LocalAvatarBridge(client_factory=client)
        with pytest.raises(AvatarError) as error:
            await bridge._request("/local/status", {}, timeout=.01)
        assert error.value.status == 503
        def oversized(request):
            return httpx.Response(200, content=b" " * (local_avatar.MAX_RESPONSE_BYTES + 1),
                                  headers={"content-type": "application/json"})
        bridge.client_factory = lambda **kwargs: httpx.AsyncClient(
            transport=httpx.MockTransport(oversized), **kwargs)
        with pytest.raises(AvatarError) as error:
            await bridge._request("/local/status", {})
        assert error.value.status == 502
    asyncio.run(run())


def test_interrupt_wins_over_inflight_speak_and_sends_generation():
    async def run():
        worker = Worker()
        bridge = LocalAvatarBridge(client_factory=worker.client)
        data = await bridge.connect("teacher", "a" * 32, "v=0\r\n")
        binding = bridge.lookup(data["avatar_session_id"])
        started, release = asyncio.Event(), asyncio.Event()
        original = bridge._request
        async def request(path, payload=None, **kwargs):
            if path == "/local/speak":
                started.set()
                await release.wait()
                return {"ok": True}
            return await original(path, payload, **kwargs)
        bridge._request = request
        speak = asyncio.create_task(bridge.speak(binding, "old", "u1", 0))
        await started.wait()
        await bridge.interrupt(binding, 1)
        release.set()
        with pytest.raises(AvatarError) as error:
            await speak
        assert error.value.status == 409 and binding.generation == 1
        assert any(call[0] == "/local/interrupt" and call[1]["generation"] == 1 for call in worker.calls)
        await bridge.close(binding)
    asyncio.run(run())


def enable_worker_features(worker, *, available=("explain", "compare", "summary"), **extra):
    metadata = {"features": {"prepare_next_pcm": True, "semantic_motion": True},
                "motion": {"available": list(available), "fallback": "stable-pose"}, **extra}
    worker.override["/local/health"] = {"protocol": local_avatar.PROTOCOL, "provider": "musetalk",
                                        "ready": True, "local_only": True, **metadata}
    worker.override["/offer"] = {"sessionid": "worker-uuid", "type": "answer",
                                  "sdp": "v=0\r\nsynthetic", **metadata}


def test_feature_and_motion_metadata_is_whitelisted_for_health_and_offer(fixture):
    client, worker, _, _, _ = fixture
    enable_worker_features(worker)
    for path in ("/local/health", "/offer"):
        worker.override[path]["features"]["private"] = "private-feature-source"
        worker.override[path]["motion"]["path"] = "private-motion-source"
    health = client.get("/api/tutor/avatar/capabilities")
    binding = connect(fixture)
    for result in (health.json(), {"features": local_avatar.public_features(worker.override["/offer"]["features"]),
                                   "motion": local_avatar.public_motion(worker.override["/offer"]["motion"])}):
        assert result["features"] == {"prepare_next_pcm": True, "semantic_motion": True}
        assert result["motion"] == {"available": ["explain", "compare", "summary"], "fallback": "stable-pose"}
        assert "private-" not in json.dumps(result)
    assert "private-" not in health.text
    client.post(f"/api/tutor/avatar/{binding}/close")


@pytest.mark.parametrize("extra", [
    {"features": {"prepare_next_pcm": "yes"}}, {"features": []},
    {"motion": {"available": ["invented"], "fallback": "stable-pose"}},
    {"motion": {"available": ["explain", "explain"], "fallback": "stable-pose"}},
    {"motion": {"available": [], "fallback": "private-motion-source"}},
])
def test_invalid_optional_metadata_is_not_a_ready_worker(fixture, extra):
    client, worker, _, _, _ = fixture
    enable_worker_features(worker, **extra)
    result = client.get("/api/tutor/avatar/capabilities")
    assert result.status_code == 200 and result.json()["ready"] is False
    assert "private-motion-source" not in result.text


def test_prepare_and_speak_share_identity_but_have_separate_idempotent_acknowledgements(fixture):
    client, worker, _, _, _ = fixture
    enable_worker_features(worker)
    binding = connect(fixture)
    base = f"/api/tutor/avatar/{binding}"
    payload = {"text": "下一段整数除法。", "utterance_id": "next", "generation": 0}
    state = dict(worker.state)
    assert client.post(base + "/prepare", json=payload).json()["ok"] is True
    assert client.post(base + "/prepare", json=payload).json()["duplicate"] is True
    assert worker.state == state  # Preparation is never a Playback/status update.
    assert client.post(base + "/speak", json={**payload, "gesture": "explain"}).json()["ok"] is True
    assert client.post(base + "/speak", json={**payload, "gesture": "explain"}).json()["duplicate"] is True
    assert [call[0] for call in worker.calls].count("/local/prepare") == 1
    assert [call[0] for call in worker.calls].count("/local/speak") == 1
    speak = next(call[1] for call in worker.calls if call[0] == "/local/speak")
    assert speak == {"sessionid": "worker-uuid", **payload, "gesture": "explain"}
    for action in ("prepare", "speak"):
        assert client.post(base + "/" + action, json={**payload, "text": "不同正文。"}).status_code == 409
    client.post(base + "/interrupt", json={"generation": 1})
    assert client.post(base + "/prepare", json=payload).status_code == 409
    assert client.post(base + "/prepare", json={**payload, "text": "新一轮。", "generation": 1}).status_code == 200


def test_legacy_worker_and_unavailable_motion_have_stable_fallback(fixture):
    client, worker, _, _, _ = fixture
    binding = connect(fixture)
    base = f"/api/tutor/avatar/{binding}"
    payload = {"text": "讲解。", "utterance_id": "u", "generation": 0}
    assert client.post(base + "/prepare", json=payload).json()["supported"] is False
    assert all(call[0] != "/local/prepare" for call in worker.calls)
    assert client.post(base + "/speak", json={**payload, "gesture": "explain"}).status_code == 200
    assert "gesture" not in next(call[1] for call in worker.calls if call[0] == "/local/speak")
    client.post(base + "/close")
    enable_worker_features(worker, available=("compare",))
    binding = connect(fixture)
    assert client.post(f"/api/tutor/avatar/{binding}/speak", json={**payload, "gesture": "summary"}).status_code == 200
    assert "gesture" not in [call[1] for call in worker.calls if call[0] == "/local/speak"][-1]


@pytest.mark.parametrize("changes", [{"text": " "}, {"text": "a" * 4001}, {"generation": True},
    {"generation": -1}, {"utterance_id": "../private"}, {"gesture": "explain"}])
def test_invalid_prepare_payload_never_reaches_worker(fixture, changes):
    client, worker, _, _, _ = fixture
    enable_worker_features(worker)
    binding = connect(fixture)
    count = len(worker.calls)
    response = client.post(f"/api/tutor/avatar/{binding}/prepare", json={
        "text": "next", "utterance_id": "u", "generation": 0, **changes})
    assert response.status_code == 422 and len(worker.calls) == count


def test_invalid_gesture_cannot_select_a_motion_file_or_generated_prompt(fixture):
    client, worker, _, _, _ = fixture
    binding = connect(fixture)
    count = len(worker.calls)
    response = client.post(f"/api/tutor/avatar/{binding}/speak", json={
        "text": "讲解。", "utterance_id": "u", "generation": 0, "gesture": "../custom-motion"})
    assert response.status_code == 422 and len(worker.calls) == count


def test_prepare_rechecks_current_class_approval_and_deleted_lesson(fixture, monkeypatch):
    client, worker, _, _, _ = fixture
    binding = connect(fixture)
    path = f"/api/tutor/avatar/{binding}/prepare"
    payload = {"text": "next", "utterance_id": "u", "generation": 0}
    count = len(worker.calls)
    monkeypatch.setattr(auth, "teacher_can_access_student", lambda teacher, sid: False)
    assert client.post(path, json=payload).status_code == 403
    monkeypatch.setattr(auth, "teacher_can_access_student", lambda teacher, sid: True)
    client.app.state.tutor_sessions.get = lambda sid: None
    assert client.post(path, json=payload).status_code == 404 and len(worker.calls) == count


def test_prepare_timeout_retry_keeps_the_text_identity_without_marking_speech(fixture):
    client, worker, bridge, _, _ = fixture
    enable_worker_features(worker)
    binding_id = connect(fixture)
    base = f"/api/tutor/avatar/{binding_id}"
    payload = {"text": "next", "utterance_id": "retry", "generation": 0}
    worker.override["/local/prepare"] = httpx.Response(503, text="private-timeout-body")
    response = client.post(base + "/prepare", json=payload)
    assert response.status_code == 503 and "private-timeout-body" not in response.text
    assert client.post(base + "/prepare", json={**payload, "text": "different"}).status_code == 409
    worker.override.pop("/local/prepare")
    assert client.post(base + "/prepare", json=payload).status_code == 200
    assert client.post(base + "/speak", json=payload).status_code == 200
    assert bridge.lookup(binding_id).generation == 0
    assert [call[0] for call in worker.calls].count("/local/prepare") == 2
    assert [call[0] for call in worker.calls].count("/local/speak") == 1


def test_pending_prepare_never_claims_success_and_late_old_response_cannot_touch_new_generation():
    async def run():
        worker = Worker()
        enable_worker_features(worker)
        bridge = LocalAvatarBridge(client_factory=worker.client)
        data = await bridge.connect("teacher", "a" * 32, "v=0\r\n")
        binding = bridge.lookup(data["avatar_session_id"])
        original = bridge._request
        started, release = asyncio.Event(), asyncio.Event()
        async def request(path, payload=None, **kwargs):
            if path == "/local/prepare" and payload["generation"] == 0:
                started.set()
                await release.wait()
                return {"ok": True}
            return await original(path, payload, **kwargs)
        bridge._request = request
        pending = asyncio.create_task(bridge.prepare(binding, "old", "shared", 0))
        await started.wait()
        with pytest.raises(AvatarError) as duplicate:
            await bridge.prepare(binding, "old", "shared", 0)
        assert duplicate.value.status == 409
        await bridge.interrupt(binding, 1)
        await bridge.prepare(binding, "new", "shared", 1)
        await bridge.speak(binding, "new", "shared", 1)
        release.set()
        with pytest.raises(AvatarError) as stale:
            await pending
        assert stale.value.status == 409
        assert binding.utterances == {(1, "shared"): "new"}
        assert (await bridge.prepare(binding, "new", "shared", 1))["duplicate"] is True
        assert (await bridge.speak(binding, "new", "shared", 1))["duplicate"] is True
        await bridge.close(binding)
    asyncio.run(run())
