'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

// A deliberately small DOM fixture: no browser, microphone, provider, or private data.
function setup(microphoneAvailable = true, detailResponse = null, compositorProvider = null) {
    const ids = new Map(), actions = new Map(), windowListeners = new Map(), nodes=[];
    let doc;
    class Element {
        constructor(tag = 'div') {
            nodes.push(this);
            this.tagName = tag; this.children = []; this.dataset = {}; this.attributes = {};
            this.listeners = new Map(); this.value = ''; this.hidden = false; this.disabled = false;
            this.style = {}; this._text = ''; this._id = ''; this.open = false;
            const classes = new Set();
            this.classList = {
                add: (...names) => names.forEach(name => classes.add(name)),
                remove: (...names) => names.forEach(name => classes.delete(name)),
                contains: name => classes.has(name),
                toggle: (name, force) => {
                    const enabled = force === undefined ? !classes.has(name) : force;
                    if (enabled) classes.add(name); else classes.delete(name);
                    return enabled;
                }
            };
        }
        set id(value) { this._id = value; ids.set(value, this); }
        get id() { return this._id; }
        set textContent(value) { this._text = String(value); this.children = []; }
        get textContent() { return this._text; }
        set innerHTML(value) {
            this.markup = value;
            for (const match of value.matchAll(/<([a-z][a-z0-9]*)\b([^>]*)>/g)) {
                const node = new Element(match[1]);
                node.textContent = value.slice(match.index + match[0].length).split(`</${match[1]}>`)[0].replace(/<[^>]+>/g, '');
                const id = match[2].match(/\bid="([^"]+)"/);
                const action = match[2].match(/\bdata-lesson="([^"]+)"/);
                for(const attribute of match[2].matchAll(/([\w:-]+)="([^"]*)"/g))node.setAttribute(attribute[1],attribute[2]);
                if(/\bhidden(?:\s|$)/.test(match[2]))node.hidden=true;
                if (id) node.id = id[1];
                if (action) { node.dataset.lesson = action[1]; actions.set(action[1], node); }
            }
        }
        append(...nodes) { this.children.push(...nodes); }
        prepend(...nodes) { this.children.unshift(...nodes); }
        replaceChildren(...nodes) { this.children = nodes; }
        get lastElementChild() { return this.children.at(-1); }
        setAttribute(name, value) { this.attributes[name] = String(value); }
        getAttribute(name) { return this.attributes[name] ?? null; }
        removeAttribute(name) { delete this.attributes[name]; }
        querySelector(selector) {
            const match = selector.match(/^\[data-lesson="([^"]+)"\]$/);
            if(match)return actions.get(match[1]);
            if(/^\.[\w-]+$/.test(selector))return nodes.find(node=>
                (node.getAttribute('class') || '').split(/\s+/).includes(selector.slice(1))) || null;
            return null;
        }
        closest(selector) { return selector === '[data-lesson]' && this.dataset.lesson ? this : null; }
        addEventListener(name, handler) {
            if (!this.listeners.has(name)) this.listeners.set(name, []);
            this.listeners.get(name).push(handler);
        }
        async dispatch(name, data = {}) {
            for (const handler of this.listeners.get(name) || []) await handler({ preventDefault() {}, ...data });
        }
        focus() { doc.activeElement = this; }
        scrollIntoView() {}
        showModal() { this.open = true; }
        close() { this.open = false; for (const handler of this.listeners.get('close') || []) handler({}); }
    }
    doc = {
        body: new Element('body'), activeElement: new Element('button'), fullscreenElement: null,
        createElement: tag => new Element(tag), createTextNode: value => ({ textContent: value }),
        getElementById: id => ids.get(id), exitFullscreen: async () => {}
    };
    for (const id of ['tutor-avatar', 'tutor-step-classroom', 'tutor-classroom-entry', 'tutor-photo-status', 'tutor-chat-status']) {
        new Element().id = id;
    }
    const state = {
        session: 'synthetic-session', phase: 'idle', autoVoice: false, voiceMode: 'speaker', source: 'llm', index: 0,
        epoch: 0, narration_id: 0, turn_id: 0, narration_progress: null,
        context: { source_question_id: 'synthetic-question', question_text: '循环结束条件是什么？', student_answer: 'i <= 10', reference_answer: 'i < 10' },
        steps: [
            {type:'analysis',script:'先检查循环边界。',board_title:'循环边界',board_items:[{text:'结束条件：i < 10',kind:'text',reveal_after:'先检查循环边界。'.length}]},
            {type:'example',script:'再对比两个条件。',board_title:'条件比较',board_items:[{text:'i = 10：i < 10 为假',kind:'text',reveal_after:'再对比两个条件。'.length}]}
        ],
        messages: []
    };
    const calls = { end: 0, continue: 0, interrupt: 0, asks: [], toggles: 0, voiceModes: [], avatarConnections: 0, avatarDisconnections: 0 };
    const emit = detail => {
        for (const handler of windowListeners.get('tutor-classroom') || []) handler({ detail });
    };
    let askImpl = async text => ({ text: `说明：${text}`, source: 'llm' }),recheckImpl=null;
    const classroom = {
        microphoneAvailable,
        snapshot: () => ({ ...state }),
        end() { calls.end++; state.autoVoice = false; state.phase = 'idle'; state.narration_id++; state.turn_id++; state.narration_progress=null; },
        openQuestion: async () => state,
        async openPaperQuestion(jobId,questionId){calls.paperQuestion=[jobId,questionId];return state;},
        async continueLesson() { calls.continue++; },
        interrupt() { calls.interrupt++; state.phase = 'interrupted'; state.narration_id++; state.turn_id++; state.narration_progress=null; emit({ ...state, type: 'phase' }); },
        showStep(index) { state.index = index; state.narration_id++; state.narration_progress=null; emit({ ...state, type: 'step' }); },
        microphone() {},
        async connectAvatar() { calls.avatarConnections++; state.avatar = { connected: true, connecting: false }; emit({ ...state, type: 'avatar' }); return true; },
        async disconnectAvatar() { calls.avatarDisconnections++; state.avatar = { connected: false, connecting: false }; emit({ ...state, type: 'avatar' }); },
        setVoiceMode(value) { calls.voiceModes.push(value); state.voiceMode = value === 'headphones' ? 'headphones' : 'speaker'; emit({ type: 'voice', mode: state.voiceMode, enabled: state.autoVoice, listening: state.autoVoice }); return state.voiceMode; },
        async toggleAutoVoice() { calls.toggles++; state.autoVoice = !state.autoVoice; emit({ type: 'voice', mode: state.voiceMode, enabled: state.autoVoice, listening: state.autoVoice }); return state.autoVoice; },
        ask(text) { calls.asks.push(text); return askImpl(text); }
    };
    const win = {
        TutorClassroom: classroom,
        addEventListener(name, handler) {
            if (!windowListeners.has(name)) windowListeners.set(name, []);
            windowListeners.get(name).push(handler);
        }
    };
    if(compositorProvider)win.AvatarCompositor=compositorProvider;
    const source = fs.readFileSync(path.join(__dirname, '../../frontend/js/live-lesson.js'), 'utf8');
    vm.runInNewContext(source, {
        window: win, document: doc, API_BASE: '', Date, Object, String, Boolean,
        setInterval: () => 1, clearInterval() {},
        fetch: async (url,options) => { if(url.endsWith('/recheck') && recheckImpl)return recheckImpl(url,options);if(detailResponse)return {ok:true,json:async()=>detailResponse};throw new Error('Unexpected network access in UI fixture'); }
    });
    return {
        win, classroom, state, calls, ids, actions, emit, document:doc,
        setAsk: implementation => { askImpl = implementation; },
        setRecheck: implementation=>{recheckImpl=implementation;},
        progress(extra={}) {
            const raw=extra.raw_text ?? state.steps[extra.step_index ?? state.index]?.script ?? '';
            const progress={epoch:state.epoch,narration_id:state.narration_id,turn_id:state.turn_id,
                kind:'step',step_index:state.index,event:'start',raw_text:raw,
                source_start:0,source_end:raw.length,source_offset:0,
                sentence_index:0,sentence_start:0,sentence_end:raw.length,
                started_chars:raw.length,completed_chars:0,...extra};
            state.narration_progress=progress;state.phase='speaking';emit({...state,type:'phase'});
            emit({...state,type:'narration-progress',...progress});return progress;
        },
        click: action => ids.get('live-lesson').dispatch('click', { target: actions.get(action) }),
        pagehide: () => { for (const handler of windowListeners.get('pagehide') || []) handler({}); }
    };
}

test('paper discussion is readable without media, speech progress or connecting an avatar', async()=>{
    const ui=setup();
    await ui.win.LiveLesson.startDiscussion('Q1','S001','exam1','8');
    assert.equal(ui.calls.avatarConnections,0);
    assert.equal(ui.ids.get('lesson-rail').hidden,true);
    assert.equal(ui.actions.get('play').hidden,true);
    assert.ok(ui.ids.get('live-lesson').classList.contains('text-discussion'));
    assert.ok(ui.ids.get('lesson-steps').children.length>0);
    ui.ids.get('lesson-input').value='为什么要取余？';
    await ui.ids.get('lesson-form').onsubmit({preventDefault(){}});
    assert.match(ui.ids.get('lesson-reply').textContent,/为什么要取余/);
    ui.win.LiveLesson.close();
});

test('personal upload enters its saved question in text discussion without digital human',async()=>{
    const ui=setup();await ui.win.LiveLesson.startPaperQuestion('job_owned','q001');
    assert.deepEqual(ui.calls.paperQuestion,['job_owned','q001']);
    assert.equal(ui.calls.avatarConnections,0);assert.equal(ui.actions.get('play').hidden,true);
    assert.ok(ui.ids.get('lesson-steps').children.length>0);
    ui.win.LiveLesson.close();
});

test('closing a pending revision cannot leave the next personal discussion check button disabled',async()=>{
    const ui=setup();await ui.win.LiveLesson.startPaperQuestion('job_owned','q001');
    const revision=ui.ids.get('lesson-dialogue').children.find(node=>node.className==='lesson-revision');
    const [label,button,result]=revision.children,input=label.children[0];
    let finish;ui.setRecheck(()=>new Promise(resolve=>{finish=resolve;}));
    input.value='2';const pending=button.onclick();assert.equal(button.disabled,true);
    ui.win.LiveLesson.close();await ui.win.LiveLesson.startPaperQuestion('job_other','q002');
    assert.equal(button.disabled,false);assert.equal(input.value,'');
    finish({ok:true,json:async()=>({checking:{verdict:'correct',reason:'旧题结果',correction:''}})});
    await pending;assert.equal(result.textContent,'');assert.equal(button.disabled,false);
    ui.emit({type:'partial',text:'这是围绕当前题目的实时回答'});
    assert.match(ui.ids.get('lesson-reply').textContent,/这是围绕当前题目的实时回答/);
    ui.win.LiveLesson.close();
});

test('interaction entry uses continueLesson and interrupt instead of replay-only or stop-only calls', async () => {
    const ui = setup();
    ui.win.LiveLesson.openCurrent();
    assert.equal(ui.ids.get('lesson-title').textContent, '实时互动讲解');
    assert.match(ui.ids.get('lesson-mode').textContent, /非真人通话/);
    assert.equal(ui.actions.get('play').textContent, '开始讲解');
    await ui.click('play');
    await ui.click('pause');
    assert.equal(ui.calls.continue, 1);
    assert.equal(ui.calls.interrupt, 1);
    assert.equal(ui.ids.get('lesson-phase').textContent, '已打断');
});

test('local worked arithmetic is labelled as a rule solution, not a model-generated lecture', () => {
    const ui = setup();
    ui.state.source = 'local_rule';
    ui.win.LiveLesson.openCurrent();
    assert.match(ui.ids.get('lesson-mode').textContent, /本地规则逐步解题/);
    assert.doesNotMatch(ui.ids.get('lesson-mode').textContent, /模型讲解/);
    assert.equal(ui.actions.get('auto-voice').disabled, false);
});

test('generated partial and final replies remain hidden until actual narration starts', () => {
    const ui = setup();
    ui.win.LiveLesson.openCurrent();
    const text = '<img src=x onerror=alert(1)>\n请先看循环边界。';
    ui.emit({ type: 'phase', phase: 'thinking' });
    ui.emit({ type: 'partial', text });
    ui.emit({ ...ui.state, phase: 'thinking', type: 'messages' });
    assert.equal(ui.ids.get('lesson-reply').hidden, true);
    assert.equal(ui.ids.get('lesson-reply').textContent, '');
    assert.equal(ui.ids.get('lesson-reply').children.length, 0);
    assert.ok(!ui.ids.get('lesson-subtitle').textContent.includes(text));
    assert.equal(ui.actions.get('play').textContent, '开始讲解');
    ui.emit({ type: 'reply', reply: { text, source: 'llm' } });
    assert.equal(ui.ids.get('lesson-reply').hidden, true);
    assert.equal(ui.ids.get('lesson-reply').textContent, '');
    ui.progress({kind:'reply',raw_text:text});
    assert.equal(ui.ids.get('lesson-reply').hidden, false);
    assert.ok(ui.ids.get('lesson-reply').textContent.includes(text));
    assert.equal(ui.ids.get('lesson-reply').children.length, 0);
    ui.emit({ ...ui.state, type: 'messages' });
    assert.ok(ui.ids.get('lesson-reply').textContent.includes(text));
});

