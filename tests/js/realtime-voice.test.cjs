/* No real microphones, browser accounts, student audio, or network services are used here. */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const code = fs.readFileSync(path.join(__dirname, '../../frontend/js/realtime-voice.js'), 'utf8');

function harness({permissionFailure = false, noRecognition = false, noAudio = false, deferredMedia = false, deferredStart = false} = {}) {
    let now = 100000, timerId = 0, rms = 0, mediaCalls = 0, mediaOptions, resolveMedia;
    const timers = new Map(), events = {status: [], states: [], starts: [], transcripts: [], previews: []};
    const tracks = [{stops: 0, stop() { this.stops++; }}], stream = {getTracks: () => tracks};
    const contexts = [], recognitions = [];
    const setTimer = (fn, delay, interval = false) => {
        const id = ++timerId; timers.set(id, {fn, at: now + delay, delay, interval}); return id;
    };
    function tick(ms) {
        const target = now + ms;
        for (let safety = 0; safety < 100000; safety++) {
            const next = [...timers.entries()].filter(([, item]) => item.at <= target).sort((a, b) => a[1].at - b[1].at || a[0] - b[0])[0];
            if (!next) break;
            const [id, item] = next; now = item.at;
            if (item.interval) item.at += item.delay; else timers.delete(id);
            item.fn();
            if (safety === 99999) throw new Error('runaway timers');
        }
        now = target;
    }
    class Recognition {
        constructor() { this.starts = 0; this.aborts = 0; this.stops = 0; recognitions.push(this); }
        start() { this.starts++; if (!deferredStart) this.onstart?.(); }
        abort() { this.aborts++; }
        stop() { this.stops++; }
        result(text, final = true, index = 0) {
            const results = [];
            for (let i = 0; i < index; i++) { const placeholder = [{transcript: ''}]; placeholder.isFinal = true; results.push(placeholder); }
            const item = [{transcript: text}]; item.isFinal = final; results.push(item);
            this.onresult?.({resultIndex: index, results});
        }
    }
    class Audio {
        constructor() {
            this.closed = 0; this.state = 'running';
            this.source = {connected: 0, disconnected: 0, connect() { this.connected++; }, disconnect() { this.disconnected++; }};
            this.analyser = {fftSize: 0, disconnected: 0, getFloatTimeDomainData(buffer) { buffer.fill(rms); }, disconnect() { this.disconnected++; }};
            contexts.push(this);
        }
        createMediaStreamSource(value) { assert.equal(value, stream); return this.source; }
        createAnalyser() { return this.analyser; }
        close() { this.closed++; return Promise.resolve(); }
    }
    const window = {
        SpeechRecognition: noRecognition ? undefined : Recognition,
        AudioContext: noAudio ? undefined : Audio,
        navigator: {mediaDevices: {getUserMedia: async options => {
            mediaCalls++; mediaOptions = options;
            if (permissionFailure) { const err = new Error('denied'); err.name = 'NotAllowedError'; throw err; }
            if (deferredMedia) return new Promise(resolve => { resolveMedia = resolve; });
            return stream;
        }}},
        setTimeout: (fn, delay) => setTimer(fn, delay), clearTimeout: id => timers.delete(id),
        setInterval: (fn, delay) => setTimer(fn, delay, true), clearInterval: id => timers.delete(id)
    };
    vm.runInNewContext(code, {window, Date: {now: () => now}, Float32Array, Set});
    let spoken = '', transcriptHook = null;
    const controller = window.RealtimeVoice.create({
        onSpeechStart: () => events.starts.push(now),
        onTranscript: value => { events.transcripts.push(value); transcriptHook?.(value); },
        onTranscriptPreview: value => events.previews.push(value),
        onStatus: value => events.status.push(value),
        onState: value => events.states.push(value),
        getSpokenText: () => spoken
    });
    return {
        controller, events, tracks, contexts, recognitions, timers, tick,
        get mediaCalls() { return mediaCalls; }, get mediaOptions() { return mediaOptions; },
        setRms: value => { rms = value; }, setSpoken: value => { spoken = value; },
        setTranscriptHook: value => { transcriptHook = value; },
        resolveMedia: () => resolveMedia(stream),
        current: () => recognitions.at(-1)
    };
}

