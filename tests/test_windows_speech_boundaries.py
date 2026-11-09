"""Synthetic Windows speech boundary validation; no COM, speakers or GPU."""
import pytest
import json

from local_avatar_runtime import windows_speech
from local_avatar_runtime.windows_speech import speech_boundaries, synthesize_with_timing


def test_real_audio_positions_keep_utf16_positions_and_include_pcm_lead():
    boundaries=speech_boundaries([
        {"name":"sentence","audio_offset_ms":1000,"char_index":5,"length":4},
        {"name":"word","audio_offset_ms":500,"char_index":2,"length":3},
        {"name":"sentence","audio_offset_ms":0,"char_index":0,"length":5}
    ],9,1500,400)
    assert boundaries==[
        {"name":"sentence","char_index":0,"length":5,"audio_offset_ms":400},
        {"name":"word","char_index":2,"length":3,"audio_offset_ms":900},
        {"name":"sentence","char_index":5,"length":4,"audio_offset_ms":1400},
    ]


def test_absent_events_never_invent_duration_proportional_word_positions():
    assert speech_boundaries([],20,100000)==[]


def test_malformed_or_out_of_audio_positions_are_ignored():
    events=[{"name":name,"audio_offset_ms":time,"char_index":char_index,"length":length}
        for name,time,char_index,length in [
            ("word",-1,0,1),("word",0,-1,1),("word",0,0,0),
            ("word",0,2,5),("other",0,0,1),("word",1000,0,1)]]
    assert speech_boundaries(events,5,1000)==[]


def test_fractional_millisecond_is_rounded_up_instead_of_revealing_early():
    assert speech_boundaries([{"name":"word","audio_offset_ms":.25,"char_index":0,"length":1}],2,10)[0]["audio_offset_ms"]==1


@pytest.mark.parametrize("duration",[0,-1,float('nan'),float('inf')])
def test_invalid_native_pcm_geometry_is_rejected(duration):
    with pytest.raises(ValueError):
        speech_boundaries([],5,duration)


def test_hidden_timing_child_gets_text_only_through_stdin_and_has_no_policy_override(tmp_path,monkeypatch):
    calls=[]
    timing={"name":"word","char_index":0,"length":1,"audio_offset_ms":100}

    class Process:
        returncode=0
        def communicate(self,input=None,timeout=None):
            calls.append(json.loads(input))
            return json.dumps([timing]),None
        def poll(self):
            return 0

    def spawn(arguments,**options):
        assert "-WindowStyle" in arguments and "Hidden" in arguments
        assert "-ExecutionPolicy" not in arguments
        assert "-Command" in arguments
        assert "合成测试文字" not in " ".join(arguments)
        assert options["stderr"]==windows_speech.subprocess.DEVNULL
        return Process()

    monkeypatch.setattr(windows_speech.subprocess,"CREATE_NO_WINDOW",0,raising=False)
    monkeypatch.setattr(windows_speech.subprocess,"Popen",spawn)
    assert synthesize_with_timing("合成测试文字",tmp_path/"synthetic.wav",lambda:True)==[timing]
    assert calls==[{"text":"合成测试文字","path":str((tmp_path/"synthetic.wav").resolve())}]


def test_interruption_terminates_timing_child_and_does_not_return_late_positions(tmp_path,monkeypatch):
    observed=[]

    class Process:
        returncode=None
        def communicate(self,input=None,timeout=None):
            if timeout is not None:
                observed.append("waiting")
                raise windows_speech.subprocess.TimeoutExpired("synthetic",timeout)
            observed.append("drained")
            return "[]",None
        def poll(self):
            return self.returncode
        def kill(self):
            observed.append("killed")
            self.returncode=-1

    process=Process()
    monkeypatch.setattr(windows_speech.subprocess,"CREATE_NO_WINDOW",0,raising=False)
    monkeypatch.setattr(windows_speech.subprocess,"Popen",lambda *args,**kwargs:process)
    current=iter([True,False])
    with pytest.raises(RuntimeError,match="cancelled"):
        synthesize_with_timing("合成测试文字",tmp_path/"synthetic.wav",lambda:next(current))
    assert observed==["waiting","killed","drained"]