test('a cancelled manual completion does not overwrite listening before automatic dictation submits', async () => {
    const ui = setup();
    let finishManual;
    ui.setAsk(() => new Promise(resolve => { finishManual = resolve; }));
    ui.win.LiveLesson.openCurrent();
    ui.ids.get('lesson-input').value = '旧的手动问题';
    const pending = ui.ids.get('lesson-form').onsubmit({ preventDefault() {} });
    ui.emit({ type: 'phase', phase: 'listening', text: '正在听你说，请继续' });
    finishManual(undefined);
    await pending;
    assert.equal(ui.ids.get('lesson-status').textContent, '正在听你说，请继续');
});

test('submitted automatic dictation clears the draft and supersedes a manual pending completion', async () => {
    const ui = setup();
    let finishManual;
    ui.setAsk(() => new Promise(resolve => { finishManual = resolve; }));
    ui.win.LiveLesson.openCurrent();
    const input = ui.ids.get('lesson-input');
    input.value = '旧的手动问题';
    const pending = ui.ids.get('lesson-form').onsubmit({ preventDefault() {} });
    ui.emit({ type: 'dictation', text: '新的语音问题' });
    assert.equal(input.value, '新的语音问题');
    ui.emit({ type: 'dictation', text: '新的语音问题', submitted: true, auto: true });
    ui.emit({ type: 'phase', phase: 'listening', text: '等待你说完' });
    assert.equal(input.value, '');
    finishManual(undefined);
    await pending;
    assert.equal(ui.ids.get('lesson-status').textContent, '等待你说完');
    assert.equal(ui.ids.get('lesson-phase').textContent, '正在听你说');
});

test('a new question can replace a pending question without stale completion overwriting status', async () => {
    const ui = setup();
    const pending = [];
    ui.setAsk(() => new Promise(resolve => pending.push(resolve)));
    ui.win.LiveLesson.openCurrent();
    const input = ui.ids.get('lesson-input'), form = ui.ids.get('lesson-form');
    input.value = '为什么用小于？';
    const first = form.onsubmit({ preventDefault() {} });
    assert.equal(ui.ids.get('lesson-send').disabled, false);
    assert.equal(input.value, '');
    input.value = '换个例子说明';
    const second = form.onsubmit({ preventDefault() {} });
    assert.deepEqual(ui.calls.asks, ['为什么用小于？', '换个例子说明']);
    pending[1]({ text: '最新回答', source: 'llm' });
    await second;
    const status = ui.ids.get('lesson-status').textContent;
    pending[0]({ text: '旧回答', source: 'offline' });
    await first;
    assert.equal(ui.ids.get('lesson-status').textContent, status);
});

test('automatic voice is opt-in, shows states, and closes with the lesson or page', async () => {
    const ui = setup();
    ui.win.LiveLesson.openCurrent();
    assert.equal(ui.calls.toggles, 0);
    assert.equal(ui.actions.get('auto-voice').getAttribute('aria-pressed'), 'false');
    assert.match(ui.ids.get('lesson-voice-help').textContent, /厂商服务/);
    await ui.click('auto-voice');
    assert.equal(ui.actions.get('auto-voice').getAttribute('aria-pressed'), 'true');
    assert.equal(ui.actions.get('mic').disabled, true);
    ui.emit({ type: 'phase', phase: 'listening' });
    assert.equal(ui.ids.get('lesson-phase').textContent, '正在听你说');
    ui.emit({ type: 'phase', phase: 'speaking' });
    assert.equal(ui.ids.get('lesson-teacher').classList.contains('speaking'), true);
    assert.equal(ui.ids.get('lesson-phase').textContent, '老师正在讲（识别暂停）');
    ui.win.LiveLesson.close();
    assert.equal(ui.classroom.snapshot().autoVoice, false);
    assert.equal(ui.ids.get('live-lesson').open, false);
    ui.win.LiveLesson.openCurrent();
    await ui.click('auto-voice');
    ui.pagehide();
    assert.equal(ui.classroom.snapshot().autoVoice, false);
    assert.equal(ui.ids.get('live-lesson').open, false);
});

test('speaker mode is the safe default and explains click-to-interrupt instead of promising open-mic barge-in', async () => {
    const ui = setup();
    ui.win.LiveLesson.openCurrent();
    assert.equal(ui.ids.get('lesson-voice-mode').value, 'speaker');
    assert.match(ui.ids.get('lesson-voice-help').textContent, /老师讲话时暂停识别/);
    assert.match(ui.ids.get('lesson-voice-help').textContent, /先点击“打断提问”/);
    assert.match(ui.ids.get('lesson-voice-help').textContent, /等待“正在听你说”再开口/);
    assert.match(ui.ids.get('lesson-voice-help').textContent, /约800毫秒/);
    assert.match(ui.ids.get('lesson-voice-help').textContent, /本系统不保存录音/);
    await ui.click('auto-voice');
    assert.match(ui.ids.get('lesson-status').textContent, /外放防回声已开启/);
    assert.match(ui.ids.get('lesson-status').textContent, /老师讲话时暂停识别/);
    assert.doesNotMatch(ui.ids.get('lesson-status').textContent, /开口打断/);
    await ui.click('pause');
    assert.equal(ui.calls.interrupt, 1);
});

test('speaker tail wait is labelled as recovery until the actual voice listening marker becomes true', async () => {
    const ui = setup();
    ui.win.LiveLesson.openCurrent();
    await ui.click('auto-voice');
    ui.emit({ type: 'voice', enabled: true, mode: 'speaker', listening: false });
    for (const phase of ['idle', 'interrupted', 'listening']) {
        ui.emit({ type: 'phase', phase });
        assert.equal(ui.ids.get('lesson-phase').textContent, '等待识别恢复');
    }
    ui.emit({ ...ui.state, autoVoice: true, phase: 'listening', type: 'messages' });
    assert.equal(ui.ids.get('lesson-phase').textContent, '等待识别恢复');
    ui.emit({ type: 'voice', enabled: true, mode: 'speaker', listening: true });
    assert.equal(ui.ids.get('lesson-phase').textContent, '正在听你说');
    ui.emit({ type: 'voice', enabled: false, mode: 'speaker', listening: false });
    ui.emit({ type: 'phase', phase: 'idle' });
    assert.equal(ui.ids.get('lesson-phase').textContent, '准备就绪');
});

test('headphone mode is an explicit classroom setting and warns that full-duplex echo cancellation is not guaranteed', async () => {
    const ui = setup();
    ui.win.LiveLesson.openCurrent();
    const selector = ui.ids.get('lesson-voice-mode');
    selector.value = 'headphones';
    await selector.onchange();
    assert.deepEqual(ui.calls.voiceModes, ['headphones']);
    assert.equal(ui.classroom.snapshot().voiceMode, 'headphones');
    assert.equal(selector.value, 'headphones');
    assert.match(ui.ids.get('lesson-voice-help').textContent, /必须佩戴耳机/);
    assert.match(ui.ids.get('lesson-voice-help').textContent, /不保证全双工回声消除/);
    assert.match(ui.ids.get('lesson-voice-help').textContent, /勿用扬声器外放/);
    await ui.click('auto-voice');
    assert.match(ui.ids.get('lesson-status').textContent, /耳机开口打断已开启/);
    assert.match(ui.ids.get('lesson-status').textContent, /必须佩戴耳机/);
    ui.emit({ type: 'phase', phase: 'speaking' });
    assert.equal(ui.ids.get('lesson-phase').textContent, '老师正在讲');
    ui.state.voiceMode = 'speaker';
    ui.emit({ type: 'voice', enabled: true, mode: 'speaker' });
    assert.equal(selector.value, 'speaker');
    assert.equal(ui.ids.get('lesson-phase').textContent, '老师正在讲（识别暂停）');
});

test('mode selection follows the classroom snapshot instead of optimistically trusting a setter return', async () => {
    const ui = setup();
    ui.win.LiveLesson.openCurrent();
    ui.classroom.setVoiceMode = async () => 'headphones'; // Simulate a setting that was not applied.
    const selector = ui.ids.get('lesson-voice-mode');
    selector.value = 'headphones';
    await selector.onchange();
    assert.equal(selector.value, 'speaker');
    assert.match(ui.ids.get('lesson-voice-help').textContent, /^外放防回声/);
});

test('unsupported browsers keep text available without claiming the microphone is active', () => {
    const ui = setup(false);
    ui.win.LiveLesson.openCurrent();
    assert.equal(ui.actions.get('auto-voice').disabled, true);
    assert.equal(ui.actions.get('mic').disabled, true);
    assert.equal(ui.ids.get('lesson-voice-mode').disabled, true);
    assert.equal(ui.ids.get('lesson-send').disabled, false);
    assert.equal(ui.actions.get('auto-voice').getAttribute('aria-pressed'), 'false');
});

test('the classroom removes the old photo, poster and fixed mask instead of previewing an inactive teacher',()=>{
    const ui=setup();ui.win.LiveLesson.openCurrent();
    assert.equal(ui.ids.has('lesson-portrait'),false);
    assert.equal(ui.ids.has('lesson-portrait-fallback'),false);
    assert.equal(ui.ids.get('lesson-avatar-video').getAttribute('poster'),null);
    assert.doesNotMatch(ui.ids.get('live-lesson').markup,/<img\b|teacher-portrait|portrait-mask|\bposter=/);
    assert.doesNotMatch(ui.ids.get('live-lesson').markup,/<svg|AI 动画老师/);
    assert.equal(ui.ids.get('lesson-presenter-placeholder').getAttribute('role'),'status');
    assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,false);
    assert.match(ui.ids.get('lesson-media-state').textContent,/尚未连接数字人/);
    assert.match(ui.ids.get('lesson-persona-note').textContent,/待连接本人视频形象.*非真人通话/);
    assert.match(ui.ids.get('live-lesson').markup,/AI 合成数字人不是真人通话/);
    assert.doesNotMatch(ui.ids.get('lesson-mode').textContent,/照片老师/);
    assert.equal(ui.ids.get('lesson-avatar-video').classList.contains('composited-source'),true);
    assert.equal(ui.ids.get('lesson-rail').hidden,false);
});

test('a neutral presenter placeholder leaves the lesson and follow-up questions available',async()=>{
    const ui=setup();ui.win.LiveLesson.openCurrent();
    assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,false);
    assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true);
    assert.equal(ui.ids.get('lesson-question').textContent,ui.state.context.question_text);
    assert.equal(ui.ids.get('lesson-send').disabled,false);
    await ui.click('play');assert.equal(ui.calls.continue,1);
});

test('question prompts fill editable drafts and never spend model usage by themselves',async()=>{
    const ui=setup();ui.win.LiveLesson.openCurrent();
    for(const [action,expected] of [['prompt-why','我的作答具体错在哪一步？'],['prompt-example','请用一个小例子解释这道题。'],['prompt-hint','请给我一个提示，让我自己继续推导。']]){
        await ui.click(action);assert.equal(ui.ids.get('lesson-input').value,expected);
        assert.equal(ui.document.activeElement,ui.ids.get('lesson-input'));
    }
    assert.deepEqual(ui.calls.asks,[]);assert.equal(ui.calls.toggles,0);
    assert.match(ui.ids.get('lesson-status').textContent,/可以修改/);
});

test('question, multiline answers, reference and pending review remain literal in the redesigned layout',()=>{
    const ui=setup();const raw='<script>alert(1)</script>\nint a = 25 / 3;';
    ui.state.context={question_text:raw,student_answer:'a = 8;\nreturn a;',reference_answer:'8',options:{A:'<img src=x>',B:'8'},grading:{pending:true,correct:1}};
    ui.win.LiveLesson.openCurrent();
    assert.equal(ui.ids.get('lesson-question').textContent,raw);
    assert.equal(ui.ids.get('lesson-question').children.length,0);
    assert.equal(ui.ids.get('lesson-answer').textContent,'a = 8;\nreturn a;');
    assert.equal(ui.ids.get('lesson-reference').textContent,'8');
    assert.equal(ui.ids.get('lesson-options').textContent,'A：<img src=x>\nB：8');
    assert.match(ui.ids.get('lesson-grade').textContent,/待复核/);
    assert.doesNotMatch(ui.ids.get('lesson-grade').textContent,/作答正确/);
});

test('detail mode gives the whiteboard full width, preserves evidence and can enter the live classroom',async()=>{
    const response={evidence:{question_text:'int a = 25 / 3;',student_answer:'8',reference_answer:'8',grading:{pending:true,detail:'待教师复核'}},steps:[{type:'analysis',script:'25除以3取整数商8。'}],source:'local_rule'};
    const ui=setup(true,response);await ui.win.LiveLesson.detail('synthetic-question','synthetic-student');
    assert.equal(ui.ids.get('live-lesson').dataset.mode,'detail');assert.equal(ui.ids.get('lesson-rail').hidden,true);
    assert.equal(ui.ids.get('lesson-avatar-actions').hidden,true);
    assert.equal(ui.ids.get('lesson-form').hidden,true);assert.equal(ui.actions.get('video').hidden,false);
    assert.equal(ui.ids.get('lesson-board-title').textContent,'解题步骤与评分依据');
    assert.match(ui.ids.get('lesson-grade').textContent,/待复核/);assert.equal(ui.calls.asks.length,0);
    await ui.actions.get('video').onclick();
    assert.equal(ui.ids.get('live-lesson').dataset.mode,'live');assert.equal(ui.ids.get('lesson-rail').hidden,false);
    assert.equal(ui.ids.get('lesson-avatar-actions').hidden,false);
    assert.equal(ui.ids.get('lesson-form').hidden,false);assert.equal(ui.actions.get('video').hidden,true);
});

