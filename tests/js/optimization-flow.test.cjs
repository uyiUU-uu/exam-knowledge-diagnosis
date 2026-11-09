'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const frontend = path.join(__dirname, '../../frontend');

// Minimal DOM contract; these tests execute the production classic scripts and mock HTTP,
// without a browser, real account, backend writes, external model or audio service.
function setup({role = 'student', student = 'S001', remembered = null, sessions: initialSessions} = {}) {
    const ids = new Map(), elements = [], events = new Map(), calls = [], alerts = [], clicks = [], timers = [], errors = [];
    const store = new Map(role ? [['c_edu_role', role], ['c_edu_user_id', student], ['c_edu_token', 'test-token']] : []);
    if (remembered) store.set('c_edu_exam_session:' + student, remembered);
    class Element {
        constructor(tag = 'div', attributes = {}) {
            this.tagName = tag.toUpperCase(); this.attributes = {...attributes}; this.style = {}; this.dataset = {}; this.children = [];
            this.id = attributes.id || ''; this.value = attributes.value || ''; this.disabled = false; this._html = ''; this.textContent = '';
            this.classes = new Set((attributes.class || '').split(/\s+/).filter(Boolean));
            this.classList = {contains: k => this.classes.has(k), add: (...keys) => keys.forEach(k => this.classes.add(k)), remove: (...keys) => keys.forEach(k => this.classes.delete(k)), toggle: (k, force) => { const on = force ?? !this.classes.has(k); on ? this.classes.add(k) : this.classes.delete(k); return on; }};
            for (const [key, value] of Object.entries(attributes)) if (key.startsWith('data-')) this.dataset[key.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = value;
            if (this.id) ids.set(this.id, this); elements.push(this);
        }
        set innerHTML(value) {
            this._html = String(value); this.children = [];
            for (const match of this._html.matchAll(/<([a-z][\w-]*)([^>]*)>/gi)) {
                const attrs = parseAttrs(match[2]);
                if (match[1].toLowerCase() === 'option' || attrs.id || (match[1].toLowerCase() === 'button' && attrs.onclick)) {
                    const child = new Element(match[1], attrs); this.children.push(child);
                    if ('selected' in attrs) this.value = child.value;
                }
            }
            if (this.tagName === 'SELECT' && !this.children.some(c => c.value === this.value)) this.value = this.children[0]?.value || '';
        }
        get innerHTML() { return this._html; }
        get options() { return this.children.filter(c => c.tagName === 'OPTION'); }
        insertAdjacentHTML(_, text) { this.innerHTML += text; }
        setAttribute(key, value) { this.attributes[key] = String(value); }
        getAttribute(key) { return this.attributes[key] ?? null; }
        removeAttribute(key) { delete this.attributes[key]; if (key.startsWith('data-')) delete this.dataset[key.slice(5)]; }
        appendChild(child) { this.children.push(child); return child; }
        getClientRects() { return this.style.display === 'none' ? [] : [{}]; }
        addEventListener(name, fn) { this['on' + name] = fn; }
        focus() { document.activeElement = this; }
        click() { clicks.push(this); if (this.onclick) return this.onclick({target:this}); if (this.attributes.onclick) return vm.runInContext('(function(event){' + this.attributes.onclick + '})', context).call(this, {target:this}); }
        remove() { this.removed = true; }
        reset() {}
        scrollIntoView() {}
        querySelectorAll(selector) { return document.querySelectorAll(selector); }
    }
    function parseAttrs(raw) {
        const attrs = {}; for (const match of raw.matchAll(/([\w:-]+)(?:="([^"]*)"|='([^']*)')?/g)) attrs[match[1]] = match[2] ?? match[3] ?? '';
        return attrs;
    }
    const markup = fs.readFileSync(path.join(frontend, 'index.html'), 'utf8');
    for (const match of markup.matchAll(/<([a-z][\w-]*)([^>]*)>/gi)) {
        const attrs = parseAttrs(match[2]); if (attrs.id) new Element(match[1], attrs);
    }
    function matches(el, selector) {
        if (selector.startsWith('#')) return el.id === selector.slice(1);
        if (selector === '.nav-tab') return el.classes.has('nav-tab');
        if (selector === '.section') return el.classes.has('section');
        if (selector === '.nav-tab[aria-selected="true"]') return el.classes.has('nav-tab') && el.attributes['aria-selected'] === 'true';
        if (selector === '[data-role]') return 'data-role' in el.attributes;
        if (selector === '[data-role="admin"]') return el.dataset.role === 'admin';
        if (selector === '[data-exam-result]') return 'data-exam-result' in el.attributes;
        if (selector === 'select[data-filled]') return el.tagName === 'SELECT' && 'filled' in el.dataset;
        if (selector === '[onclick="triggerReassess(this)"]') return el.attributes.onclick === 'triggerReassess(this)';
        return false;
    }
    const document = {activeElement:null, body:new Element('body'), getElementById:id => ids.get(id) || null,
        createElement:tag => new Element(tag), querySelectorAll:selector => [...new Set(selector.split(',').flatMap(s => elements.filter(el => matches(el, s.trim()))))],
        querySelector:selector => document.querySelectorAll(selector)[0] || null,
        addEventListener:(name,fn) => { events.set(name,[...(events.get(name) || []), fn]); }};
    const localStorage = {getItem:k => store.get(k) ?? null, setItem:(k,v) => store.set(k,String(v)), removeItem:k => store.delete(k)};
    let sessions = initialSessions ?? [{id:'exam-new',name:'新考试',student_id:student,updated_at:'2026-10-08T15:00:00'}, {id:'exam-old',name:'旧考试',student_id:student,created_at:'2026-10-01T09:00:00'}];
    let responder = async (url, init) => {
        if (url.pathname === '/api/auth/login') return response({access_token:'login-token',role:'student',approval_status:'approved'});
        if (url.pathname === '/api/my/exam-sessions') return response({sessions,latest_session_id:sessions[0]?.id || null});
        const match = url.pathname.match(/^\/api\/exam-sessions\/([^/]+)\/students\/([^/]+)\/diagnosis$/);
        if (match) return response({session:{id:match[1],name:match[1] === 'exam-new' ? '新考试' : '旧考试',updated_at:'2026-10-08T15:00:00'},status:'diagnosed',mastery:{1:0.3},learning_path:[{kp_id:1,kp_name:'循环',role:'前置薄弱候选'}],root_causes:[{kp_id:1,kp_name:'循环',reason:'需核查'}], stages:[{kp_id:1,kp_name:'循环',stages:[{type:'practice',name:'练习',questions:[]},{type:'target',name:'达标检测',current_mastery:0.3,mastery_threshold:0.7}]}],progress_compare:[{kp_id:1,kp_name:'循环',baseline:0.3,current:0.6,delta:0.3,practice_count:3,practice_correct:2}],practice_total:3,evidence_metadata:{evidence_count:6,updated_at:'2026-10-08T15:00:00'}});
        if (url.pathname.endsWith('/reassess')) return response({message:'已保存独立快照并保留原考试基线',snapshot:{id:'snapshot-1'}});
        if (url.pathname === '/api/kg') return response({nodes:[{id:1,name:'循环'}]});
        if (url.pathname === '/api/practice/submit') return response({correct:true,correct_answer:'A',analysis:'解释',mastery_update:{old_score:0.3,new_score:0.4,delta:0.1}});
        if (url.pathname === '/api/integration/template' || url.pathname === '/api/grade/download') return response({},200,{'Content-Disposition':"attachment; filename*=UTF-8''%E6%88%90%E7%BB%A9.csv"});
        throw new Error('Unexpected mock HTTP: ' + url.pathname);
    };
    function response(data,status=200,headers={}) { return {ok:status>=200 && status<300,status,headers:new Headers(headers),json:async()=>data,blob:async()=>new Blob(['test-export'])}; }
    class MockURL extends URL {}
    MockURL.createObjectURL=() => 'blob:test-export'; MockURL.revokeObjectURL=url=>calls.push({revoke:url});
    const context = {document,localStorage,sessionStorage:{getItem:k=>store.get('session:'+k) || null,setItem:(k,v)=>store.set('session:'+k,String(v))},location:{search:'',protocol:'http:',origin:'http://localhost:8001',href:'http://localhost:8001/frontend/index.html'},Headers,URL:MockURL,URLSearchParams,Blob,alert:msg=>alerts.push(msg),console:{error:(...args)=>errors.push(args)},setTimeout:fn=>{timers.push(fn);return timers.length;},clearTimeout(){},setInterval(){},clearInterval(){}};
    context.window = context; context.fetch = async (input,init={}) => { const url = new URL(typeof input === 'string' ? input : input.url, context.location.href); calls.push({url:url.toString(),init}); return responder(url,init); };
    vm.createContext(context);
    const scripts = [...markup.matchAll(/<script src="(js\/(?:app-[^"?]+|student-exam-context\.js))[^\"]*"><\/script>/g)].map(m=>m[1]);
    assert.equal(scripts.length,13,'The real HTML must load all extracted classic scripts');
    for (const filename of scripts) vm.runInContext(fs.readFileSync(path.join(frontend,filename),'utf8'),context,{filename});
    return {context,document,ids,calls,alerts,store,clicks,errors,timers,response,setSessions:value=>{sessions=value;},setResponder:fn=>{responder=fn;},eval:source=>vm.runInContext(source,context),flush:async()=>{for(let i=0;i<8;i++) await new Promise(resolve=>setImmediate(resolve));},start:async()=>{for(const fn of events.get('DOMContentLoaded') || []) await fn(); for(let i=0;i<8;i++)await new Promise(resolve=>setImmediate(resolve));}};
}

