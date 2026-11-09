'use strict';
const test = require('node:test'), assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const sourcePath = path.join(__dirname,'../../frontend/js/scan.js');
const {resultModel,pageMarks,pageCallouts,resultDetail,workspaceMarkup,validBbox,annotationTarget,replaceAnnotation,normalizedDrag} = require(sourcePath);

function fixture() {
    return {id:'job_demo',status:'done',exam:{name:'C 运算符小测',questions:[
        {id:'Q1',label:'1',type:'fill',score:5,kp_id:7,stem:'若 a 是 int 型，a = 25 / 3 % 3，a 为多少？',answer:'2'},
        {id:'Q2',label:'2',type:'programming',score:10,kp_id:8,stem:'编写循环',reference_answer:'for (int i = 0; i < 3; i++) {}'},
        {id:'Q3',label:'3',type:'judge',score:5,kp_id:7,stem:'整数除法会保留小数吗？',answer:false}
    ]},pages:[{id:'p1',filename:'试卷第一页.png'},{id:'p2',filename:'试卷第二页.png'},{id:'other',filename:'其他学生.png'}],sheets:[
        {id:'sheet1',student_id:'unconfirmed-ocr-id',page_ids:['p1','p2'],items:[
            {question_id:'Q1',answer:'8',page_id:'p1',bbox:[.1,.1,.8,.22]},
            {question_id:'Q2',answer:'int i;',page_id:'p2',bbox:[.1,.2,.8,.5]},
            {question_id:'Q3',answer:'',page_id:'p1',bbox:null}
        ]},
        {id:'sheet2',student_id:'002',page_ids:['other'],items:[{question_id:'Q1',answer:'2',page_id:'other',bbox:[.1,.1,.8,.2]}]}
    ],result:{session_id:'session_demo',reports:[
        {student_id:'001',scan_source:{sheet_ids:['sheet1']},submitted_answers:{Q1:'8',Q2:'int i;',Q3:false},objective:{results:[
            {question_id:'Q1',score:0,detail:'整数除法先得到 8，再用 8 % 3 得到 2。'},
            {question_id:'Q3',score:5,given:false,detail:'作答正确'}
        ]},programming:[{question_id:'Q2',overall:.8,note:'仅静态检查',sandbox:{executed:false,reason:'待教师复核'},dimensions:{D1:{name:'语法',score:.8,note:'未执行程序'}}}],needs_review:[{question_id:'Q2',reason:'没有动态测试与语义评分证据'}]},
        {student_id:'002',scan_source:{sheet_ids:['sheet2']},submitted_answers:{Q1:'2'},objective:{results:[{question_id:'Q1',score:5}]},needs_review:[]}
    ]}};
}
const knowledge = [{id:7,name:'整数除法与取余'},{id:8,name:'循环结构'}];

test('correctness mode keeps partial and uncertain distinct and never invents a score',()=>{
    const job=fixture();job.exam.assessment_mode='correctness';
    job.exam.questions.forEach((q,index)=>{q.assessment_mode='correctness';q.checking={verdict:['incorrect','partial','uncertain'][index],reason:'依据题目要求检查'};});
    const model=resultModel(job,knowledge);
    assert.deepEqual(model.student.questions.map(q=>q.status),['wrong','partial','pending']);
    assert.ok(model.student.questions.every(q=>q.score===null));
    assert.equal(pageMarks(model,'p1')[0].text,'需要纠正');
    const html=workspaceMarkup(model,job);
    assert.match(html,/不计分/);assert.doesNotMatch(html,/已确认得分|0\.00 \/ 5|teacher-portrait/);
});