test('a delayed native close event from detail mode does not end the reopened live classroom',async()=>{
    const response={evidence:{question_text:'int a = 25 / 3;',student_answer:'8',reference_answer:'8'},steps:[{type:'analysis',script:'整数除法取商。'}],source:'local_rule'};
    const ui=setup(true,response);await ui.win.LiveLesson.detail('synthetic-question','synthetic-student');
    await ui.actions.get('video').onclick();
    const dialog=ui.ids.get('live-lesson');
    assert.equal(dialog.open,true);assert.equal(dialog.dataset.mode,'live');
    await ui.click('prompt-hint');
    const endCalls=ui.calls.end;
    await dialog.dispatch('close');
    assert.equal(dialog.open,true);
    assert.equal(ui.calls.end,endCalls);
    assert.equal(ui.document.body.classList.contains('lesson-open'),true);
    assert.equal(ui.document.activeElement,ui.ids.get('lesson-input'));
    assert.equal(ui.ids.get('lesson-avatar-actions').hidden,false);
    await ui.click('play');assert.equal(ui.calls.continue,1);
});

test('an external close event for a genuinely closed dialog ends the classroom and restores focus',async()=>{
    const ui=setup();const origin=ui.document.activeElement;ui.win.LiveLesson.openCurrent();
    await ui.click('auto-voice');await ui.click('prompt-hint');
    assert.equal(ui.classroom.snapshot().autoVoice,true);
    assert.equal(ui.document.activeElement,ui.ids.get('lesson-input'));
    const dialog=ui.ids.get('live-lesson'),endCalls=ui.calls.end;
    dialog.open=false;
    await dialog.dispatch('close');
    assert.equal(dialog.open,false);
    assert.equal(ui.calls.end,endCalls+1);
    assert.equal(ui.classroom.snapshot().autoVoice,false);
    assert.equal(ui.document.body.classList.contains('lesson-open'),false);
    assert.equal(ui.document.activeElement,origin);
    await dialog.dispatch('close');assert.equal(ui.calls.end,endCalls+1);
});

test('closing or Escape restores focus and stops the classroom after the new compose field was focused',async()=>{
    const ui=setup();const origin=ui.document.activeElement;ui.win.LiveLesson.openCurrent();
    await ui.click('prompt-hint');assert.notEqual(ui.document.activeElement,origin);
    await ui.ids.get('live-lesson').dispatch('cancel');
    assert.equal(ui.ids.get('live-lesson').open,false);assert.equal(ui.document.activeElement,origin);
    assert.equal(ui.classroom.snapshot().autoVoice,false);assert.ok(ui.calls.end>=2);
});

test('immersive classroom pins the complete question and keeps follow-up entry below the teaching scene',()=>{
    const ui=setup();ui.win.LiveLesson.openCurrent();
    const markup=ui.ids.get('live-lesson').markup;
    const footer=markup.slice(markup.indexOf('<footer'));
    assert.equal(ui.ids.get('lesson-question-panel').tagName,'details');
    assert.equal(ui.ids.get('lesson-question-panel').open,false);
    assert.equal(ui.ids.get('lesson-question').textContent,ui.state.context.question_text);
    assert.ok(markup.indexOf('id="lesson-question"')<markup.indexOf('id="lesson-question-panel"'));
    assert.ok(footer.includes('id="lesson-form"'));
    assert.ok(footer.includes('id="lesson-settings"'));
    assert.ok(footer.includes('id="lesson-history"'));
    assert.ok(footer.includes('id="lesson-avatar-actions"'));
    assert.ok(footer.includes('data-lesson="connect-avatar"'));
    assert.ok(footer.includes('data-lesson="disconnect-avatar"'));
    const presenter=markup.slice(markup.indexOf('<aside'),markup.indexOf('</aside>'));
    assert.ok(!presenter.includes('id="lesson-avatar-actions"'));
    assert.ok(!presenter.includes('id="lesson-persona-note"'));
    assert.ok(footer.includes('id="lesson-reply"'));
    assert.ok(!markup.slice(markup.indexOf('id="lesson-paper"'),markup.indexOf('id="lesson-rail"')).includes('id="lesson-reply"'));
    assert.ok(footer.includes('data-lesson="read-replies"'));
    assert.equal(ui.ids.get('lesson-dialogue').hidden,false);
    assert.match(ui.actions.get('close').getAttribute('aria-label'),/结束课堂，返回批改结果/);
    assert.equal(ui.ids.get('lesson-subtitle').getAttribute('tabindex'),'0');
    assert.match(markup,/class="lesson-paper" tabindex="0" aria-label="讲解白板，可滚动阅读"/);
});

test('expanded detail mode retains complete question evidence without exposing classroom compose controls',async()=>{
    const ui=setup(true,{evidence:{question_text:'int a = 25 / 3 % 3;',student_answer:'1',reference_answer:'2'},steps:[{type:'analysis',script:'先算整数除法，再求余。'}],source:'local_rule'});
    await ui.win.LiveLesson.detail('synthetic-question','synthetic-student');
    assert.equal(ui.ids.get('lesson-question-panel').open,true);
    assert.equal(ui.ids.get('lesson-dialogue').hidden,true);
    assert.equal(ui.ids.get('lesson-avatar-actions').hidden,true);
    assert.equal(ui.ids.get('lesson-input').disabled,true);
    assert.equal(ui.ids.get('lesson-reference').textContent,'2');
    await ui.actions.get('video').onclick();
    assert.equal(ui.ids.get('lesson-question-panel').open,false);
    assert.equal(ui.ids.get('lesson-dialogue').hidden,false);
    assert.equal(ui.ids.get('lesson-avatar-actions').hidden,false);
    assert.equal(ui.ids.get('lesson-input').disabled,false);
});

test('connecting keeps a neutral placeholder instead of showing old photos or claiming live video',()=>{
    const ui=setup();ui.state.avatar={connected:false,connecting:true};ui.win.LiveLesson.openCurrent();
    assert.equal(ui.ids.get('lesson-avatar-video').hidden,true);
    assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,false);
    assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true);
    assert.equal(ui.ids.get('lesson-teacher').classList.contains('has-video'),false);
    assert.equal(ui.actions.get('connect-avatar').disabled,true);
    assert.equal(ui.actions.get('disconnect-avatar').hidden,false);
    assert.equal(ui.actions.get('disconnect-avatar').textContent,'取消连接');
    assert.equal(ui.actions.get('play').disabled,true);
    assert.match(ui.ids.get('lesson-media-state').textContent,/正在连接本地数字人/);
    assert.equal(ui.calls.continue,0);
    assert.equal(ui.calls.avatarConnections,0);
});

test('an unverified connected media event keeps RTC pixels invisible and never starts speech automatically',()=>{
    const ui=setup();ui.win.LiveLesson.openCurrent();
    ui.state.avatar={connected:true,connecting:false};ui.emit({...ui.state,type:'avatar'});
    assert.equal(ui.ids.get('lesson-avatar-video').hidden,false);
    assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,false);
    assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true);
    assert.equal(ui.ids.get('lesson-avatar-video').classList.contains('composited-source'),true);
    assert.equal(ui.ids.get('lesson-teacher').classList.contains('has-video'),true);
    assert.equal(ui.ids.get('lesson-media-state').dataset.connected,'true');
    assert.match(ui.ids.get('lesson-media-state').textContent,/等待透明画面/);
    assert.match(ui.ids.get('lesson-presenter-placeholder').textContent,/不支持透明视频/);
    assert.equal(ui.ids.get('lesson-avatar-video').getAttribute('src'),null);
    assert.equal(ui.calls.continue,0);assert.equal(ui.calls.toggles,0);
});

test('local digital human connection and disconnection preserve the question and support explicit continued reading',async()=>{
    const ui=setup();ui.win.LiveLesson.openCurrent();
    await ui.click('connect-avatar');
    assert.equal(ui.calls.avatarConnections,1);assert.equal(ui.calls.continue,0);
    assert.equal(ui.ids.get('lesson-avatar-video').hidden,false);
    await ui.click('disconnect-avatar');
    assert.equal(ui.calls.avatarDisconnections,1);assert.equal(ui.calls.interrupt,1);
    assert.equal(ui.ids.get('lesson-avatar-video').hidden,true);
    assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,false);
    assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true);
    assert.equal(ui.ids.get('lesson-question').textContent,ui.state.context.question_text);
    assert.equal(ui.ids.get('lesson-steps').children.length,0);
    assert.match(ui.ids.get('lesson-status').textContent,/文字仍可阅读/);
});

test('legacy photo connections are explicitly unsupported and cannot show an animated or background fallback',()=>{
    const ui=setup();ui.state.avatar={connected:true};ui.win.LiveLesson.openCurrent();
    assert.match(ui.ids.get('lesson-persona-note').textContent,/旧照片形象已停用/);
    assert.match(ui.ids.get('lesson-persona-note').title,/不显示旧照片、原视频背景或双画面/);
    assert.equal(ui.ids.get('lesson-avatar-video').classList.contains('composited-source'),true);
    assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true);
    assert.match(ui.ids.get('live-lesson').markup,/问答文字仍使用已配置的模型/);
    assert.doesNotMatch(ui.ids.get('live-lesson').markup,/teacher-audio|<svg|loop(?:\s|>)/);
    assert.equal(ui.ids.get('lesson-avatar-video').getAttribute('aria-label'),'本人形象的AI合成数字人实时视频');
});

test('capability disclosures stay in speech privacy settings and follow actual media readiness',()=>{
    const ui=setup();ui.win.LiveLesson.openCurrent();
    const markup=ui.ids.get('live-lesson').markup;
    const settings=markup.slice(markup.indexOf('id="lesson-settings"'),markup.indexOf('</details>',markup.indexOf('id="lesson-settings"')));
    assert.ok(settings.includes('id="lesson-persona-note"'));
    assert.doesNotMatch(settings,/静态照片预览|单张照片仅生成口型动态/);
    assert.equal([...markup.matchAll(/id="lesson-persona-note"/g)].length,1);
    assert.equal(ui.ids.get('lesson-settings').open,false);
    assert.match(ui.ids.get('lesson-persona-note').textContent,/待连接本人视频形象.*非真人通话/);
    ui.state.avatar={connected:false,connecting:true};ui.emit({...ui.state,type:'avatar'});
    assert.match(ui.ids.get('lesson-persona-note').textContent,/音视频尚未就绪.*不显示旧照片/);
    assert.equal(ui.ids.get('lesson-avatar-video').hidden,true);
    ui.state.avatar={connected:true,connecting:false,profile:livePersonalProfile()};ui.emit({...ui.state,type:'avatar'});
    assert.match(ui.ids.get('lesson-persona-note').textContent,/原片动作复用.*本人音色复刻.*非真人通话/);
    assert.equal(ui.ids.get('lesson-avatar-video').hidden,false);
    assert.equal(ui.calls.continue,0);assert.equal(ui.calls.toggles,0);
});

test('loading a new question disables input and voice actions and restores them after the matching completion',async()=>{
    const ui=setup();let finish;
    ui.classroom.openQuestion=()=>new Promise(resolve=>{finish=resolve;});
    const pending=ui.win.LiveLesson.startQuestion('synthetic-question','synthetic-student');
    for(const action of ['play','pause','mic','auto-voice','prompt-why','connect-avatar'])assert.equal(ui.actions.get(action).disabled,true,action);
    assert.equal(ui.ids.get('lesson-input').disabled,true);
    assert.equal(ui.ids.get('lesson-send').disabled,true);
    finish(ui.state);await pending;
    for(const action of ['play','pause','mic','auto-voice','prompt-why'])assert.equal(ui.actions.get(action).disabled,false,action);
    assert.equal(ui.actions.get('connect-avatar').disabled,true);
    assert.equal(ui.ids.get('lesson-input').disabled,false);
    assert.equal(ui.ids.get('lesson-send').disabled,false);
    assert.equal(ui.calls.continue,0);assert.equal(ui.calls.avatarConnections,1);
});

test('default generation entry opens the new classroom and connects media once without voice or microphone',async()=>{
    const ui=setup();
    await ui.win.LiveLesson.openCurrent({autoConnect:true});
    assert.equal(ui.ids.get('live-lesson').open,true);
    assert.equal(ui.calls.avatarConnections,1);assert.equal(ui.calls.continue,0);assert.equal(ui.calls.toggles,0);
    assert.equal(ui.ids.get('lesson-steps').children.length,0);
    assert.match(ui.ids.get('lesson-status').textContent,/点击“开始讲解”/);
    assert.match(ui.ids.get('lesson-status').textContent,/麦克风需另行主动开启/);
});

test('one in-flight default connection disables playback and duplicate connect, and can be cancelled',async()=>{
    const ui=setup();let finish;
    ui.classroom.connectAvatar=()=>{ui.calls.avatarConnections++;return new Promise(resolve=>{finish=resolve;});};
    const pending=ui.win.LiveLesson.openCurrent({autoConnect:true});
    assert.equal(ui.actions.get('play').disabled,true);
    assert.equal(ui.actions.get('connect-avatar').disabled,true);
    assert.equal(ui.actions.get('disconnect-avatar').hidden,false);
    await ui.click('connect-avatar');assert.equal(ui.calls.avatarConnections,1);
    await ui.click('disconnect-avatar');const saved=ui.ids.get('lesson-status').textContent;
    finish(false);await pending;
    assert.equal(ui.ids.get('lesson-status').textContent,saved);
    assert.match(saved,/数字人已断开/);assert.equal(ui.calls.continue,0);
});

