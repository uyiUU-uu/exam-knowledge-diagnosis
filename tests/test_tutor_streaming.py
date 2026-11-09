"""Real-time tutor contracts, safety and interruption, without paid API calls."""
import asyncio
import json

import httpx
import pytest

from api.routers import tutor
from grading.llm_client import LLMClient, LLMConfig
from tests.test_tutor_dialogue import client, explain, headers
from tutor import dialogue, streaming
from tutor.session_store import TutorSessions


@pytest.fixture(autouse=True)
def isolate_temporary_fragments(monkeypatch):
    monkeypatch.setattr(tutor, "_interrupted_fragments", {})
    monkeypatch.setattr(tutor, "_fragment_cleanup_timer", None)


def events(response):
    assert response.headers["content-type"].startswith("text/event-stream")
    result = []
    for frame in response.text.strip().split("\n\n"):
        lines = frame.splitlines()
        result.append((lines[0][7:], json.loads(lines[1][6:])))
    return result


def stream_path(client):
    sid = explain(client)["session_id"]
    return sid, f"/api/tutor/sessions/{sid}/messages/stream"


def install_transport(monkeypatch, lines, status=200, content_type="text/event-stream", captured=None,
                      original=httpx.AsyncClient):
    def handler(request):
        if captured is not None:
            captured.append(request)
        return httpx.Response(status, text=lines, headers={"content-type": content_type})
    def factory(**kwargs):
        return original(transport=httpx.MockTransport(handler), **kwargs)
    monkeypatch.setattr(httpx, "AsyncClient", factory)


def chunk(text="", **delta):
    return "data: " + json.dumps({"choices": [{"delta": {"content": text, **delta}}]}, ensure_ascii=False) + "\n\n"


def collect(llm):
    async def run():
        return [part async for part in streaming.answer_chunks(llm, "system", "user")]
    return asyncio.run(run())


def model(**values):
    return LLMClient(LLMConfig(api_key="sk-synthetic-not-real", model="deepseek-flash",
                             base_url="https://api.deepseek.com", **values))


def test_adapter_streams_content_only_and_forces_tutor_policy(monkeypatch):
    captured = []
    install_transport(monkeypatch, chunk(reasoning_content="private chain") + chunk("换种方式解释。")
                      + "data: [DONE]\n\n", captured=captured)
    assert collect(model()) == ["换种方式解释。"]
    request = captured[0]
    body = json.loads(request.content)
    assert body["stream"] is True and body["thinking"] == {"type": "disabled"}
    assert body["max_tokens"] == 2000 and body["messages"][0]["role"] == "system"
    assert str(request.url) == "https://api.deepseek.com/chat/completions"


def test_upstream_cannot_echo_credentials_across_answer_deltas(monkeypatch):
    llm = model()
    install_transport(monkeypatch, chunk("讲解 sk-synthe") + chunk("tic-not-real，已隐藏。") + "data: [DONE]\n\n")
    answer = "".join(collect(llm))
    assert llm.config.api_key not in answer and "sk-synthe" not in answer
    assert "[私密信息已隐藏]" in answer


@pytest.mark.parametrize("status", [302, 401, 402, 429, 500])
def test_adapter_upstream_errors_are_static_and_redirects_not_followed(monkeypatch, status):
    captured = []
    install_transport(monkeypatch, 'private sk-synthetic-not-real', status, captured=captured)
    with pytest.raises(streaming.TutorStreamError) as error:
        collect(model())
    assert error.value.code == "provider_unavailable" and len(captured) == 1
    assert "private" not in str(error.value) and "sk-" not in str(error.value)


@pytest.mark.parametrize("lines", [chunk("半句"), "data: {bad json\n\n",
    chunk(reasoning_content="not answer") + "data: [DONE]\n\n",
    'data: {"choices": [{"delta": {"content": 13}}]}\n\n',
    'data: {"error": {"message":"secret"}}\n\n'])
def test_adapter_rejects_incomplete_empty_and_malformed_answers(monkeypatch, lines):
    install_transport(monkeypatch, lines)
    with pytest.raises(streaming.TutorStreamError):
        collect(model())


def test_adapter_limits_output_and_does_not_emit_length_stop_as_complete(monkeypatch):
    install_transport(monkeypatch, chunk("a" * (streaming.MAX_OUTPUT_CHARS + 1)) + "data: [DONE]\n\n")
    with pytest.raises(streaming.TutorStreamError) as error:
        collect(model())
    assert error.value.code == "response_limit"
    install_transport(monkeypatch, chunk("半段") + 'data: {"choices":[{"delta":{},"finish_reason":"length"}]}\n\n')
    with pytest.raises(streaming.TutorStreamError) as error:
        collect(model())
    assert error.value.code == "incomplete_response"