test('permission failure leaves no listening, audio resources, timers or transcript', async () => {
    const h = harness({permissionFailure: true});
    assert.equal(await h.controller.enable(), false);
    assert.equal(h.controller.enabled, false);
    assert.equal(h.contexts.length, 0);
    assert.equal(h.recognitions.length, 0);
    assert.equal(h.timers.size, 0);
    assert.ok(h.events.status.at(-1).includes('权限被拒绝'));
    assert.deepEqual(h.events.transcripts, []);
});

test('unsupported recognition does not request microphone and gives a clear fallback', async () => {
    const h = harness({noRecognition: true});
    assert.equal(await h.controller.enable(), false);
    assert.equal(h.mediaCalls, 0);
    assert.equal(h.controller.state, 'unsupported');
    assert.ok(h.events.status.at(-1).includes('文字输入'));
});

test('final text waits for 1200 ms silence and submits exactly once', async () => {
    const h = harness(); await h.controller.enable();
    assert.equal(h.mediaOptions.audio.echoCancellation, true);
    assert.equal(h.mediaOptions.audio.noiseSuppression, true);
    assert.equal(h.current().lang, 'zh-CN');
    assert.equal(h.current().continuous, true);
    assert.equal(h.current().interimResults, true);
    h.current().result('为什么这里的循环条件不成立');
    h.tick(1199); assert.deepEqual(h.events.transcripts, []);
    h.tick(1); assert.deepEqual(h.events.transcripts, ['为什么这里的循环条件不成立']);
    h.tick(3000); assert.equal(h.events.transcripts.length, 1);
    h.current().result('请换一个例子', true, 1); h.tick(1200);
    assert.deepEqual(h.events.transcripts, ['为什么这里的循环条件不成立', '请换一个例子']);
    h.controller.disable();
});

test('interim words are never automatically sent; provider final result replaces them', async () => {
    const h = harness(); await h.controller.enable();
    h.current().result('为什么这里', false); h.tick(1300);
    assert.deepEqual(h.events.transcripts, []);
    assert.ok(h.current().stops >= 1);
    h.current().result('为什么这里没有输出', true); h.tick(1200);
    assert.deepEqual(h.events.transcripts, ['为什么这里没有输出']);
    h.controller.disable();
});

test('speech activity during teacher playback interrupts once after sustained sound', async () => {
    const h = harness(); h.controller.setMode('headphones'); await h.controller.enable();
    h.setSpoken('循环条件决定了循环继续执行还是停止'); h.controller.setTeacherSpeaking(true);
    h.setRms(0.09); h.tick(200); assert.equal(h.events.starts.length, 0);
    h.tick(50); assert.equal(h.events.starts.length, 1);
    h.tick(350); assert.equal(h.events.starts.length, 1);
    h.setRms(0); h.current().result('为什么会停在这里'); h.tick(1300);
    assert.deepEqual(h.events.transcripts, ['为什么会停在这里']);
    h.controller.disable();
});

test('teacher echo text is ignored; a question using the same terms is accepted', async () => {
    const h = harness(); h.controller.setMode('headphones'); await h.controller.enable();
    h.setSpoken('循环条件决定了循环继续执行还是停止'); h.controller.setTeacherSpeaking(true);
    h.current().result('循环条件决定了循环继续执行还是停止'); h.tick(1200);
    assert.deepEqual(h.events.transcripts, []);
    h.current().result('为什么循环条件决定了循环继续执行还是停止', true, 1); h.tick(1200);
    assert.deepEqual(h.events.transcripts, ['为什么循环条件决定了循环继续执行还是停止']);
    h.controller.disable();
});

