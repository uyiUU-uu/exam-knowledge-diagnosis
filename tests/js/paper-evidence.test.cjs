'use strict';
const {test}=require('node:test'),assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const sourcePath=path.join(__dirname,'../../frontend/js/paper-evidence.js');
const {normalizePaper,validBbox,pageUrl,evidenceKey}=require(sourcePath);
const tick=()=>new Promise(resolve=>setImmediate(resolve));
function evidence(student='S001') {
    return {student_id:student,source_question_id:'Q1',exam_session_id:'exam 1',grading:{correct:false,detail:'先做整数除法，再取余。'},paper:{
        job_id:'job_1',session_id:'exam 1',student_id:student,question_id:'Q1',label:'1',exam_name:'C 语言试卷',note:'关注实际作答的运算顺序。',
        pages:[{id:'p1',width:800,height:1200},{id:'p2',width:800,height:1200}],regions:[{page_id:'p2',bbox:[.1,.2,.8,.4],note:'25 / 3 % 3 = 2'}]
    }};
}
function setup() {
    class Element {
        constructor(tag='div'){this.tagName=tag;this.children=[];this.style={};this.dataset={};this.attributes={};this.hidden=false;this.value='';this.clientHeight=500;this.scrollTop=0;this._text='';}
        set textContent(value){this._text=String(value);this.children=[];}get textContent(){return this._text+this.children.map(child=>child.textContent).join('');}
        append(...items){this.children.push(...items);}replaceChildren(...items){this.children=items;this._text='';}
        setAttribute(name,value){this.attributes[name]=String(value);}
    }
    const document={createElement:tag=>new Element(tag)},listeners=new Map(),requests=[],created=[],revoked=[];
    const store=new Map([['c_edu_token','synthetic-token'],['c_edu_user_id','teacher'],['c_edu_role','teacher']]);
    const localStorage={getItem:key=>store.get(key) ?? null};
    const window={addEventListener(type,handler){if(!listeners.has(type))listeners.set(type,new Set());listeners.get(type).add(handler);},removeEventListener(type,handler){listeners.get(type)?.delete(handler);}};
    const fetch=(url,options)=>new Promise((resolve,reject)=>requests.push({url,options,resolve,reject}));
    const URL={createObjectURL(blob){const url=`blob:synthetic-${created.length+1}`;created.push({url,blob});return url;},revokeObjectURL(url){revoked.push(url);}};
    const context={window,document,localStorage,fetch,URL,AbortController,API_BASE:'http://127.0.0.1:8001'};
    vm.runInNewContext(fs.readFileSync(sourcePath,'utf8'),context,{filename:sourcePath});
    const host=new Element(),view=window.PaperEvidence.create(host);
    const walk=node=>[node,...node.children.flatMap(walk)];
    const find=(className)=>walk(host).find(node=>node.className===className);
    const tag=(name)=>walk(host).filter(node=>node.tagName===name);
    const respond=async(index,status=200,type='image/png')=>{requests[index].resolve({ok:status>=200&&status<300,status,blob:async()=>({type,size:200})});await tick();};
    return {view,host,requests,created,revoked,store,find,tag,respond,fire(type,event={}){for(const handler of listeners.get(type) || [])handler(event);},listeners};
}
test('paper model preserves confirmed scope, exact notes and valid normalized locations without mutating input',()=>{
    const input=evidence(),saved=JSON.stringify(input),model=normalizePaper(input);
    assert.equal(model.available,true);assert.deepEqual(model.regions[0].bbox,[.1,.2,.8,.4]);
    assert.match(model.grading,/作答有误.*先做整数除法/);assert.equal(model.regions[0].note,'25 / 3 % 3 = 2');
    model.regions[0].bbox[0]=.5;assert.equal(JSON.stringify(input),saved);
});
test('canonical student ids are equivalent but different student, exam and question scopes are rejected',()=>{
    const input=evidence();input.student_id='1';assert.equal(normalizePaper(input).available,true);
    for (const alias of ['stu-001','STU_001','s001']) {
        input.paper.student_id=alias;assert.equal(normalizePaper(input).available,true);
    }
    for(const [key,value] of [['student_id','S002'],['exam_session_id','another-exam'],['source_question_id','Q2']]){
        const changed=evidence();changed[key]=value;assert.equal(normalizePaper(changed).available,false);
    }
    const changed=evidence();changed.paper.pages=[];assert.equal(normalizePaper(changed).available,false);
});
test('unknown pages and malformed boxes never become invented paper marks, while saved note-only annotations remain readable',()=>{
    for(const box of [null,[],[0,0,1],[0,0,1.1,1],[-.1,0,1,1],[1,0,0,1],[0,1,1,0],[0,0,0,1],[0,0,'1',1],[0,0,Infinity,1]])assert.equal(validBbox(box),false);
    assert.equal(validBbox([0,0,1,1]),true);
    const input=evidence();input.paper.regions=[{page_id:'p1',bbox:null,note:'教师尚未定位的已保存批注'},
        {page_id:'another-student-page',bbox:[0,0,1,1],note:'不能显示的其他学生批注'}];
    const model=normalizePaper(input);assert.deepEqual(model.regions,[]);assert.match(model.message,/尚未保存有效位置/);
    assert.ok(model.notes.includes('教师尚未定位的已保存批注'));assert.ok(!model.notes.includes('不能显示的其他学生批注'));
});
test('standalone paper rendering preserves pending judgment and its grading reason',()=>{
    const input=evidence().paper;input.pending=true;input.grading={correct:false};input.grading_reason='执行证据不足';
    const model=normalizePaper(input);assert.equal(model.pending,true);assert.equal(model.grading,'待教师复核 / 暂定判断：执行证据不足');
});
test('image routes encode every supplied scope value and never use server supplied URLs or foreign page ids',()=>{
    const input=evidence();Object.assign(input.paper,{job_id:'job?injected',student_id:'student &1',question_id:'Q &1',session_id:'exam?1'});
    delete input.student_id;delete input.source_question_id;delete input.exam_session_id;
    input.paper.pages[0].id='p?#1';input.paper.pages[0].url='https://foreign.example/private';
    const model=normalizePaper(input);
    assert.equal(pageUrl(model,'p?#1','http://localhost:8001/'),'http://localhost:8001/api/tutor/paper/job%3Finjected/pages/p%3F%231?student_id=student%20%261&exam_session_id=exam%3F1&question_id=Q%20%261');
    assert.equal(pageUrl(model,'foreign'),null);
    for(const job_id of ['.','..','a/b','a\\b']){const input=evidence().paper;input.job_id=job_id;assert.equal(normalizePaper(input).available,false);}
    assert.equal(evidenceKey(evidence()),evidenceKey(JSON.parse(JSON.stringify(evidence()))));
});
test('viewer fetches the located page with authentication and overlays literal original notes after actual image load',async()=>{
    const f=setup(),input=evidence();input.paper.regions[0].note='<img onerror=evil()> 25 / 3 % 3';
    f.view.render(input);assert.equal(f.requests.length,1);assert.match(f.requests[0].url,/\/pages\/p2\?/);
    assert.equal(f.requests[0].options.headers.Authorization,'Bearer synthetic-token');assert.equal(f.requests[0].options.cache,'no-store');
    await f.respond(0);const image=f.tag('img')[0];assert.match(image.src,/^blob:/);assert.equal(f.created.length,1);
    const mark=f.find('paper-evidence-region');assert.equal(mark.style.left,'10%');assert.equal(mark.style.top,'20%');
    assert.equal(f.find('paper-evidence-callout').textContent,'<img onerror=evil()> 25 / 3 % 3');assert.equal(f.tag('img').length,1);
    assert.equal(f.host.dataset.paperState,'loading');image.onload();assert.equal(f.host.dataset.paperState,'ready');
    assert.match(f.find('paper-evidence-notes').textContent,/检查结果：作答有误/);
});
test('personal paper uses its private page route with no teacher exam or student prerequisites',()=>{
    const input=evidence();input.paper.source='personal_check';input.paper.student_id='self';
    input.student_id=null;input.exam_session_id=null;
    const model=normalizePaper(input);
    assert.equal(model.available,true);
    assert.equal(pageUrl(model,'p2','http://localhost:8768/'),'http://localhost:8768/api/paper-check/jobs/job_1/pages/p2');
});
test('speech or message rerenders with identical evidence do not reload the original',async()=>{
    const f=setup();f.view.render(evidence());await f.respond(0);const url=f.tag('img')[0].src;
    f.view.render(JSON.parse(JSON.stringify(evidence())));f.view.render(evidence());
    assert.equal(f.requests.length,1);assert.equal(f.tag('img')[0].src,url);assert.deepEqual(f.revoked,[]);
});
test('switching students aborts pending requests and late old blobs cannot appear in the replacement viewer',async()=>{
    const f=setup();f.view.render(evidence());const first=f.requests[0];f.view.render(evidence('S002'));
    assert.equal(first.options.signal.aborted,true);await f.respond(0);assert.equal(f.created.length,0);
    await f.respond(1);assert.equal(f.created.length,1);assert.match(f.requests[1].url,/student_id=S002/);
    f.view.clear();assert.deepEqual(f.revoked,['blob:synthetic-1']);assert.equal(f.tag('img').length,0);
});
test('page selection revokes the previous blob, zoom does not fetch again, and positioning returns to the located page',async()=>{
    const f=setup();f.view.render(evidence());await f.respond(0);const [pages,zoom]=f.tag('select');
    zoom.value='2';zoom.onchange();assert.equal(f.find('paper-evidence-page').style.width,'200%');assert.equal(f.requests.length,1);
    pages.value='p1';pages.onchange();assert.deepEqual(f.revoked,['blob:synthetic-1']);await f.respond(1);
    assert.equal(f.find('paper-evidence-region'),undefined);const locate=f.tag('button').find(node=>node.textContent==='定位本题');locate.onclick();
    assert.match(f.requests[2].url,/\/pages\/p2\?/);assert.deepEqual(f.revoked,['blob:synthetic-1','blob:synthetic-2']);
});
test('logout and account replacement discard pending images even if fetch ignores abort',async()=>{
    const f=setup();f.view.render(evidence());f.store.set('c_edu_token','another-account-token');await f.respond(0);
    assert.equal(f.created.length,0);assert.equal(f.tag('img').length,0);assert.equal(f.host.dataset.paperState,'empty');
    f.view.render(evidence());await f.respond(1);f.fire('storage',{key:'c_edu_token'});assert.equal(f.tag('img').length,0);assert.equal(f.revoked.length,1);
    f.view.render(evidence());const pending=f.requests[2];f.view.destroy();assert.equal(pending.options.signal.aborted,true);
    await f.respond(2);assert.equal(f.created.length,1);assert.equal(f.host.children.length,0);assert.equal(f.listeners.get('storage').size,0);
});
test('missing original, absent location, permission failure and non-image responses have honest visible states',async()=>{
    const f=setup();f.view.render({origin:'manual'});assert.match(f.find('paper-evidence-status').textContent,/未关联/);assert.equal(f.requests.length,0);
    const input=evidence();input.paper.regions=[];f.view.render(input);await f.respond(0);f.tag('img')[0].onload();assert.equal(f.find('paper-evidence-region'),undefined);
    assert.match(f.find('paper-evidence-status').textContent,/没有本题的已保存定位/);
    f.view.render(evidence('S002'));await f.respond(1,403);assert.equal(f.host.dataset.paperState,'error');assert.match(f.find('paper-evidence-status').textContent,/无权读取/);
    f.view.render(evidence('S003'));await f.respond(2,200,'text/html');assert.equal(f.created.length,1);assert.match(f.find('paper-evidence-status').textContent,/格式不可用/);
});