def test_adapter_bounds_unterminated_wire_lines(monkeypatch):
    install_transport(monkeypatch, "data: " + "x" * (streaming.MAX_FRAME_CHARS + 1))
    with pytest.raises(streaming.TutorStreamError) as error:
        collect(model())
    assert error.value.code == "response_limit"


def test_async_transport_closes_on_cancel_and_overall_timeout(monkeypatch):
    original = httpx.AsyncClient
    closed = []
    started = asyncio.Event()
    class SlowStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield chunk("开头。").encode()
            started.set()
            await asyncio.Event().wait()
        async def aclose(self):
            closed.append(True)
    def handler(request):
        return httpx.Response(200, stream=SlowStream(), headers={"content-type": "text/event-stream"})
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs))
    async def run():
        async def consume():
            return [part async for part in streaming.answer_chunks(model(), "system", "user")]
        task = asyncio.create_task(consume())
        await asyncio.wait_for(started.wait(), 1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert closed
    asyncio.run(run())
    monkeypatch.setattr(streaming, "TOTAL_TIMEOUT", .02)
    with pytest.raises(streaming.TutorStreamError) as error:
        collect(model())
    assert error.value.code == "timeout" and len(closed) == 2


@pytest.mark.parametrize("base_url", ["http://external.test", "https://secret:pass@example.test",
                                     "https://example.test?key=secret"])
def test_adapter_rejects_unsafe_endpoints_before_network(monkeypatch, base_url):
    llm = model()
    llm.config.base_url = base_url
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: pytest.fail("Unexpected network"))
    with pytest.raises(streaming.TutorStreamError) as error:
        collect(llm)
    assert error.value.code == "invalid_config"


def test_prompt_only_reads_saved_script_and_continue_is_bridge_not_replay():
    script = {"steps": [{"script": "先判断条件。再检查下标。"}, {"script": "接下来比较 n-1。"}]}
    context = {"question_text": "数组下标", "student_answer": "n", "reference_answer": "n-1"}
    system, user = dialogue.followup_prompt(context, [{"role": "user", "text": "为什么 n 越界？"}],
        "听懂了，继续讲", script, {"step_index": 0, "sentence_index": 1, "spoken_chars": 6}, "continue")
    assert "1 到 3 句" in system and "不要再提确认" in system and "不要重讲整道题" in system
    assert "先判断条件" in user and "接下来比较" in user and "为什么 n 越界" in user
    system, _ = dialogue.followup_prompt(context, [], "为什么", script)
    assert "换一种表达" in system and "确认理解" in system
    assert dialogue.playback_context(script, {"step_index": 99}) == {"position_known": False}


def test_stream_route_contract_persists_complete_turn_and_idempotency(client, monkeypatch):
    sid, path = stream_path(client)
    prompts = []
    async def parts(llm, system, user):
        prompts.append((system, user))
        yield "因为 n 是越界下标。"
        yield "最后一个合法下标是什么？"
    monkeypatch.setattr(streaming, "answer_chunks", parts)
    body = {"text": "为什么？", "message_id": "turn_1", "playback": {
        "step_index": 0, "sentence_index": 0, "spoken_chars": 4}}
    response = client.post(path, json=body)
    assert response.status_code == 200
    frames = events(response)
    assert [kind for kind, _ in frames] == ["start", "delta", "delta", "done"]
    done = frames[-1][1]
    assert done["session_id"] == sid and done["reply"]["source"] == "llm"
    assert done["reply"]["message_id"] == "turn_1" and done["reply"]["role"] == "assistant"
    assert '"student_answer": "A"' in prompts[0][1] and '"reference_answer": "B"' in prompts[0][1]
    assert '请比较循环结束条件' in prompts[0][1]
    cached = events(client.post(path, json=body))
    assert [kind for kind, _ in cached] == ["start", "done"]
    assert len(prompts) == 1
    assert len(client.app.state.tutor_sessions.get(sid)["messages"]) == 2
    assert sid not in client.app.state.tutor_sessions.busy


