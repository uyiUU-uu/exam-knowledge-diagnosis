/* Browser voice turn-taking, not a guaranteed full-duplex RTC or offline ASR service. */
(() => {
    'use strict';
    const defaults = {silenceMs: 1200, maxTurnMs: 30000, maxChars: 2000, idleMs: 180000};
    const tailGuardMs = 800;
    const normalize = value => String(value || '').toLowerCase().replace(/[\s\p{P}\p{S}]/gu, '');
    // Keep ordinary short student requests usable, even if the teacher used these words.
    const shortRequest = /^(?:为什么|怎么|怎么了|什么意思|我?(?:不懂|没懂|没听懂|不明白|听不懂)|(?:请|能不能|可以)?(?:再讲|再说|再讲一遍|再说一遍|讲慢一点|说慢一点|换个例子)|等一下|等等|停一下|暂停)[吗呢呀啊吧]?$/;
    function nearSubstring(text, reference) {
        // Semi-global edit distance: ASR often captures one sentence out of a long narration.
        // Bound work to 240 x 4000 characters rather than comparing unbounded histories.
        // A long student's question may quote the teacher at both ends but add a new
        // question in the middle. Only exact containment is safe for these long turns.
        if (text.length > 240) return false;
        const allowed = Math.max(1, Math.floor(text.length * 0.1));
        let row = new Uint16Array(reference.length + 1);
        for (let i = 1; i <= text.length; i++) {
            const next = new Uint16Array(reference.length + 1); next[0] = i;
            for (let j = 1; j <= reference.length; j++) {
                next[j] = Math.min(next[j - 1] + 1, row[j] + 1, row[j - 1] + (text[i - 1] === reference[j - 1] ? 0 : 1));
            }
            row = next;
        }
        for (const distance of row) if (distance <= allowed) return true;
        return false;
    }
    function echoLike(text, spoken) {
        const a = normalize(text), b = normalize(spoken);
        if (a.length < 2 || !b || shortRequest.test(a)) return false;
        if (b.includes(a)) return true;
        // A new question cue should not be treated as ASR noise merely because the
        // student quotes an otherwise identical teacher sentence before asking it.
        if (['为什么', '怎么', '什么意思', '不懂', '没听懂', '不明白', '能不能', '请问'].some(cue => a.includes(cue) && !b.includes(cue))) return false;
        return a.length >= 6 && nearSubstring(a, b);
    }
    function create(options = {}) {
        const limits = {...defaults};
        // Limits can be shortened for accessibility/tests, but not disabled or made unbounded.
        for (const [key, low, high] of [['silenceMs', 600, 2500], ['maxTurnMs', 5000, 60000], ['maxChars', 100, 4000], ['idleMs', 10000, 300000]]) {
            if (Number.isFinite(options[key])) limits[key] = Math.max(low, Math.min(high, options[key]));
        }
        const call = (name, ...args) => { try { options[name]?.(...args); } catch (_) { /* UI callback must not strand the microphone. */ } };
        let enabled = false, enabling = false, generation = 0, recognitionGeneration = 0;
        let recognitionReady = false;
        let stream = null, audio = null, source = null, analyser = null, samples = null, recognition = null;
        let sampleTimer = null, silenceTimer = null, maxTurnTimer = null, idleTimer = null, restartTimer = null, tailTimer = null;
        let mode = 'speaker', tailUntil = 0;
        let teacherSpeaking = false, recentSpoken = '', lastTeacherAt = -Infinity;
        let noiseFloor = 0.008, voiceSince = null, lastLoudAt = 0, inSpeech = false;
        let finals = [], interim = '', lastFinalIndex = -1;
        let lastActivity = 0, endTimes = [], noSpeechErrors = 0, currentState = 'disabled';
        const state = value => { currentState = value; call('onState', {enabled, mode, listening: enabled && recognitionReady && Boolean(recognition) && !speakerBlocked() && ['listening', 'hearing', 'submitted'].includes(value), state: value}); };
        const status = text => call('onStatus', text);
        const clearTimer = (timer, interval = false) => { if (timer != null) (interval ? window.clearInterval : window.clearTimeout)(timer); };
        function speakerBlocked() { return mode === 'speaker' && (teacherSpeaking || Date.now() < tailUntil); }
        function spokenNow() {
            let value = ''; try { value = options.getSpokenText?.() || ''; } catch (_) { /* best effort */ }
            if (teacherSpeaking && value) { recentSpoken = String(value).slice(-4000); lastTeacherAt = Date.now(); }
            return Date.now() - lastTeacherAt <= 6000 ? recentSpoken : '';
        }
        function isEcho(value) { return echoLike(value, spokenNow()); }
        function clearTurn() {
            clearTimer(silenceTimer); clearTimer(maxTurnTimer);
            silenceTimer = maxTurnTimer = null; finals = []; interim = ''; inSpeech = false;
            call('onTranscriptPreview', '');
        }
        function touch() { lastActivity = Date.now(); }
        function armSilence(delay = limits.silenceMs) {
            clearTimer(silenceTimer);
            const token = generation;
            silenceTimer = window.setTimeout(() => {
                silenceTimer = null;
                if (!enabled || token !== generation || speakerBlocked()) return;
                // Acoustic activity takes priority over delayed recognition events.
                const wait = limits.silenceMs - (Date.now() - lastLoudAt);
                if (inSpeech && wait > 0) { armSilence(wait); return; }
                if (interim) {
                    status('正在等待语音识别的最终结果，临时文字不会提交。');
                    // End capture for this recognition session so the provider can finalize.
                    try { recognition?.stop(); } catch (_) { /* bounded max-turn timer remains */ }
                    return;
                }
                commit();
            }, delay);
        }
        function beginSpeech() {
            if (!enabled || !recognitionReady || inSpeech || speakerBlocked()) return;
            inSpeech = true; touch();
            const token = generation;
            state('hearing'); call('onSpeechStart');
            // onSpeechStart may close or reset the classroom.
            if (!enabled || !recognitionReady || token !== generation || speakerBlocked()) return;
            status('已打断老师，正在听你说；停顿后会自动发送最终识别文字。');
            maxTurnTimer = window.setTimeout(() => {
                if (!enabled || token !== generation) return;
                status('本次发言已达到时长限制，请分成短问题重新说或使用文字输入。');
                // Never send truncated/interim speech as though it were a complete question.
                reset();
            }, limits.maxTurnMs);
        }
        function commit() {
            if (!enabled || interim || speakerBlocked()) return;
            const text = finals.join(' ').trim();
            clearTurn();
            if (!text) { state('listening'); return; }
            if (text.length > limits.maxChars) {
                status('本次语音过长，未自动提交，请缩短问题或使用文字输入。'); state('listening'); return;
            }
            if (isEcho(text)) { status('已忽略可能来自老师扬声器的回声；建议使用耳机。'); state('listening'); return; }
            touch(); state('submitted'); call('onTranscript', text);
            if (enabled && !speakerBlocked()) state('listening');
        }
        function detach(rec) {
            if (!rec) return;
            rec.onresult = rec.onerror = rec.onend = rec.onspeechstart = rec.onspeechend = rec.onstart = null;
        }
        function stopRecognition() {
            recognitionReady = false;
            recognitionGeneration++;
            const rec = recognition; recognition = null; detach(rec);
            try { rec?.abort(); } catch (_) { /* already ended */ }
        }
        function disable(message = '') {
            generation++; enabled = enabling = false;
            clearTimer(sampleTimer, true); clearTimer(idleTimer, true); clearTimer(restartTimer); clearTimer(tailTimer);
            sampleTimer = idleTimer = restartTimer = tailTimer = null;
            clearTurn(); stopRecognition(); lastFinalIndex = -1;
            try { source?.disconnect(); } catch (_) { /* already disconnected */ }
            try { analyser?.disconnect(); } catch (_) { /* already disconnected */ }
            for (const track of stream?.getTracks?.() || []) try { track.stop(); } catch (_) { /* continue releasing others */ }
            const oldAudio = audio;
            stream = source = analyser = samples = audio = null;
            try { const closing = oldAudio?.close(); closing?.catch?.(() => {}); } catch (_) { /* already closed */ }
            teacherSpeaking = false; recentSpoken = ''; lastTeacherAt = -Infinity; tailUntil = 0;
            voiceSince = null; lastLoudAt = 0;
            state('disabled'); if (message) status(message);
        }
        function startRecognition(token) {
            if (!enabled || token !== generation || speakerBlocked()) return;
            recognitionReady = false;
            const Constructor = window.SpeechRecognition || window.webkitSpeechRecognition;
            let rec;
            try { rec = new Constructor(); }
            catch (_) { disable('浏览器语音识别无法启动；麦克风已释放，可使用文字输入。'); return; }
            recognition = rec;
            const recognitionToken = ++recognitionGeneration;
            lastFinalIndex = -1;
            const current = () => enabled && !speakerBlocked() && token === generation && recognitionToken === recognitionGeneration && recognition === rec;
            state('starting'); status('正在启动浏览器语音识别，尚未开始收听；请等待就绪提示后再说。');
            if (!current()) return;
            rec.lang = 'zh-CN'; rec.continuous = true; rec.interimResults = true; rec.maxAlternatives = 1;
            rec.onstart = () => {
                if (!current()) return;
                recognitionReady = true; state(inSpeech ? 'hearing' : 'listening');
                if (!current() || !recognitionReady) return;
                status(mode === 'speaker' ? '外放安全模式识别已就绪，正在听你说；停顿后自动发送最终识别文字。' : '耳机模式识别已就绪，正在听你说；开口可打断，停顿后自动发送最终识别文字。');
            };
            rec.onspeechstart = () => { if (current() && recognitionReady && !teacherSpeaking) beginSpeech(); };
            rec.onspeechend = () => { if (current() && recognitionReady) armSilence(); };
            rec.onresult = event => {
                if (!current() || !recognitionReady) return;
                let temporary = '';
                for (let i = event.resultIndex || 0; i < event.results.length; i++) {
                    const result = event.results[i], text = String(result[0]?.transcript || '').trim();
                    if (!text) continue;
                    if (result.isFinal) {
                        if (i > lastFinalIndex) {
                            lastFinalIndex = i;
                            if (!isEcho(text)) { beginSpeech(); if (!current()) return; finals.push(text); }
                        }
                    } else if (!isEcho(text)) { temporary += text; beginSpeech(); if (!current()) return; }
                }
                interim = temporary; noSpeechErrors = 0;
                if (!current()) return;
                if (finals.join(' ').length + interim.length > limits.maxChars) {
                    status('本次语音过长，未自动提交，请缩短问题或使用文字输入。'); reset(); return;
                }
                if (finals.length || interim) {
                    touch(); call('onTranscriptPreview', [...finals, interim].filter(Boolean).join(' ')); armSilence();
                }
            };
            rec.onerror = event => {
                if (!current()) return;
                const error = event.error || 'unknown';
                if (error === 'no-speech' && ++noSpeechErrors <= 2) {
                    status('暂未识别到讲话，正在有限重试；也可关闭麦克风使用文字提问。'); return;
                }
                const messages = {
                    'not-allowed': '麦克风或语音识别权限被拒绝；已关闭麦克风，请授权后重试或使用文字输入。',
                    'service-not-allowed': '浏览器不允许语音识别服务；已关闭麦克风，请使用文字输入。',
                    'audio-capture': '无法采集麦克风；已关闭，请检查设备或使用文字输入。',
                    network: '浏览器语音识别网络不可用；已关闭麦克风，可使用文字输入。',
                    'no-speech': '多次未识别到讲话，已关闭麦克风；需要时请重新开启。'
                };
                disable(messages[error] || '语音识别已停止，麦克风已释放；可重新开启或使用文字输入。');
            };
            rec.onend = () => {
                if (!current()) return;
                recognitionReady = false;
                recognition = null; detach(rec); recognitionGeneration++;
                // Interim words are not trustworthy final results, and must never be sent.
                if (interim) {
                    clearTurn(); status('语音识别结束但没有完整最终结果，请重新说或使用文字输入。');
                } else if (finals.length) armSilence();
                const now = Date.now(); endTimes = endTimes.filter(at => now - at < 10000); endTimes.push(now);
                if (endTimes.length >= 3) {
                    disable('语音识别反复断开，已关闭麦克风；请检查浏览器服务后重试，或使用文字输入。'); return;
                }
                state('restarting');
                restartTimer = window.setTimeout(() => { restartTimer = null; startRecognition(token); }, 450 * endTimes.length);
            };
            try { rec.start(); }
            catch (_) { disable('浏览器语音识别无法启动；麦克风已释放，可使用文字输入。'); }
        }
        function sampleAudio() {
            // Speaker output cannot be distinguished reliably from a student's voice by RMS.
            // Hard-gate both VAD and recognition instead of pretending WebAudio provides AEC.
            if (!enabled || !recognitionReady || speakerBlocked() || !analyser || !samples) return;
            try { analyser.getFloatTimeDomainData(samples); }
            catch (_) { disable('麦克风音量检测中断，已关闭并释放设备；可重新开启或使用文字输入。'); return; }
            let total = 0;
            for (const value of samples) total += value * value;
            const rms = Math.sqrt(total / samples.length), now = Date.now();
            const threshold = Math.max(0.025, noiseFloor * (teacherSpeaking ? 3.5 : 2.7));
            if (rms > threshold) {
                lastLoudAt = now;
                if (voiceSince == null) voiceSince = now;
                if (now - voiceSince >= 200) { beginSpeech(); touch(); }
            } else {
                voiceSince = null;
                // Do not learn teacher playback as the room's background noise.
                if (!teacherSpeaking && !inSpeech) noiseFloor = noiseFloor * 0.96 + Math.min(rms, 0.05) * 0.04;
                if (inSpeech && now - lastLoudAt >= 150 && silenceTimer == null) armSilence();
            }
        }
        async function enable() {
            if (enabled) return true;
            if (enabling) return false;
            const Constructor = window.SpeechRecognition || window.webkitSpeechRecognition;
            if (!Constructor) { status('当前浏览器不支持连续语音识别；请使用文字输入或手动语音提问。'); state('unsupported'); return false; }
            if (!window.navigator?.mediaDevices?.getUserMedia) { status('当前环境无法授权麦克风；请在 HTTPS 或 localhost 使用支持的浏览器，或改用文字输入。'); state('unsupported'); return false; }
            enabling = true; const token = ++generation; state('requesting');
            let acquired = null;
            try {
                acquired = await window.navigator.mediaDevices.getUserMedia({audio: {echoCancellation: true, noiseSuppression: true, autoGainControl: true}});
                if (token !== generation || !enabling) {
                    for (const track of acquired.getTracks()) track.stop(); return false;
                }
                stream = acquired;
                const Audio = window.AudioContext || window.webkitAudioContext;
                if (Audio) {
                    audio = new Audio();
                    if (audio.state === 'suspended') await audio.resume();
                    if (token !== generation || !enabling) return false;
                    source = audio.createMediaStreamSource(stream); analyser = audio.createAnalyser();
                    analyser.fftSize = 1024; samples = new Float32Array(analyser.fftSize); source.connect(analyser);
                }
                enabled = true; enabling = false; lastActivity = Date.now();
                endTimes = []; noSpeechErrors = 0; noiseFloor = 0.008;
                reconcileListening();
                if (!enabled) return false;
                if (analyser) sampleTimer = window.setInterval(sampleAudio, 50);
                idleTimer = window.setInterval(() => {
                    if (enabled && !teacherSpeaking && Date.now() - lastActivity >= limits.idleMs) disable('长时间没有提问，已自动关闭麦克风；需要时请重新开启。');
                }, 1000);
                status(mode === 'speaker'
                    ? '外放安全模式已开启：老师讲解及尾音期间暂停识别，避免自问自答。请点击打断后再说，或戴耳机切换耳机模式。浏览器语音服务可能联网处理音频。'
                    : analyser ? '耳机模式已开启：开口可打断，停顿后自动发送；请佩戴耳机。浏览器语音服务可能联网处理音频，回声抑制并非全双工保证。' : '耳机模式已开启，但当前浏览器缺少音量检测；打断依赖识别结果。浏览器语音服务可能联网处理音频，请佩戴耳机。');
                return true;
            } catch (error) {
                // Cancellation may have already released resources; never disturb a newer session.
                if (token !== generation) {
                    for (const track of acquired?.getTracks?.() || []) try { track.stop(); } catch (_) { /* released */ }
                    return false;
                }
                disable(error?.name === 'NotAllowedError' ? '麦克风权限被拒绝；未开启连续语音，可授权后重试或使用文字输入。' : '麦克风或音频检测无法启动，已释放设备；请检查浏览器和麦克风，或使用文字输入。');
                return false;
            }
        }
        function reset() {
            clearTurn(); voiceSince = null; lastLoudAt = 0;
            clearTimer(restartTimer); clearTimer(tailTimer); restartTimer = tailTimer = null;
            stopRecognition();
            reconcileListening();
        }
        function reconcileListening() {
            clearTimer(tailTimer); tailTimer = null;
            if (!enabled) return;
            if (mode === 'speaker' && teacherSpeaking) {
                state('teacher-speaking'); status('外放安全模式：老师讲解期间暂停语音识别。请先点击“打断提问”，再开口。'); return;
            }
            if (mode === 'speaker' && Date.now() < tailUntil) {
                state('echo-guard'); status('正在等待老师外放尾音消退，稍后自动恢复识别。');
                const token = generation;
                tailTimer = window.setTimeout(() => {
                    tailTimer = null;
                    if (!enabled || token !== generation || mode !== 'speaker' || teacherSpeaking) return;
                    voiceSince = null; lastLoudAt = 0; startRecognition(token);
                }, tailUntil - Date.now());
                return;
            }
            if (!recognition) startRecognition(generation);
            else state(recognitionReady ? (inSpeech ? 'hearing' : 'listening') : 'starting');
        }
        function setMode(value) {
            if (!['speaker', 'headphones'].includes(value) || value === mode) return mode;
            mode = value;
            // Switching modes never carries words captured under a different acoustic contract.
            clearTurn(); voiceSince = null; lastLoudAt = 0;
            clearTimer(restartTimer); clearTimer(tailTimer); restartTimer = tailTimer = null;
            stopRecognition();
            if (enabled) reconcileListening(); else state(currentState);
            return mode;
        }
        function setTeacherSpeaking(value) {
            const next = Boolean(value), previous = teacherSpeaking;
            if (previous && !next) spokenNow();
            teacherSpeaking = next;
            if (teacherSpeaking) { spokenNow(); tailUntil = 0; }
            else if (previous) tailUntil = Date.now() + tailGuardMs;
            if (mode !== 'speaker' || (!previous && !next)) return;
            // This includes late recognition results and already scheduled automatic submissions.
            clearTurn(); voiceSince = null; lastLoudAt = 0;
            clearTimer(restartTimer); clearTimer(tailTimer); restartTimer = tailTimer = null;
            stopRecognition();
            reconcileListening();
        }
        return {
            enable, disable: () => disable('连续语音已关闭，麦克风已释放。'), reset, setMode, setTeacherSpeaking,
            get enabled() { return enabled; },
            get state() { return currentState; },
            get mode() { return mode; }
        };
    }
    window.RealtimeVoice = {create};
})();