test('disable releases tracks/context/recognition/timers and discards queued callbacks', async () => {
    const h = harness(); await h.controller.enable();
    const rec = h.current(), oldResult = rec.onresult, oldEnd = rec.onend, oldError = rec.onerror;
    rec.result('不能发送这句话'); h.controller.disable();
    assert.equal(h.controller.enabled, false);
    assert.equal(h.tracks[0].stops, 1);
    assert.equal(h.contexts[0].closed, 1);
    assert.equal(h.contexts[0].source.disconnected, 1);
    assert.equal(rec.aborts, 1);
    assert.equal(h.timers.size, 0);
    const item = [{transcript: '迟到的最终识别'}]; item.isFinal = true;
    oldResult({resultIndex: 0, results: [item]}); oldEnd(); oldError({error: 'network'});
    h.tick(5000);
    assert.deepEqual(h.events.transcripts, []);
    assert.equal(h.recognitions.length, 1);
    assert.equal(h.timers.size, 0);
});

test('reset keeps microphone but isolates old recognition callbacks and prior finals', async () => {
    const h = harness(); await h.controller.enable();
    const old = h.current(), late = old.onresult;
    old.result('旧题目上的提问'); h.controller.reset();
    const item = [{transcript: '另一个迟到问题'}]; item.isFinal = true;
    late({resultIndex: 0, results: [item]}); h.tick(2000);
    assert.equal(h.controller.enabled, true); assert.equal(h.tracks[0].stops, 0);
    assert.equal(old.aborts, 1); assert.deepEqual(h.events.transcripts, []);
    h.current().result('现在是新题目'); h.tick(1200);
    assert.deepEqual(h.events.transcripts, ['现在是新题目']); h.controller.disable();
});

test('disabling a pending permission request releases a late-arriving stream', async () => {
    const h = harness({deferredMedia: true});
    const pending = h.controller.enable(); h.controller.disable(); h.resolveMedia();
    assert.equal(await pending, false); assert.equal(h.tracks[0].stops, 1);
    assert.equal(h.contexts.length, 0); assert.equal(h.timers.size, 0);
});

test('recognition network errors shut down rather than infinitely restarting', async () => {
    const h = harness(); await h.controller.enable();
    h.current().onerror({error: 'network'}); h.tick(10000);
    assert.equal(h.controller.enabled, false); assert.equal(h.recognitions.length, 1);
    assert.equal(h.tracks[0].stops, 1); assert.equal(h.timers.size, 0);
    assert.ok(h.events.status.at(-1).includes('网络不可用'));
});

test('repeated recognition end has a bounded restart budget', async () => {
    const h = harness(); await h.controller.enable();
    h.current().onend(); h.tick(450); h.current().onend(); h.tick(900); h.current().onend();
    assert.equal(h.controller.enabled, false); h.tick(10000);
    assert.equal(h.recognitions.length, 3); assert.equal(h.timers.size, 0);
    assert.deepEqual(h.events.transcripts, []);
});

test('silence auto-off never submits empty questions or burns model calls', async () => {
    const h = harness(); await h.controller.enable(); h.tick(180000);
    assert.equal(h.controller.enabled, false); assert.equal(h.tracks[0].stops, 1);
    assert.equal(h.timers.size, 0); assert.deepEqual(h.events.transcripts, []);
});

test('overlong speech is rejected instead of silently truncating and submitting', async () => {
    const h = harness(); await h.controller.enable();
    h.current().result('长'.repeat(2100)); h.tick(2000);
    assert.deepEqual(h.events.transcripts, []);
    assert.ok(h.events.status.some(value => value.includes('过长')));
    assert.equal(h.controller.enabled, true); h.controller.disable();
});

test('missing Web Audio gives an explicit recognition-based fallback', async () => {
    const h = harness({noAudio: true}); h.controller.setMode('headphones'); assert.equal(await h.controller.enable(), true);
    assert.ok(h.events.status.at(-1).includes('缺少音量检测'));
    h.current().result('请解释一下指针'); h.tick(1200);
    assert.equal(h.events.starts.length, 1);
    assert.deepEqual(h.events.transcripts, ['请解释一下指针']); h.controller.disable();
});