test('failed default media connection keeps a readable lesson and an explicit retry, never starts ordinary speech',async()=>{
    const ui=setup();ui.classroom.connectAvatar=async()=>{ui.calls.avatarConnections++;throw new Error('服务尚未就绪');};
    await ui.win.LiveLesson.openCurrent({autoConnect:true});
    assert.equal(ui.ids.get('live-lesson').open,true);
    assert.match(ui.ids.get('lesson-status').textContent,/服务尚未就绪/);
    assert.match(ui.ids.get('lesson-status').textContent,/阅读完整解析/);
    assert.equal(ui.actions.get('connect-avatar').disabled,false);
    assert.equal(ui.calls.continue,0);assert.equal(ui.calls.toggles,0);
    await ui.click('read-analysis');
    assert.equal(ui.ids.get('lesson-board-title').textContent,'解题步骤与评分依据');
    assert.equal(ui.ids.get('lesson-steps').children.length,2);
});

test('closing while the default connection is pending cannot reopen the lesson or replace its status',async()=>{
    const ui=setup();let finish;
    ui.classroom.connectAvatar=()=>new Promise(resolve=>{finish=resolve;});
    const pending=ui.win.LiveLesson.openCurrent({autoConnect:true});
    ui.win.LiveLesson.close();const saved=ui.ids.get('lesson-status').textContent;
    finish(false);await pending;
    assert.equal(ui.ids.get('live-lesson').open,false);
    assert.equal(ui.ids.get('lesson-status').textContent,saved);
    assert.equal(ui.calls.continue,0);
});

test('entry card remains outside the old panel and exposes legacy text and practice only on request',async()=>{
    const ui=setup(),panel=ui.ids.get('tutor-step-classroom'),entry=ui.ids.get('tutor-classroom-entry');
    panel.style.display='none';
    assert.equal(entry.children[0].textContent,'重新进入新版课堂');
    const text=entry.children.at(-1);assert.equal(text.textContent,'文字解析与配套练习');
    text.onclick();assert.equal(panel.style.display,'block');
    text.onclick();assert.equal(panel.style.display,'none');
    await entry.children[0].onclick();assert.equal(ui.ids.get('live-lesson').open,true);
    assert.equal(ui.calls.avatarConnections,0);assert.equal(ui.calls.continue,0);
    assert.equal(ui.ids.get('lesson-history').open,true);
});

test('return to grading terminates the classroom and stale loading completion cannot reopen it',async()=>{
    const ui=setup();const origin=ui.document.activeElement;let finish;
    ui.classroom.openQuestion=()=>new Promise(resolve=>{finish=resolve;});
    const pending=ui.win.LiveLesson.startQuestion('synthetic-question','synthetic-student');
    await ui.click('close');finish(ui.state);await pending;
    assert.equal(ui.ids.get('live-lesson').open,false);
    assert.equal(ui.document.activeElement,origin);
    assert.equal(ui.document.body.classList.contains('lesson-open'),false);
    assert.ok(ui.calls.end>=2);
});

test('pinned question preserves long literal multiline text and code waits for completed narration',()=>{
    const ui=setup();const raw='<img src=x onerror=alert(1)>\nint a = 25 / 3 % 3;\n'+ '边界说明'.repeat(50);
    ui.state.context.question_text=raw;ui.state.steps[0].code='旧详情代码，不应渲染成板书';
    const boardCode='int a = 25 / 3 % 3;\n// <script>不是 HTML</script>';
    ui.state.steps[0].board_items=[{kind:'code',text:boardCode,reveal_after:ui.state.steps[0].script.length}];
    ui.win.LiveLesson.openCurrent();
    assert.equal(ui.ids.get('lesson-question').textContent,raw);
    assert.equal(ui.ids.get('lesson-question').children.length,0);
    assert.equal(ui.ids.get('lesson-steps').children.length,0);
    ui.progress({event:'end',source_offset:ui.state.steps[0].script.length,completed_chars:ui.state.steps[0].script.length});
    const step=ui.ids.get('lesson-steps').children[0];
    assert.equal(step.children.at(-1).tagName,'pre');
    assert.equal(step.children.at(-1).textContent,boardCode);
    assert.ok(!boardText(ui).includes(ui.state.steps[0].code));
    assert.equal(step.children.at(-1).children.length,0);
});

test('speech settings and dialogue panels collapse between sessions instead of reusing old open overlays',()=>{
    const ui=setup();ui.win.LiveLesson.openCurrent();
    ui.ids.get('lesson-history').open=true;ui.ids.get('lesson-settings').open=true;
    ui.win.LiveLesson.close();ui.win.LiveLesson.openCurrent();
    assert.equal(ui.ids.get('lesson-history').open,false);
    assert.equal(ui.ids.get('lesson-settings').open,false);
    assert.match(ui.ids.get('lesson-voice-help').textContent,/不保存录音/);
    assert.equal(ui.ids.get('lesson-input').getAttribute('maxlength'),'4000');
});

test('cancelled connection completion cannot overwrite the disconnected status or claim a connected digital human',async()=>{
    const ui=setup();let finish;
    ui.classroom.connectAvatar=()=>new Promise(resolve=>{finish=resolve;});
    ui.win.LiveLesson.openCurrent();
    const pending=ui.click('connect-avatar');
    await ui.click('disconnect-avatar');
    const status=ui.ids.get('lesson-status').textContent;
    finish(false);await pending;
    assert.equal(ui.ids.get('lesson-status').textContent,status);
    assert.match(status,/数字人已断开/);
    assert.equal(ui.ids.get('lesson-avatar-video').hidden,true);
});

test('a resolved connection without playable media is not announced as connected',async()=>{
    const ui=setup();ui.classroom.connectAvatar=async()=>false;
    ui.win.LiveLesson.openCurrent();await ui.click('connect-avatar');
    assert.match(ui.ids.get('lesson-status').textContent,/尚未建立可播放的音视频连接/);
    assert.equal(ui.ids.get('lesson-avatar-video').hidden,true);
    assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,false);
    assert.equal(ui.calls.continue,0);
});

test('speech privacy and conversation popovers are mutually exclusive and remain keyboard-operable native details',async()=>{
    const ui=setup();ui.win.LiveLesson.openCurrent();
    const history=ui.ids.get('lesson-history'),settings=ui.ids.get('lesson-settings');
    assert.equal(history.tagName,'details');assert.equal(settings.tagName,'details');
    history.open=true;settings.open=true;await settings.dispatch('toggle');
    assert.equal(history.open,false);assert.equal(settings.open,true);
    history.open=true;await history.dispatch('toggle');
    assert.equal(history.open,true);assert.equal(settings.open,false);
});

function boardText(ui) {
    const text=node=>[node.textContent || '',...(node.children || []).map(text)].join('\n');
    return text(ui.ids.get('lesson-steps'));
}

function setBoard(ui,script,items,title='运算推导') {
    ui.state.steps[0]={type:'analysis',script,board_title:title,board_items:items};
}

test('unstarted, loading and silent phases never reveal lesson script, code or future steps',async()=>{
    const ui=setup();ui.state.steps[0].code='int unseen = 17;';
    let finish;ui.classroom.openQuestion=()=>new Promise(resolve=>{finish=resolve;});
    const pending=ui.win.LiveLesson.startQuestion('synthetic-question','synthetic-student');
    assert.equal(ui.ids.get('lesson-steps').children.length,0);
    ui.emit({...ui.state,type:'speaking',text:ui.state.steps[0].script});
    assert.ok(!ui.ids.get('lesson-subtitle').textContent.includes(ui.state.steps[0].script));
    finish(ui.state);await pending;
    for(const phase of ['idle','thinking','speaking','interrupted','error']) {
        ui.emit({...ui.state,type:'phase',phase});
        ui.emit({...ui.state,type:'messages',phase});
        assert.equal(ui.ids.get('lesson-steps').children.length,0,phase);
        assert.ok(!ui.ids.get('lesson-subtitle').textContent.includes(ui.state.steps[0].script),phase);
    }
    assert.equal(ui.calls.continue,0);
});

test('completed semantic ranges reveal full concise board lines and code waits for its own threshold',()=>{
    const ui=setup(), first='咱们先检查循环的边界条件。', future='接着比较结束位置和循环次数。';
    setBoard(ui,first+future,[
        {text:'循环条件：i < 10',kind:'text',reveal_after:first.length},
        {text:'退出位置：i = 10',kind:'text',reveal_after:first.length+future.length},
        {text:'for (int i=0; i<10; i++) {}',kind:'code',reveal_after:first.length+future.length}
    ],'循环跟踪');
    ui.state.steps[0].code='详情独有代码';ui.win.LiveLesson.openCurrent();
    const progress=ui.progress({started_chars:first.length,sentence_end:first.length});
    assert.equal(ui.ids.get('lesson-steps').children.length,0,'sentence start is not semantic completion');
    assert.ok(ui.ids.get('lesson-subtitle').textContent.includes(first));
    ui.progress({...progress,event:'boundary',source_offset:first.length,completed_chars:first.length});
    assert.ok(boardText(ui).includes('循环条件：i < 10'));assert.ok(!boardText(ui).includes('退出位置'));
    assert.ok(!boardText(ui).includes(first));assert.ok(!boardText(ui).includes(future));
    assert.ok(!boardText(ui).includes('for ('));assert.ok(!boardText(ui).includes('详情独有代码'));
    ui.emit({...ui.state,type:'messages'});assert.ok(boardText(ui).includes('循环条件：i < 10'));
    ui.progress({...progress,event:'boundary',sentence_index:1,sentence_start:first.length,
        sentence_end:first.length+future.length,source_offset:first.length,
        started_chars:first.length+future.length,completed_chars:first.length});
    assert.ok(!boardText(ui).includes('退出位置'));
    ui.progress({event:'end',source_offset:first.length+future.length,completed_chars:first.length+future.length});
    assert.ok(boardText(ui).includes('退出位置：i = 10'));assert.ok(boardText(ui).includes('for ('));
    assert.equal(ui.ids.get('lesson-steps').children[0].getAttribute('aria-current'),'step');
});
test('interrupt freezes completed board lines and rejects a late end from the cancelled narration',async()=>{
    const ui=setup(), first='先看条件。', future='最后得到答案。';
    setBoard(ui,first+future,[{text:'条件：i < 10',kind:'text',reveal_after:first.length},
        {text:'结论：循环 10 次',kind:'text',reveal_after:first.length+future.length}]);
    ui.win.LiveLesson.openCurrent();
    const old=ui.progress({event:'boundary',started_chars:first.length,sentence_end:first.length,completed_chars:first.length});
    assert.ok(boardText(ui).includes('条件：i < 10'));
    await ui.click('pause');const frozen=boardText(ui),subtitle=ui.ids.get('lesson-subtitle').textContent;
    ui.emit({...ui.state,type:'narration-progress',...old,event:'end',
        started_chars:first.length+future.length,completed_chars:first.length+future.length});
    ui.emit({...ui.state,type:'messages'});
    assert.equal(boardText(ui),frozen);assert.equal(ui.ids.get('lesson-subtitle').textContent,subtitle);
    assert.ok(!boardText(ui).includes('结论：循环 10 次'));
});
test('current narration, epoch, turn and session identities reject otherwise plausible stale board progress',()=>{
    const ui=setup(),first='先检查。',future='结论是十次。';
    setBoard(ui,first+future,[{text:'检查：i < 10',kind:'text',reveal_after:first.length},
        {text:'结果：10 次',kind:'text',reveal_after:first.length+future.length}]);
    ui.win.LiveLesson.openCurrent();
    const valid=ui.progress({started_chars:first.length,sentence_end:first.length,completed_chars:first.length});
    const frozen=boardText(ui);assert.ok(frozen.includes('检查：i < 10'));
    for(const invalid of [{narration_id:valid.narration_id-1},{epoch:valid.epoch-1},
        {turn_id:valid.turn_id-1},{session:'different-session'}]) {
        ui.emit({...ui.state,type:'narration-progress',...valid,...invalid,event:'end',
            started_chars:first.length+future.length,completed_chars:first.length+future.length});
        assert.equal(boardText(ui),frozen);
    }
    ui.emit({...ui.state,type:'narration-progress',...valid,raw_text:'另一题的答案。',started_chars:8,completed_chars:8});
    assert.equal(boardText(ui),frozen);
});
test('resume accumulates completed board items and navigation never unlocks unspoken steps',async()=>{
    const ui=setup(),first='先看循环条件。',future='再看循环变量。';
    setBoard(ui,first+future,[{text:'条件：i < 10',kind:'text',reveal_after:first.length},
        {text:'更新：i++',kind:'text',reveal_after:first.length+future.length}]);
    ui.win.LiveLesson.openCurrent();
    ui.progress({started_chars:first.length,sentence_end:first.length,completed_chars:first.length});
    await ui.click('pause');await ui.click('play');assert.equal(ui.calls.continue,1);
    ui.progress({source_start:first.length,source_offset:first.length,sentence_index:1,
        sentence_start:first.length,started_chars:first.length+future.length,completed_chars:first.length});
    assert.ok(boardText(ui).includes('条件：i < 10'));assert.ok(!boardText(ui).includes('更新：i++'));
    ui.progress({event:'end',source_offset:first.length+future.length,completed_chars:first.length+future.length});
    assert.ok(boardText(ui).includes('更新：i++'));
    await ui.click('next');assert.ok(boardText(ui).includes('更新：i++'));
    assert.ok(!boardText(ui).includes(ui.state.steps[1].board_items[0].text));
    ui.progress({event:'end',source_offset:ui.state.steps[1].script.length,completed_chars:ui.state.steps[1].script.length});
    assert.ok(boardText(ui).includes(ui.state.steps[1].board_items[0].text));
    assert.equal(ui.ids.get('lesson-steps').children[1].getAttribute('aria-current'),'step');
});
test('media reconnects preserve completed board items and never unlock pending lines from playback markers',()=>{
    const ui=setup(),first='先看运算符。',future='再给最终结果。';
    setBoard(ui,first+future,[{text:'分组：(25 / 3) % 3',kind:'text',reveal_after:first.length},
        {text:'赋值：a = 2',kind:'text',reveal_after:first.length+future.length}]);
    ui.win.LiveLesson.openCurrent();ui.progress({started_chars:first.length,sentence_end:first.length,completed_chars:first.length});
    ui.state.playback={step_index:0,sentence_index:1,spoken_chars:first.length+future.length};
    for(const avatar of [{connected:false,connecting:true},{connected:true,connecting:false},{connected:false,connecting:false}]) {
        ui.state.avatar=avatar;ui.emit({...ui.state,type:'avatar'});
        assert.ok(boardText(ui).includes('分组：(25 / 3) % 3'));assert.ok(!boardText(ui).includes('赋值：a = 2'));
    }
});
test('a new classroom session clears board progress even when the new question has the same script',async()=>{
    const ui=setup();ui.win.LiveLesson.openCurrent();
    const script=ui.state.steps[0].script;
    const old=ui.progress({event:'end',completed_chars:script.length});
    assert.ok(boardText(ui).includes(ui.state.steps[0].board_items[0].text));
    ui.win.LiveLesson.close();ui.state.session='synthetic-session-new';ui.state.epoch++;
    ui.state.context={source_question_id:'synthetic-question-new',question_text:'新题题干',reference_answer:'未播报新答案'};
    setBoard(ui,script,[{text:'新题板书：return 99;',kind:'code',reveal_after:script.length}]);
    await ui.win.LiveLesson.startQuestion('synthetic-question-new','synthetic-student');
    assert.equal(ui.ids.get('lesson-question').textContent,'新题题干');assert.equal(ui.ids.get('lesson-steps').children.length,0);
    ui.emit({...ui.state,type:'narration-progress',...old,event:'end',completed_chars:old.raw_text.length});
    assert.equal(ui.ids.get('lesson-steps').children.length,0);
});
test('reply narration reveals only the started sentence and a new turn does not reuse the prior answer',async()=>{
    const ui=setup(), first='先看你的条件。', future='正确答案在下一句。';ui.win.LiveLesson.openCurrent();
    ui.emit({...ui.state,type:'partial',text:first+future});
    ui.emit({...ui.state,type:'reply',reply:{text:first+future,source:'llm'}});
    assert.equal(ui.ids.get('lesson-reply').hidden,true);
    const old=ui.progress({kind:'reply',raw_text:first+future,started_chars:first.length,sentence_end:first.length});
    assert.ok(ui.ids.get('lesson-reply').textContent.includes(first));
    assert.ok(!ui.ids.get('lesson-reply').textContent.includes(future));
    await ui.click('pause');
    ui.ids.get('lesson-input').value='换个例子';
    await ui.ids.get('lesson-form').onsubmit({preventDefault(){}});
    ui.emit({...ui.state,type:'narration-progress',...old,event:'end',started_chars:first.length+future.length,completed_chars:first.length+future.length});
    assert.equal(ui.ids.get('lesson-reply').hidden,true);
    ui.progress({kind:'reply',raw_text:'新回答第一句。新回答第二句。',started_chars:'新回答第一句。'.length,sentence_end:'新回答第一句。'.length});
    assert.ok(ui.ids.get('lesson-reply').textContent.includes('新回答第一句。'));
    assert.ok(!ui.ids.get('lesson-reply').textContent.includes('新回答第二句。'));
    assert.ok(!ui.ids.get('lesson-reply').textContent.includes(first));
});

