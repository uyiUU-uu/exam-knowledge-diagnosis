$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
Add-Type -ReferencedAssemblies System.Speech -TypeDefinition @'
using System;
using System.Collections.Generic;
using System.Speech.AudioFormat;
using System.Speech.Synthesis;
using System.Threading;

public sealed class OfflineSpeechBoundary {
    public int char_index;
    public int length;
    public double audio_offset_ms;
    public string name = "word";
}

public static class OfflineSpeechTiming {
    public static OfflineSpeechBoundary[] Synthesize(string text, string path) {
        var boundaries = new List<OfflineSpeechBoundary>();
        using (var speech = new SpeechSynthesizer())
        using (var complete = new ManualResetEvent(false)) {
            string voice = null;
            foreach (var installed in speech.GetInstalledVoices()) {
                if (installed.Enabled && installed.VoiceInfo.Culture.Name == "zh-CN") {
                    voice = installed.VoiceInfo.Name;
                    break;
                }
            }
            if (voice == null) throw new InvalidOperationException("No offline Simplified Chinese voice");
            speech.SelectVoice(voice);
            speech.Rate = 0;
            speech.SetOutputToWaveFile(path, new SpeechAudioFormatInfo(16000,
                AudioBitsPerSample.Sixteen, AudioChannel.Mono));
            Exception failure = null;
            speech.SpeakProgress += delegate(object sender, SpeakProgressEventArgs e) {
                if (boundaries.Count < 8000) boundaries.Add(new OfflineSpeechBoundary {
                    char_index = e.CharacterPosition, length = e.CharacterCount,
                    audio_offset_ms = Math.Ceiling(e.AudioPosition.TotalMilliseconds)
                });
            };
            speech.SpeakCompleted += delegate(object sender, SpeakCompletedEventArgs e) {
                failure = e.Error;
                complete.Set();
            };
            speech.SpeakAsync(text);
            if (!complete.WaitOne(38000)) {
                speech.SpeakAsyncCancelAll();
                throw new TimeoutException("Offline speech timed out");
            }
            if (failure != null) throw new InvalidOperationException("Offline speech failed");
            speech.SetOutputToNull();
            return boundaries.ToArray();
        }
    }
}
'@
$payload = [Console]::In.ReadToEnd() | ConvertFrom-Json
$boundaries = [OfflineSpeechTiming]::Synthesize([string]$payload.text, [string]$payload.path)
ConvertTo-Json -InputObject @($boundaries) -Compress