test('a new acoustic phrase delays an earlier final transcript until the student finishes', async () => {
    const h = harness(); await h.controller.enable();
    h.current().result('为什么这里没有输出'); h.tick(700);
    h.setRms(0.1); h.tick(800);
    assert.deepEqual(h.events.transcripts, []);
    h.setRms(0); h.tick(1199); assert.deepEqual(h.events.transcripts, []);
    h.tick(1); assert.deepEqual(h.events.transcripts, ['为什么这里没有输出']);
    h.controller.disable();
});

test('a too-long uninterrupted turn is reset without sending interim or truncated text', async () => {
    const h = harness(); await h.controller.enable();
    h.current().result('一个还没说完的问题', false); h.setRms(0.1); h.tick(30000);
    assert.deepEqual(h.events.transcripts, []);
    assert.ok(h.events.status.some(value => value.includes('时长限制')));
    assert.ok(h.recognitions.length >= 2);
    h.controller.disable();
});

test('no-speech retries are finite even without recognition end events', async () => {
    const h = harness(); await h.controller.enable();
    h.current().onerror({error: 'no-speech'}); assert.equal(h.controller.enabled, true);
    h.current().onerror({error: 'no-speech'}); assert.equal(h.controller.enabled, true);
    h.current().onerror({error: 'no-speech'}); assert.equal(h.controller.enabled, false);
    assert.equal(h.timers.size, 0); assert.equal(h.tracks[0].stops, 1);
});

test('a late callback cannot submit or close a new enable session', async () => {
    const h = harness(); await h.controller.enable();
    const lateResult = h.current().onresult, lateError = h.current().onerror;
    h.controller.disable(); await h.controller.enable();
    const item = [{transcript: '来自旧课堂的提问'}]; item.isFinal = true;
    lateResult({resultIndex: 0, results: [item]}); lateError({error: 'network'});
    h.tick(2000); assert.deepEqual(h.events.transcripts, []); assert.equal(h.controller.enabled, true);
    h.current().result('这是当前课堂的问题'); h.tick(1200);
    assert.deepEqual(h.events.transcripts, ['这是当前课堂的问题']); h.controller.disable();
});

test('audio sampling failure releases the microphone instead of stranding a timer', async () => {
    const h = harness(); await h.controller.enable();
    h.contexts[0].analyser.getFloatTimeDomainData = () => { throw new Error('device gone'); };
    h.tick(50); assert.equal(h.controller.enabled, false); assert.equal(h.timers.size, 0);
    assert.equal(h.tracks[0].stops, 1); assert.equal(h.contexts[0].closed, 1);
});

test('speaker is the default, with listening state accurately reflecting teacher playback', async () => {
    const h = harness(); assert.equal(h.controller.mode, 'speaker'); await h.controller.enable();
    assert.equal(h.events.states.at(-1).mode, 'speaker');
    assert.equal(h.events.states.at(-1).listening, true);
    const old = h.current(); h.controller.setTeacherSpeaking(true);
    assert.equal(old.aborts, 1); assert.equal(h.controller.enabled, true);
    assert.equal(h.controller.state, 'teacher-speaking');
    assert.equal(h.events.states.at(-1).listening, false);
    h.setRms(0.4); h.tick(4000);
    assert.equal(h.events.starts.length, 0); assert.deepEqual(h.events.transcripts, []);
    assert.equal(h.recognitions.length, 1); h.controller.disable();
});