test('approved login obtains the student exam and renders diagnosis without a teacher browser', async () => {
    const ui=setup({role:null});
    ui.ids.get('auth-user-id').value='S001'; ui.ids.get('auth-password').value='password123'; ui.ids.get('auth-role').value='student';
    await ui.context.authSubmit({preventDefault(){}}); await ui.flush();
    assert.equal(ui.eval('activeFlowSessionId'),'exam-new');
    assert.equal(ui.ids.get('tab-my-diagnosis').getAttribute('aria-selected'),'true');
    assert.match(ui.ids.get('my-diagnosis-header').innerHTML,/新考试/);
    assert.match(ui.ids.get('student-exam-context').innerHTML,/student-exam-select/);
    const ownRequests=ui.calls.filter(c=>c.url.includes('/api/my/exam-sessions'));
    assert.equal(ownRequests.length,1); assert.equal(ownRequests[0].init.headers.get('Authorization'),'Bearer login-token');
    assert.equal(ui.calls.some(c=>/\/api\/exam-sessions\?/.test(c.url)),false);
});

test('expired startup token cannot reopen a student panel after logout', async () => {
    const ui = setup();
    ui.setResponder(async url => {
        if (url.pathname === '/api/my/exam-sessions') return ui.response({detail:'expired'},401);
        if (url.pathname === '/api/kg') return ui.response({nodes:[]});
        throw new Error('Unexpected mock HTTP: ' + url.pathname);
    });
    await ui.start(); await ui.flush();
    assert.equal(ui.store.has('c_edu_token'), false);
    assert.equal(ui.ids.get('section-overview').classList.contains('active'), true);
    assert.equal(ui.ids.get('section-my-diagnosis').classList.contains('active'), false);
    assert.equal(ui.ids.get('tab-my-diagnosis').getAttribute('aria-selected'), 'false');
    assert.match(ui.ids.get('onboarding-card').innerHTML, /请先登录/);
});

test('startup restores the remembered exam, and diagnosis/tasks/progress use its authenticated records', async () => {
    const ui=setup({remembered:'exam-old'}); await ui.start();
    assert.equal(ui.eval('activeFlowSessionId'),'exam-old');
    assert.match(ui.ids.get('my-diagnosis-header').innerHTML,/旧考试/);
    await ui.context.loadLearningTasks(); await ui.context.loadLearningProgress();
    assert.match(ui.ids.get('learning-tasks-stages').innerHTML,/达标检测/);
    assert.match(ui.ids.get('learning-progress-compare').innerHTML,/基线：30%/);
    assert.equal(ui.ids.get('tab-learning-tasks').style.display,''); assert.equal(ui.ids.get('tab-learning-progress').style.display,'');
    const diagnosis=ui.calls.filter(c=>c.url.endsWith('/diagnosis'));
    assert.ok(diagnosis.length>=3); assert.ok(diagnosis.every(c=>c.url.includes('/exam-old/students/S001/')));
    assert.ok(diagnosis.every(c=>c.init.headers.get('Authorization')==='Bearer test-token'));
    assert.match(ui.ids.get('my-diagnosis-header').innerHTML,/证据量：6/);
});

test('exam selection persists for that account and clears unfinished questions before rendering the new exam', async () => {
    const ui=setup(); await ui.start(); ui.eval("practiceQuestions=[{id:'old-question'}]; selectedOpt='A';");
    await ui.context.StudentExamFlow.select('exam-old'); await ui.flush();
    assert.equal(ui.store.get('c_edu_exam_session:S001'),'exam-old');
    assert.equal(ui.eval('practiceQuestions.length'),0); assert.equal(ui.eval('selectedOpt'),null);
    assert.match(ui.ids.get('my-diagnosis-header').innerHTML,/旧考试/);
    await ui.context.StudentExamFlow.select('someone-elses-exam');
    assert.equal(ui.eval('activeFlowSessionId'),'exam-old');
});

test('removed or empty exams never leave stale student results visible and refresh can recover', async () => {
    const ui=setup({remembered:'removed',sessions:[]}); await ui.start();
    assert.equal(ui.eval('activeFlowSessionId'),null); assert.match(ui.ids.get('my-diagnosis-header').innerHTML,/暂无你的已批改考试/);
    ui.setSessions([{id:'exam-new',name:'新考试'}]); await ui.context.StudentExamFlow.refresh(); await ui.flush();
    assert.match(ui.ids.get('my-diagnosis-header').innerHTML,/新考试/);
    ui.setSessions([]); await ui.context.StudentExamFlow.refresh(); await ui.flush();
    assert.equal(ui.ids.get('my-diagnosis-weak').innerHTML,'');
    assert.equal(ui.store.has('c_edu_exam_session:S001'),false);
});

