"""Synthetic own-voice protocol tests; no GPU, microphone, voice or cloud calls."""
import base64
import io
import json
import queue
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from local_avatar_runtime.personal_voice import PersonalVoice, validate_boundaries
from local_avatar_runtime.personal_voice_worker import sentence_parts, phrase_parts, synthesize


def test_sentence_spans_preserve_original_text_and_utf16_not_python_codepoints():
    raw = "同学😀你好。\n二十五除以三！剩余解释"
    parts = sentence_parts(raw)
    assert "".join(part[0] for part in parts) == raw
    assert parts[0][1] == 8
    assert parts[-1][1] == len(raw.encode("utf-16-le")) // 2


def test_decimal_and_c_division_are_not_split_as_sentence_stops():
    assert sentence_parts("a = 25 / 3 % 3，2.5只是小数。") == [("a = 25 / 3 % 3，2.5只是小数。", 23)]


@pytest.mark.parametrize("text", [None, "", " \n", "a\0b", "字" * 4001])
def test_invalid_text_is_rejected_before_model_inference(text):
    with pytest.raises(ValueError):
        sentence_parts(text)


def test_only_real_pcm_sentence_end_markers_are_accepted():
    boundaries = [{"name": "sentence-end", "char_index": 2, "length": 0, "audio_offset_ms": 100},
                  {"name": "sentence-end", "char_index": 4, "length": 0, "audio_offset_ms": 200}]
    assert validate_boundaries(boundaries, "一。二。", 3200) == boundaries


@pytest.mark.parametrize("change", [
    {"name": "word"}, {"length": 1}, {"char_index": 5}, {"char_index": True},
    {"audio_offset_ms": -1}, {"audio_offset_ms": float("nan")},
    {"audio_offset_ms": 201}, {"audio_offset_ms": 199},
])
def test_invalid_or_incomplete_endpoint_never_reveals_words(change):
    entry = {"name": "sentence-end", "char_index": 4, "length": 0, "audio_offset_ms": 200}
    entry.update(change)
    with pytest.raises(RuntimeError):
        validate_boundaries([entry], "一。二。", 3200)


def test_nonmonotonic_sentence_positions_and_times_are_rejected():
    with pytest.raises(RuntimeError):
        validate_boundaries([
            {"name": "sentence-end", "char_index": 3, "length": 0, "audio_offset_ms": 100},
            {"name": "sentence-end", "char_index": 2, "length": 0, "audio_offset_ms": 200},
        ], "一。二。", 3200)


def test_sentence_endpoints_follow_actual_unequal_generated_pcm_not_text_length(tmp_path):
    class Engine:
        count = 0
        def run(self, inputs):
            self.count += 1
            assert inputs["prompt_text"] == ""
            assert inputs["return_fragment"] is False
            assert inputs["batch_size"] == 1 and inputs["streaming_mode"] is False
            size = 1600 if self.count == 1 else 4800
            yield 16000, np.ones(size, dtype=np.int16) * 1000
    audio, boundaries = synthesize(Engine(), tmp_path / "own.wav", "", "第一句。二。", lambda: False)
    assert audio.size == 6400
    assert [item["audio_offset_ms"] for item in boundaries] == [100, 400]
    assert [item["char_index"] for item in boundaries] == [4, 6]


def test_phrase_clauses_preserve_utf16_code_and_quoted_commas():
    raw = '咱们先想一想😀，再看 `a,b` 和 "x,y"，接着看 f(a,b)。'
    parts = phrase_parts(raw)
    assert "".join(part[0] for part in parts) == raw
    assert parts[0][1] == len(parts[0][0].encode("utf-16-le")) // 2
    assert any('`a,b`' in part[0] and '"x,y"' in part[0] for part in parts)
    assert any('f(a,b)' in part[0] for part in parts)
    assert parts[-1][1] == len(raw.encode("utf-16-le")) // 2


@pytest.mark.parametrize("raw", ['讲解字符串 printf("这是什么意思？"); 时，先看转义字符。',
    '先看 `printf("问？答");`，再看它的输出。', '```c\nprintf("问？答!");\n```，这里是字符串。'])