test('speaker mode clears pending student final text and isolates late callbacks on teacher start', async () => {
    const h = harness(); await h.controller.enable();
    const old = h.current(), lateResult = old.onresult, lateEnd = old.onend, lateError = old.onerror;
    old.result('原来还没提交的学生提问'); h.controller.setTeacherSpeaking(true);
    const item = [{transcript: '老师的整段外放尾音'}]; item.isFinal = true;
    lateResult({resultIndex: 1, results: [null, item]}); lateEnd(); lateError({error: 'network'});
    h.tick(5000); assert.deepEqual(h.events.transcripts, []);
    assert.equal(h.controller.enabled, true); assert.equal(h.recognitions.length, 1);
    assert.equal(h.controller.state, 'teacher-speaking'); h.controller.disable();
});

test('speaker tail guard waits 800ms, gates loud playback, then starts a fresh recognizer', async () => {
    const h = harness(); await h.controller.enable();
    h.controller.setTeacherSpeaking(true); h.tick(1000); h.controller.setTeacherSpeaking(false);
    h.setRms(0.4); h.tick(799);
    assert.equal(h.events.starts.length, 0); assert.equal(h.recognitions.length, 1);
    assert.equal(h.controller.state, 'echo-guard'); assert.equal(h.events.states.at(-1).listening, false);
    h.setRms(0); h.tick(1);
    assert.equal(h.recognitions.length, 2); assert.equal(h.events.states.at(-1).listening, true);
    assert.equal(h.controller.state, 'listening');
    h.current().result('为什么这里没有返回值'); h.tick(1200);
    assert.deepEqual(h.events.transcripts, ['为什么这里没有返回值']); h.controller.disable();
});

test('speaker reset does not bypass a teacher or remaining tail guard', async () => {
    const h = harness(); await h.controller.enable();
    h.controller.setTeacherSpeaking(true); h.controller.reset(); h.tick(1000);
    assert.equal(h.recognitions.length, 1); assert.equal(h.controller.state, 'teacher-speaking');
    h.controller.setTeacherSpeaking(false); h.tick(300); h.controller.reset(); h.tick(499);
    assert.equal(h.recognitions.length, 1); assert.equal(h.controller.state, 'echo-guard');
    h.tick(1); assert.equal(h.recognitions.length, 2); h.controller.disable();
});

test('a new teacher turn during the tail guard cancels reopening recognition', async () => {
    const h = harness(); await h.controller.enable();
    h.controller.setTeacherSpeaking(true); h.controller.setTeacherSpeaking(false); h.tick(400);
    h.controller.setTeacherSpeaking(true); h.tick(2000);
    assert.equal(h.recognitions.length, 1); assert.equal(h.controller.state, 'teacher-speaking');
    h.controller.setTeacherSpeaking(false); h.tick(800); assert.equal(h.recognitions.length, 2);
    h.controller.disable();
});

test('disable clears the tail guard and cannot resurrect recognition later', async () => {
    const h = harness(); await h.controller.enable();
    h.controller.setTeacherSpeaking(true); h.controller.setTeacherSpeaking(false); h.controller.disable(); h.tick(5000);
    assert.equal(h.recognitions.length, 1); assert.equal(h.timers.size, 0);
    assert.equal(h.tracks[0].stops, 1); assert.equal(h.controller.enabled, false);
});

test('teacher state set before enabling blocks ASR from the first microphone frame', async () => {
    const h = harness(); h.controller.setTeacherSpeaking(true); await h.controller.enable();
    assert.equal(h.recognitions.length, 0); assert.equal(h.controller.state, 'teacher-speaking');
    assert.equal(h.events.states.at(-1).listening, false);
    h.setRms(0.3); h.tick(3000); assert.equal(h.events.starts.length, 0);
    h.controller.setTeacherSpeaking(false); h.tick(800); assert.equal(h.recognitions.length, 1);
    h.controller.disable();
});

test('teacher starting while microphone permission is pending still prevents startup ASR', async () => {
    const h = harness({deferredMedia: true}); const pending = h.controller.enable();
    h.controller.setTeacherSpeaking(true); h.resolveMedia(); assert.equal(await pending, true);
    assert.equal(h.recognitions.length, 0); assert.equal(h.controller.state, 'teacher-speaking');
    h.controller.disable();
});