test('student practice uses the account and active session, then links to session progress', async () => {
    const ui=setup(); await ui.start(); await ui.context.initPractice();
    assert.equal(ui.ids.get('practice-student').value,'S001'); assert.equal(ui.ids.get('practice-student').disabled,true);
    assert.equal(ui.calls.some(c=>c.url.endsWith('/api/students')),false);
    ui.eval("practiceQuestions=[{id:'Q1',item_key:'practice:Q1',difficulty:'入门',stem:'请选择',options:{A:'正确',B:'错误'}}]; practiceIndex=0; renderQuestion(); selectedOpt='A'; questionStartTime=Date.now();");
    await ui.context.submitAnswer();
    const body=JSON.parse(ui.calls.find(c=>c.url.endsWith('/api/practice/submit')).init.body);
    assert.equal(body.student_id,'S001'); assert.equal(body.session_id,'exam-new');
    assert.match(ui.ids.get('q-result').innerHTML,/已更新本次考试练习证据/);
    assert.match(ui.ids.get('q-result').innerHTML,/gotoTab\('learning-progress'\)/);
    assert.equal(ui.calls.some(c=>/\/exam-new\/diagnosis$/.test(c.url)),false);
});

test('reassessment uses the logged student and explicit button, preserving the baseline message', async () => {
    const ui=setup(); await ui.start(); await ui.context.loadLearningProgress();
    const button=ui.document.createElement('button'); await ui.context.triggerReassess(button);
    const call=ui.calls.find(c=>c.url.endsWith('/reassess'));
    assert.ok(call.url.includes('/students/S001/')); assert.equal(JSON.parse(call.init.body).student_id,'S001');
    assert.equal(button.disabled,false); assert.match(ui.ids.get('reassess-result').innerHTML,/保留原考试基线/);
    assert.equal(ui.calls.some(c=>/\/exam-new\/diagnosis$/.test(c.url)),false);
});

test('export performs authenticated fetch and downloads a Blob using the server filename', async () => {
    const ui=setup({role:'teacher'}); await ui.context.downloadClassExcel('class-test.xlsx'); await ui.context.downloadIntegration('template');
    const downloads=ui.calls.filter(c=>c.url.includes('/download') || c.url.includes('/integration/template'));
    assert.equal(downloads.length,2); assert.ok(downloads.every(c=>c.init.headers.get('Authorization')==='Bearer test-token'));
    const links=ui.clicks.filter(c=>c.tagName==='A'); assert.equal(links.length,2);
    assert.ok(links.every(link=>link.href==='blob:test-export' && link.download==='成绩.csv' && link.removed));
    for(const timer of ui.timers) timer(); assert.equal(ui.calls.filter(c=>c.revoke).length,2);
});

test('download failure produces readable error without a misleading download link', async () => {
    const ui=setup({role:'teacher'}); ui.setResponder(async()=>ui.response({detail:'无权导出此班级'},403));
    await ui.context.downloadIntegration('scores/export'); assert.match(ui.alerts[0],/无权导出/); assert.equal(ui.clicks.length,0);
});

test('logout clears visible results, and an old in-flight response cannot repopulate a new account', async () => {
    const ui=setup(); let resolve;
    ui.setResponder(()=>new Promise(r=>{resolve=r;})); const pending=ui.context.StudentExamFlow.ensure();
    ui.ids.get('my-diagnosis-weak').innerHTML='secret student result'; ui.context.authLogout();
    ui.store.set('c_edu_role','student');ui.store.set('c_edu_user_id','S002');ui.store.set('c_edu_token','new-token');
    resolve(ui.response({sessions:[{id:'old-private-exam',name:'private'}]})); await pending;
    assert.equal(ui.eval('activeFlowSessionId'),null); assert.equal(ui.ids.get('my-diagnosis-weak').innerHTML,'');
    assert.equal(ui.store.has('c_edu_exam_session:S002'),false);
});

test('automatic bearer injection is limited to the configured API origin', async () => {
    const ui=setup(); ui.setResponder(async()=>ui.response({}));
    await ui.context.fetch('https://example.invalid/api/external'); await ui.context.fetch('http://localhost:8001/frontend/js/test.js');
    await ui.context.fetch('http://localhost:8001/api/test');
    assert.equal(ui.calls[0].init.headers.has('Authorization'),false); assert.equal(ui.calls[1].init.headers.has('Authorization'),false);
    assert.equal(ui.calls[2].init.headers.get('Authorization'),'Bearer test-token');
});

test('incomplete subjective grading retains dimensions and labels provisional scores for review', async () => {
    const ui=setup({role:'teacher'});
    ui.context.renderGradeResult({student_id:'S001',short_answer:[{question_id:'SA1',overall:null,pending:true,provisional_overall:96,dimensions:{S1:{name:'概念理解',score:100,note:'仅此维度有证据'}}}],programming:[{question_id:'P1',overall:null,pending:true,provisional_overall:70,dimensions:{D1:{name:'语法',score:70}}}]});
    const html=ui.ids.get('grade-result').innerHTML;
    assert.match(html,/待人工/);assert.match(html,/已评分维度参考：96/);assert.match(html,/概念理解：100/);
    assert.doesNotMatch(html,/正式得分 <b>0/);assert.doesNotMatch(html,/综合 <b>70/);
});

test('model estimates expose trained version and stale evidence separately from current exam scores', () => {
    const ui=setup(); const html=ui.context.diagnosisEvidenceHTML({model_metadata:{version:'v4',trained_at:'2026-10-01',record_count:42,stale:true}},'model');
    assert.match(html,/模型估计掌握度/); assert.match(html,/版本：v4/); assert.match(html,/证据量：42/);assert.match(html,/尚未纳入当前模型/);
});

test('practice locks concurrent clicks and reuses the same submission ID after a network retry', async () => {
    const ui=setup(); await ui.start(); await ui.context.initPractice();
    ui.eval("practiceQuestions=[{id:'Q1',difficulty:'入门',stem:'请选择',options:{A:'正确'}}]; renderQuestion(); selectedOpt='A';");
    let reject;
    ui.setResponder(()=>new Promise((_,fail)=>{reject=fail;}));
    const first=ui.context.submitAnswer(); await ui.context.submitAnswer();
    assert.equal(ui.calls.filter(c=>c.url.endsWith('/api/practice/submit')).length,1);
    assert.equal(ui.ids.get('q-submit-btn').disabled,true); reject(new Error('temporary network failure')); await first;
    assert.equal(ui.ids.get('q-submit-btn').disabled,false);
    assert.match(ui.ids.get('q-result').innerHTML,/再次点击提交/);
    ui.setResponder(async()=>ui.response({correct:true,correct_answer:'A',analysis:'解释'}));
    await ui.context.submitAnswer();
    const attempts=ui.calls.filter(c=>c.url.endsWith('/api/practice/submit')).map(c=>JSON.parse(c.init.body).submission_id);
    assert.equal(attempts.length,2); assert.ok(attempts[0]); assert.equal(attempts[0],attempts[1]);
});

test('a late diagnosis response for an old exam never overwrites the selected exam', async () => {
    const ui=setup(); await ui.start(); let resolveOld;
    ui.setResponder(url=>url.pathname.includes('exam-new') ? new Promise(resolve=>{resolveOld=resolve;}) : Promise.resolve(ui.response({session:{id:'exam-old',name:'旧考试'},mastery:{},status:'diagnosed'})));
    const old=ui.context.loadMyDiagnosis(); await ui.flush();
    await ui.context.StudentExamFlow.select('exam-old'); await ui.flush();
    resolveOld(ui.response({session:{id:'exam-new',name:'stale new exam'},status:'diagnosed',mastery:{}})); await old;
    assert.match(ui.ids.get('my-diagnosis-header').innerHTML,/旧考试/);
    assert.doesNotMatch(ui.ids.get('my-diagnosis-header').innerHTML,/stale new exam/);
});