test('explicit read-analysis opens complete saved evidence without starting speech',async()=>{
    const ui=setup();ui.state.steps[0]={type:'analysis',script:'未播报也可在详情阅读的完整解析。',code:'return 10;'};
    await ui.win.LiveLesson.startQuestion('synthetic-question','synthetic-student');
    assert.equal(ui.ids.get('lesson-steps').children.length,0);
    await ui.click('read-analysis');
    assert.equal(ui.ids.get('live-lesson').dataset.mode,'detail');
    assert.ok(boardText(ui).includes(ui.state.steps[0].script));assert.ok(boardText(ui).includes(ui.state.steps[0].code));
    assert.equal(ui.calls.continue,0);
});

function historyText(ui) {
    return ui.ids.get('lesson-messages').children.map(node=>node.textContent).join('\n');
}

test('precise speech progress keeps short board items whole and uses completed source offsets, not board length',()=>{
    const ui=setup(),first='先看运算顺序并确认这是同级运算。',future='这个答案尚未说到。';
    setBoard(ui,first+future,[{text:'/ 与 % 同级',kind:'text',reveal_after:first.length},
        {text:'a = 2;',kind:'code',reveal_after:first.length+future.length}]);
    ui.win.LiveLesson.openCurrent();
    ui.progress({started_chars:first.length,sentence_end:first.length,revealed_chars:0});
    assert.equal(ui.ids.get('lesson-steps').children.length,0);
    ui.progress({event:'boundary',source_offset:1,completed_chars:1,started_chars:first.length,
        sentence_end:first.length,revealed_chars:2});
    assert.equal(ui.ids.get('lesson-steps').children.length,0,'no partial board item appears');
    assert.equal(ui.ids.get('lesson-subtitle').textContent,first.slice(0,2));
    ui.progress({event:'boundary',completed_chars:first.length-1,revealed_chars:first.length,started_chars:first.length});
    assert.equal(ui.ids.get('lesson-steps').children.length,0,'revealed speech is not completed speech');
    ui.progress({event:'boundary',completed_chars:first.length,revealed_chars:first.length,started_chars:first.length});
    assert.ok(boardText(ui).includes('/ 与 % 同级'));assert.ok(!boardText(ui).includes('a = 2;'));
    assert.ok(!boardText(ui).includes(first));assert.ok(!boardText(ui).includes(future));
});
test('precise reply progress cannot expose a full sentence through reply, subtitle or conversation history',()=>{
    const ui=setup(), raw='第一句还在播报中。第二句还没有开始。';
    ui.win.LiveLesson.openCurrent();ui.state.messages=[{role:'assistant',text:raw}];
    ui.progress({kind:'reply',raw_text:raw,started_chars:10,sentence_end:10,revealed_chars:2});
    for(const visible of [ui.ids.get('lesson-reply').textContent,ui.ids.get('lesson-subtitle').textContent,historyText(ui)]) {
        assert.ok(visible.includes(raw.slice(0,2)));assert.ok(!visible.includes(raw.slice(2,10)));
        assert.ok(!visible.includes(raw.slice(10)));
    }
});

test('open conversation history keeps user questions complete and hides generated teacher messages until spoken',()=>{
    const ui=setup(), user='我的提问：\n为什么 i < 10？', first='先检查循环边界。', future='接着给出完整答案。';
    ui.state.messages=[{role:'user',text:user},{role:'assistant',text:first+future}];
    ui.win.LiveLesson.openCurrent();ui.ids.get('lesson-history').open=true;
    assert.ok(historyText(ui).includes(user));
    assert.ok(historyText(ui).includes('回答已准备，播报后逐句显示'));
    assert.ok(!historyText(ui).includes(first));assert.ok(!historyText(ui).includes(future));
    ui.emit({...ui.state,type:'partial',text:first+future});
    ui.emit({...ui.state,type:'reply',reply:{text:first+future,source:'llm'}});
    ui.emit({...ui.state,type:'messages'});
    assert.ok(!historyText(ui).includes(first));assert.ok(!historyText(ui).includes(future));
    ui.progress({kind:'reply',raw_text:first+future,started_chars:first.length,sentence_end:first.length});
    assert.ok(historyText(ui).includes(user));assert.ok(historyText(ui).includes(first));
    assert.ok(!historyText(ui).includes(future));
    ui.emit({...ui.state,type:'messages'});
    assert.ok(historyText(ui).includes(first));assert.ok(!historyText(ui).includes(future));
});

test('history matches heard text prefixes rather than unlocking an unspoken message from a generated raw prefix',()=>{
    const ui=setup(), first='已经说过的首句。', future='尚未说过的末句。';
    ui.win.LiveLesson.openCurrent();
    ui.state.messages=[{role:'assistant',text:first+future},{role:'assistant',text:first.slice(0,4)}];
    ui.progress({kind:'reply',raw_text:first+future,started_chars:first.length,sentence_end:first.length});
    const rows=ui.ids.get('lesson-messages').children;
    assert.ok(rows[0].textContent.includes(first));assert.ok(!rows[0].textContent.includes(future));
    assert.ok(rows[1].textContent.includes('回答已准备，播报后逐句显示'));
    assert.ok(!rows[1].textContent.includes(first.slice(0,4)));
    ui.state.messages[0].text=first+future+'新生成而未播报的第三句。';ui.emit({...ui.state,type:'messages'});
    assert.ok(historyText(ui).includes(first));
    assert.ok(!historyText(ui).includes(future));assert.ok(!historyText(ui).includes('新生成而未播报的第三句。'));
});

test('history heard ranges clear between questions even when the next answer shares the old prefix',async()=>{
    const ui=setup(), first='两题共同的开头。', future='这一题尚未说过的答案。';
    ui.win.LiveLesson.openCurrent();ui.state.messages=[{role:'assistant',text:first+future}];
    const old=ui.progress({kind:'reply',raw_text:first+future,started_chars:first.length,sentence_end:first.length});
    assert.ok(historyText(ui).includes(first));
    ui.win.LiveLesson.close();ui.state.session='synthetic-session-history-new';ui.state.epoch++;
    ui.state.context={source_question_id:'synthetic-question-history-new',question_text:'新题'};
    ui.state.messages=[{role:'user',text:'新的完整问题'},{role:'assistant',text:first+future}];
    await ui.win.LiveLesson.startQuestion('synthetic-question-history-new','synthetic-student');
    ui.ids.get('lesson-history').open=true;
    assert.ok(historyText(ui).includes('新的完整问题'));
    assert.ok(historyText(ui).includes('回答已准备，播报后逐句显示'));
    assert.ok(!historyText(ui).includes(first));assert.ok(!historyText(ui).includes(future));
    ui.emit({...ui.state,type:'narration-progress',...old,event:'end',started_chars:old.raw_text.length,completed_chars:old.raw_text.length});
    ui.emit({...ui.state,type:'messages'});
    assert.ok(!historyText(ui).includes(first));assert.ok(!historyText(ui).includes(future));
});

test('board items without an explicit offset wait for the trimmed script to finish',()=>{
    const ui=setup(),spoken='本步解释已经完成。';
    setBoard(ui,spoken+'\n  ',[{text:'return 7;',kind:'code'}]);
    ui.state.steps[0].code='详情旧代码';ui.win.LiveLesson.openCurrent();
    ui.progress({started_chars:spoken.length,sentence_end:spoken.length,source_end:spoken.length});
    assert.equal(ui.ids.get('lesson-steps').children.length,0);
    ui.progress({event:'end',source_end:spoken.length,source_offset:spoken.length,
        sentence_end:spoken.length,started_chars:spoken.length,completed_chars:spoken.length});
    assert.ok(boardText(ui).includes('return 7;'));assert.ok(!boardText(ui).includes('详情旧代码'));
});
function compositorFixture() {
    const components=[];
    return {components,create(options) {
        let finish,fail,info={ready:false,transparent:false,mode:'empty',fallback:false};
        const part={options,loads:0,starts:0,stops:[],destroys:0,profiles:[],sequence:[],
            load() {this.loads++;return new Promise((resolve,reject)=>{finish=resolve;fail=reject;});},
            publish(next) {info={...info,...next};options.onState(info);},
            setProfile(profile) {this.profiles.push(profile?{...profile}:null);this.sequence.push(['profile',profile?.profile_id || null]);
                this.publish({profile:profile?{...profile}:null,packed_video:Boolean(profile),raw_video_safe:false,
                    transparent:false,mode:'empty'});return true;},
            start() {this.starts++;this.sequence.push(['start']);this.publish({ready:true,transparent:true,mode:'video',fallback:false});},
            stop(next) {this.stops.push(next);this.publish({transparent:false,mode:'empty'});},
            destroy() {this.destroys++;this.publish({ready:false,transparent:false,mode:'destroyed'});},
            finish() {this.publish({ready:true,transparent:false,mode:'empty',fallback:false});finish(info);},
            fail() {this.publish({ready:false,transparent:false,mode:'fallback',fallback:true});fail(new Error('synthetic transparent video failure'));}
        };
        components.push(part);return part;
    }};
}

async function flushCompositor() {await Promise.resolve();await Promise.resolve();}

test('compositor readiness chooses real RTC frames and closing destroys its lifecycle',async()=>{
    const provider=compositorFixture(), ui=setup(true,null,provider);ui.win.LiveLesson.openCurrent();
    assert.equal(provider.components.length,1);const part=provider.components[0];assert.equal(part.loads,1);
    assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true);
    assert.equal(part.options.videoOnly,true);
    assert.equal(Object.hasOwn(part.options,'portrait'),false);
    assert.equal(Object.hasOwn(part.options,'mask'),false);
    ui.state.avatar={connected:true,connecting:false,profile:livePersonalProfile()};ui.emit({...ui.state,type:'avatar'});
    assert.equal(part.starts,0);assert.equal(ui.ids.get('lesson-avatar-video').hidden,false);
    part.finish();await flushCompositor();
    assert.equal(part.starts,1);assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,false);
    assert.equal(ui.ids.get('lesson-avatar-video').hidden,false);
    assert.equal(ui.ids.get('lesson-avatar-video').classList.contains('composited-source'),true);
    assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,true);
    assert.equal(ui.calls.continue,0);
    ui.win.LiveLesson.close();assert.equal(part.destroys,1);assert.equal(ui.ids.get('live-lesson').open,false);
});