test('switching to headphones while teacher speaks restores recognition; speaker closes it immediately', async () => {
    const h = harness(); await h.controller.enable(); h.controller.setTeacherSpeaking(true);
    h.controller.setMode('headphones'); assert.equal(h.recognitions.length, 2);
    assert.equal(h.events.states.at(-1).mode, 'headphones'); assert.equal(h.events.states.at(-1).listening, true);
    h.setRms(0.1); h.tick(300); assert.equal(h.events.starts.length, 1);
    const old = h.current(), lateResult = old.onresult;
    old.result('切换之前尚未提交的问题'); h.controller.setMode('speaker');
    const item = [{transcript: '切换之后迟到的老师回声'}]; item.isFinal = true;
    lateResult({resultIndex: 1, results: [null, item]}); h.tick(2000);
    assert.equal(h.controller.state, 'teacher-speaking'); assert.equal(h.events.states.at(-1).listening, false);
    assert.deepEqual(h.events.transcripts, []); h.controller.disable();
});

test('headphones mode selection is preserved across enable and disable without hidden ASR startup', async () => {
    const h = harness(); h.controller.setMode('headphones');
    assert.equal(h.recognitions.length, 0); assert.equal(h.events.states.at(-1).listening, false);
    await h.controller.enable(); h.controller.disable(); assert.equal(h.controller.mode, 'headphones');
    assert.equal(h.events.states.at(-1).mode, 'headphones');
    assert.equal(h.controller.setMode('invalid-mode'), 'headphones');
    await h.controller.enable(); assert.equal(h.controller.mode, 'headphones'); h.controller.disable();
});

test('switching modes during tail guard cannot revive an old recognizer or pending timer', async () => {
    const h = harness(); await h.controller.enable();
    h.controller.setTeacherSpeaking(true); h.controller.setTeacherSpeaking(false); h.tick(200);
    h.controller.setMode('headphones'); assert.equal(h.recognitions.length, 2);
    h.tick(100); h.controller.setMode('speaker'); assert.equal(h.controller.state, 'echo-guard');
    h.tick(499); assert.equal(h.recognitions.length, 2); h.tick(1); assert.equal(h.recognitions.length, 3);
    h.tick(1000); assert.equal(h.recognitions.length, 3); h.controller.disable();
});

test('headphones echo filtering handles short phrases but preserves common short student questions', async () => {
    const h = harness(); h.controller.setMode('headphones'); await h.controller.enable();
    h.setSpoken('我们现在看循环。你为什么不懂呢？需要再讲一遍吗？'); h.controller.setTeacherSpeaking(true);
    h.current().result('循环'); h.tick(1200); assert.deepEqual(h.events.transcripts, []);
    h.current().result('为什么', true, 1); h.tick(1200);
    h.current().result('不懂', true, 2); h.tick(1200);
    h.current().result('再讲一遍', true, 3); h.tick(1200);
    assert.deepEqual(h.events.transcripts, ['为什么', '不懂', '再讲一遍']); h.controller.disable();
});

test('headphones filters approximate local echo and question-shaped echo within a long teacher reference', async () => {
    const h = harness(); h.controller.setMode('headphones'); await h.controller.enable();
    h.setSpoken('今天我们先回顾输入与输出的规则，然后看这份程序。为什么这里的循环会停止呢？因为条件已经不再成立。接着我们用另外的例子检验这个结论。');
    h.controller.setTeacherSpeaking(true);
    h.current().result('为什么这里地循环会停止呢'); h.tick(1200);
    h.current().result('因为条件己经不再成立', true, 1); h.tick(1200);
    assert.deepEqual(h.events.transcripts, []);
    h.current().result('老师为什么不能把循环条件改成小于等于', true, 2); h.tick(1200);
    assert.deepEqual(h.events.transcripts, ['老师为什么不能把循环条件改成小于等于']);
    h.controller.disable();
});

