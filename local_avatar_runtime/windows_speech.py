"""Offline Windows SAPI speech. No cloud TTS, cloned voice or plaintext logging."""
from __future__ import annotations

import tempfile
import math
import json
import os
import subprocess
import time
from pathlib import Path


def speech_boundaries(events, text_length, duration_ms, lead_ms=0):
    """Validate actual Windows speech AudioPosition values, never estimate them.

    Character positions are SAPI's UTF-16 offsets, matching JavaScript strings.
    Keeping this conversion independent of COM/CUDA allows synthetic coverage.
    """
    if (type(text_length) is not int or text_length<0
            or not math.isfinite(duration_ms) or duration_ms<=0
            or type(lead_ms) is not int or lead_ms<0):
        raise ValueError("Invalid speech boundary geometry")
    result=[]
    for boundary in events[:8000]:
        if not isinstance(boundary,dict):
            continue
        name,offset_ms,char_index,length=(boundary.get(key) for key in
            ("name","audio_offset_ms","char_index","length"))
        if (name not in {"word", "sentence"} or type(offset_ms) not in {int,float}
                or not math.isfinite(offset_ms) or offset_ms<0
                or type(char_index) is not int or char_index<0 or type(length) is not int or length<=0
                or char_index+length>text_length):
            continue
        offset_ms=math.ceil(offset_ms)
        if offset_ms>=duration_ms:
            continue
        result.append({"name":name,"char_index":char_index,"length":length,
                       "audio_offset_ms":offset_ms+lead_ms})
    return sorted(result,key=lambda boundary:(boundary["audio_offset_ms"],boundary["char_index"]))


def synthesize_with_timing(text, path, is_current):
    """System.Speech exposes genuine word positions even for offline WAV output.

    SpVoice suppresses COM events when AudioOutputStream is SpFileStream. The
    .NET wrapper reports SpeakProgress.AudioPosition for the same Windows SAPI
    voice, without playing audio. Text crosses only a hidden local child's
    stdin; neither arguments, status fields nor diagnostics contain narration.
    """
    powershell=Path(os.environ.get("SystemRoot","C:/Windows"))/"System32/WindowsPowerShell/v1.0/powershell.exe"
    helper=Path(__file__).resolve().with_name("windows_speech_timing.ps1")
    script=helper.read_text(encoding="utf-8")
    process=subprocess.Popen([str(powershell),"-NoProfile","-NonInteractive","-WindowStyle","Hidden",
        "-Command",script],stdin=subprocess.PIPE,stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,text=True,encoding="utf-8",creationflags=subprocess.CREATE_NO_WINDOW)
    payload=json.dumps({"text":text,"path":str(path.resolve())},ensure_ascii=True)
    deadline=time.monotonic()+40
    try:
        while True:
            if not is_current() or time.monotonic()>deadline:
                raise RuntimeError("Offline speech cancelled or timed out")
            try:
                result,_=process.communicate(input=payload,timeout=.05)
                break
            except subprocess.TimeoutExpired:
                payload=None
        if process.returncode or len(result)>1000000:
            raise RuntimeError("Offline speech timing synthesis failed")
        boundaries=json.loads(result)
        if not isinstance(boundaries,list):
            raise RuntimeError("Invalid offline speech timing")
        return boundaries
    finally:
        if process.poll() is None:
            process.kill()
            process.communicate()


def synthesize(text: str, cache: Path, is_current=lambda: True, *, with_boundaries=False):
    import pythoncom
    import win32com.client
    import numpy as np
    import soundfile as sf
    from scipy.signal import resample_poly
    from math import gcd
    import wave

    cache.mkdir(parents=True, exist_ok=True)
    voice = stream = None
    com_initialized=False
    try:
        with tempfile.NamedTemporaryFile(suffix=".wav", dir=cache, delete=False) as temporary:
            path = Path(temporary.name)
        if with_boundaries:
            boundary_events=synthesize_with_timing(text,path,is_current)
        else:
            pythoncom.CoInitialize()
            com_initialized=True
            voice = win32com.client.Dispatch("SAPI.SpVoice")
            voices = voice.GetVoices()
            chinese = [voices.Item(i) for i in range(voices.Count)
                       if "804" in voices.Item(i).GetAttribute("Language").lower().split(";")]
            if not chinese:
                raise RuntimeError("An offline Simplified Chinese SAPI voice is required")
            voice.Voice = chinese[0]
            voice.Rate = 0
            stream = win32com.client.Dispatch("SAPI.SpFileStream")
            stream.Open(str(path), 3, False)
            voice.AudioOutputStream = stream
            voice.Speak(text, 17)  # ASYNC | IS_NOT_XML; can purge synthesis on interrupt.
            deadline = time.monotonic() + 40
            while not voice.WaitUntilDone(20):
                if not is_current() or time.monotonic() > deadline:
                    voice.Speak("", 18)  # PURGEBEFORESPEAK | IS_NOT_XML
                    raise RuntimeError("Offline speech cancelled or timed out")
            stream.Close()
            stream = None
        audio, rate = sf.read(path, dtype="float32", always_2d=False)
        if with_boundaries:
            with wave.open(str(path),"rb") as pcm:
                duration_ms=pcm.getnframes()*1000/pcm.getframerate()
            boundaries=speech_boundaries(boundary_events,len(text.encode("utf-16-le"))//2,
                                         duration_ms)
        if audio.ndim > 1:
            audio = audio.mean(axis=1)
        if rate != 16000:
            divisor = gcd(rate, 16000)
            audio = resample_poly(audio, 16000 // divisor, rate // divisor).astype(np.float32)
        if not audio.size:
            raise RuntimeError("Offline speech produced no audio")
        return (audio,boundaries) if with_boundaries else audio
    finally:
        if stream is not None:
            stream.Close()
        voice = None
        try:
            path.unlink(missing_ok=True)
        except (UnboundLocalError, OSError):
            pass
        if com_initialized:
            pythoncom.CoUninitialize()