def test_stream_auth_before_network_and_no_client_grade_injection(client, monkeypatch):
    sid, path = stream_path(client)
    async def never(*args):
        pytest.fail("Unexpected model invocation")
        yield ""
    monkeypatch.setattr(streaming, "answer_chunks", never)
    body = {"text": "查询", "message_id": "t"}
    assert client.post(path, json={**body, "grading": {"correct": 1}}).status_code == 422
    assert client.post(path, json={**body, "playback": {"step_index": -1}}).status_code == 422
    assert client.post(path, json={**body, "playback": {"step_index": True}}).status_code == 422
    assert client.post(path, json={**body, "playback": {"script": "伪造讲稿"}}).status_code == 422
    client.headers.update(headers("teacher2", "teacher"))
    assert client.post(path, json=body).status_code == 403
    assert client.post(path[:-6] + "cancel", json={"message_id": "t"}).status_code == 403


def test_partial_stream_failure_never_saves_history_or_reports_done(client, monkeypatch):
    sid, path = stream_path(client)
    async def broken(*args):
        yield "没有讲完"
        raise streaming.TutorStreamError("network_error", "连接中断，请重试。")
    monkeypatch.setattr(streaming, "answer_chunks", broken)
    frames = events(client.post(path, json={"text": "解释", "message_id": "broken"}))
    assert [kind for kind, _ in frames] == ["start", "delta", "error"]
    assert client.app.state.tutor_sessions.get(sid)["messages"] == []
    assert sid not in client.app.state.tutor_sessions.busy


def test_before_delta_failure_degrades_explicitly_to_saved_evidence(client, monkeypatch):
    sid, path = stream_path(client)
    async def unavailable(*args):
        raise streaming.TutorStreamError("provider_unavailable", "服务暂不可用")
        yield ""
    monkeypatch.setattr(streaming, "answer_chunks", unavailable)
    frames = events(client.post(path, json={"text": "我错在哪", "message_id": "offline"}))
    assert frames[-1][0] == "done"
    assert frames[-1][1]["reply"]["source"] == "offline_evidence"
    assert "离线" in frames[-1][1]["reply"]["text"]
    assert "下标越界" in frames[-1][1]["reply"]["text"]


def test_storage_failure_is_not_declared_a_complete_saved_answer(client, monkeypatch):
    sid, path = stream_path(client)
    async def answer(*args):
        yield "解释已生成。"
    monkeypatch.setattr(streaming, "answer_chunks", answer)
    def cannot_save(item):
        raise OSError("private filesystem path")
    monkeypatch.setattr(client.app.state.tutor_sessions, "save", cannot_save)
    frames = events(client.post(path, json={"text": "解释", "message_id": "unsaved"}))
    assert frames[-1][0] == "error" and frames[-1][1]["code"] == "history_unavailable"
    assert "private" not in json.dumps(frames)
    assert client.app.state.tutor_sessions.get(sid)["messages"] == []
    assert sid not in client.app.state.tutor_sessions.busy


def test_unexpected_transport_exception_is_sanitized(client, monkeypatch):
    sid, path = stream_path(client)
    async def failed(*args):
        yield "半句。"
        raise RuntimeError("secret credential must not appear")
    monkeypatch.setattr(streaming, "answer_chunks", failed)
    frames = events(client.post(path, json={"text": "解释", "message_id": "internal"}))
    assert frames[-1][0] == "error" and frames[-1][1]["code"] == "stream_error"
    assert "credential" not in json.dumps(frames)
    assert client.app.state.tutor_sessions.get(sid)["messages"] == []


def test_continue_route_has_bridge_intent_and_does_not_modify_grade(client, monkeypatch):
    sid, path = stream_path(client)
    before = client.app.state.grade_store.get_exam("S001")
    async def bridge(llm, system, user):
        assert "不要再提确认" in system and "continue" in user
        yield "接下来沿着数组下标的边界继续检查。"
    monkeypatch.setattr(streaming, "answer_chunks", bridge)
    result = client.post(path, json={"text": "听懂了，继续讲", "message_id": "bridge", "intent": "continue"})
    assert events(result)[-1][0] == "done"
    assert client.app.state.tutor_sessions.get(sid)["messages"][0]["intent"] == "continue"
    assert client.app.state.grade_store.get_exam("S001") == before


def test_cancel_no_active_turn_is_safe_and_message_specific(client):
    sid, path = stream_path(client)
    result = client.post(path[:-6] + "cancel", json={"message_id": "old"})
    assert result.status_code == 200 and result.json() == {"cancelled": False, "message_id": "old"}