test('class code failures are requested with the current exam scope', async () => {
    const ui=setup({role:'teacher'}); ui.eval("activeFlowSessionId='exam-new';");
    ui.setResponder(async()=>ui.response({session:{id:'exam-new',name:'新考试'},status:'diagnosed',student_count:0}));
    await ui.context.loadClassAnalysis();
    const call=ui.calls.find(c=>c.url.includes('/api/grade/class-code-failures'));
    assert.equal(new URL(call.url).searchParams.get('session_id'),'exam-new');
});

test('personal HTML report generates and downloads the same selected session with authentication', async () => {
    const ui=setup(); await ui.start();
    ui.setResponder(async url=>url.pathname.startsWith('/api/grade/report/') ? ui.response({html_path:'D:\\reports\\grade_report_S001_test.html'}) : ui.response({},200,{'Content-Disposition':'attachment; filename="grade_report_S001_test.html"'}));
    const button = ui.ids.get('student-report-export');
    assert.equal(button.dataset.studentId, 'S001');
    button.click(); await ui.flush();
    assert.equal(button.disabled, false);
    const generate=ui.calls.find(c=>c.url.includes('/api/grade/report/'));
    const download=ui.calls.find(c=>c.url.includes('/api/grade/download'));
    assert.equal(new URL(generate.url).searchParams.get('session_id'),'exam-new');
    assert.equal(new URL(download.url).searchParams.get('session_id'),'exam-new');
    assert.equal(new URL(download.url).searchParams.get('file'),'grade_report_S001_test.html');
    assert.equal(download.init.headers.get('Authorization'),'Bearer test-token');
    assert.equal(ui.clicks.filter(c=>c.tagName==='A').length,1); assert.equal(ui.alerts.length,0);
});

test('new prerequisite-candidate roles render the candidate treatment without promising downstream improvements', () => {
    const ui=setup();
    const role='前置薄弱候选（建议先复测）';
    assert.equal(ui.context.rxIsPrerequisiteCandidate(role),true);
    assert.equal(ui.context.rxIsPrerequisiteCandidate('根源前置（需优先巩固）'),true);
    assert.equal(ui.context.rxIsPrerequisiteCandidate('薄弱环节'),false);
    const candidates=ui.context.rxRootIds([{items:[{kp_id:1,role},{kp_id:2,role:'薄弱环节'}]}]);
    assert.equal(candidates.size,1); assert.equal(candidates.has(1),true);
    const html=ui.context.rxKitHTML({kp_id:1,kp_name:'循环',role,mastery:0.2,drives:3,kit:{say:'重复执行',mnemonic:'循环',trap:'检查边界'}});
    assert.match(html,/data-kind="root"/); assert.match(html,/优先核查前置/);
    assert.match(html,/关联后续知识点 3 个/); assert.doesNotMatch(html,/带动|根源前置|修好/);
    ui.context.renderLearningPath({total_steps:1,root_count:1,path:[{kp_id:1,kp_name:'循环',role,mastery:0.2,step:1,chapter:'控制结构'}]});
    assert.match(ui.ids.get('learning-path-list').innerHTML,/step-circle root/);
    assert.match(ui.ids.get('learning-path-list').innerHTML,/前置薄弱候选/);
});

test('S001 starts code remediation from the real rendered button and advances only unanswered stage questions', async () => {
    const ui=setup();
    const list=ui.ids.get('recommend-list');
    list.innerHTML=ui.context.renderPrescription({student_id:'S001',code_advice:[{title:'边界检查',advice:'完成专项训练'}],diagnosis:[],stages:[]});
    const start=list.children.find(el=>el.attributes.onclick==='startCodeRemediationFromButton(this)');
    assert.ok(start); assert.equal(start.dataset.studentId,'S001');
    const answered=[];
    ui.setResponder(async (url,init)=>{
        assert.ok(url.pathname.startsWith('/api/code-remediation/S001/'));
        if (url.pathname.endsWith('/start')) return ui.response({id:'RT1'});
        if (url.pathname.endsWith('/submit')) { answered.push(JSON.parse(init.body)); return ui.response({correct:true}); }
        const questions=answered.length===0 ? [{id:'R1',stem:'第一道前测'},{id:'R2',stem:'第二道前测'}]
            : answered.length===1 ? [{id:'R2',stem:'第二道前测'}] : [{id:'T1',stem:'训练题'}];
        return ui.response({task:{completed:false,stage:answered.length<2 ? 'baseline' : 'training'},questions});
    });
    start.click(); await ui.flush();
    assert.equal(start.disabled,false); assert.equal(ui.ids.get('rem-submit-btn').dataset.questionId,'R1');
    ui.ids.get('rem-answer').value='A'; ui.ids.get('rem-submit-btn').click(); await ui.flush();
    assert.equal(ui.ids.get('rem-submit-btn').dataset.questionId,'R2');
    assert.equal(ui.ids.get('rem-submit-btn').dataset.stage,'baseline');
    ui.ids.get('rem-answer').value='B'; ui.ids.get('rem-submit-btn').click(); await ui.flush();
    assert.deepEqual(answered,[{question_id:'R1',answer:'A',stage:'baseline'},{question_id:'R2',answer:'B',stage:'baseline'}]);
    assert.equal(ui.ids.get('rem-submit-btn').dataset.questionId,'T1');
    assert.equal(ui.ids.get('rem-submit-btn').dataset.stage,'training');
    assert.ok(ui.calls.every(call=>call.init.headers.get('Authorization')==='Bearer test-token'));
    assert.equal(ui.alerts.length,0); assert.equal(ui.errors.length,0);
});

test('code remediation locks duplicate clicks and retries a 503 with the original stage after backend advancement', async () => {
    const ui=setup();
    ui.ids.get('recommend-list').innerHTML=ui.context.renderPrescription({student_id:'S001',diagnosis:[],stages:[]});
    let finishFirst,posts=0,gets=0;
    ui.setResponder((url,init)=>{
        if (url.pathname.endsWith('/submit')) {
            posts++;
            if (posts===1) return new Promise(resolve=>{finishFirst=resolve;});
            return Promise.resolve(ui.response({correct:true,duplicate:true,task:{stage:'training'}}));
        }
        gets++;
        return Promise.resolve(ui.response({task:{completed:false,stage:gets===1 ? 'baseline' : 'training'},questions:[{id:'R-shared',stem:'同题可在不同阶段出现'}]}));
    });
    await ui.context.loadCodeRemediation('S001','RT-retry');
    const button=ui.ids.get('rem-submit-btn'),answer=ui.ids.get('rem-answer'); answer.value='A';
    const first=ui.context.submitCodeRemediationFromButton(button);
    await ui.context.submitCodeRemediationFromButton(button);
    assert.equal(posts,1); assert.equal(button.disabled,true); assert.equal(answer.disabled,true);
    finishFirst(ui.response({detail:'作答已记录，证据暂未保存，请重试'},503)); await first;
    assert.equal(button.disabled,false); assert.equal(answer.disabled,false); assert.equal(answer.value,'A');
    assert.equal(button.dataset.stage,'baseline'); assert.equal(gets,1);
    assert.match(ui.ids.get('rem-feedback').textContent,/答案已保留.*再次点击提交/);
    await ui.context.submitCodeRemediationFromButton(button);
    const submitted=ui.calls.filter(call=>call.url.endsWith('/submit')).map(call=>JSON.parse(call.init.body));
    assert.deepEqual(submitted,[{question_id:'R-shared',answer:'A',stage:'baseline'},{question_id:'R-shared',answer:'A',stage:'baseline'}]);
    assert.equal(ui.ids.get('rem-submit-btn').dataset.stage,'training');
    assert.equal(ui.ids.get('rem-submit-btn').dataset.questionId,'R-shared');
    ui.ids.get('rem-answer').value='B'; await ui.context.submitCodeRemediationFromButton(ui.ids.get('rem-submit-btn'));
    const next=JSON.parse(ui.calls.filter(call=>call.url.endsWith('/submit'))[2].init.body);
    assert.deepEqual(next,{question_id:'R-shared',answer:'B',stage:'training'});
    assert.equal(ui.alerts.length,0); assert.equal(ui.errors.length,0);
});