test('confirmed scores exclude pending heuristic grades and preserve an actual zero grade',() => {
    const model = resultModel(fixture(),knowledge);
    assert.equal(model.student.points,5); assert.equal(model.student.maximum,20);
    assert.equal(model.student.pending,1); assert.equal(model.student.needsWork,1);
    assert.equal(model.question.score,0); assert.equal(model.question.status,'wrong');
    assert.equal(model.student.questions[1].score,null);
    assert.equal(model.student.questions[2].answer,'false');
    assert.equal(model.student.questions[2].reference,'false');
});
test('explicit false and zero reference answers are not replaced by another answer field',() => {
    for (const value of [false,0]) {
        const job=fixture();job.exam.questions[0].reference_answer=value;
        assert.equal(resultModel(job,knowledge).question.reference,String(value));
    }
});
test('empty reference answer falls back to the saved objective answer',() => {
    const job=fixture();job.exam.questions[0].reference_answer='';
    assert.equal(resultModel(job,knowledge).question.reference,'2');
});
test('multi-page regions retain the original coordinates and support selecting the later page',() => {
    const job=fixture();job.sheets[0].items[1].regions=[{page_id:'p1',bbox:[.12,.6,.8,.9]},{page_id:'p2',bbox:[.1,.2,.8,.5]}];
    const model=resultModel(job,knowledge,{questionId:'Q2',pageId:'p2'});
    assert.equal(model.pageId,'p2');
    assert.deepEqual(pageMarks(model,'p1').map(mark=>mark.questionId),['Q1','Q2']);
    assert.deepEqual(pageMarks(model,'p2')[0].bbox,[.1,.2,.8,.5]);
    assert.equal(pageMarks(model,'other').length,0);
});
test('OCR references outside the confirmed sheet page bounds cannot expose another student original',() => {
    const job=fixture();job.sheets[0].items[0].regions=[{page_id:'other',bbox:[.1,.1,.8,.4]}];
    job.annotations=[{sheet_id:'sheet1',question_id:'Q1',page_id:'other',bbox:[.2,.2,.8,.5],note:'无效跨学生注释'}];
    const model=resultModel(job,knowledge);
    assert.deepEqual(model.student.pages.map(page=>page.id),['p1','p2']);
    assert.equal(model.question.source,null);assert.deepEqual(pageMarks(model,'other'),[]);
});
test('manual locations override only the matching sheet, question and page, with escaped persistent notes',() => {
    const job=fixture();job.annotations=[
        {sheet_id:'sheet1',question_id:'Q1',page_id:'p1',bbox:[.2,.3,.7,.45],note:'<script>teacher</script>'},
        {sheet_id:'sheet2',question_id:'Q1',page_id:'other',bbox:[.4,.4,.8,.8],note:'另一个学生'},
        {sheet_id:'sheet1',question_id:'Q2',page_id:'other',bbox:[.1,.1,.9,.9],note:'错误关联'}
    ];
    const model=resultModel(job,knowledge);
    assert.deepEqual(pageMarks(model,'p1')[0].bbox,[.2,.3,.7,.45]);
    assert.equal(pageMarks(model,'p1')[0].manual,true);
    assert.equal(pageCallouts(model,'p1')[0].note,'<script>teacher</script>');
    assert.equal(model.student.questions[1].annotations.length,0);
    assert.equal(annotationTarget(model).sheet_id,'sheet1');
    assert.match(resultDetail(model,'session_demo'),/&lt;script&gt;teacher&lt;\/script&gt;/);
    assert.doesNotMatch(resultDetail(model,'session_demo'),/<script>teacher/);
    assert.deepEqual(job.sheets[0].items[0].bbox,[.1,.1,.8,.22]);
    const second=resultModel(job,knowledge,{studentId:'002'});
    assert.deepEqual(pageMarks(second,'other')[0].bbox,[.4,.4,.8,.8]);
    assert.equal(annotationTarget(resultModel(job,knowledge,{questionId:'Q1',pageId:'p2'})).page_id,'p2');
});
test('note-only annotations do not fabricate a location and other students cannot contribute callouts',() => {
    const job=fixture();job.annotations=[{sheet_id:'sheet1',question_id:'Q3',page_id:'p1',bbox:null,note:'请检查整除规则'}];
    const model=resultModel(job,knowledge,{questionId:'Q3'});
    assert.equal(annotationTarget(model).note,'请检查整除规则');
    assert.equal(model.question.source.bbox,null);
    assert.equal(pageCallouts(model,'p1').length,1);
    assert.equal(pageCallouts(model,'other').length,0);
    assert.match(resultDetail(model,'session_demo'),/请检查整除规则/);
});
test('replacing an annotation preserves other students and pages without mutating persisted entries',() => {
    const entries=[{sheet_id:'s1',question_id:'q1',page_id:'p1',bbox:null,note:'旧'}, {sheet_id:'s2',question_id:'q1',page_id:'p2',bbox:null,note:'其他'}];
    const replacement={sheet_id:'s1',question_id:'q1',page_id:'p1',bbox:[.2,.2,.8,.8],note:'新'};
    const result=replaceAnnotation(entries,replacement);
    assert.equal(result.length,2);assert.equal(result[0].note,'其他');assert.equal(result[1].note,'新');
    result[1].bbox[0]=.4;assert.equal(replacement.bbox[0],.2);assert.equal(entries[0].note,'旧');
});
test('drag coordinates stay normalized at zoom and scroll offsets, including reverse drags and tiny cancellation',() => {
    const rect={left:100,top:-300,width:500,height:1000};
    assert.deepEqual(normalizedDrag({x:500,y:200},{x:200,y:-200},rect),[.2,.1,.8,.5]);
    assert.deepEqual(normalizedDrag({x:0,y:-400},{x:700,y:900},rect),[0,0,1,1]);
    assert.equal(normalizedDrag({x:101,y:1},{x:103,y:3},rect),null);
    assert.equal(normalizedDrag({x:1,y:1},{x:100,y:100},{width:0,height:0}),null);
});
test('missing or invalid scoring evidence remains pending rather than pretending to be wrong or complete',() => {
    for (const score of [undefined,null,NaN,Infinity,-1,50]) {
        const job = fixture(); job.result.reports[0].objective.results[0].score = score;
        assert.equal(resultModel(job,knowledge).question.status,'pending');
    }
    const job = fixture(); job.result.reports[0].objective.results[0].needs_review = true;
    assert.equal(resultModel(job,knowledge).question.score,null);
    const second = resultModel(fixture(),knowledge,{studentId:'002'}).student;
    assert.equal(second.pending,2); assert.equal(second.points,5);
});
test('partially graded programs use their real ratio and question maximum',() => {
    const job = fixture();job.result.reports[0].needs_review=[];
    const model = resultModel(job,knowledge,{questionId:'Q2'});
    assert.equal(model.question.score,8);assert.equal(model.question.status,'partial');
    assert.equal(model.student.points,13);assert.equal(model.student.needsWork,2);
});
test('human review correctness thresholds do not convert a partial objective score into full marks',() => {
    const job=fixture();job.result.reports[0].objective.results[0]={question_id:'Q1',score:3,max_score:5,correct:1,needs_review:false};
    const model=resultModel(job,knowledge);
    assert.equal(model.question.status,'partial');assert.equal(model.question.score,3);
    assert.equal(model.student.points,8);
    job.result.reports[0].needs_review=[];job.result.reports[0].programming[0].pending=false;
    assert.equal(resultModel(job,knowledge).student.pending,0);
});
test('paper pages are associated by confirmed sheet ids even when OCR student id was corrected',() => {
    const model = resultModel(fixture(),knowledge);
    assert.deepEqual(model.student.pages.map(p=>p.id),['p1','p2']);
    assert.equal(model.pageId,'p1');
    const second = resultModel(fixture(),knowledge,{studentId:'002',questionId:'Q1',pageId:'p1'});
    assert.deepEqual(second.student.pages.map(p=>p.id),['other']);assert.equal(second.pageId,'other');
});
test('a missing student-paper association never substitutes another student original',() => {
    const job=fixture();job.result.reports[0].scan_source.sheet_ids=['nonexistent'];
    const model=resultModel(job,knowledge);assert.equal(model.student.pages.length,0);
    assert.equal(model.pageId,null);assert.deepEqual(pageMarks(model,'other'),[]);
    assert.match(workspaceMarkup(model,job),/没有可关联的原卷页/);
});
test('selection and filters are independent, including clearly empty filter states',() => {
    const job=fixture();const model=resultModel(job,knowledge,{questionId:'Q2',filter:'pending'});
    assert.equal(model.question.id,'Q2');assert.equal(model.pageId,'p2');
    assert.deepEqual(model.filtered.map(q=>q.id),['Q2']);
    assert.deepEqual(resultModel(job,knowledge,{filter:'needs-work'}).filtered.map(q=>q.id),['Q1']);
    assert.equal(resultModel(job,knowledge,{filter:'invalid'}).filter,'all');
    const clean=resultModel(job,knowledge,{studentId:'002',filter:'needs-work'});
    assert.match(workspaceMarkup(clean,job),/没有符合筛选条件/);
});
test('marks use only valid persisted coordinates on the current student page and carry real score states',() => {
    const job=fixture(),model=resultModel(job,knowledge,{questionId:'Q2'});
    assert.deepEqual(pageMarks(model,'p1').map(x=>[x.questionId,x.status,x.text]),[['Q1','wrong','0.00 / 5']]);
    assert.deepEqual(pageMarks(model,'p2').map(x=>[x.questionId,x.status,x.selected,x.text]),[['Q2','pending',true,'待复核']]);
    assert.deepEqual(pageMarks(model,'other'),[]);
    const marked=pageMarks(model,'p1')[0];marked.bbox[0]=.99;
    assert.equal(job.sheets[0].items[0].bbox[0],.1,'rendering must not mutate OCR evidence');
});
test('out-of-range, malformed and reversed boxes are not clamped into invented locations',() => {
    assert.equal(validBbox([0,0,1,1]),true);
    for(const box of [null,[],[0,0,1],[-.1,0,1,1],[0,0,1.1,1],[1,0,0,1],[0,1,1,0],[0,0,0,1],[0,0,'1',1],[0,0,Infinity,1]])assert.equal(validBbox(box),false);
    const job=fixture();job.sheets[0].items[0].bbox=[-.1,.1,.8,.2];
    assert.equal(pageMarks(resultModel(job,knowledge),'p1').length,0);
});
test('historical snapshots override subsequently edited question content and provide a fallback question list',() => {
    const job=fixture();job.result.reports[0].question_snapshots={Q1:{...job.exam.questions[0],stem:'历史保存题干',answer:'历史答案'}};
    assert.equal(resultModel(job,knowledge).question.question.stem,'历史保存题干');
    assert.equal(resultModel(job,knowledge).question.reference,'历史答案');
    job.exam.questions=[];assert.equal(resultModel(job,knowledge).student.questions.length,1);
});
test('all user supplied text and question action attributes are escaped while C operators stay readable',() => {
    const job=fixture();job.exam.questions[0].stem='<script>alert(1)</script> a = 25 / 3 % 3';
    job.result.reports[0].submitted_answers.Q1='<img src=x onerror=alert(1)>';
    job.result.reports[0].student_id='001" onclick="evil()';
    const model=resultModel(job,knowledge),html=resultDetail(model,'session"bad');
    assert.doesNotMatch(html,/<script>|<img src=x|data-student="001" onclick/);
    assert.match(html,/&lt;script&gt;/);assert.match(html,/25 \/ 3 % 3/);
    assert.match(html,/data-student="001&quot; onclick=&quot;evil\(\)"/);
    assert.match(html,/data-session="session&quot;bad"/);
});
test('the original-paper workspace exposes text discussion without any avatar dependency',() => {
    const job=fixture(),html=workspaceMarkup(resultModel(job,knowledge),job);
    assert.match(html,/scan-question-nav/);assert.match(html,/scan-paper-panel/);assert.match(html,/scan-question-detail/);
    assert.doesNotMatch(html,/assets\/teacher-portrait.jpg/);assert.match(html,/进入一对一答疑/);
    assert.doesNotMatch(html,/静态预览/);assert.match(html,/data-action="tutor"/);
    assert.match(html,/data-action="analysis"/);assert.doesNotMatch(html,/<video|autoplay|https?:\/\//);
    const ids=[...html.matchAll(/\sid="([^"]+)"/g)].map(x=>x[1]);assert.equal(new Set(ids).size,ids.length);
});
test('pending details preserve the reason, hide unconfirmed numeric score and show executable evidence honestly',() => {
    const job=fixture(),html=resultDetail(resultModel(job,knowledge,{questionId:'Q2'}),'session_demo');
    assert.match(html,/没有动态测试与语义评分证据/);assert.match(html,/不能把无法判断当成错误/);
    assert.match(html,/未确认/);assert.doesNotMatch(html,/8\.00 \/ 10 分/);
    job.result.reports[0].programming[0].sandbox={executed:true,passed_cases:2,total_cases:4};
    assert.match(resultDetail(resultModel(job,knowledge,{questionId:'Q2'}),'session_demo'),/已执行测试：2 \/ 4 通过/);
});

// A small DOM driver exercises the real click/change handlers without accounts, models or paid APIs.
function uiFixture() {
    const ids=new Map(),listeners=new Map(),calls=[],revoked=[],requests=[],mutations=[],network={};let objectId=0;
    const job=fixture();
    class Element {
        constructor(tag='div'){this.tagName=tag;this.children=[];this.dataset={};this.style={};this.attributes={};this.value='';this._html='';this.className='';this.classList={contains:()=>true,toggle(){}};this.isConnected=true;this.disabled=false;this.textContent='';}
        set innerHTML(value){this._html=value;for(const match of value.matchAll(/\bid="([^"]+)"/g))ids.set(match[1],new Element());
            for(const match of value.matchAll(/<input[^>]*id="([^"]+)"[^>]*value="([^"]*)"/g))ids.get(match[1]).value=match[2];
            for(const match of value.matchAll(/<textarea[^>]*id="([^"]+)"[^>]*>([\s\S]*?)<\/textarea>/g))ids.get(match[1]).value=match[2];
            for(const match of value.matchAll(/<select[^>]*id="([^"]+)"[^>]*>([\s\S]*?)<\/select>/g)){const options=[...match[2].matchAll(/<option value="([^"]*)"([^>]*)>/g)];ids.get(match[1]).value=(options.find(x=>x[2].includes('selected'))||options[0]||[])[1]||'';}}
        get innerHTML(){return this._html;} replaceChildren(...nodes){this.children=nodes;} append(...nodes){this.children.push(...nodes);}
        addEventListener(name,fn){listeners.set(name,fn);} setAttribute(name,value){this.attributes[name]=value;}
        contains(){return true;} closest(){return this.dataset.action ? this : null;} matches(selector){return selector==='[data-confirm]' ? !!this.dataset.confirm : false;}
        querySelectorAll(){return [];} querySelector(selector){if(selector==='.scan-paper-canvas')return ids.get('scan-image-wrap')?.children.find(x=>x.className==='scan-paper-canvas') || null;if(selector.includes('zoom-reset'))return zoomReset;if(selector==='.scan-question-link.selected')return new Element('button');return null;}
        focus(){} scrollIntoView(){}
    }
    const root=new Element(),zoomReset=new Element('button');ids.set('scan-workspace',root);ids.set('section-exam-process',new Element());
    const document={hidden:false,getElementById:id=>ids.get(id),createElement:tag=>new Element(tag),addEventListener(){}};
    const window={LiveLesson:{startQuestion(...args){calls.push(['tutor',...args]);},detail(...args){calls.push(['analysis',...args]);}},addEventListener(){}};
    const fetch=async(url,options={})=>{requests.push(url);let body;
        if(url==='/api/scan/status')body={vision_available:false,omr_available:true,pdf_available:true};
        else if(url==='/api/scan/bank')body={questions:[],knowledge_points:knowledge,student_ids:['001','002']};
        else if(url==='/api/scan/exams')body={exams:[]};
        else if(url==='/api/scan/jobs')body={jobs:[{id:job.id,status:'done'}]};
        else if(url===`/api/scan/jobs/${job.id}`)body=job;
        else if(url===`/api/scan/jobs/${job.id}/annotations`&&options.method==='PUT'){
            if(network.rejectSave)return {ok:false,status:500,json:async()=>({detail:'批注保存失败，请重试'})};
            const payload=JSON.parse(options.body);mutations.push(payload);if(network.saveGate)await network.saveGate;job.annotations=payload.annotations;body=job;
        }
        else if(url.startsWith(`/api/scan/jobs/${job.id}/pages/`))return {ok:true,blob:async()=>new Blob(['synthetic-image'])};
        else throw Error('Unexpected request: '+url);
        return {ok:true,json:async()=>body};};
    const context={window,document,fetch,localStorage:{getItem:()=> 'synthetic-owner-token'},AbortController,setTimeout,clearTimeout,URL:{createObjectURL:()=>`blob:synthetic-${++objectId}`,revokeObjectURL:url=>revoked.push(url)},MutationObserver:class{observe(){}}};
    vm.createContext(context);vm.runInContext(fs.readFileSync(sourcePath,'utf8'),context);
    const flush=()=>new Promise(resolve=>setImmediate(resolve));
    const click=async(action,dataset={})=>{const button=new Element('button');button.dataset={action,...dataset};await listeners.get('click')({target:button});await flush();};
    const change=async(id,value,checked)=>{const input=ids.get(id);input.id=id;input.value=value;input.checked=checked;listeners.get('change')({target:input});await flush();};
    const input=(id,value)=>{const input=ids.get(id);input.id=id;input.value=value;listeners.get('input')({target:input});};
    return {job,root,ids,window,calls,requests,mutations,network,revoked,zoomReset,click,change,input,flush};
}
test('actual handlers synchronize paper selection, question evidence, learner answer and live classroom entry',async() => {
    const ui=uiFixture();await ui.window.ScanUI.load();await ui.click('open-job',{id:'job_demo'});
    assert.equal(ui.ids.get('scan-preparation').open,false);
    assert.match(ui.ids.get('scan-job').innerHTML,/看见作答，找到下一步/);
    assert.ok(ui.requests.includes('/api/scan/jobs/job_demo/pages/p1'));
    await ui.click('select-question',{question:'Q2',student:'001'});
    assert.equal(ui.ids.get('scan-page-select').value,'p2');
    assert.match(ui.ids.get('scan-job').innerHTML,/data-question="Q2"/);
    await ui.click('analysis',{question:'Q2',student:'001',session:'session_demo'});
    await ui.click('tutor',{question:'Q2',student:'001',session:'session_demo'});
    assert.deepEqual(ui.calls,[['analysis','Q2','001','session_demo','int i;'],['tutor','Q2','001','session_demo','int i;']]);
});
test('student switching never keeps the previous student paper; marks can be hidden and zoom restored',async() => {
    const ui=uiFixture();await ui.window.ScanUI.load();await ui.click('open-job',{id:'job_demo'});
    let canvas=ui.ids.get('scan-image-wrap').children[0];assert.equal(canvas.children[0].children[1].dataset.question,'Q1');
    await ui.change('scan-result-marks','',false);
    canvas=ui.ids.get('scan-image-wrap').children[0];assert.equal(canvas.children[0].children.length,1);
    await ui.click('zoom-in');assert.equal(canvas.style.width,'125%');assert.equal(ui.zoomReset.textContent,'125%');
    await ui.click('zoom-reset');assert.equal(canvas.style.width,'100%');
    await ui.change('scan-result-student','002');assert.equal(ui.ids.get('scan-page-select').value,'other');
    assert.ok(ui.requests.includes('/api/scan/jobs/job_demo/pages/other'));
    ui.window.ScanUI.reset();assert.equal(ui.revoked.length,2,'all authenticated blob URLs must be released');
});
test('an unavailable classroom produces an actionable error instead of a button silently doing nothing',async() => {
    const ui=uiFixture();await ui.window.ScanUI.load();await ui.click('open-job',{id:'job_demo'});ui.window.LiveLesson=null;
    await ui.click('tutor',{question:'Q1',student:'001',session:'session_demo'});
    assert.match(ui.ids.get('scan-error').textContent,/讲解课堂尚未加载/);
});
test('actual teacher save persists the matching note and location, refreshes evidence, and retains another student annotation',async() => {
    const ui=uiFixture();ui.job.annotations=[{sheet_id:'sheet2',question_id:'Q1',page_id:'other',bbox:null,note:'另一个学生'}];
    await ui.window.ScanUI.load();await ui.click('open-job',{id:'job_demo'});await ui.click('select-question',{question:'Q2',student:'001'});
    ui.ids.get('scan-annotation-note').value='循环边界需要检查 <i>';
    [20,30,80,60].forEach((value,index)=>ui.ids.get(`scan-annotation-coord-${index}`).value=String(value));
    await ui.click('save-annotation');
    assert.equal(ui.mutations.length,1);assert.equal(ui.job.annotations.length,2);
    assert.deepEqual(ui.job.annotations.find(entry=>entry.sheet_id==='sheet1'),{sheet_id:'sheet1',question_id:'Q2',page_id:'p2',bbox:[.2,.3,.8,.6],note:'循环边界需要检查 <i>'});
    assert.equal(ui.job.annotations[0].note,'另一个学生');
    assert.match(ui.ids.get('scan-job').innerHTML,/循环边界需要检查 &lt;i&gt;/);
    assert.match(ui.ids.get('scan-annotation-state').textContent,/已保存/);
    await ui.click('refresh-job');assert.match(ui.ids.get('scan-job').innerHTML,/循环边界需要检查 &lt;i&gt;/);
});
test('failed annotation saves retain the teacher text and can be retried as note only',async() => {
    const ui=uiFixture();await ui.window.ScanUI.load();await ui.click('open-job',{id:'job_demo'});await ui.click('select-question',{question:'Q3',student:'001'});
    ui.ids.get('scan-annotation-note').value='请对照整页查看';ui.network.rejectSave=true;
    await ui.click('save-annotation');assert.match(ui.ids.get('scan-error').textContent,/批注保存失败/);
    assert.equal(ui.ids.get('scan-annotation-note').value,'请对照整页查看');
    ui.network.rejectSave=false;await ui.click('save-annotation');
    assert.equal(ui.job.annotations[0].bbox,null);assert.equal(ui.job.annotations[0].note,'请对照整页查看');
});
test('an annotation save completing after account reset cannot repopulate or refresh the old workspace',async() => {
    const ui=uiFixture();await ui.window.ScanUI.load();await ui.click('open-job',{id:'job_demo'});
    let release;ui.network.saveGate=new Promise(resolve=>release=resolve);
    ui.ids.get('scan-annotation-note').value='reset race';const pending=ui.click('save-annotation');
    await ui.flush();const reads=ui.requests.filter(url=>url==='/api/scan/jobs/job_demo').length;
    ui.window.ScanUI.reset();release();await pending;
    assert.equal(ui.root.children.length,0);
    assert.equal(ui.requests.filter(url=>url==='/api/scan/jobs/job_demo').length,reads);
});
test('typing while an annotation save is in flight keeps the newer text as an unsaved draft',async() => {
    const ui=uiFixture();await ui.window.ScanUI.load();await ui.click('open-job',{id:'job_demo'});
    let release;ui.network.saveGate=new Promise(resolve=>release=resolve);
    ui.input('scan-annotation-note','先保存的批注');const pending=ui.click('save-annotation');
    await ui.flush();ui.input('scan-annotation-note','保存期间继续编辑的新批注');release();await pending;
    assert.equal(ui.job.annotations[0].note,'先保存的批注');
    assert.match(ui.ids.get('scan-job').innerHTML,/保存期间继续编辑的新批注/);
    assert.match(ui.ids.get('scan-job').innerHTML,/有未保存的批注/);
    ui.network.saveGate=null;await ui.click('save-annotation');
    assert.equal(ui.job.annotations[0].note,'保存期间继续编辑的新批注');
});
test('manual override of duplicate regions produces a single grading rectangle on the page',() => {
    const job=fixture();job.sheets[0].items[0].regions=[{page_id:'p1',bbox:[.1,.1,.8,.22]},{page_id:'p1',bbox:[.1,.3,.8,.4]}];
    job.annotations=[{sheet_id:'sheet1',question_id:'Q1',page_id:'p1',bbox:[.2,.2,.8,.5],note:'一处修正位置'}];
    assert.equal(pageMarks(resultModel(job,knowledge),'p1').length,1);
});