def test_cancel_inflight_closes_adapter_releases_lock_and_saves_nothing(tmp_path, monkeypatch):
    store = TutorSessions(str(tmp_path / "sessions"))
    item = store.create("owner", {"question_text": "数组", "kp_ids": []}, {"steps": []})
    closed = []
    waiting = asyncio.Event()
    async def unfinished(*args):
        try:
            yield "半句"
            waiting.set()
            await asyncio.Event().wait()
        finally:
            closed.append(True)
    monkeypatch.setattr(streaming, "answer_chunks", unfinished)
    class Request:
        async def is_disconnected(self):
            return False
    async def run():
        turn = await tutor._begin_stream_turn(store, item["id"], "old")
        req = tutor.StreamFollowupReq(text="解释", message_id="old")
        async def consume():
            return [value async for value in tutor._followup_events(turn, item, req, None, Request())]
        task = asyncio.create_task(consume())
        await asyncio.wait_for(waiting.wait(), 1)
        new = await tutor._begin_stream_turn(store, item["id"], "new")
        assert closed and turn.released and task.done()
        assert store.get(item["id"])["messages"] == []
        assert item["id"] in store.busy
        new.finish()
        assert item["id"] not in store.busy
    asyncio.run(run())


def test_disconnected_client_does_not_persist(tmp_path, monkeypatch):
    store = TutorSessions(str(tmp_path / "sessions"))
    item = store.create("owner", {"question_text": "数组", "kp_ids": []}, {"steps": []})
    closed = []
    async def parts(*args):
        try:
            yield "回答完整，但用户已离开"
        finally:
            closed.append(True)
    monkeypatch.setattr(streaming, "answer_chunks", parts)
    class Request:
        async def is_disconnected(self):
            return True
    async def run():
        turn = await tutor._begin_stream_turn(store, item["id"], "gone")
        req = tutor.StreamFollowupReq(text="解释", message_id="gone")
        result = [value async for value in tutor._followup_events(turn, item, req, None, Request())]
        assert len(result) == 1 and "event: start" in result[0]
    asyncio.run(run())
    assert closed and store.get(item["id"])["messages"] == [] and not store.busy


def test_http_cancel_interrupts_active_stream_and_next_question_works(client, monkeypatch):
    sid, path = stream_path(client)
    started = asyncio.Event()
    closed = []
    async def unfinished(*args):
        try:
            yield "还没完成的解释"
            started.set()
            await asyncio.Event().wait()
        finally:
            closed.append(True)
    monkeypatch.setattr(streaming, "answer_chunks", unfinished)
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app),
                                     base_url="http://testserver", headers=dict(client.headers)) as browser:
            task = asyncio.create_task(browser.post(path, json={"text": "解释", "message_id": "cancel_me"}))
            await asyncio.wait_for(started.wait(), 1)
            mismatched = await browser.post(path[:-6] + "cancel", json={"message_id": "unrelated"})
            assert mismatched.json()["cancelled"] is False and not task.done()
            result = await browser.post(path[:-6] + "cancel", json={"message_id": "cancel_me"})
            assert result.json()["cancelled"] is True
            stream = await asyncio.wait_for(task, 1)
            assert [kind for kind, _ in events(stream)] == ["start", "delta"]
            assert closed and client.app.state.tutor_sessions.get(sid)["messages"] == []
            assert sid not in client.app.state.tutor_sessions.busy
            async def complete(*args):
                system, user = args[1:]
                assert "还没完成的解释" in user
                assert "上一轮未完成的临时讲解" in user and "不是完整结论" in user
                assert "不是完整结论或评分依据" in system
                yield "新的完整回答。"
            monkeypatch.setattr(streaming, "answer_chunks", complete)
            response = await browser.post(path, json={"text": "新的问题", "message_id": "new"})
            assert events(response)[-1][0] == "done"
            assert tutor._interrupted_fragment_for(client.app.state.tutor_sessions, sid) is None
    asyncio.run(run())


def test_new_stream_supersedes_old_and_uses_last_public_fragment(client, monkeypatch):
    sid, path = stream_path(client)
    started = asyncio.Event()
    async def answer(llm, system, user):
        if "【学生输入】\n原问题" in user:
            yield "数组 n 个元素的最后一个下标是 n-1，因为从零计数。"
            started.set()
            await asyncio.Event().wait()
        else:
            assert "从零计数" in user and "你刚才那句是什么意思" in user
            assert "上一轮未完成的临时讲解" in user
            yield "从零计数就是第一个元素编号为零。"
    monkeypatch.setattr(streaming, "answer_chunks", answer)
    async def run():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=client.app),
                                     base_url="http://testserver", headers=dict(client.headers)) as browser:
            old = asyncio.create_task(browser.post(path, json={"text": "原问题", "message_id": "old"}))
            await asyncio.wait_for(started.wait(), 1)
            response = await browser.post(path, json={"text": "你刚才那句是什么意思", "message_id": "new"})
            assert events(response)[-1][0] == "done"
            assert [kind for kind, _ in events(await old)] == ["start", "delta"]
    asyncio.run(run())
    messages = client.app.state.tutor_sessions.get(sid)["messages"]
    assert len(messages) == 2 and messages[0]["message_id"] == "new"
    # The temporary original explanation itself is never stored as a chat turn.
    assert "因为从零计数" not in json.dumps(messages, ensure_ascii=False)