// Exam submissions use real production functions and synthetic HTTP only.
function examPaper(id = 'paper-A') {
    return {paper_id:id,title:id,question_count:1,complete_count:1,incomplete_nos:[],
        sections:[{title:'选择题',question_nos:[1]}],
        questions:[{no:1,stem:'请选择',type:'choice',type_label:'单选',score:2,complete:true,options:{A:'甲',B:'乙'}}]};
}
function examResult({pending=false,got=2} = {}) {
    return {score:{got:pending ? null : got,full:2,accuracy:pending ? null : got/2,pending_count:pending?1:0},
        by_section:[{title:'选择题',question_count:1,got:pending?null:got,full:2,accuracy:pending?null:got/2}],
        items:[{no:1,complete:true,type:'choice',pending,correct:pending?null:got===2,score:pending?null:got,max:2,note:pending?'尚待复核':'已批改'}],
        pending_nos:pending?[1]:[],kp_summary:pending?[]:[{kp_id:1,kp_name:'整数运算',chapter:'表达式',got,full:2,mastery:got/2,weak:got<2,question_nos:[1]}],
        weak_kps:[],skipped:[]};
}
async function openExam(ui, paper='paper-A', student='S001') {
    ui.ids.get('fe-paper').innerHTML=`<option value="${paper}">${paper}</option>`;
    ui.ids.get('fe-student').innerHTML=`<option value="${student}">${student}</option>`;
    ui.ids.get('fe-student').value=student;
    await ui.context.startExam();
}
function chooseExam(ui, answer='A') {
    const option=ui.document.createElement('div'); option.dataset.no='1'; option.dataset.key=answer;
    ui.context.fePick(option);
}
function teacherDiagnosis(id,student) {
    return {session:{id,name:id},students:[{student_id:student}],class_weak_kps:[],status:'diagnosed',student_count:1,pending_review_total:0};
}

test('logout clears the complete exam and answers; the next account can only submit a fresh attempt', async () => {
    const ui=setup();
    ui.setResponder(async (url,init)=>url.pathname.endsWith('/submit') ? ui.response(examResult()) : ui.response(examPaper(decodeURIComponent(url.pathname.split('/').pop()))));
    await openExam(ui); chooseExam(ui,'A');
    assert.equal(ui.eval('feAnswers[1]'),'A');
    ui.context.authLogout();
    assert.equal(ui.eval('fePaper'),null); assert.equal(ui.eval('Object.keys(feAnswers).length'),0);
    assert.equal(ui.ids.get('fe-area').innerHTML,'');
    ui.store.set('c_edu_role','student');ui.store.set('c_edu_user_id','S002');ui.store.set('c_edu_token','account-two');
    ui.ids.get('fe-student').value='S002'; await ui.context.submitExam();
    assert.equal(ui.calls.filter(c=>c.url.endsWith('/submit')).length,0);
    await openExam(ui,'paper-B','S002'); chooseExam(ui,'B'); await ui.context.submitExam();
    const submitted=ui.calls.find(c=>c.url.endsWith('/submit'));
    assert.match(submitted.url,/paper-B/);
    assert.deepEqual(JSON.parse(submitted.init.body),{student_id:'S002',answers:{1:'B'}});
});

test('teacher proxy submissions reject old answers after changing the selected student, then allow a fresh attempt', async () => {
    const ui=setup({role:'teacher',student:'T001'});
    ui.setResponder(async url=>url.pathname.endsWith('/submit') ? ui.response(examResult()) : ui.response(examPaper()));
    await openExam(ui,'paper-A','S001'); chooseExam(ui);
    ui.ids.get('fe-student').innerHTML='<option value="S002">S002</option>';
    await ui.context.submitExam();
    assert.equal(ui.calls.filter(c=>c.url.endsWith('/submit')).length,0);
    assert.match(ui.ids.get('fe-area').innerHTML,/作答学生已变更/);
    assert.equal(ui.eval('Object.keys(feAnswers).length'),0);
    assert.equal(ui.ids.get('fe-paper').value,'paper-A');
    await ui.context.startExam(); chooseExam(ui,'B'); await ui.context.submitExam();
    assert.deepEqual(JSON.parse(ui.calls.find(c=>c.url.endsWith('/submit')).init.body),{student_id:'S002',answers:{1:'B'}});
});

test('only the latest paper load renders, including returning to the same paper after an intervening attempt', async () => {
    const ui=setup(); const waiting=[];
    ui.setResponder(()=>new Promise(resolve=>waiting.push(resolve)));
    const first=openExam(ui,'paper-A'); const second=openExam(ui,'paper-B'); const third=openExam(ui,'paper-A');
    waiting[2](ui.response(examPaper('fresh-A')));await third; chooseExam(ui,'B');
    waiting[1](ui.response(examPaper('old-B')));waiting[0](ui.response(examPaper('old-A')));await Promise.all([first,second]);
    assert.equal(ui.eval('fePaper.paper_id'),'fresh-A'); assert.equal(ui.eval('feAnswers[1]'),'B');
    assert.match(ui.ids.get('fe-area').innerHTML,/fresh-A/);assert.doesNotMatch(ui.ids.get('fe-area').innerHTML,/old-A|old-B/);
});

test('a paper response begun before logout never restores the previous account exam', async () => {
    const ui=setup();let resolve;
    ui.setResponder(()=>new Promise(done=>{resolve=done;}));const pending=openExam(ui);
    ui.context.authLogout();resolve(ui.response(examPaper('private-old-paper')));await pending;
    assert.equal(ui.eval('fePaper'),null);assert.equal(ui.ids.get('fe-area').innerHTML,'');
});