function livePersonalProfile(extra={}) {
    return {profile_id:'teacher_video_v1',voice:'personal-gpt-sovits',layout:'rgb-alpha-side-by-side-v1',
        width:540,height:720,frame_count:280,source_fps:25,...extra};
}

test('verified packed descriptor is wired before start and raw packed pixels remain hidden while loading',async()=>{
    const provider=compositorFixture(),ui=setup(true,null,provider);ui.win.LiveLesson.openCurrent();
    const part=provider.components[0];ui.state.avatar={connected:true,connecting:false,profile:livePersonalProfile()};
    ui.emit({...ui.state,type:'avatar'});
    assert.equal(part.starts,0);assert.equal(ui.ids.get('lesson-avatar-video').hidden,false,'decoder must keep running');
    assert.equal(ui.ids.get('lesson-avatar-video').classList.contains('composited-source'),true,'never show the packed stream directly');
    assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,false);assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true);
    part.finish();await flushCompositor();
    assert.deepEqual(part.sequence,[['profile','teacher_video_v1'],['start']]);
    assert.equal(JSON.stringify(part.profiles[0]),JSON.stringify(livePersonalProfile()));
    assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,false);assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,true);
    assert.equal(ui.ids.get('lesson-avatar-video').classList.contains('composited-source'),true);
    ui.emit({...ui.state,type:'avatar'});assert.equal(part.starts,1,'an unchanged profile must not reset media on renders');
});

test('packed matte failure and absent compositor keep raw pixels invisible with a neutral status placeholder',async()=>{
    for(const hasCompositor of [true,false]) {
        const provider=hasCompositor?compositorFixture():null,ui=setup(true,null,provider);
        ui.win.LiveLesson.openCurrent();ui.state.avatar={connected:true,connecting:false,profile:livePersonalProfile()};
        ui.emit({...ui.state,type:'avatar'});
        if(provider){provider.components[0].fail();await flushCompositor();}
        assert.equal(ui.ids.get('lesson-avatar-video').hidden,false);
        assert.equal(ui.ids.get('lesson-avatar-video').classList.contains('composited-source'),true);
        assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,false);assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true);
        if(provider)assert.match(ui.ids.get('lesson-media-state').textContent,/透明画面不可用.*停止显示画面/);
        assert.equal(ui.ids.get('lesson-send').disabled,false);
    }
});

test('dynamic compositor failure cannot expose packed pixels even if a later UI update temporarily omits profile',async()=>{
    const provider=compositorFixture(),ui=setup(true,null,provider);ui.win.LiveLesson.openCurrent();
    const part=provider.components[0];part.finish();await flushCompositor();
    ui.state.avatar={connected:true,connecting:false,profile:livePersonalProfile()};ui.emit({...ui.state,type:'avatar'});
    // Only its authenticated profile establishes packed mode; the component
    // remembers that mode when its draw fails and protects transient callbacks.
    part.publish({ready:false,transparent:false,mode:'fallback',fallback:true,packed_video:true,raw_video_safe:false});
    ui.state.avatar={connected:true,connecting:false};ui.emit({...ui.state,type:'avatar'});
    assert.equal(ui.ids.get('lesson-avatar-video').classList.contains('composited-source'),true);
    assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,false);assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true);
    assert.match(ui.ids.get('lesson-media-state').textContent,/透明画面不可用.*停止显示画面/);
});

test('connected packed profile stays latched across omitted or null profile updates while the compositor is ready',async()=>{
    const provider=compositorFixture(),ui=setup(true,null,provider);ui.win.LiveLesson.openCurrent();
    const part=provider.components[0];part.finish();await flushCompositor();
    ui.state.avatar={connected:true,connecting:false,profile:livePersonalProfile()};ui.emit({...ui.state,type:'avatar'});
    const profiles=part.profiles.length,starts=part.starts;
    for(const avatar of [{connected:true,connecting:false},{connected:true,connecting:false,profile:null}]) {
        ui.state.avatar=avatar;ui.emit({...ui.state,type:'avatar'});
        assert.equal(part.profiles.length,profiles,'absence is not a request to restore fixed-matte decoding');
        assert.equal(part.starts,starts,'missing metadata cannot restart a verified media stream');
        assert.equal(ui.ids.get('lesson-avatar-video').classList.contains('composited-source'),true);
        assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,false,'missing metadata must retain the accepted transparent frame');
        assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,true);
        assert.match(ui.ids.get('lesson-persona-note').textContent,/本人音色复刻/);
    }
    part.publish({ready:true,transparent:false,mode:'fallback',fallback:true,packed_video:true,raw_video_safe:false});
    ui.emit({...ui.state,type:'avatar'});
    assert.equal(part.profiles.length,profiles);assert.equal(part.starts,starts);
    assert.equal(ui.ids.get('lesson-avatar-video').classList.contains('composited-source'),true);
    assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,false);assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true);
    assert.match(ui.ids.get('lesson-media-state').textContent,/透明画面不可用.*停止显示画面/);
});

test('profile omission while the matte is loading still configures packed decoding once after load',async()=>{
    const provider=compositorFixture(),ui=setup(true,null,provider);ui.win.LiveLesson.openCurrent();
    const part=provider.components[0];ui.state.avatar={connected:true,connecting:false,profile:livePersonalProfile()};
    ui.emit({...ui.state,type:'avatar'});ui.state.avatar={connected:true,connecting:false};
    ui.emit({...ui.state,type:'avatar'});
    assert.equal(ui.ids.get('lesson-avatar-video').classList.contains('composited-source'),true);
    part.finish();await flushCompositor();
    assert.deepEqual(part.sequence,[['profile','teacher_video_v1'],['start']]);
    assert.equal(part.profiles[0].voice,'personal-gpt-sovits');
    assert.equal(ui.ids.get('lesson-avatar-video').classList.contains('composited-source'),true);
});

test('a genuine disconnect clears the packed latch and a later legacy photo connection never exposes original background',async()=>{
    const provider=compositorFixture(),ui=setup(true,null,provider);ui.win.LiveLesson.openCurrent();
    const part=provider.components[0];part.finish();await flushCompositor();
    ui.state.avatar={connected:true,connecting:false,profile:livePersonalProfile()};ui.emit({...ui.state,type:'avatar'});
    ui.state.avatar={connected:false,connecting:false};ui.emit({...ui.state,type:'avatar'});
    assert.equal(part.profiles.at(-1),null);assert.equal(ui.ids.get('lesson-avatar-video').hidden,true);
    ui.state.avatar={connected:true,connecting:false};ui.emit({...ui.state,type:'avatar'});
    assert.equal(part.profiles.at(-1),null);assert.match(ui.ids.get('lesson-persona-note').textContent,/旧照片形象已停用/);
    part.publish({ready:true,transparent:false,mode:'fallback',fallback:true,packed_video:false,raw_video_safe:true});
    assert.equal(ui.ids.get('lesson-avatar-video').hidden,false);
    assert.equal(ui.ids.get('lesson-avatar-video').classList.contains('composited-source'),true,
        'legacy RGB is no longer a presentable fallback even if the component calls it safe');
    assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true);
    assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,false);
    assert.match(ui.ids.get('lesson-presenter-placeholder').textContent,/不支持透明视频/);
    assert.doesNotMatch(ui.ids.get('lesson-media-state').textContent,/显示原背景|恢复照片/);
});

test('personal voice semantic completion reveals concise board items across preparation and media errors',async()=>{
    const provider=compositorFixture(),ui=setup(true,null,provider),first='同学😀先算整数除法。',future='尚未讲到的取余步骤。';
    setBoard(ui,first+future,[{text:'整数除法：25 / 3 = 8',kind:'text',reveal_after:first.length},
        {text:'int a = 25 / 3 % 3;',kind:'code',reveal_after:first.length+future.length}]);
    ui.win.LiveLesson.openCurrent();const part=provider.components[0];part.finish();await flushCompositor();
    ui.state.avatar={connected:true,connecting:false,profile:livePersonalProfile()};ui.emit({...ui.state,type:'avatar'});
    ui.progress({event:'start',revealed_chars:0,completed_chars:0});
    ui.emit({type:'partial',text:first+future});ui.emit({...ui.state,type:'messages'});
    assert.equal(ui.ids.get('lesson-steps').children.length,0);assert.ok(!ui.ids.get('lesson-subtitle').textContent.includes(future));
    ui.progress({event:'boundary',source_offset:first.length,completed_chars:first.length,
        revealed_chars:first.length,sentence_end:first.length});
    assert.ok(boardText(ui).includes('整数除法：25 / 3 = 8'));assert.ok(!boardText(ui).includes('int a ='));
    assert.ok(!boardText(ui).includes(first));assert.equal(ui.ids.get('lesson-subtitle').textContent,first);
    ui.state.phase='thinking';ui.emit({...ui.state,type:'phase'});ui.emit({type:'partial',text:first+future});
    part.publish({ready:true,transparent:false,mode:'fallback',fallback:true,packed_video:true,raw_video_safe:false});
    ui.emit({...ui.state,type:'messages'});
    assert.ok(boardText(ui).includes('整数除法：25 / 3 = 8'));assert.ok(!boardText(ui).includes('int a ='));
    const stale={...ui.state.narration_progress,event:'end',revealed_chars:first.length+future.length,
        completed_chars:first.length+future.length};await ui.click('pause');
    ui.emit({...ui.state,type:'narration-progress',...stale});ui.emit({...ui.state,type:'messages'});
    assert.ok(boardText(ui).includes('整数除法：25 / 3 = 8'));assert.ok(!boardText(ui).includes('int a ='));
});
test('disconnect clears the canvas and packed profile without restoring any fixed photo, then reconnect applies the new voice',async()=>{
    const provider=compositorFixture(),ui=setup(true,null,provider);ui.win.LiveLesson.openCurrent();
    const part=provider.components[0];part.finish();await flushCompositor();
    ui.state.avatar={connected:true,connecting:false,profile:livePersonalProfile()};ui.emit({...ui.state,type:'avatar'});
    const starts=part.starts;await ui.click('disconnect-avatar');
    assert.equal(part.profiles.at(-1),null);assert.equal(part.stops.at(-1).portrait,false);
    assert.equal(ui.ids.get('lesson-avatar-video').hidden,true);assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true);
    assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,false);
    ui.state.avatar={connected:true,connecting:false,profile:livePersonalProfile({voice:'windows'})};ui.emit({...ui.state,type:'avatar'});
    assert.equal(part.starts,starts+1);assert.equal(part.profiles.at(-1).voice,'windows');
    assert.match(ui.ids.get('lesson-persona-note').textContent,/系统合成音色/);
});

test('personal voice and reused source motion are disclosed without claiming a real call or generated gestures',()=>{
    const ui=setup();ui.win.LiveLesson.openCurrent();
    ui.state.avatar={connected:true,connecting:false,profile:livePersonalProfile()};ui.emit({...ui.state,type:'avatar'});
    const note=ui.ids.get('lesson-persona-note'),privacy=ui.ids.get('live-lesson').querySelector('.lesson-privacy-note');
    assert.match(note.textContent,/本人音色复刻/);assert.match(note.textContent,/原片动作复用/);
    assert.match(note.textContent,/非真人通话/);assert.match(note.title,/不随解题语义生成新手势/);
    assert.match(privacy.textContent,/本人音色为AI合成/);assert.match(privacy.textContent,/问答文字仍使用已配置的模型/);
    assert.doesNotMatch(privacy.textContent,/声音不是本人克隆音色/);
    ui.state.avatar.profile=livePersonalProfile({profile_id:'teacher_photo_v1',layout:'rgb-video-v1',frame_count:1});
    ui.emit({...ui.state,type:'avatar'});
    assert.match(note.textContent,/旧照片形象已停用/);assert.match(note.title,/不显示旧照片、原视频背景或双画面/);
    assert.match(privacy.textContent,/课堂只显示透明视频.*不回退旧照片/);
    assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true);
    assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,false);
    ui.state.avatar={connected:false,connecting:false};ui.emit({...ui.state,type:'avatar'});
    assert.match(privacy.textContent,/声音和麦克风需主动开启/);
});

test('late compositor load and state callbacks from a closed lesson cannot repaint its reopened replacement',async()=>{
    const provider=compositorFixture(), ui=setup(true,null,provider);ui.win.LiveLesson.openCurrent();
    const old=provider.components[0];ui.win.LiveLesson.close();assert.equal(old.destroys,1);
    ui.win.LiveLesson.openCurrent();assert.equal(provider.components.length,2);const current=provider.components[1];
    const stateText=ui.ids.get('lesson-media-state').textContent;
    old.finish();old.publish({ready:true,transparent:true,mode:'portrait',fallback:true});await flushCompositor();
    assert.equal(ui.ids.get('lesson-media-state').textContent,stateText);
    assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true);
    assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,false);
    assert.equal(current.starts,0);assert.equal(current.stops.length,0);
    current.finish();await flushCompositor();
    assert.equal(current.stops.length,1);assert.equal(current.stops[0].portrait,false);
    assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true);assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,false);
    old.publish({ready:false,transparent:false,mode:'fallback',fallback:true});
    assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true);assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,false);
});

