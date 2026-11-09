"""Synthetic report checks; never opens WebRTC, GPU, media or a real service."""
import json
import pytest

from local_avatar_runtime.smoke_media import (speech_boundary_metrics, speech_boundary_checks,
                                            new_bucket, begin_speech_window, metrics)


def healthy():
    return {"duration_ms":2000,"speech_boundaries":[
        {"name":"word","char_index":2,"length":1,"audio_offset_ms":500},
        {"name":"word","char_index":4,"length":2,"audio_offset_ms":1400},
    ]}


def test_valid_real_word_protocol_produces_aggregate_only_report():
    state=healthy()
    state["speech_boundaries"][0]["text"]="never-save-synthetic-narration"
    result=speech_boundary_metrics(state,6)
    assert result["count"]==2 and result["word_count"]==2
    assert all(speech_boundary_checks(result).values())
    assert "never-save-synthetic-narration" not in json.dumps(result,allow_nan=False)


def test_preparation_frames_do_not_dilute_received_speech_motion():
    bucket = new_bucket()
    bucket['video_times'] = [1, 2]
    bucket['mouth_deltas'] = [.001] * 100
    bucket['outside_deltas'] = [.001] * 100
    bucket['mouth_hashes'] = {'preparation'}
    bucket['audio_frames'] = 100
    started = bucket['started']
    begin_speech_window(bucket, started + 3)
    assert bucket['audio_frames'] == 100  # Keep full preparation latency/traffic.
    assert bucket['first_sound'] == started + 3
    assert bucket['visual_epoch'] == 1
    assert not bucket['video_times'] and not bucket['outside_deltas']
    bucket['mouth_deltas'].append(.03)
    bucket['mouth_hashes'].add('actual-speech')
    result = metrics(bucket)
    assert result['mouth_mean_absolute_delta_p95'] == .03
    assert result['mouth_quantized_unique_frames'] == 1
    assert result['first_non_silent_audio_delay_seconds'] == 3


@pytest.mark.parametrize("update",[
    {"char_index":True},{"char_index":6},{"length":0},
    {"audio_offset_ms":399},{"audio_offset_ms":2001},{"audio_offset_ms":float('nan')},
    {"name":"invented"},
])
def test_invalid_positions_or_time_cannot_pass_new_protocol_gate(update):
    state=healthy()
    state["speech_boundaries"][0].update(update)
    result=speech_boundary_metrics(state,6)
    assert not all(speech_boundary_checks(result).values())
    json.dumps(result,allow_nan=False)


def test_old_worker_without_timing_or_reordered_word_clock_fails():
    assert not all(speech_boundary_checks(speech_boundary_metrics({"duration_ms":2000},6)).values())
    state=healthy()
    state["speech_boundaries"].reverse()
    result=speech_boundary_metrics(state,6)
    assert not result["time_offsets_monotonic"]
    assert not result["source_offsets_monotonic"]


def sentence_ends():
    return {"duration_ms":2000,"speech_boundaries":[
        {"name":"sentence-end","char_index":3,"length":0,"audio_offset_ms":720},
        {"name":"sentence-end","char_index":6,"length":0,"audio_offset_ms":1800},
    ]}


def test_personal_voice_uses_actual_sentence_end_clock_not_word_fabrication():
    metrics = speech_boundary_metrics(sentence_ends(), 6)
    assert metrics["sentence_end_count"] == 2
    assert metrics["word_count"] == 0
    assert all(speech_boundary_checks(metrics, "sentence-end").values())
    assert not all(speech_boundary_checks(metrics, "word").values())


def phrase_pairs():
    return {'duration_ms': 2000, 'speech_boundaries': [
        {'name':'phrase-start', 'char_index':0, 'char_end':3, 'length':0, 'audio_offset_ms':400},
        {'name':'phrase-end', 'char_index':3, 'length':0, 'audio_offset_ms':720},
        {'name':'sentence-end', 'char_index':3, 'length':0, 'audio_offset_ms':720},
        {'name':'phrase-start', 'char_index':3, 'char_end':6, 'length':0, 'audio_offset_ms':800},
        {'name':'phrase-end', 'char_index':6, 'length':0, 'audio_offset_ms':1800},
        {'name':'sentence-end', 'char_index':6, 'length':0, 'audio_offset_ms':1800},
    ]}


def test_current_personal_protocol_reports_real_paired_phrases_and_sentence_ends():
    result = speech_boundary_metrics(phrase_pairs(), 6)
    assert result['phrase_start_count'] == result['phrase_end_count'] == 2
    assert result['word_count'] == 0 and result['first_source_offset'] == 0
    assert all(speech_boundary_checks(result, 'sentence-end').values())


def test_phrase_times_cannot_disguise_duplicate_sentence_end_timestamps():
    state = phrase_pairs()
    state['speech_boundaries'] = state['speech_boundaries'][:3]
    state['speech_boundaries'].append(dict(state['speech_boundaries'][-1]))
    result = speech_boundary_metrics(state, 3)
    assert result['phrase_spans_paired'] and result['sentence_end_count'] == 2
    assert not result['multiple_distinct_sentence_end_times']
    assert not all(speech_boundary_checks(result, 'sentence-end').values())


@pytest.mark.parametrize('update', [{'name': []}, {'name': {}},
    {'audio_offset_ms': 10**400}, {'audio_offset_ms': float('inf')}])
def test_bad_json_boundary_values_fail_closed_without_a_diagnostic_crash(update):
    state = phrase_pairs()
    state['speech_boundaries'][0].update(update)
    result = speech_boundary_metrics(state, 6)
    assert not all(speech_boundary_checks(result, 'sentence-end').values())
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize('state, length', [(None, 6), ({}, True),
    ({'duration_ms':10**400}, 6), (phrase_pairs(), 10**400)])
def test_invalid_report_envelope_fails_closed(state, length):
    result = speech_boundary_metrics(state, length)
    assert not all(speech_boundary_checks(result, 'sentence-end').values())
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize('slot, update', [
    (0, {'char_end':7}), (0, {'char_end':True}), (1, {'char_index':2}),
    (1, {'audio_offset_ms':400}), (3, {'char_index':2}), (4, {'name':'unknown'}),
    (5, {'char_index':5}),
])
def test_malformed_current_phrase_protocol_cannot_pass(slot, update):
    state = phrase_pairs()
    state['speech_boundaries'][slot].update(update)
    assert not all(speech_boundary_checks(speech_boundary_metrics(state, 6), 'sentence-end').values())


@pytest.mark.parametrize("update", [
    {"char_index":0},{"char_index":7},{"length":1},
    {"audio_offset_ms":399},{"audio_offset_ms":2001},
])
def test_invalid_sentence_end_is_not_accepted_as_heard_text(update):
    state = sentence_ends()
    state["speech_boundaries"][0].update(update)
    assert not all(speech_boundary_checks(speech_boundary_metrics(state, 6), "sentence-end").values())