test('successful grading unlocks resubmission, prevents concurrent duplicate clicks, and keeps updated answers', async () => {
    const ui=setup();let resolve,posts=0;
    ui.setResponder(url=>url.pathname.endsWith('/submit') ? (++posts===1 ? new Promise(done=>{resolve=done;}) : Promise.resolve(ui.response(examResult({got:0})))) : Promise.resolve(ui.response(examPaper())));
    await openExam(ui);chooseExam(ui);
    const first=ui.context.submitExam();await ui.context.submitExam();
    assert.equal(posts,1);assert.equal(ui.ids.get('fe-submit').disabled,true);
    resolve(ui.response(examResult()));await first;
    assert.equal(ui.ids.get('fe-submit').disabled,false);assert.equal(ui.ids.get('fe-submit').textContent,'重新交卷');
    chooseExam(ui,'B');await ui.context.submitExam();
    assert.equal(posts,2);assert.equal(JSON.parse(ui.calls.filter(c=>c.url.endsWith('/submit'))[1].init.body).answers[1],'B');
    assert.equal(ui.ids.get('fe-submit').disabled,false);
});

test('failed grading unlocks retry and preserves answers while a late failure cannot replace a new exam', async () => {
    const ui=setup();
    ui.setResponder(async url=>{if(url.pathname.endsWith('/submit'))throw new Error('network interrupted');return ui.response(examPaper());});
    await openExam(ui);chooseExam(ui);await ui.context.submitExam();
    assert.equal(ui.ids.get('fe-submit').disabled,false);assert.equal(ui.eval('feAnswers[1]'),'A');
    assert.match(ui.ids.get('fe-result').innerHTML,/network interrupted/);
    let reject;
    ui.setResponder(url=>url.pathname.endsWith('/submit') ? new Promise((_,fail)=>{reject=fail;}) : Promise.resolve(ui.response(examPaper('paper-B'))));
    const old=ui.context.submitExam();await openExam(ui,'paper-B');
    reject(new Error('late old failure'));await old;
    assert.equal(ui.ids.get('fe-result').innerHTML,'');assert.match(ui.ids.get('fe-area').innerHTML,/paper-B/);
});

test('a stale grading response cannot overwrite a new pending submission or unlock its button', async () => {
    const ui=setup();const waiting=[];
    ui.setResponder(url=>url.pathname.endsWith('/submit') ? new Promise(resolve=>waiting.push(resolve)) : Promise.resolve(ui.response(examPaper(url.pathname.split('/').pop()))));
    await openExam(ui);chooseExam(ui);const first=ui.context.submitExam();
    await openExam(ui,'paper-B');chooseExam(ui,'B');const second=ui.context.submitExam();
    waiting[0](ui.response(examResult({got:0})));await first;
    assert.equal(ui.ids.get('fe-submit').disabled,true);assert.equal(ui.eval('feSubmissionPending'),true);
    assert.doesNotMatch(ui.ids.get('fe-result').innerHTML,/交卷结果/);
    waiting[1](ui.response(examResult()));await second;
    assert.equal(ui.ids.get('fe-submit').disabled,false);assert.equal(ui.eval('feSubmissionPending'),false);
});