test('compositor failures keep text interaction usable and stale rejected loads cannot revive old photos',async()=>{
    const provider=compositorFixture(), ui=setup(true,null,provider);ui.win.LiveLesson.openCurrent();
    const old=provider.components[0];ui.win.LiveLesson.close();ui.win.LiveLesson.openCurrent();
    old.fail();await flushCompositor();
    assert.ok(!ui.ids.get('lesson-media-state').textContent.includes('透明画面不可用'));
    const current=provider.components[1];current.fail();await flushCompositor();
    assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true);assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,false);
    assert.match(ui.ids.get('lesson-media-state').textContent,/透明画面不可用/);
    assert.equal(ui.actions.get('play').disabled,false);assert.equal(ui.ids.get('lesson-send').disabled,false);
    await ui.click('play');assert.equal(ui.calls.continue,1);
});

test('a short media gap and narration updates keep the last transparent video frame instead of switching backdrops',async()=>{
    const provider=compositorFixture(),ui=setup(true,null,provider);ui.win.LiveLesson.openCurrent();
    const part=provider.components[0];part.finish();await flushCompositor();
    ui.state.avatar={connected:true,connecting:false,profile:livePersonalProfile()};ui.emit({...ui.state,type:'avatar'});
    const starts=part.starts,profiles=part.profiles.length;
    const phases=['thinking','speaking','idle','interrupted'];
    for(const phase of phases) {
        // A temporary decoder gap changes neither its last successful frame nor
        // the established profile. Ordinary UI events must not reattach media.
        ui.state.phase=phase;ui.state.avatar={connected:true,connecting:false};
        ui.emit({...ui.state,type:'phase'});ui.emit({...ui.state,type:'messages'});ui.emit({...ui.state,type:'avatar'});
        part.publish({ready:true,transparent:true,mode:'video',fallback:false});
        assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,false,phase);
        assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,true,phase);
        assert.equal(ui.ids.get('lesson-avatar-video').classList.contains('composited-source'),true,phase);
        assert.equal(part.starts,starts,'rendering a narration phase must not restart the video');
        assert.equal(part.profiles.length,profiles,'a gap must not replace the verified profile');
    }
    assert.equal(ui.ids.has('lesson-portrait'),false);
    assert.equal(ui.ids.get('lesson-avatar-video').getAttribute('poster'),null);
});

test('portrait or empty compositor modes cannot become visible even if labelled transparent and ready',async()=>{
    const provider=compositorFixture(),ui=setup(true,null,provider);ui.win.LiveLesson.openCurrent();
    const part=provider.components[0];part.finish();await flushCompositor();
    ui.state.avatar={connected:true,connecting:false,profile:livePersonalProfile()};ui.emit({...ui.state,type:'avatar'});
    assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,false);
    for(const mode of ['portrait','empty','destroyed','fallback']) {
        part.publish({ready:true,transparent:true,mode,fallback:false});
        assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true,mode);
        assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,false,mode);
        assert.equal(ui.ids.get('lesson-avatar-video').classList.contains('composited-source'),true,mode);
    }
    part.publish({ready:true,transparent:true,mode:'video',fallback:false});
    assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,false);
    assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,true);
});

test('closing and reopening with a different question cannot expose the previous canvas or late frame',async()=>{
    const provider=compositorFixture(),ui=setup(true,null,provider);ui.win.LiveLesson.openCurrent();
    const old=provider.components[0];old.finish();await flushCompositor();
    ui.state.avatar={connected:true,connecting:false,profile:livePersonalProfile()};ui.emit({...ui.state,type:'avatar'});
    assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,false);
    ui.win.LiveLesson.close();ui.state.avatar={connected:false,connecting:false};
    ui.state.session='different-synthetic-session';ui.state.epoch++;ui.state.context.question_text='新的一道题';
    ui.win.LiveLesson.openCurrent();
    assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true);
    assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,false);
    old.publish({ready:true,transparent:true,mode:'video',fallback:false});
    assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true);
    assert.equal(ui.ids.get('lesson-question').textContent,'新的一道题');
    assert.equal(ui.calls.continue,0);assert.equal(ui.calls.toggles,0);
});

test('layout-only and malformed packed descriptors cannot unlock a transparent canvas or raw-video fallback',async()=>{
    const provider=compositorFixture(),ui=setup(true,null,provider);ui.win.LiveLesson.openCurrent();
    const part=provider.components[0];part.finish();await flushCompositor();
    const invalid=[
        {layout:'rgb-alpha-side-by-side-v1'},
        livePersonalProfile({profile_id:'teacher_photo_v1'}),
        livePersonalProfile({layout:'rgb-video-v1'}),
        livePersonalProfile({width:541}),
        livePersonalProfile({height:720.5}),
        livePersonalProfile({width:2000}),
        livePersonalProfile({width:1600,height:1600}),
        livePersonalProfile({frame_count:0}),
        livePersonalProfile({source_fps:Infinity})
    ];
    for(const profile of invalid) {
        ui.state.avatar={connected:true,connecting:false,profile};ui.emit({...ui.state,type:'avatar'});
        assert.equal(part.profiles.at(-1),null,'unverified geometry is never passed to packed decoding');
        assert.equal(part.starts,0);
        assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true);
        assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,false);
        assert.equal(ui.ids.get('lesson-avatar-video').classList.contains('composited-source'),true);
        assert.match(ui.ids.get('lesson-presenter-placeholder').textContent,/不支持透明视频/);
        // A bad component callback cannot override the UI profile validation.
        part.publish({ready:true,transparent:true,mode:'video',fallback:false});
        assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true);
    }
    assert.equal(ui.calls.continue,0);assert.equal(ui.calls.toggles,0);
});

test('a compositor that rejects an otherwise valid profile is not started and cannot show pending media',async()=>{
    const provider=compositorFixture(),ui=setup(true,null,provider);ui.win.LiveLesson.openCurrent();
    const part=provider.components[0];part.finish();await flushCompositor();
    part.setProfile=profile=>{part.profiles.push(profile);return false;};
    ui.state.avatar={connected:true,connecting:false,profile:livePersonalProfile()};ui.emit({...ui.state,type:'avatar'});
    assert.equal(part.starts,0);
    assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true);
    assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,false);
    assert.equal(ui.ids.get('lesson-avatar-video').classList.contains('composited-source'),true);
    assert.equal(ui.calls.continue,0);assert.equal(ui.calls.toggles,0);
});

test('rejecting a replacement profile hides the prior canvas even when old video-ready callbacks continue',async()=>{
    const provider=compositorFixture(),ui=setup(true,null,provider);ui.win.LiveLesson.openCurrent();
    const part=provider.components[0];part.finish();await flushCompositor();
    ui.state.avatar={connected:true,connecting:false,profile:livePersonalProfile()};ui.emit({...ui.state,type:'avatar'});
    assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,false);
    const starts=part.starts;
    // Simulate refusal without a clearing callback: the old component state is
    // still video/transparent/ready, but belongs to a different descriptor.
    part.setProfile=profile=>{part.profiles.push(profile);return false;};
    ui.state.avatar={connected:true,connecting:false,profile:livePersonalProfile({width:542})};ui.emit({...ui.state,type:'avatar'});
    assert.equal(part.starts,starts);
    assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true);
    assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,false);
    for(const avatar of [{connected:true,connecting:false},{connected:true,connecting:false,profile:null}]) {
        ui.state.avatar=avatar;ui.emit({...ui.state,type:'avatar'});
        part.publish({ready:true,transparent:true,mode:'video',fallback:false});
        assert.equal(ui.ids.get('lesson-avatar-canvas').hidden,true,'old callbacks must not revive a rejected profile');
        assert.equal(ui.ids.get('lesson-presenter-placeholder').hidden,false);
        assert.equal(ui.ids.get('lesson-avatar-video').classList.contains('composited-source'),true);
        assert.equal(part.starts,starts);
    }
    assert.equal(ui.calls.continue,0);assert.equal(ui.calls.toggles,0);
});

test('stage captions start empty and quiet while the complete question stays pinned above analysis',()=>{
    const ui=setup();ui.win.LiveLesson.openCurrent();
    const captions=ui.ids.get('lesson-captions'),markup=ui.ids.get('live-lesson').markup;
    assert.equal(captions.hidden,true);assert.equal(captions.textContent,'');
    assert.equal(captions.getAttribute('aria-live'),'off');
    assert.match(markup,/<\/aside><p id="lesson-captions"[^>]+><\/p><\/main>/);
    assert.equal(ui.ids.get('lesson-board-title').textContent,'思路分析');
    assert.equal(ui.ids.get('lesson-question').textContent,ui.state.context.question_text);
    assert.ok(!captions.textContent.includes(ui.state.context.question_text));
});

test('ordinary narration start never captions a sentence envelope and only actual heard word ranges appear',()=>{
    const ui=setup(),first='先看运算顺序。',future='还没讲到最终答案。';
    ui.state.steps[0].script=first+future;ui.win.LiveLesson.openCurrent();
    ui.progress({started_chars:first.length,sentence_end:first.length,revealed_chars:0});
    assert.equal(ui.ids.get('lesson-captions').hidden,true);
    ui.progress({event:'boundary',source_offset:1,completed_chars:1,started_chars:first.length,
        sentence_end:first.length,revealed_chars:2});
    assert.equal(ui.ids.get('lesson-captions').textContent,first.slice(0,2));
    assert.equal(ui.ids.get('lesson-captions').hidden,false);
    assert.ok(!ui.ids.get('lesson-captions').textContent.includes(first.slice(2)));
    assert.ok(!ui.ids.get('lesson-captions').textContent.includes(future));
});

test('true phrase start replaces the current cue without revealing future board text or the following phrase',()=>{
    const ui=setup(),first='咱们把整数除法想象成分水果，',second='二十五个水果平均分给三个人。';
    setBoard(ui,first+second,[{text:'整数除法：取整数商',kind:'text',reveal_after:first.length},
        {text:'25 / 3 = 8',kind:'text',reveal_after:first.length+second.length}]);ui.win.LiveLesson.openCurrent();
    ui.progress({event:'boundary',boundary_name:'phrase-start',source_offset:0,completed_chars:0,
        revealed_chars:0,caption_start:0,caption_end:first.length});
    assert.equal(ui.ids.get('lesson-captions').textContent,first);
    assert.equal(ui.ids.get('lesson-steps').children.length,0);
    assert.ok(!ui.ids.get('lesson-captions').textContent.includes(second));
    ui.progress({event:'boundary',boundary_name:'phrase-start',source_offset:first.length,
        completed_chars:first.length,revealed_chars:first.length,caption_start:first.length,caption_end:first.length+second.length});
    assert.equal(ui.ids.get('lesson-captions').textContent,second);
    assert.ok(!ui.ids.get('lesson-captions').textContent.includes(first));
    assert.ok(boardText(ui).includes('整数除法：取整数商'));assert.ok(!boardText(ui).includes('25 / 3 = 8'));
    assert.ok(!boardText(ui).includes(first));assert.ok(!boardText(ui).includes(second));
    assert.equal(ui.ids.get('lesson-question').textContent,ui.state.context.question_text);
});

test('confirmed phrase and sentence end leave thinking pauses caption-free without losing accumulated board text',()=>{
    const ui=setup(),first='你觉得余数可能等于除数吗？',second='想一想分完还剩多少。';
    setBoard(ui,first+second,[{text:'余数范围：0 ≤ r < 除数',kind:'text',reveal_after:first.length},
        {text:'8 % 3 = 2',kind:'text',reveal_after:first.length+second.length}]);ui.win.LiveLesson.openCurrent();
    const old=ui.progress({event:'boundary',boundary_name:'phrase-start',source_offset:0,
        completed_chars:0,revealed_chars:0,caption_start:0,caption_end:first.length});
    for(const boundary_name of ['phrase-end','sentence-end']){
        ui.progress({event:'boundary',boundary_name,source_offset:first.length,
            completed_chars:first.length,revealed_chars:first.length});
        assert.equal(ui.ids.get('lesson-captions').hidden,true);
        assert.equal(ui.ids.get('lesson-captions').textContent,'');
        assert.ok(boardText(ui).includes('余数范围：0 ≤ r < 除数'));assert.ok(!boardText(ui).includes('8 % 3 = 2'));
        ui.emit({...ui.state,type:'narration-progress',...old});
        assert.equal(ui.ids.get('lesson-captions').hidden,true,'a late old phrase-start cannot return');
    }
    ui.progress({event:'boundary',boundary_name:'phrase-start',source_offset:first.length,
        completed_chars:first.length,revealed_chars:first.length,caption_start:first.length,caption_end:first.length+second.length});
    assert.equal(ui.ids.get('lesson-captions').textContent,second);
});

test('oversized captions are bounded to two short Unicode-safe lines without timed rotation',()=>{
    const ui=setup(),raw='😀'.repeat(60)+'先算 25 / 3 % 3。';
    ui.state.steps[0].script=raw;ui.win.LiveLesson.openCurrent();
    ui.progress({event:'boundary',source_offset:raw.length,completed_chars:raw.length,revealed_chars:raw.length});
    const caption=ui.ids.get('lesson-captions').textContent,lines=caption.split('\n');
    assert.equal(lines.length,2);assert.ok(lines.every(line=>Array.from(line).length<=24));
    assert.equal(caption.replace(/\n/g,''),Array.from(raw).slice(-48).join(''));
    assert.ok(!/(?:^|[^\uD800-\uDBFF])[\uDC00-\uDFFF]/.test(caption));
    ui.emit({...ui.state,type:'messages'});
    assert.equal(ui.ids.get('lesson-captions').textContent,caption);
});

