"""Use synthetic tones only: duration, pitch, safe bounds and source endpoints."""
import numpy as np
import pytest
from local_avatar_runtime.speech_pacing import pace_clause, stretch_voice
from local_avatar_runtime.personal_voice_worker import synthesize
from local_avatar_runtime.personal_voice import validate_boundaries


def tone(seconds, frequency=220):
    t = np.arange(round(seconds * 16000)) / 16000
    return (.2 * np.sin(2 * np.pi * frequency * t)).astype(np.float32)


@pytest.mark.parametrize("tempo", [.9, 1.1])
def test_tempo_changes_duration_and_keeps_pitch(tempo):
    pcm = stretch_voice(tone(2), tempo)
    assert pcm.size == round(32000 / tempo)
    spectrum = np.abs(np.fft.rfft(pcm[320:-320]))
    peak = np.fft.rfftfreq(pcm.size - 640, 1 / 16000)[spectrum.argmax()]
    assert abs(peak - 220) < 3
    assert pcm.dtype == np.float32 and np.isfinite(pcm).all()
    assert np.max(np.abs(pcm)) <= .201


@pytest.mark.parametrize("tempo", [0, .8, 1.2, True, float('nan')])
def test_unsafe_tempo_is_rejected(tempo):
    with pytest.raises(ValueError):
        stretch_voice(tone(1), tempo)


@pytest.mark.parametrize('tempo', [.9, 1.1])
def test_nonperiodic_quiet_clause_preserves_the_real_final_consonant(tempo):
    source = np.zeros(16000, dtype=np.float32)
    source[-160:] = np.random.default_rng(42).uniform(-.1, .1, 160)
    result = stretch_voice(source, tempo)
    assert result.size == round(source.size / tempo)
    assert np.array_equal(result[-320:], source[-320:])
    assert np.array_equal(result[:320], source[:320])


@pytest.mark.parametrize('tempo', [.9, 1.1])
def test_ending_anchor_is_crossfaded_without_a_new_join_click(tempo):
    source = tone(2)
    result = stretch_voice(source, tempo)
    assert np.array_equal(result[-320:], source[-320:])
    # A 220 Hz / 0.2 tone has natural adjacent differences <= .018.
    # The tail fade must not create a phase discontinuity above that scale.
    assert np.max(np.abs(np.diff(result[-680:]))) < .022


def test_fast_clause_slowed_and_slow_clause_sped_up_with_bounded_correction():
    text = "我们按照运算顺序依次计算每个表达式。"
    fast, fast_metrics = pace_clause(tone(1.5), text)
    slow, slow_metrics = pace_clause(tone(6), text)
    assert fast.size > 24000 and slow.size < 96000
    assert fast_metrics['tempo'] == .9 and slow_metrics['tempo'] == 1.1
    assert fast_metrics['output_cps'] < fast_metrics['input_cps']
    assert slow_metrics['output_cps'] > slow_metrics['input_cps']


@pytest.mark.parametrize("text", ['先看题目。', 'int a = 25 / 3;', '变量 a 的值是 25。'])
def test_short_cues_and_code_are_not_time_stretched(text):
    source = tone(2)
    result, metrics = pace_clause(source, text)
    assert result is source and not metrics['adjusted']


def test_leading_and_trailing_real_silence_are_preserved():
    source = np.concatenate([np.zeros(640), tone(1.5), np.zeros(960)]).astype(np.float32)
    result, metrics = pace_clause(source, "我们按照运算顺序依次计算每个表达式。")
    assert metrics['adjusted']
    assert np.array_equal(result[:640], source[:640])
    assert np.array_equal(result[-960:], source[-960:])


def test_worker_boundaries_follow_paced_samples_and_keep_original_source_span(tmp_path):
    text = "我们按照运算顺序依次计算每个表达式。"
    class Engine:
        def run(self, inputs):
            yield 16000, tone(1.5)
        def stop(self):
            pass
    pcm, boundaries = synthesize(Engine(), tmp_path/'synthetic.wav', '', text, lambda: False)
    assert pcm.size > 24000
    assert boundaries[-1]['audio_offset_ms'] == pcm.size / 16
    assert boundaries[-1]['char_index'] == len(text)
    assert validate_boundaries(boundaries, text, pcm.size) == boundaries


def test_paced_utf16_spans_and_thinking_silence_stay_on_actual_sample_clock(tmp_path):
    text = "我们按照运算顺序依次计算每个表达式🙂？再检查计算步骤是否正确。"
    class Engine:
        def run(self, inputs):
            yield 16000, tone(1.5)
        def stop(self):
            pass
    pcm, boundaries = synthesize(Engine(), tmp_path/'synthetic.wav', '', text,
                                 lambda: False, with_phrases=True)
    first_end = len(text.split('？')[0].encode('utf-16-le')) // 2 + 1
    phrase_end = next(b for b in boundaries if b['name'] == 'phrase-end')
    sentence_end = next(b for b in boundaries if b['name'] == 'sentence-end')
    assert phrase_end['char_index'] == first_end
    assert sentence_end['audio_offset_ms'] - phrase_end['audio_offset_ms'] == 1200
    start_sample = round(phrase_end['audio_offset_ms'] * 16)
    assert not np.any(pcm[start_sample:start_sample + 19200])
    assert boundaries[-1]['char_index'] == len(text.encode('utf-16-le')) // 2
    assert boundaries[-1]['audio_offset_ms'] == pcm.size / 16
    assert validate_boundaries(boundaries, text, pcm.size) == boundaries