def test_question_inside_code_or_string_never_splits_it_or_adds_a_thinking_pause(raw):
    parts = phrase_parts(raw)
    assert "".join(part[0] for part in parts) == raw
    assert not any(part[3] for part in parts)
    assert any('？' in part[0] and ('答' in part[0] or '什么意思' in part[0]) for part in parts)


def test_phrase_events_follow_actual_pcm_and_question_pause_without_wall_clock(tmp_path):
    class Engine:
        def run(self, inputs):
            yield 16000, np.ones(1600, dtype=np.int16) * 1000
    text = "先想一下？咱们再来算。"
    audio, boundaries = synthesize(Engine(), tmp_path / "synthetic.wav", "", text, lambda: False, with_phrases=True)
    assert audio.size == 1600 * 2 + 19200
    assert np.all(audio[1600:20800] == 0)
    starts = [item for item in boundaries if item["name"] == "phrase-start"]
    ends = [item for item in boundaries if item["name"] == "phrase-end"]
    assert [item["audio_offset_ms"] for item in starts] == [0, 1300]
    assert [item["audio_offset_ms"] for item in ends] == [100, 1400]
    assert starts[0]["char_end"] == 5 and starts[1]["char_index"] == 5
    assert validate_boundaries(boundaries, text, audio.size) == boundaries


class SyntheticFragmentEngine:
    """Declared pre-segments and unequal PCM: no model or timing estimates."""
    def __init__(self, pre_segments, sizes, *, rate=16000):
        self.pre_segments = pre_segments
        self.sizes = sizes
        self.rate = rate
        self.calls = []
        self.probes = []
        self.stopped = False
        self.text_preprocessor = SimpleNamespace(pre_seg_text=self.pre_seg_text)

    def pre_seg_text(self, text, language, method):
        assert language == "zh" and method == "cut0"
        self.probes.append(text)
        return self.pre_segments

    def run(self, inputs):
        self.calls.append(inputs.copy())
        assert inputs["return_fragment"] is True
        assert inputs["batch_size"] == 1 and inputs["split_bucket"] is False
        assert inputs["streaming_mode"] is False
        # GPT-SoVITS repeats pre-segmentation inside run before yielding one
        # completed PCM per batch (not streaming token/audio chunks).
        self.pre_seg_text(inputs["text"], inputs["text_lang"], inputs["text_split_method"])
        for index, size in enumerate(self.sizes):
            yield self.rate, np.full(size, (index + 1) * 1000, dtype=np.int16)

    def stop(self):
        self.stopped = True


def test_real_fragment_api_reduces_calls_and_keeps_unequal_phrase_pcm_endpoints(tmp_path):
    text = "同学们先观察这两个整数😀，接下来计算整数相除的结果，最后再检查余数。"
    clauses = phrase_parts(text)
    assert len(clauses) == 3
    engine = SyntheticFragmentEngine([part[0] for part in clauses], [1600, 4800, 3200])
    audio, boundaries = synthesize(engine, tmp_path / "synthetic.wav", "", text,
                                   lambda: False, with_phrases=True)
    assert len(engine.calls) == 1  # Previously one expensive run per clause.
    assert engine.calls[0]["text"] == "\n".join(part[0] for part in clauses)
    assert [cue["audio_offset_ms"] for cue in boundaries if cue["name"] == "phrase-end"] == [100, 400, 600]
    assert [cue["char_index"] for cue in boundaries if cue["name"] == "phrase-end"] == [part[1] for part in clauses]
    assert audio.size == 9600
    assert validate_boundaries(boundaries, text, audio.size) == boundaries


