'use strict';
const test=require('node:test'),assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const sourcePath=path.join(__dirname,'../../frontend/js/personal-paper.js');
const {validBox,dragBox,marksFor,confirmationQuestions,questionMarkup}=require(sourcePath);
const question=()=>({id:'q001',label:'1',type:'fill',stem:'求 25 / 3 % 3 的值',student_answer:'8',reference_answer:'',page_id:'p001',bbox:[.1,.2,.8,.4],options:{}});

test('personal confirmation needs only the recognized question and actual answer; empty reference is valid',()=>{
    const q=question();const confirmed=confirmationQuestions([q])[0];
    assert.equal(confirmed.student_answer,'8');assert.equal(confirmed.reference_answer,'');
    for(const key of ['student_id','exam_id','score','kp_id','rubric'])assert.equal(Object.hasOwn(confirmed,key),false);
    confirmed.bbox[0]=.3;assert.equal(q.bbox[0],.1);
    assert.throws(()=>confirmationQuestions([{...q,stem:'  '}]),/题干/);
    assert.throws(()=>confirmationQuestions([]),/没有识别/);
    assert.equal(confirmationQuestions([{...q,incomplete:true,content_complete:true}])[0].content_complete,true);
    assert.match(questionMarkup({...q,incomplete:true,warnings:['题目跨页，条件不完整']},true),/我已补齐跨页题目的完整题干与作答/);
});
test('actual blank answers and false-like literal answers remain intact',()=>{
    assert.equal(confirmationQuestions([{...question(),student_answer:''}])[0].student_answer,'');
    assert.equal(confirmationQuestions([{...question(),student_answer:false}])[0].student_answer,'false');
    assert.equal(confirmationQuestions([{...question(),reference_answer:0}])[0].reference_answer,'0');
});
test('manual annotation overrides OCR location; missing or invalid boxes never fabricate a rectangle',()=>{
    const q=question(),q2={...question(),id:'q002',bbox:null};
    const manual={...q,annotation:{page_id:'p002',bbox:[.3,.5,.9,.8],note:'检查余数'}};
    assert.deepEqual(marksFor([manual,q2],'p001','q001'),[]);
    const marks=marksFor([manual,q2],'p002','q001');
    assert.equal(marks.length,1);assert.equal(marks[0].selected,true);assert.equal(marks[0].note,'检查余数');
    marks[0].bbox[0]=0;assert.equal(manual.annotation.bbox[0],.3);
    assert.equal(validBox([0,0,1,1]),true);
    for(const b of [[.8,0,.1,1],[-1,0,1,1],[0,NaN,1,1],[0,0,0,1],null])assert.equal(validBox(b),false);
});
test('pointer boxes remain correct after scrolling and zoom, clamp to original, and ignore tiny drags',()=>{
    const rect={left:150,top:-300,width:500,height:1000};
    assert.deepEqual(dragBox({x:550,y:200},{x:250,y:-100},rect),[.2,.2,.8,.5]);
    assert.deepEqual(dragBox({x:-1,y:-900},{x:1000,y:1400},rect),[0,0,1,1]);
    assert.equal(dragBox({x:160,y:1},{x:162,y:3},rect),null);
    assert.equal(dragBox({x:0,y:0},{x:1,y:1},{width:0,height:0}),null);
});
test('review escapes model text and makes references optional; results separate uncertain from incorrect',()=>{
    const review=questionMarkup({...question(),stem:'<img src=x onerror=alert(1)>',student_answer:'</textarea><script>x</script>'},true);
    assert.match(review,/参考答案（选填）/);assert.match(review,/&lt;img/);assert.doesNotMatch(review,/<script>/);
    const done=questionMarkup({...question(),checking:{verdict:'uncertain',reason:'字迹不清'}},false);
    assert.match(done,/暂时无法判断/);assert.match(done,/字迹不清/);assert.match(done,/进入一对一答疑/);assert.doesNotMatch(done,/得分/);
    const derived=questionMarkup({...question(),checking:{verdict:'incorrect',reason:'尚需计算余数',correction:'2',reference_origin:'model_derived'}},false);
    assert.match(derived,/模型推导的纠正建议/);assert.match(derived,/需要纠正/);
});

function environment(fetcher){
    const nodes=new Map(),listeners=new Map(),windowListeners=new Map(),storage=new Map([['c_edu_token','owner-A']]);
    function node(id){if(!nodes.has(id))nodes.set(id,{id,innerHTML:'',textContent:'',disabled:false,classList:{add(){},toggle(){},contains(){return false;}},addEventListener(type,fn){listeners.set(type,fn);},querySelector(){return null;}});return nodes.get(id);}
    const root=node('personal-paper-workspace');
    const context={console,Headers,AbortController,DOMException,Map,Set,URL,setTimeout,clearTimeout,localStorage:{getItem:key=>storage.get(key) || null},document:{hidden:false,getElementById:node,addEventListener(){},},window:{addEventListener(type,fn){windowListeners.set(type,fn);}},MutationObserver:class{observe(){}},fetch:fetcher};
    vm.runInNewContext(fs.readFileSync(sourcePath,'utf8'),context);
    return {context,root,nodes,node,storage,listeners,windowListeners};
}
test('reset aborts pending account-bound loads and stale responses cannot restore private history',async()=>{
    const pending=[],env=environment((url,options)=>new Promise(resolve=>pending.push({url,options,resolve})));
    const load=env.context.window.PersonalPaperUI.load();assert.equal(pending.length,2);
    assert.equal(pending[0].options.headers.get('Authorization'),'Bearer owner-A');
    env.context.window.PersonalPaperUI.reset();env.storage.set('c_edu_token','owner-B');
    assert.equal(pending.every(p=>p.options.signal.aborted),true);
    for(const p of pending)p.resolve({ok:true,json:async()=>p.url.endsWith('/status') ? {vision_available:true,checking_available:true} : {jobs:[{id:'private-old-paper',name:'旧用户原卷',status:'done'}]}});
    await load;assert.equal(env.root.textContent,'');
    assert.doesNotMatch(env.node('pp-history-list').innerHTML,/旧用户原卷/);
});
test('entry exposes a direct upload flow and clearly blocks upload without a visual recognition service',async()=>{
    const env=environment(async url=>({ok:true,json:async()=>url.endsWith('/status') ? {vision_available:false,checking_available:false,reason:'尚未配置视觉模型'} : {jobs:[]}}));
    await env.context.window.PersonalPaperUI.load();
    assert.match(env.root.innerHTML,/上传并识别/);assert.match(env.root.innerHTML,/不需要先建考试或填写学号/);
    assert.match(env.node('pp-capability').textContent,/尚不能自动识题/);
    assert.match(env.node('pp-capability').textContent,/尚未配置视觉模型/);
});