def remember_partial(store, sid, text):
    turn = tutor._StreamTurn(store, sid, "interrupted")
    turn.cancelled = True
    turn.public_partial = text[-tutor._FRAGMENT_MAX_CHARS:]
    turn.finish()


def test_temporary_fragment_is_bounded_private_and_expires(tmp_path, monkeypatch):
    store = TutorSessions(str(tmp_path / "sessions"))
    other = TutorSessions(str(tmp_path / "other"))
    item = store.create("owner", {"question_text": "数组"}, {"steps": []})
    clock = [100.0]
    monkeypatch.setattr(tutor, "_fragment_clock", lambda: clock[0])
    remember_partial(store, item["id"], "开头不需保留" + "a" * 3000 + "最后一句")
    text = tutor._interrupted_fragment_for(store, item["id"])
    assert len(text) == 2000 and text.endswith("最后一句") and "开头" not in text
    assert tutor._interrupted_fragment_for(store, "f" * 32) is None
    assert tutor._interrupted_fragment_for(other, item["id"]) is None
    assert store.get(item["id"])["messages"] == []
    clock[0] = 189.9
    assert tutor._interrupted_fragment_for(store, item["id"])
    clock[0] = 190.0
    assert tutor._interrupted_fragment_for(store, item["id"]) is None
    assert not tutor._interrupted_fragments


def test_temporary_fragment_cache_has_global_entry_limit(tmp_path, monkeypatch):
    store = TutorSessions(str(tmp_path / "sessions"))
    clock = [0.0]
    monkeypatch.setattr(tutor, "_fragment_clock", lambda: clock[0])
    for index in range(tutor._FRAGMENT_MAX_ENTRIES + 4):
        clock[0] += 0.1
        remember_partial(store, f"{index:032x}", "公开未完成片段")
    assert len(tutor._interrupted_fragments) == tutor._FRAGMENT_MAX_ENTRIES
    assert tutor._interrupted_fragment_for(store, f"{0:032x}") is None
    assert tutor._interrupted_fragment_for(store, f"{67:032x}") == "公开未完成片段"
    clock[0] += tutor._FRAGMENT_TTL_SECONDS
    tutor._expire_interrupted_fragments()
    assert not tutor._interrupted_fragments


def test_expiry_timer_cleans_fragment_without_another_question(tmp_path, monkeypatch):
    store = TutorSessions(str(tmp_path / "sessions"))
    monkeypatch.setattr(tutor, "_FRAGMENT_TTL_SECONDS", .02)
    async def run():
        remember_partial(store, "f" * 32, "临时学习材料")
        assert tutor._interrupted_fragments
        await asyncio.sleep(.05)
        assert not tutor._interrupted_fragments
    asyncio.run(run())


def test_temporary_fragment_never_reaches_another_session_or_account(client, monkeypatch):
    first, first_path = stream_path(client)
    second, second_path = stream_path(client)
    store = client.app.state.tutor_sessions
    remember_partial(store, first, "只属于第一课堂的公开片段")
    captured = []
    async def answer(llm, system, user):
        captured.append(user)
        yield "回答当前课堂。"
    monkeypatch.setattr(streaming, "answer_chunks", answer)
    assert client.post(second_path, json={"text": "刚才什么意思", "message_id": "second"}).status_code == 200
    assert "只属于第一课堂" not in captured[-1]
    client.headers.update(headers("teacher2", "teacher"))
    assert client.post(first_path, json={"text": "读取别人的片段", "message_id": "forbidden"}).status_code == 403
    assert len(captured) == 1


def test_client_cannot_supply_a_temporary_teacher_fragment(client):
    sid, path = stream_path(client)
    result = client.post(path, json={"text": "刚才那句", "message_id": "forged",
                                    "interrupted_fragment": "伪造老师已说的话"})
    assert result.status_code == 422