def test_fragment_spans_follow_upstream_short_clause_merge_and_added_punctuation(tmp_path):
    text = "同学们先观察这两个整数，再检查一下刚才计算的结果，好。"
    clauses = phrase_parts(text)
    assert len(clauses) == 3
    # Upstream merge_short_text_in_array appends a trailing <5-char clause to
    # its predecessor. Only these two actual outputs have observable endpoints.
    engine = SyntheticFragmentEngine([clauses[0][0], clauses[1][0] + clauses[2][0]], [1600, 8000])
    audio, boundaries = synthesize(engine, tmp_path / "synthetic.wav", "", text,
                                   lambda: False, with_phrases=True)
    ends = [cue for cue in boundaries if cue["name"] == "phrase-end"]
    assert len(engine.calls) == 1
    assert [(cue["char_index"], cue["audio_offset_ms"]) for cue in ends] == [(clauses[0][1], 100), (clauses[-1][1], 600)]
    assert validate_boundaries(boundaries, text, audio.size) == boundaries

    text = "一，再检查这两个整数， 接下来计算整数相除的结果， 最后再检查余数。"
    clauses = phrase_parts(text)
    assert len(clauses) >= 2
    pre_segments = [part[0] for part in clauses]
    pre_segments[0] = "。" + pre_segments[0]  # get_first(text) has <4 characters.
    engine = SyntheticFragmentEngine(pre_segments, [1600] * len(clauses))
    audio, boundaries = synthesize(engine, tmp_path / "synthetic.wav", "", text,
                                   lambda: False, with_phrases=True)
    assert len([cue for cue in boundaries if cue["name"] == "phrase-end"]) == len(clauses)
    assert validate_boundaries(boundaries, text, audio.size) == boundaries

    text = "同学们先观察这两个整数，接下来计算整数相除的结果。 "
    clauses = phrase_parts(text)
    engine = SyntheticFragmentEngine([clauses[0][0], clauses[1][0] + "。"], [1600, 4800])
    audio, boundaries = synthesize(engine, tmp_path / "synthetic.wav", "", text,
                                   lambda: False, with_phrases=True)
    assert len([cue for cue in boundaries if cue["name"] == "phrase-end"]) == 2
    assert validate_boundaries(boundaries, text, audio.size) == boundaries


@pytest.mark.parametrize("unexpected", ["normalization", "missing", "extra"])
def test_unmapped_or_changed_fragment_results_use_only_the_complete_sentence_endpoint(tmp_path, unexpected):
    text = "同学们先观察这两个整数，接下来计算整数相除的结果，最后再检查余数。"
    clauses = phrase_parts(text)
    segments = [part[0] for part in clauses]
    sizes = [1600, 4800, 3200]
    if unexpected == "normalization":
        segments[0] = "模型把这段文本规范化了，"
    elif unexpected == "missing":
        sizes.pop()
    else:
        sizes.append(1600)
    engine = SyntheticFragmentEngine(segments, sizes)
    audio, boundaries = synthesize(engine, tmp_path / "synthetic.wav", "", text,
                                   lambda: False, with_phrases=True)
    assert len(engine.calls) == 1
    assert [cue["char_index"] for cue in boundaries if cue["name"] == "phrase-end"] == [clauses[-1][1]]
    assert boundaries[-1]["audio_offset_ms"] == sum(sizes) / 16
    assert validate_boundaries(boundaries, text, audio.size) == boundaries


@pytest.mark.parametrize("protected", ['printf("这是什么意思？,答!")', '`printf("问？答!");`',
    'f(a,b)', '```c\nprintf("问？答!");\n```'])
def test_batched_phrases_keep_code_protected_and_pause_only_after_a_real_question(tmp_path, protected):
    explanation = f"同学们先观察这段表达式 {protected}，接下来分析表达式的计算结果。"
    text = explanation + "现在你能说明理由吗？"
    clauses = phrase_parts(explanation)
    engine = SyntheticFragmentEngine([part[0] for part in clauses], [1600, 4800])
    audio, boundaries = synthesize(engine, tmp_path / "synthetic.wav", "", text,
                                   lambda: False, with_phrases=True)
    assert len(engine.calls) == 2  # One protected sentence plus the question.
    assert protected in engine.calls[0]["text"]
    protected_start = len(explanation[:explanation.index(protected)].encode("utf-16-le")) // 2
    protected_end = protected_start + len(protected.encode("utf-16-le")) // 2
    assert not any(protected_start < cue["char_index"] < protected_end for cue in boundaries)
    assert np.all(audio[-19200:] == 0)
    assert np.count_nonzero(audio == 0) == 19200
    assert boundaries[-1]["audio_offset_ms"] - boundaries[-2]["audio_offset_ms"] == 1200
    assert validate_boundaries(boundaries, text, audio.size) == boundaries