test('automatic submission starting a teacher turn cannot overwrite the speaker gate state', async () => {
    const h = harness(); await h.controller.enable();
    h.setTranscriptHook(() => h.controller.setTeacherSpeaking(true));
    h.current().result('这里为什么是三次迭代'); h.tick(1200);
    assert.deepEqual(h.events.transcripts, ['这里为什么是三次迭代']);
    assert.equal(h.controller.state, 'teacher-speaking');
    assert.equal(h.events.states.at(-1).listening, false);
    h.tick(2000); assert.equal(h.recognitions.length, 1); h.controller.disable();
});

test('speaker enable uses the remaining tail guard if teacher finishes during permission request', async () => {
    const h = harness({deferredMedia: true});
    h.controller.setTeacherSpeaking(true); const pending = h.controller.enable();
    h.controller.setTeacherSpeaking(false); h.tick(300); h.resolveMedia(); assert.equal(await pending, true);
    assert.equal(h.controller.state, 'echo-guard'); assert.equal(h.recognitions.length, 0);
    h.tick(499); assert.equal(h.recognitions.length, 0); h.tick(1); assert.equal(h.recognitions.length, 1);
    h.controller.disable();
});

test('long student question quoting narration at both ends is not discarded by fuzzy echo matching', async () => {
    const h = harness(); h.controller.setMode('headphones'); await h.controller.enable();
    const quoted = '循环条件决定循环是否继续执行。'.repeat(12);
    h.setSpoken(quoted); h.controller.setTeacherSpeaking(true);
    const question = `${quoted}但是老师我想问如果初始值是负数为什么还能进入循环${quoted}`;
    h.current().result(question); h.tick(1200);
    assert.deepEqual(h.events.transcripts, [question]); h.controller.disable();
});

test('a student adding a new question cue to a teacher quotation is not an echo', async () => {
    const h = harness(); h.controller.setMode('headphones'); await h.controller.enable();
    const quoted = '程序执行完输出语句以后进入循环条件判断，如果条件成立就继续执行循环体。';
    h.setSpoken(quoted); h.controller.setTeacherSpeaking(true);
    const question = `${quoted}为什么`;
    h.current().result(question); h.tick(1200);
    assert.deepEqual(h.events.transcripts, [question]); h.controller.disable();
});

test('tail guard completion remains starting, not listening, until the actual ASR start event', async () => {
    const h = harness({deferredStart: true}); await h.controller.enable();
    assert.equal(h.controller.state, 'starting'); assert.equal(h.events.states.at(-1).listening, false);
    h.controller.setTeacherSpeaking(true); h.controller.setTeacherSpeaking(false); h.tick(800);
    assert.equal(h.recognitions.length, 2); assert.equal(h.controller.state, 'starting');
    assert.equal(h.events.states.at(-1).listening, false);
    assert.ok(h.events.status.at(-1).includes('尚未开始收听'));
    h.setRms(0.2); h.current().onspeechstart(); h.current().result('识别尚未启动时的内容'); h.tick(1000);
    assert.deepEqual(h.events.starts, []); assert.deepEqual(h.events.transcripts, []);
    h.current().onstart(); assert.equal(h.controller.state, 'listening');
    assert.equal(h.events.states.at(-1).listening, true); assert.ok(h.events.status.at(-1).includes('正在听你说'));
    h.tick(250); assert.equal(h.events.starts.length, 1);
    h.setRms(0); h.current().result('现在老师已经能听到我了'); h.tick(1200);
    assert.deepEqual(h.events.transcripts, ['现在老师已经能听到我了']); h.controller.disable();
});

test('a late ASR start callback cannot open listening after teacher playback blocks it', async () => {
    const h = harness({deferredStart: true}); await h.controller.enable();
    const staleStart = h.current().onstart; h.controller.setTeacherSpeaking(true); staleStart();
    assert.equal(h.controller.state, 'teacher-speaking'); assert.equal(h.events.states.at(-1).listening, false);
    h.setRms(0.2); h.tick(1500); assert.deepEqual(h.events.starts, []); h.controller.disable();
});