test('pending results stay neutral and say awaiting review; real zero results remain zero and replace old verdicts', async () => {
    const ui=setup();ui.setResponder(async()=>ui.response(examPaper()));await openExam(ui);
    const box=ui.ids.get('feq-1');box.classList.add('right','wrong');let removed=0;
    box.querySelectorAll=selector=>selector==='.fe-verdict' ? [{remove(){removed++;}}] : [];
    ui.context.renderExamResult(examResult({pending:true}));
    assert.equal(box.classList.contains('wrong'),false);assert.equal(box.classList.contains('right'),false);assert.equal(removed,1);
    assert.match(box.innerHTML,/待复核/);
    const html=ui.ids.get('fe-result').innerHTML;
    assert.match(html,/待复核\/2/);assert.match(html,/待复核题暂不计入知识点判定/);
    assert.doesNotMatch(html,/stat-value">0<\/div><div class="stat-label">得分/);
    ui.context.renderExamResult(examResult({got:0}));
    assert.equal(box.classList.contains('wrong'),true);assert.equal(box.classList.contains('right'),false);assert.equal(removed,2);
    assert.match(ui.ids.get('fe-result').innerHTML,/stat-value">0<\/div><div class="stat-label">得分/);
});

test('old prescription success and failure cannot appear in a newly started exam', async () => {
    const ui=setup();let resolve;
    ui.setResponder(url=>url.pathname.includes('/prescription/') ? new Promise(done=>{resolve=done;}) : Promise.resolve(ui.response(examPaper(url.pathname.split('/').pop()))));
    await openExam(ui);ui.context.renderExamResult(examResult());const old=ui.context.loadExamPrescription();
    await openExam(ui,'paper-B');resolve(ui.response({title:'private-A',summary:{},diagnosis:[],stages:[]}));await old;
    assert.doesNotMatch(ui.ids.get('fe-area').innerHTML,/private-A/);
    assert.equal(ui.eval('fePaper.paper_id'),'paper-B');
});

test('teacher exam diagnosis responses arriving in reverse order retain the selected exam and its students', async () => {
    const ui=setup({role:'teacher'}),waiting=new Map();
    ui.setResponder(url=>new Promise(resolve=>waiting.set(url.pathname,resolve)));
    ui.eval("selectFlowSession('exam-A')");const first=ui.context.flowRenderSessionDiagnosis('exam-A');
    ui.eval("selectFlowSession('exam-B')");const second=ui.context.flowRenderSessionDiagnosis('exam-B');
    waiting.get('/api/exam-sessions/exam-B/diagnosis')(ui.response(teacherDiagnosis('exam-B','B-student')));await second;
    waiting.get('/api/exam-sessions/exam-A/diagnosis')(ui.response(teacherDiagnosis('exam-A','A-student')));assert.equal(await first,null);
    assert.equal(ui.eval('activeFlowSessionId'),'exam-B');assert.equal(ui.eval('activeFlowSessionStudents.join()'),'B-student');
    assert.match(ui.ids.get('flow-analysis-header').innerHTML,/exam-B/);assert.doesNotMatch(ui.ids.get('flow-analysis-header').innerHTML,/exam-A/);
});

test('same-exam refresh and A to B to A selection still reject earlier diagnosis generations', async () => {
    const ui=setup({role:'teacher'}),waiting=[];ui.setResponder(()=>new Promise(resolve=>waiting.push(resolve)));
    ui.eval("selectFlowSession('exam-A')");const first=ui.context.flowRenderSessionDiagnosis('exam-A');
    const refresh=ui.context.flowRenderSessionDiagnosis('exam-A');
    waiting[1](ui.response(teacherDiagnosis('exam-A','fresh-student')));await refresh;
    waiting[0](ui.response(teacherDiagnosis('exam-A','outdated-student')));await first;
    assert.equal(ui.eval('activeFlowSessionStudents.join()'),'fresh-student');
    const older=ui.context.flowRenderSessionDiagnosis('exam-A');
    ui.eval("selectFlowSession('exam-B');selectFlowSession('exam-A')");
    waiting[2](ui.response(teacherDiagnosis('exam-A','obsolete-A')));await older;
    assert.equal(ui.eval('activeFlowSessionStudents.length'),0);
});

test('logout and an old teacher review response cannot restore private workflow data', async () => {
    const ui=setup({role:'teacher'});let resolveDiagnosis,resolveReview;
    ui.setResponder(url=>new Promise(resolve=>{if(url.pathname.endsWith('/diagnosis'))resolveDiagnosis=resolve;else resolveReview=resolve;}));
    ui.eval("selectFlowSession('exam-private')");
    const diagnosis=ui.context.flowRenderSessionDiagnosis('exam-private'),review=ui.context.flowRenderReview('exam-private');
    ui.context.authLogout();
    resolveDiagnosis(ui.response(teacherDiagnosis('exam-private','private-student')));
    resolveReview(ui.response({items:[{id:'1',student_id:'private-student',answer:'private-answer'}]}));
    await Promise.all([diagnosis,review]);
    assert.equal(ui.eval('activeFlowSessionId'),null);assert.equal(ui.ids.get('flow-review').innerHTML,'');assert.equal(ui.ids.get('flow-analysis').innerHTML,'');
});

test('a logout invalidates late login success, and the latest concurrent login owns the account', async () => {
    const ui=setup({role:null}),waiting=[];
    ui.setResponder(url=>url.pathname==='/api/auth/login' ? new Promise(resolve=>waiting.push(resolve)) : Promise.resolve(ui.response({sessions:[]})));
    ui.ids.get('auth-user-id').value='S001';ui.ids.get('auth-password').value='password123';
    const first=ui.context.authSubmit({preventDefault(){}});ui.context.authLogout();
    waiting[0](ui.response({access_token:'ignored',role:'student',approval_status:'approved'}));await first;
    assert.equal(ui.store.has('c_edu_user_id'),false);assert.equal(ui.ids.get('auth-submit').disabled,false);
    const oldLogin=ui.context.authSubmit({preventDefault(){}});
    ui.ids.get('auth-user-id').value='S002';const newLogin=ui.context.authSubmit({preventDefault(){}});
    waiting[2](ui.response({access_token:'new-login',role:'student',approval_status:'pending'}));await newLogin;
    waiting[1](ui.response({access_token:'old-login',role:'student',approval_status:'pending'}));await oldLogin;
    assert.equal(ui.store.get('c_edu_user_id'),'S002');assert.equal(ui.store.get('c_edu_token'),'new-login');
});

test('a late teacher roster cannot refill the student account selector after logout', async () => {
    const ui=setup({role:'teacher'});let resolve;
    ui.setResponder(()=>new Promise(done=>{resolve=done;}));const pending=ui.context.fillStudentSelect('fe-student');
    ui.context.authLogout();ui.store.set('c_edu_role','student');ui.store.set('c_edu_user_id','S002');ui.store.set('c_edu_token','new-token');
    await ui.context.fillStudentSelect('fe-student');
    resolve(ui.response({students:[{student_id:'private-student',student_name:'old teacher private roster'}]}));await pending;
    assert.equal(ui.ids.get('fe-student').value,'S002');assert.doesNotMatch(ui.ids.get('fe-student').innerHTML,/private/);
});

test('recommendations carry the selected exam and discard old success after a switch', async () => {
    const ui=setup();await ui.start();await ui.context.initPractice();let resolve;
    ui.setResponder(url=>url.pathname==='/api/ladder' ? Promise.resolve(ui.response({detail:[]})) : new Promise(done=>{resolve=done;}));
    const pending=ui.context.loadRecommend();await ui.flush();
    const call=ui.calls.find(c=>c.url.includes('/api/recommend/practice/'));
    assert.equal(new URL(call.url).searchParams.get('session_id'),'exam-new');
    ui.eval("selectFlowSession('exam-old');resetPracticeState()");
    resolve(ui.response({items:[{id:'old-question',item_key:'practice:old-question',difficulty:'入门',stem:'old recommendation',options:{A:'甲'}}]}));await pending;
    assert.equal(ui.eval('recState.items.length'),0);assert.equal(ui.ids.get('rec-area').innerHTML,'');
    assert.equal(ui.ids.get('rec-btn').disabled,false);ui.context.quickPractice(0);assert.equal(ui.eval('practiceQuestions.length'),0);
});

test('filtered practice errors recover clearly and old question loads cannot replace the next account', async () => {
    const ui=setup();await ui.start();await ui.context.initPractice();
    ui.setResponder(async()=>ui.response({detail:'题库暂未就绪'},503));await ui.context.startPractice();
    assert.match(ui.ids.get('practice-area').innerHTML,/题库暂未就绪.*再次点击开始/);
    let resolve;ui.setResponder(()=>new Promise(done=>{resolve=done;}));const old=ui.context.startPractice();ui.context.authLogout();
    resolve(ui.response({questions:[{id:'private-question',stem:'private old question',difficulty:'入门',options:{A:'甲'}}]}));await old;
    assert.equal(ui.eval('practiceQuestions.length'),0);assert.equal(ui.ids.get('practice-area').innerHTML,'');
});

test('practice HTTP failure preserves the answer and retry id, and its late failure cannot replace the next question', async () => {
    const ui=setup();await ui.start();await ui.context.initPractice();
    ui.eval("practiceQuestions=[{id:'Q1',difficulty:'入门',stem:'题一',options:{A:'正确'}}];renderQuestion();selectedOpt='A'");
    ui.setResponder(async()=>ui.response({detail:'稍后再试'},503));await ui.context.submitAnswer();
    const retryId=ui.eval('practiceSubmissionId');assert.equal(ui.ids.get('q-submit-btn').disabled,false);assert.equal(ui.eval('selectedOpt'),'A');
    assert.match(ui.ids.get('q-result').innerHTML,/答案已保留.*再次点击提交/);
    let resolve;ui.setResponder(()=>new Promise(done=>{resolve=done;}));const old=ui.context.submitAnswer();
    ui.eval("practiceQuestions=[{id:'Q2',difficulty:'入门',stem:'题二',options:{B:'正确'}}];renderQuestion();selectedOpt='B'");
    resolve(ui.response({detail:'old error'},503));await old;
    assert.equal(JSON.parse(ui.calls.filter(c=>c.url.endsWith('/api/practice/submit'))[1].init.body).submission_id,retryId);
    assert.equal(ui.eval('practiceQuestions[0].id'),'Q2');assert.equal(ui.ids.get('q-result').innerHTML,'');
});

test('recommendation labels reflect the provided evidence source and generic cold-start prior', () => {
    const ui=setup();const rec={student_id:'S001',cold_start:true,items:[{item_key:'practice:Q1',difficulty:'入门',kp_name:'表达式',kp_id:1,stem:'请选择',score:0.5}]};
    assert.match(ui.context.renderRecommend({...rec,mastery_source_label:'本次考试确定评分'},{}),/推荐依据：本次考试确定评分/);
    const html=ui.context.renderRecommend(rec,{});assert.match(html,/通用题库先验/);assert.doesNotMatch(html,/班级共性画像/);
});


function createRemediationArea(ui) {
    ui.ids.get('recommend-list').innerHTML=ui.context.renderPrescription({student_id:'S001',diagnosis:[],stages:[]});
}
function remediationTask(student) {
    return {task:{completed:false,stage:'baseline'},questions:[{id:student+'-Q1',stem:student+' training'}]};
}

test('late code remediation creation and load are invalidated by logout even when the same account logs in again', async () => {
    const ui=setup();createRemediationArea(ui);let resolve;
    ui.setResponder(()=>new Promise(done=>{resolve=done;}));
    const creating=ui.context.startCodeRemediation('S001');ui.context.authLogout();
    ui.store.set('c_edu_role','student');ui.store.set('c_edu_user_id','S001');ui.store.set('c_edu_token','replacement-token');
    resolve(ui.response({id:'private-old-task'}));await creating;
    assert.equal(ui.calls.filter(c=>c.url.includes('/api/code-remediation/')).length,1);
    assert.equal(ui.ids.get('code-remediation-area').innerHTML,'');
    const reading=ui.context.loadCodeRemediation('S001','old-task');ui.context.authLogout();
    resolve(ui.response(remediationTask('S001')));await reading;
    assert.equal(ui.ids.get('code-remediation-area').innerHTML,'');
});

test('code remediation follows the teacher selected student and latest task generation', async () => {
    const ui=setup({role:'teacher'});createRemediationArea(ui);const waiting=[];
    ui.ids.get('recommend-select').innerHTML='<option value="S001">S001</option><option value="S002">S002</option>';
    ui.setResponder(()=>new Promise(done=>waiting.push(done)));
    const old=ui.context.loadCodeRemediation('S001','task-A');
    ui.ids.get('recommend-select').value='S002';const latest=ui.context.loadCodeRemediation('S002','task-B');
    waiting[1](ui.response(remediationTask('S002')));await latest;
    waiting[0](ui.response(remediationTask('S001')));await old;
    assert.equal(ui.ids.get('rem-submit-btn').dataset.studentId,'S002');assert.equal(ui.ids.get('rem-submit-btn').dataset.taskId,'task-B');
    assert.match(ui.ids.get('code-remediation-area').innerHTML,/S002 training/);assert.doesNotMatch(ui.ids.get('code-remediation-area').innerHTML,/S001 training/);
});

test('changing students without a second task request still suppresses a late remediation response', async () => {
    const ui=setup({role:'teacher'});createRemediationArea(ui);let resolve;
    ui.ids.get('recommend-select').innerHTML='<option value="S001">S001</option><option value="S002">S002</option>';
    ui.setResponder(()=>new Promise(done=>{resolve=done;}));const old=ui.context.loadCodeRemediation('S001','task-A');
    ui.ids.get('recommend-select').value='S002';resolve(ui.response(remediationTask('S001')));await old;
    assert.equal(ui.ids.get('code-remediation-area').innerHTML,'');
});

test('an old remediation submission cannot reload its student over another student pending task', async () => {
    const ui=setup({role:'teacher'});createRemediationArea(ui);
    ui.ids.get('recommend-select').innerHTML='<option value="S001">S001</option><option value="S002">S002</option>';
    ui.setResponder(async()=>ui.response(remediationTask('S001')));await ui.context.loadCodeRemediation('S001','task-A');
    const oldButton=ui.ids.get('rem-submit-btn');ui.ids.get('rem-answer').value='A';let submitDone,taskDone;
    ui.setResponder(url=>new Promise(resolve=>{if(url.pathname.endsWith('/submit'))submitDone=resolve;else taskDone=resolve;}));
    const old=ui.context.submitCodeRemediationFromButton(oldButton);
    ui.ids.get('recommend-select').value='S002';const latest=ui.context.loadCodeRemediation('S002','task-B');
    submitDone(ui.response({correct:true}));await old;
    assert.equal(ui.calls.filter(c=>c.url.includes('/code-remediation/S001/task-A')).length,2);
    taskDone(ui.response(remediationTask('S002')));await latest;
    assert.equal(ui.ids.get('rem-submit-btn').dataset.studentId,'S002');
    await ui.context.submitCodeRemediationFromButton(oldButton);
    assert.equal(ui.calls.filter(c=>c.url.endsWith('/submit')).length,1);
});

test('a student cannot load or submit a remediation task owned by another student', async () => {
    const ui=setup();createRemediationArea(ui);
    await ui.context.loadCodeRemediation('S002','other-task');assert.equal(ui.calls.length,0);
    ui.setResponder(async()=>ui.response(remediationTask('S001')));await ui.context.loadCodeRemediation('S001','own-task');
    const button=ui.ids.get('rem-submit-btn');button.dataset.studentId='S002';ui.ids.get('rem-answer').value='A';
    await ui.context.submitCodeRemediationFromButton(button);assert.equal(ui.calls.filter(c=>c.url.endsWith('/submit')).length,0);
});

test('old workflow uploads discard progress and completion after another exam is selected', async () => {
    const ui=setup({role:'teacher'});const originalQuery=ui.document.querySelector;
    ui.document.querySelector=selector=>selector==='input[name="flow-mode"]:checked' ? {value:'batch'} : originalQuery(selector);
    ui.context.flowReadFile=async()=> 'student_id,Q1\nS001,A';let resolveJob,progress;
    ui.context.runBatchJob=(_text,_global,callback)=>{progress=callback;return new Promise(resolve=>{resolveJob=resolve;});};
    ui.setResponder(async url=>ui.response(url.pathname==='/api/exam-sessions' ? {id:'exam-upload',sessions:[]} : {}));
    const uploading=ui.context.flowUpload();await ui.flush();assert.ok(progress);
    ui.eval("selectFlowSession('exam-other')");ui.ids.get('flow-grade').innerHTML='selected exam view';
    progress({done:1,total:2,message:'old job progress'});assert.equal(ui.ids.get('flow-grade').innerHTML,'selected exam view');
    resolveJob({per_student:[],class_summary:{}});await uploading;
    assert.equal(ui.eval('activeFlowSessionId'),'exam-other');assert.equal(ui.ids.get('flow-grade').innerHTML,'selected exam view');
    assert.equal(ui.ids.get('flow-btn').disabled,false);
    assert.equal(ui.calls.filter(c=>c.url.includes('/review/queue') || c.url.endsWith('/diagnosis')).length,0);
});

test('a stale workflow session creation response never selects its session or starts grading', async () => {
    const ui=setup({role:'teacher'}),originalQuery=ui.document.querySelector;
    ui.document.querySelector=selector=>selector==='input[name="flow-mode"]:checked' ? {value:'single'} : originalQuery(selector);
    ui.context.flowReadFile=async()=> 'synthetic CSV';let resolve,jobCalls=0;
    ui.context.runBatchJob=async()=>{jobCalls++;return {};};ui.setResponder(()=>new Promise(done=>{resolve=done;}));
    const uploading=ui.context.flowUpload();await ui.flush();ui.eval("selectFlowSession('exam-selected')");
    resolve(ui.response({id:'late-created'}));await uploading;
    assert.equal(ui.eval('activeFlowSessionId'),'exam-selected');assert.equal(jobCalls,0);assert.equal(ui.ids.get('flow-btn').disabled,false);
});

test('batch weak-point reports use the active exam and stop fetching when that context is replaced', async () => {
    const ui=setup({role:'teacher'});ui.eval("selectFlowSession('exam-A')");let resolve;
    ui.setResponder(()=>new Promise(done=>{resolve=done;}));
    const old=ui.context.flowRenderAnalysisSuggestBatch({per_student:[{student_id:'S001'},{student_id:'S002'}]});
    assert.equal(new URL(ui.calls[0].url).searchParams.get('session_id'),'exam-A');
    ui.eval("selectFlowSession('exam-B')");ui.ids.get('flow-analysis').innerHTML='exam-B view';
    resolve(ui.response({weak_kps:[{kp_id:1,kp_name:'old weak point',score:0.1}]}));await old;
    assert.equal(ui.calls.length,1);assert.equal(ui.ids.get('flow-analysis').innerHTML,'exam-B view');
});