def test_fragment_offsets_use_resampled_pcm_sizes(tmp_path):
    text = "同学们先观察这两个整数，接下来计算整数相除的结果。"
    clauses = phrase_parts(text)
    engine = SyntheticFragmentEngine([part[0] for part in clauses], [2400, 7200], rate=24000)
    audio, boundaries = synthesize(engine, tmp_path / "synthetic.wav", "", text,
                                   lambda: False, with_phrases=True)
    assert audio.size == 6400
    assert [cue["audio_offset_ms"] for cue in boundaries if cue["name"] == "phrase-end"] == [100, 400]
    assert validate_boundaries(boundaries, text, audio.size) == boundaries


@pytest.mark.parametrize("cancel_at", [1, 2, 3, 4, 5, 6])
def test_batched_fragment_cancellation_never_returns_pcm_or_enters_the_next_sentence(tmp_path, cancel_at):
    text = "同学们先观察这两个整数，接下来计算整数相除的结果。下一句。"
    clauses = phrase_parts(text)[:-1]
    engine = SyntheticFragmentEngine([part[0] for part in clauses], [1600, 4800])
    checks = 0
    def cancelled():
        nonlocal checks
        checks += 1
        return checks >= cancel_at
    with pytest.raises(InterruptedError):
        synthesize(engine, tmp_path / "synthetic.wav", "", text, cancelled, with_phrases=True)
    assert engine.stopped
    assert len(engine.calls) <= 1


def test_cancel_during_fragment_preview_does_not_reset_stop_with_a_new_run(tmp_path):
    text = "同学们先观察这两个整数，接下来计算整数相除的结果。"
    engine = SyntheticFragmentEngine([part[0] for part in phrase_parts(text)], [1600, 4800])
    was_cancelled = False
    def pre_seg_text(*args):
        nonlocal was_cancelled
        was_cancelled = True
        return engine.pre_segments
    engine.text_preprocessor.pre_seg_text = pre_seg_text
    with pytest.raises(InterruptedError):
        synthesize(engine, tmp_path / "synthetic.wav", "", text,
                   lambda: was_cancelled, with_phrases=True)
    assert engine.stopped and not engine.calls


@pytest.mark.parametrize("change", [{"char_end": 1}, {"char_end": True}, {"char_end": 99},
    {"char_index": 1}, {"audio_offset_ms": float("nan")}, {"length": 1}])
def test_malformed_phrase_span_never_exposes_a_future_caption(change):
    boundaries = [{"name": "phrase-start", "char_index": 0, "char_end": 3, "length": 0, "audio_offset_ms": 0},
                  {"name": "phrase-end", "char_index": 3, "length": 0, "audio_offset_ms": 100},
                  {"name": "sentence-end", "char_index": 3, "length": 0, "audio_offset_ms": 100}]
    boundaries[0].update(change)
    with pytest.raises(RuntimeError):
        validate_boundaries(boundaries, "😀。", 1600)


def test_phrase_pair_missing_end_or_nonmonotonic_pcm_is_rejected():
    start = {"name": "phrase-start", "char_index": 0, "char_end": 2, "length": 0, "audio_offset_ms": 0}
    with pytest.raises(RuntimeError):
        validate_boundaries([start], "一。", 1600)
    with pytest.raises(RuntimeError):
        validate_boundaries([start, {"name": "phrase-end", "char_index": 2, "length": 0, "audio_offset_ms": 0},
                             {"name": "sentence-end", "char_index": 2, "length": 0, "audio_offset_ms": 100}], "一。", 1600)


def test_cancelled_generation_does_not_return_stale_pcm(tmp_path):
    class Engine:
        stopped = False
        def run(self, inputs):
            yield 16000, np.ones(1600, dtype=np.int16)
        def stop(self):
            self.stopped = True
    calls = []
    def cancelled():
        calls.append(True)
        return len(calls) > 1
    engine = Engine()
    with pytest.raises(InterruptedError):
        synthesize(engine, tmp_path / "own.wav", "", "一。", cancelled)
    assert engine.stopped


def test_audio_only_does_not_falsely_require_or_claim_reviewed_transcript(tmp_path):
    root = tmp_path / "personal-voice"
    root.mkdir()
    config = {"enabled": True, "reference_mode": "audio-only", "transcript": "", "transcript_reviewed": False}
    (root / "reference.json").write_text(json.dumps(config), encoding="utf-8")
    assert PersonalVoice(root).configured()
    config["transcript"] = "未校对识别结果"
    (root / "reference.json").write_text(json.dumps(config), encoding="utf-8")
    assert not PersonalVoice(root).configured()