test('caption cues keep original C operators, emoji and literal markup instead of speech-normalized wording or HTML',()=>{
    const ui=setup(),raw='😀 a = (25 / 3) % 3; == < > \\ <b>原文</b>';
    ui.state.steps[0].script=raw;ui.win.LiveLesson.openCurrent();
    ui.progress({event:'boundary',boundary_name:'phrase-start',source_offset:0,completed_chars:0,
        revealed_chars:0,caption_start:0,caption_end:raw.length});
    const captions=ui.ids.get('lesson-captions');
    assert.equal(captions.textContent.replace(/\n/g,''),raw);
    assert.equal(captions.children.length,0);assert.ok(captions.textContent.includes('/'));
    assert.ok(captions.textContent.includes('%'));assert.ok(captions.textContent.includes('=='));
});

test('invalid caption spans and stale epoch, turn, narration or session never replace a valid cue',()=>{
    const ui=setup(),raw='😀先检查边界，再继续推导。';
    ui.state.steps[0].script=raw;ui.win.LiveLesson.openCurrent();
    const valid=ui.progress({event:'boundary',boundary_name:'phrase-start',source_offset:0,
        completed_chars:0,revealed_chars:0,caption_start:0,caption_end:8});
    const expected=ui.ids.get('lesson-captions').textContent;
    const invalid=[
        {caption_start:-1},{caption_end:raw.length+1},{caption_start:1},{caption_end:1},
        {caption_start:1.5},{caption_end:'8'},{caption_start:undefined},{caption_end:undefined},
        {caption_start:8,caption_end:raw.length,source_offset:0},
        {epoch:valid.epoch-1},{narration_id:valid.narration_id-1},{turn_id:valid.turn_id-1},
        {session:'another-synthetic-session'}
    ];
    for(const extra of invalid){
        ui.emit({...ui.state,type:'narration-progress',...valid,...extra});
        assert.equal(ui.ids.get('lesson-captions').textContent,expected,JSON.stringify(extra));
    }
});

test('late earlier cues and UTF16 word boundaries cannot retract the current phrase or split an emoji',()=>{
    const ui=setup(),first='先看😀整数除法，',second='再检查取余运算。';
    ui.state.steps[0].script=first+second;ui.win.LiveLesson.openCurrent();
    const old=ui.progress({event:'boundary',source_offset:0,completed_chars:0,revealed_chars:0,
        caption_start:0,caption_end:first.length});
    ui.progress({event:'boundary',source_offset:first.length,completed_chars:first.length,revealed_chars:first.length,
        caption_start:first.length,caption_end:first.length+second.length});
    ui.emit({...ui.state,type:'narration-progress',...old});
    assert.equal(ui.ids.get('lesson-captions').textContent,second);
    ui.progress({event:'boundary',source_offset:first.indexOf('😀'),completed_chars:first.indexOf('😀'),
        revealed_chars:first.indexOf('😀')+1});
    assert.equal(ui.ids.get('lesson-captions').textContent,second);
});

test('actual utterance end clears captions, rejects late completed-part cues and allows the next real part',()=>{
    const ui=setup(),first='先算除法。',second='再算取余。';
    ui.state.steps[0].script=first+second;ui.win.LiveLesson.openCurrent();
    const old=ui.progress({event:'boundary',source_end:first.length,source_offset:0,completed_chars:0,
        revealed_chars:0,caption_start:0,caption_end:first.length});
    ui.progress({event:'end',source_end:first.length,source_offset:first.length,
        completed_chars:first.length,revealed_chars:first.length});
    assert.equal(ui.ids.get('lesson-captions').hidden,true);assert.equal(ui.ids.get('lesson-captions').textContent,'');
    ui.emit({...ui.state,type:'narration-progress',...old});assert.equal(ui.ids.get('lesson-captions').hidden,true);
    ui.progress({event:'boundary',source_start:first.length,source_offset:first.length,
        completed_chars:first.length,revealed_chars:first.length,caption_start:first.length,caption_end:first.length+second.length});
    assert.equal(ui.ids.get('lesson-captions').textContent,second);
});

test('interrupt, navigation, failure, close and question replacement clear captions while heard board content stays available',async()=>{
    const ui=setup();ui.state.steps[0].board_items[0].reveal_after=2;ui.win.LiveLesson.openCurrent();
    const speak=()=>ui.progress({event:'boundary',source_offset:2,completed_chars:2,revealed_chars:2});
    const old=speak();const heard=boardText(ui);assert.ok(heard.includes('结束条件：i < 10'));await ui.click('pause');
    assert.equal(ui.ids.get('lesson-captions').hidden,true);assert.equal(boardText(ui),heard);
    ui.emit({...ui.state,type:'narration-progress',...old});assert.equal(ui.ids.get('lesson-captions').hidden,true);
    speak();await ui.click('next');assert.equal(ui.ids.get('lesson-captions').hidden,true);
    speak();ui.emit({...ui.state,type:'phase',phase:'error'});assert.equal(ui.ids.get('lesson-captions').hidden,true);
    speak();ui.emit({type:'failed'});assert.equal(ui.ids.get('lesson-captions').hidden,true);
    speak();ui.win.LiveLesson.close();assert.equal(ui.ids.get('lesson-captions').hidden,true);
    ui.state.session='new-synthetic-caption-session';ui.state.epoch++;
    ui.state.context.question_text='新题一直显示';ui.state.steps=[{type:'analysis',script:'尚未播报的新题。'}];ui.state.index=0;
    await ui.win.LiveLesson.startQuestion('new-synthetic-question');
    ui.emit({...ui.state,type:'narration-progress',...old});
    assert.equal(ui.ids.get('lesson-captions').textContent,'');
    assert.equal(ui.ids.get('lesson-question').textContent,'新题一直显示');
});

test('semantic motion without recordings discloses stable posture instead of promising generated gestures',()=>{
    const ui=setup();ui.win.LiveLesson.openCurrent();
    ui.state.avatar={connected:true,connecting:false,profile:livePersonalProfile(),
        features:{semantic_motion:true},motion:{available:[],fallback:'stable-pose'}};
    ui.emit({...ui.state,type:'avatar'});
    const note=ui.ids.get('lesson-persona-note').textContent;
    const privacy=ui.ids.get('live-lesson').querySelector('.lesson-privacy-note').textContent;
    assert.match(note,/稳定姿态.*待补录语义动作/);
    assert.doesNotMatch(note,/原片动作复用/);
    assert.match(privacy,/缺少对应动作.*稳定/);
    assert.match(privacy,/不从零生成/);
});

test('semantic motion disclosure counts only loaded recordings and explains their one-shot playback',()=>{
    const ui=setup();ui.win.LiveLesson.openCurrent();
    ui.state.avatar={connected:true,connecting:false,profile:livePersonalProfile(),
        features:{semantic_motion:true},motion:{available:['explain','question'],fallback:'stable-pose'}};
    ui.emit({...ui.state,type:'avatar'});
    const note=ui.ids.get('lesson-persona-note').textContent;
    const privacy=ui.ids.get('live-lesson').querySelector('.lesson-privacy-note').textContent;
    assert.match(note,/已载入2类本人动作/);
    assert.match(privacy,/讲解内容只选择.*一次/);
    assert.doesNotMatch(note,/原片动作复用|待补录/);
});

test('board items longer than the spoken range appear whole at the exact semantic boundary',()=>{
    const ui=setup(),raw='好。请继续看下一步。',boardLine='变量跟踪：i = 0 → 1 → 2 → 3 → 4 → 5';
    setBoard(ui,raw,[{text:boardLine,kind:'text',reveal_after:2}],'<b>循环跟踪</b>');
    ui.win.LiveLesson.openCurrent();
    ui.progress({event:'boundary',revealed_chars:2,completed_chars:1});
    assert.equal(ui.ids.get('lesson-steps').children.length,0);
    ui.progress({event:'boundary',revealed_chars:2,completed_chars:2});
    const card=ui.ids.get('lesson-steps').children[0];
    assert.equal(card.children[1].textContent,boardLine);
    assert.equal(card.children[1].children.length,0);
    assert.equal(card.children[0].textContent,'1. <b>循环跟踪</b>');
    assert.equal(card.children[0].children.length,0);
    ui.progress({event:'boundary',revealed_chars:1,completed_chars:1});
    assert.equal(ui.ids.get('lesson-steps').children[0].children[1].textContent,boardLine,'late earlier progress never retracts a board item');
});

test('missing, empty and malformed legacy board fields never fall back to spoken script or old code',async()=>{
    const ui=setup(),script='咱们先看这道题，然后想一想答案。',code='return 123;';
    const variants=[undefined,[],null,'错误的数据',[
        {text:'不应提前出现',kind:'text',reveal_after:0},
        {text:'越界',kind:'text',reveal_after:script.length+1},
        {text:'错类型',kind:'text',reveal_after:'2'},
        {text:'错种类',kind:'html',reveal_after:2},
        {text:23,kind:'text',reveal_after:2},null
    ]];
    for(const board_items of variants){
        ui.state.steps=[{type:'analysis',script,code,board_items,board_title:script.repeat(3)}];
        ui.win.LiveLesson.openCurrent();ui.progress({event:'end',completed_chars:script.length});
        assert.equal(ui.ids.get('lesson-steps').children.length,0);
        assert.ok(!boardText(ui).includes(script));assert.ok(!boardText(ui).includes(code));
        assert.match(ui.ids.get('lesson-reveal-hint').textContent,/尚无板书.*阅读完整解析/);
        ui.win.LiveLesson.close();
    }
    ui.win.LiveLesson.openCurrent();await ui.click('read-analysis');
    assert.ok(boardText(ui).includes(script));assert.ok(boardText(ui).includes(code));
});

test('UTF16 reveal offsets cannot split a surrogate pair or unlock a board item at an invalid completion',()=>{
    const ui=setup(),script='😀先检查。';
    setBoard(ui,script,[{text:'无效锚点',kind:'text',reveal_after:1},
        {text:'检查：i < 10',kind:'text',reveal_after:2}]);
    ui.win.LiveLesson.openCurrent();
    ui.progress({event:'boundary',revealed_chars:2,completed_chars:1});
    assert.equal(ui.ids.get('lesson-steps').children.length,0);
    ui.progress({event:'boundary',revealed_chars:2,completed_chars:2});
    assert.ok(boardText(ui).includes('检查：i < 10'));assert.ok(!boardText(ui).includes('无效锚点'));
});

test('visible board steps have consecutive numbers even when narration contains board-free introductions',async()=>{
    const ui=setup();ui.state.steps.unshift({type:'intro',script:'这道题需要确认运算顺序。',board_items:[]});
    ui.win.LiveLesson.openCurrent();ui.progress({event:'end',completed_chars:ui.state.steps[0].script.length});
    assert.equal(ui.ids.get('lesson-steps').children.length,0);
    await ui.click('next');ui.progress({event:'end',completed_chars:ui.state.steps[1].script.length});
    assert.equal(ui.ids.get('lesson-steps').children[0].children[0].textContent,'1. 循环边界');
    assert.equal(ui.ids.get('lesson-step-count').textContent,'2 / 3','spoken-step progress stays independent');
    await ui.click('next');ui.progress({event:'end',completed_chars:ui.state.steps[2].script.length});
    assert.equal(ui.ids.get('lesson-steps').children[1].children[0].textContent,'2. 条件比较');
    await ui.click('previous');
    assert.equal(ui.ids.get('lesson-steps').children.length,2,'previous navigation preserves all already taught board steps');
    assert.equal(ui.ids.get('lesson-steps').children[0].getAttribute('aria-current'),'step');
    assert.equal(ui.ids.get('lesson-steps').children[1].getAttribute('aria-current'),null);
});

test('reading an unspoken final reply uses the answer history without unlocking the board or starting audio',async()=>{
    const ui=setup(),raw='先看循环边界。这个完整回答尚未播报。';
    ui.state.messages=[{role:'user',text:'为什么这里用小于？'},{role:'assistant',text:raw}];
    ui.win.LiveLesson.openCurrent();
    assert.ok(!historyText(ui).includes(raw));assert.equal(ui.actions.get('read-replies').disabled,false);
    await ui.click('read-replies');
    assert.equal(ui.ids.get('lesson-history').open,true);assert.ok(historyText(ui).includes(raw));
    assert.equal(ui.ids.get('lesson-steps').children.length,0);
    assert.equal(ui.calls.continue,0);assert.equal(ui.calls.toggles,0);
    assert.equal(ui.ids.get('lesson-question').textContent,ui.state.context.question_text);
    ui.win.LiveLesson.close();ui.win.LiveLesson.openCurrent();
    assert.ok(!historyText(ui).includes(raw),'explicit full-answer reading resets with the classroom');
});

test('reply narration preserves lesson board content and keeps oral text inside the answer history',()=>{
    const ui=setup();ui.win.LiveLesson.openCurrent();
    ui.progress({event:'end',completed_chars:ui.state.steps[0].script.length});
    const frozen=boardText(ui),raw='你可以把整数除法想象成分水果。';
    ui.progress({kind:'reply',raw_text:raw,completed_chars:raw.length,revealed_chars:raw.length,event:'end'});
    assert.equal(boardText(ui),frozen);assert.ok(!boardText(ui).includes(raw));
    assert.ok(ui.ids.get('lesson-reply').textContent.includes(raw));
    assert.ok(ui.ids.get('live-lesson').markup.slice(ui.ids.get('live-lesson').markup.indexOf('<footer')).includes('id="lesson-reply"'));
});