def test_unreviewed_text_reference_cannot_be_enabled(tmp_path):
    root = tmp_path / "personal-voice"
    root.mkdir()
    config = {"enabled": True, "reference_mode": "reviewed-text", "transcript_reviewed": False}
    (root / "reference.json").write_text(json.dumps(config), encoding="utf-8")
    assert not PersonalVoice(root).configured()


@pytest.mark.parametrize("config", [[], None, "not-a-config", 42])
def test_valid_json_nonobject_configuration_fails_closed(tmp_path, config):
    root = tmp_path / "personal-voice"
    root.mkdir()
    (root / "reference.json").write_text(json.dumps(config), encoding="utf-8")
    assert not PersonalVoice(root).configured()


def test_source_checker_and_model_loaders_do_not_rely_on_inherited_path_or_fp32_copy():
    source = Path("local_avatar_runtime/personal_voice_worker.py").read_text(encoding="utf-8")
    assert '"Git/cmd/git.exe"' in source
    assert "timeout=15" in source
    assert "low_cpu_mem_usage=True" in source
    assert "_personal_model_dtype" in source


def fake_voice(tmp_path, monkeypatch, replies):
    voice = PersonalVoice(tmp_path / "personal-voice")
    monkeypatch.setattr(voice, "_launch", lambda current: None)
    class Process:
        stdin = io.StringIO()
        stdout = None
        stderr = None
        def poll(self):
            return None
    voice.process = Process()
    voice.responses = queue.Queue()
    def write(value):
        voice.process.stdin.write(json.dumps(value) + "\n")
        for reply in replies:
            voice.responses.put({"id": value["id"], **reply})
    monkeypatch.setattr(voice, "_write", write)
    return voice


def test_ipc_pcm_is_copied_float32_and_not_exposed_as_narration(tmp_path, monkeypatch):
    pcm = np.full(1600, .1, dtype="<f4")
    reply = {"type": "result", "sample_rate": 16000, "samples": 1600,
             "pcm_f32le": base64.b64encode(pcm.tobytes()).decode(),
             "boundaries": [{"name": "sentence-end", "char_index": 2, "length": 0, "audio_offset_ms": 100}],
             "synthesis_seconds": .2}
    voice = fake_voice(tmp_path, monkeypatch, [reply])
    audio, boundaries = voice.synthesize("一。", with_boundaries=True)
    assert audio.dtype == np.float32 and audio.flags.writeable
    assert np.allclose(audio, pcm)
    assert boundaries[0]["audio_offset_ms"] == 100
    assert "一。" not in json.dumps(voice.last_metrics, ensure_ascii=False)


def test_stale_ipc_result_cannot_be_returned_for_new_request(tmp_path, monkeypatch):
    voice = fake_voice(tmp_path, monkeypatch, [
        {"type": "result", "id": "stale"},
        {"type": "error", "category": "SyntheticFailure", "code": "synthesis_failed"},
    ])
    with pytest.raises(RuntimeError, match="SyntheticFailure"):
        voice.synthesize("一。")


def test_pcm_metadata_and_finiteness_fail_closed(tmp_path, monkeypatch):
    voice = fake_voice(tmp_path, monkeypatch, [{"type": "result", "sample_rate": 22050, "samples": 1}])
    closed = []
    monkeypatch.setattr(voice, "close", lambda: closed.append(True))
    with pytest.raises(RuntimeError, match="metadata"):
        voice.synthesize("一。")
    assert closed


def test_no_public_web_server_or_unsafe_global_torch_policy_is_used():
    source = Path("local_avatar_runtime/personal_voice_worker.py").read_text(encoding="utf-8")
    adapter = Path("local_avatar_runtime/personal_voice.py").read_text(encoding="utf-8")
    assert "weights_only=True" in source
    assert "torch.load =" not in source
    assert "socket.socket.connect = deny_network" in source
    assert "TRANSFORMERS_OFFLINE" in adapter and "CREATE_NO_WINDOW" in adapter
    assert "api_v2.py" not in adapter and "uvicorn" not in adapter
    assert '"text": text' in adapter
    assert 'str(helper), "--root"' in adapter
