'use strict';
const {test}=require('node:test'),assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const frame=(event,data)=>new TextEncoder().encode(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`);
const tick=()=>new Promise(resolve=>setImmediate(resolve));
function setup({realVoice=false,deferSpeechStart=false,deferMedia=false,avatar=false,avatarProfile=null,
    avatarFeatures=null,avatarMotion=null,avatarPrepare=null,sessions=[],sessionDetails={}}={}) {
    const elements=new Map(),listeners=new Map(),events=[],turns=[],cancels=[],utterances=[],controllers=[],voiceActions=[];
    const avatarParts=[],avatarActions=[],avatarPreparations=[];
    class Element {
        constructor(){this.value='';this.style={};this.children=[];this.checked=false;this.hidden=false;this.disabled=false;
            const names=new Set(['active']);this.classList={add:x=>names.add(x),remove:x=>names.delete(x),contains:x=>names.has(x)};}
        append(...items){this.children.push(...items);} replaceChildren(...items){this.children=items;}
        setAttribute(){} addEventListener(){} focus(){} scrollIntoView(){} click(){return this.onclick?.();}
    }
    const document={hidden:false,getElementById:id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);},
        createElement:()=>new Element(),createTextNode:text=>({textContent:text}),addEventListener:(type,fn)=>listeners.set('doc:'+type,fn)};
    const speech={cancel(){},getVoices:()=>[{lang:'zh-CN'}],speak(utterance){voiceActions.push(['speak',utterance.text]);utterances.push(utterance);if(!deferSpeechStart)utterance.onstart?.();}};
    let voiceCallbacks;
    let voice={enabled:false,mode:'speaker',async enable(){voiceActions.push(['enable']);this.enabled=true;voiceCallbacks.onState({enabled:true,listening:true});return true;},
        disable(){this.enabled=false;voiceCallbacks?.onState({enabled:false,listening:false});},reset(){},
        setMode(mode){this.mode=mode;voiceActions.push(['mode',mode]);},
        setTeacherSpeaking(value){voiceActions.push(['teacher',value]);}};
    const window={speechSynthesis:speech,RealtimeVoice:{create(options){voiceCallbacks=options;return voice;}},initTutorTab(){},
        addEventListener(type,fn){listeners.set(type,fn);},dispatchEvent(event){events.push(event.detail);listeners.get(event.type)?.(event);}};
    if(avatar)window.LocalAvatar={create(){return {
        connected:false,
        async connect(){this.connected=true;return this.snapshot();},
        snapshot(){return {connected:this.connected,connecting:false,...(avatarProfile?{profile:{...avatarProfile}}:{}),
            ...(avatarFeatures?{features:{...avatarFeatures}}:{}),...(avatarMotion?{motion:avatarMotion}:{})};},
        async interrupt(){avatarActions.push('interrupt');},
        async destroy(){this.connected=false;avatarActions.push('destroy');},
        async speak(part){avatarParts.push(part);avatarActions.push('speak');},
        async prepare(part){avatarPreparations.push(part);avatarActions.push('prepare');return avatarPrepare?avatarPrepare(part):{ok:true};}
    };}};
    let now=100000,timerId=0,rms=0,resolveMedia;const timers=new Map(),recognitions=[];
    const schedule=(fn,delay,interval=false)=>{const id=++timerId;timers.set(id,{fn,at:now+delay,delay,interval});return id;};
    function advance(ms) {
        const target=now+ms;let remaining=100000;
        while(remaining--) {
            const next=[...timers.entries()].filter(([,item])=>item.at<=target).sort((a,b)=>a[1].at-b[1].at)[0];
            if(!next)break;
            const [id,item]=next;now=item.at;if(item.interval)item.at+=item.delay;else timers.delete(id);item.fn();
        }
        if(remaining<0)throw new Error('Runaway fixture timers');now=target;
    }
    if(realVoice) {
        class Recognition {
            constructor(){this.aborts=0;recognitions.push(this);}start(){this.onstart?.();}abort(){this.aborts++;}stop(){}
            result(text) {const item=[{transcript:text}];item.isFinal=true;this.onresult?.({resultIndex:0,results:[item]});}
        }
        window.SpeechRecognition=Recognition;
        window.AudioContext=class{
            createMediaStreamSource(){return {connect(){},disconnect(){}};}
            createAnalyser(){return {getFloatTimeDomainData(buffer){buffer.fill(rms);},disconnect(){}};}
            close(){return Promise.resolve();}
        };
        const stream={getTracks:()=>[{stop(){}}]};
        window.navigator={mediaDevices:{getUserMedia:async()=>deferMedia?new Promise(resolve=>{resolveMedia=()=>resolve(stream);}):stream}};
        window.setTimeout=(fn,delay)=>schedule(fn,delay);window.clearTimeout=id=>timers.delete(id);
        window.setInterval=(fn,delay)=>schedule(fn,delay,true);window.clearInterval=id=>timers.delete(id);
    }
    function streamTurn(signal,message) {
        const queue=[];let waiter=null,aborted=false,cancelled=false;
        const abort=()=>{aborted=true;if(waiter){waiter.reject(new DOMException('Abort','AbortError'));waiter=null;}};
        signal.addEventListener('abort',abort,{once:true});
        const turn={message,signal,push(type,data){const value=frame(type,data);if(waiter){waiter.resolve({value,done:false});waiter=null;}else queue.push(value);},
            get cancelled(){return cancelled;}};
        turns.push(turn);
        return {ok:true,headers:new Headers({'content-type':'text/event-stream'}),body:{getReader:()=>({
            read(){if(aborted)return Promise.reject(new DOMException('Abort','AbortError'));if(queue.length)return Promise.resolve({value:queue.shift(),done:false});return new Promise((resolve,reject)=>{waiter={resolve,reject};});},
            async cancel(){cancelled=true;signal.removeEventListener('abort',abort);},releaseLock(){}
        })}};
    }
    const data={session_id:'synthetic-session',evidence:{question_text:'循环边界题',student_answer:'i<=n',reference_answer:'i<n',kp_ids:[]},
        script:{source:'llm',steps:[{type:'concept',script:'第一句。第二句。'},{type:'example',script:'后续步骤。'}]},exercises:[]};
    const requests=[];let explainImpl=async()=>({ok:true,json:async()=>data});
    const fetch=async(url,options={})=>{
        requests.push({url,options});
        if(url.endsWith('/explain'))return explainImpl(url,options);
        if(url.endsWith('/sessions'))return {ok:true,json:async()=>({sessions})};
        if(url.endsWith('/status'))return {ok:true,json:async()=>({vision_available:false,llm_available:false,can_configure:false})};
        const sessionId=url.match(/\/sessions\/([^/]+)$/)?.[1];
        if(sessionId && sessionDetails[sessionId]) {
            const detail=sessionDetails[sessionId];
            return typeof detail==='function'?detail(url,options):{ok:true,json:async()=>detail};
        }
        if(url.endsWith('/messages/cancel')){cancels.push(JSON.parse(options.body));return {ok:true,json:async()=>({cancelled:true})};}
        if(url.endsWith('/messages/stream'))return streamTurn(options.signal,JSON.parse(options.body));
        throw new Error('Unexpected fixture endpoint');
    };
    const tutorState={voiceOn:false,steps:[],exercises:[],currentStep:0};
    const context={window,document,fetch,tutorState,API_BASE:'',localStorage:{getItem:()=>null},currentStudentId:()=>null,
        stepTypeLabel:x=>x,crypto:require('node:crypto').webcrypto,AbortController,TextDecoder,TextEncoder,Uint8Array,DOMException,
        CustomEvent:class{constructor(type,options){this.type=type;this.detail=options.detail;}},
        SpeechSynthesisUtterance:class{constructor(text){this.text=text;}},MutationObserver:class{observe(){}},URL};
    vm.createContext(context);
    if(realVoice) {
        context.Date={now:()=>now};
        vm.runInContext(fs.readFileSync(path.join(__dirname,'../../frontend/js/realtime-voice.js'),'utf8'),context);
        const create=window.RealtimeVoice.create;
        window.RealtimeVoice.create=options=>{voiceCallbacks=options;voice=create(options);return voice;};
    }
    for(const file of ['tutor-speech.js','tutor-realtime-core.js','tutor-classroom.js'])vm.runInContext(fs.readFileSync(path.join(__dirname,'../../frontend/js',file),'utf8'),context);
    // In a browser these window properties are global identifiers. The VM's
    // separate window object must bridge them too, rather than silently failing
    // generation before its ready event and default-entry hook are reached.
    context.tutorRenderStepsNav=window.tutorRenderStepsNav;
    context.tutorRenderValidation=window.tutorRenderValidation;
    return {window,document,classroom:window.TutorClassroom,tutorState,turns,cancels,utterances,events,get voice(){return voice;},
        data,requests,setExplain:implementation=>{explainImpl=implementation;},
        avatarParts,avatarActions,avatarPreparations,
        advance,recognitions,timers,setRms:value=>{rms=value;},resolveMedia:()=>resolveMedia(),
        voiceActions,voiceCallbacks:()=>voiceCallbacks,elements,listeners,load:async()=>{document.getElementById('tutor-question-text').value='循环边界题';await window.tutorExplain();}};
}
function done(turn,text='新的解释。') {turn.push('done',{reply:{role:'assistant',source:'llm',message_id:turn.message.message_id,text}});}
const personalProfile={profile_id:'teacher_video_v1',voice:'personal-gpt-sovits',
    layout:'rgb-alpha-side-by-side-v1',width:540,height:720,frame_count:282,source_fps:25};
function defaultEntry(app,{fail=false}={}) {
    const calls=[];
    app.window.LiveLesson={openCurrent(options){
        calls.push({...options});
        if(fail)throw new Error('Synthetic dialog unavailable');
        app.classroom.end();
    }};
    return calls;
}
test('successful no-choice generation enters the new classroom once without speaking or enabling the microphone',async()=>{
    const app=setup(),entries=defaultEntry(app);
    await app.load();
    assert.deepEqual(entries,[{autoConnect:false,discussion:true}]);
    assert.equal(JSON.parse(app.requests.find(item=>item.url.endsWith('/explain')).options.body).options,null);
    assert.equal(app.document.getElementById('tutor-step-classroom').style.display,'none');
    assert.equal(app.document.getElementById('tutor-classroom-entry').hidden,false);
    assert.equal(app.tutorState.voiceOn,false);assert.equal(app.document.getElementById('tutor-auto-next').checked,false);
    assert.equal(app.classroom.snapshot().autoVoice,false);assert.equal(app.utterances.length,0);
    assert.equal(app.voiceActions.some(action=>action[0]==='enable'),false);assert.equal(app.recognitions.length,0);
});
test('personal paper request clears old manual evidence and opens only the selected saved job question',async()=>{
    const app=setup(),entries=defaultEntry(app);
    app.document.getElementById('tutor-question-text').value='旧题';
    app.document.getElementById('tutor-answer').value='旧答案';
    app.document.getElementById('tutor-reference').value='旧参考';
    app.document.getElementById('tutor-student-id').value='old-student';
    const result=await app.classroom.openPaperQuestion('job_'+'a'.repeat(24),'q001');
    const payload=JSON.parse(app.requests.find(item=>item.url.endsWith('/explain')).options.body);
    assert.equal(result.session_id,'synthetic-session');assert.equal(entries.length,0);
    assert.equal(payload.paper_check_job_id,'job_'+'a'.repeat(24));assert.equal(payload.source_question_id,'q001');
    assert.equal(payload.question_text,'');assert.equal(payload.student_answer,'');
    assert.equal(payload.reference_answer,null);assert.equal(payload.student_id,null);
    assert.equal(app.voiceActions.some(action=>action[0]==='enable'),false);
});

test('multiple-choice generation preserves answer options while choosing the new default entry',async()=>{
    const app=setup(),entries=defaultEntry(app);
    app.document.getElementById('tutor-options').value='A：i < 10\nB: i <= 10';
    await app.load();
    const payload=JSON.parse(app.requests.find(item=>item.url.endsWith('/explain')).options.body);
    assert.deepEqual(payload.options,{A:'i < 10',B:'i <= 10'});assert.equal(entries.length,1);
});
test('embedded question generation never reopens the active new classroom',async()=>{
    const app=setup(),entries=defaultEntry(app);
    const result=await app.classroom.openQuestion('synthetic-question','synthetic-student',null,'i <= 10',true);
    assert.equal(result.session_id,'synthetic-session');assert.equal(entries.length,0);
    const payload=JSON.parse(app.requests.find(item=>item.url.endsWith('/explain')).options.body);
    assert.equal(payload.source_question_id,'synthetic-question');assert.equal(payload.student_answer,'i <= 10');
    assert.equal(app.utterances.length,0);assert.equal(app.classroom.snapshot().autoVoice,false);
});
test('reset before a generation response prevents stale default classroom entry',async()=>{
    const app=setup(),entries=defaultEntry(app);let finish;
    app.setExplain(()=>new Promise(resolve=>{finish=resolve;}));
    const pending=app.load();await tick();app.classroom.reset();
    finish({ok:true,json:async()=>app.data});await pending;
    assert.equal(entries.length,0);assert.equal(app.classroom.snapshot().session,null);
    assert.equal(app.document.getElementById('tutor-step-classroom').style.display,'none');
    assert.equal(app.utterances.length,0);
});
test('failed initial generation does not enter a new classroom or start audio',async()=>{
    const app=setup(),entries=defaultEntry(app);
    app.setExplain(async()=>({ok:false,status:503,json:async()=>({detail:'Synthetic generation unavailable'})}));
    await app.load();
    assert.equal(entries.length,0);assert.equal(app.classroom.snapshot().session,null);
    assert.match(app.document.getElementById('tutor-photo-status').textContent,/生成失败/);
    assert.equal(app.utterances.length,0);assert.equal(app.voiceActions.some(action=>action[0]==='enable'),false);
});
test('history refresh is passive and explicitly restoring a selected history enters once',async()=>{
    const restored={id:'synthetic-restored',context:{question_text:'历史循环题',student_answer:'i<=n',reference_answer:'i<n',kp_ids:[],source_question_id:'synthetic-history-question'},
        script:{source:'local_rule',steps:[{type:'analysis',script:'这是保存的历史讲解。'}]},exercises:[],messages:[]};
    const app=setup({sessions:[{id:restored.id,question_text:restored.context.question_text,message_count:0}],sessionDetails:{[restored.id]:restored}});
    await app.load();const entries=defaultEntry(app);
    app.window.initTutorTab();await tick();assert.equal(entries.length,0);
    const select=app.document.getElementById('tutor-history').children.find(item=>typeof item.onchange==='function');
    assert.ok(select);select.value=restored.id;await select.onchange();
    assert.equal(entries.length,1);assert.equal(app.classroom.snapshot().session,restored.id);
    assert.equal(app.document.getElementById('tutor-step-classroom').style.display,'none');
    assert.equal(app.utterances.length,0);assert.equal(app.classroom.snapshot().autoVoice,false);
});
test('the newest selected history wins when an older restore responds last',async()=>{
    const old={id:'synthetic-history-old',context:{question_text:'旧历史题',kp_ids:[]},script:{source:'local_rule',steps:[]},exercises:[]};
    const latest={...old,id:'synthetic-history-latest',context:{question_text:'新历史题',kp_ids:[]}};let finishOld;
    const app=setup({sessions:[old,latest].map(item=>({id:item.id,question_text:item.context.question_text,message_count:0})),
        sessionDetails:{[old.id]:()=>new Promise(resolve=>{finishOld=resolve;}),[latest.id]:latest}});
    await app.load();const entries=defaultEntry(app);
    const select=app.document.getElementById('tutor-history').children.find(item=>typeof item.onchange==='function');
    select.value=old.id;const first=select.onchange();await tick();
    select.value=latest.id;await select.onchange();finishOld({ok:true,json:async()=>old});await first;
    assert.equal(entries.length,1);assert.equal(app.classroom.snapshot().session,latest.id);
    assert.equal(app.classroom.snapshot().context.question_text,'新历史题');
});
test('a late older history failure cannot overwrite the newest restored classroom status',async()=>{
    const latest={id:'synthetic-history-latest',context:{question_text:'新历史题',kp_ids:[]},script:{source:'local_rule',steps:[]},exercises:[]};let rejectOld;
    const app=setup({sessions:[{id:'synthetic-history-old',question_text:'旧历史题',message_count:0},
        {id:latest.id,question_text:latest.context.question_text,message_count:0}],
        sessionDetails:{'synthetic-history-old':()=>new Promise((resolve,reject)=>{rejectOld=reject;}),[latest.id]:latest}});
    await app.load();const entries=defaultEntry(app);
    const select=app.document.getElementById('tutor-history').children.find(item=>typeof item.onchange==='function');
    select.value='synthetic-history-old';const first=select.onchange();await tick();
    select.value=latest.id;await select.onchange();
    const restoredStatus=app.document.getElementById('tutor-chat-status').textContent;
    rejectOld(new Error('Synthetic obsolete failure'));await first;
    assert.equal(entries.length,1);assert.equal(app.classroom.snapshot().session,latest.id);
    assert.equal(app.document.getElementById('tutor-chat-status').textContent,restoredStatus);
});
test('manual regeneration supersedes a pending selected history restore',async()=>{
    const restored={id:'synthetic-history-stale',context:{question_text:'已被新生成替代的历史题',kp_ids:[]},script:{source:'local_rule',steps:[]},exercises:[]};let finishRestore;
    const app=setup({sessions:[{id:restored.id,question_text:restored.context.question_text,message_count:0}],
        sessionDetails:{[restored.id]:()=>new Promise(resolve=>{finishRestore=resolve;})}});
    await app.load();const entries=defaultEntry(app);
    const select=app.document.getElementById('tutor-history').children.find(item=>typeof item.onchange==='function');
    select.value=restored.id;const pending=select.onchange();await tick();
    app.document.getElementById('tutor-question-text').value='新生成循环题';
    await app.window.tutorExplain();finishRestore({ok:true,json:async()=>restored});await pending;
    assert.equal(entries.length,1);assert.equal(app.classroom.snapshot().session,'synthetic-session');
    assert.equal(app.classroom.snapshot().context.question_text,'循环边界题');
    const generated=app.requests.filter(item=>item.url.endsWith('/explain')).at(-1);
    assert.equal(JSON.parse(generated.options.body).question_text,'新生成循环题');
    assert.equal(app.utterances.length,0);assert.equal(app.classroom.snapshot().autoVoice,false);
});
test('new default entry does not inherit active narration or automatic listening from the previous lesson',async()=>{
    const app=setup();await app.load();app.classroom.play();await app.classroom.toggleAutoVoice();
    const speechCount=app.utterances.length,enableCount=app.voiceActions.filter(action=>action[0]==='enable').length;
    const entries=defaultEntry(app);await app.load();
    assert.equal(entries.length,1);assert.equal(app.utterances.length,speechCount);
    assert.equal(app.voiceActions.filter(action=>action[0]==='enable').length,enableCount);
    assert.equal(app.tutorState.voiceOn,false);assert.equal(app.classroom.snapshot().autoVoice,false);
    assert.equal(app.document.getElementById('tutor-auto-next').checked,false);
});
test('missing new classroom script keeps the existing readable fallback available',async()=>{
    const app=setup();await app.load();
    assert.equal(app.classroom.snapshot().session,'synthetic-session');
    assert.equal(app.document.getElementById('tutor-step-classroom').style.display,'block');
    assert.equal(app.document.getElementById('tutor-classroom-entry').hidden,true);
    assert.equal(app.utterances.length,0);
});
test('a failed new dialog leaves generated text available with a clear recovery message',async()=>{
    const app=setup(),entries=defaultEntry(app,{fail:true});await app.load();
    assert.equal(entries.length,1);assert.equal(app.classroom.snapshot().session,'synthetic-session');
    assert.equal(app.document.getElementById('tutor-step-classroom').style.display,'block');
    assert.match(app.document.getElementById('tutor-photo-status').textContent,/新版课堂暂未打开/);
    assert.equal(app.utterances.length,0);assert.equal(app.classroom.snapshot().autoVoice,false);
});
test('streamed answer includes actual playback location and speaks completed sentences before done',async()=>{
    const app=setup();await app.load();app.classroom.play();
    app.utterances[0].onend();assert.equal(app.classroom.snapshot().playback.spoken_chars,4);
    const pending=app.classroom.ask('这里为什么不对？');await tick();
    const turn=app.turns[0];assert.equal(turn.message.playback.spoken_chars,4);assert.equal(turn.message.playback.step_index,0);
    turn.push('delta',{text:'另一种'});await tick();assert.equal(app.utterances.length,2);
    turn.push('delta',{text:'解释。'});await tick();assert.equal(app.utterances.at(-1).text,'另一种解释。');
    done(turn,'另一种解释。');assert.equal((await pending).source,'llm');assert.equal(app.classroom.snapshot().messages.length,2);
});
test('a new question aborts old generation and no late old reply or speech is revived',async()=>{
    const app=setup();await app.load();const first=app.classroom.ask('第一问');await tick();
    app.turns[0].push('delta',{text:'旧的部分。'});await tick();
    const second=app.classroom.ask('第二问');await tick();assert.equal(app.turns[0].signal.aborted,true);
    assert.equal(app.cancels[0].message_id,app.turns[0].message.message_id);
    done(app.turns[0],'旧回答');done(app.turns[1],'新回答');
    assert.equal(await first,undefined);assert.equal((await second).text,'新回答');
    assert.equal(app.classroom.snapshot().messages.length,2);assert.equal(app.classroom.snapshot().messages[0].text,'第二问');
});
test('step navigation cancels in-flight followup and end closes automatic listening',async()=>{
    const app=setup();await app.load();assert.equal(await app.classroom.toggleAutoVoice(),true);
    const pending=app.classroom.ask('未完成问题');await tick();app.classroom.showStep(1);
    assert.equal(app.turns[0].signal.aborted,true);assert.equal(await pending,undefined);
    app.classroom.end();assert.equal(app.voice.enabled,false);assert.equal(app.classroom.snapshot().autoVoice,false);
});
test('heard questions submit automatically; late callback after end cannot submit',async()=>{
    const app=setup();await app.load();await app.classroom.toggleAutoVoice();
    app.voiceCallbacks().onSpeechStart();app.voiceCallbacks().onTranscript('为什么是这个边界？');await tick();
    assert.equal(app.turns[0].message.text,'为什么是这个边界？');assert.ok(app.events.some(event=>event.type==='dictation' && event.submitted));
    done(app.turns[0]);await tick();app.classroom.end();app.voiceCallbacks().onTranscript('迟到的识别');await tick();assert.equal(app.turns.length,1);
});
test('understood continuation uses model bridge then resumes the unfinished sentence, not the whole step',async()=>{
    const app=setup();await app.load();app.classroom.play();app.utterances[0].onend();
    const answer=app.classroom.ask('第二句不懂');await tick();done(app.turns[0]);await answer;
    app.utterances.at(-1).onend();
    const continuation=app.classroom.continueLesson();await tick();assert.equal(app.turns[1].message.intent,'continue');
    done(app.turns[1],'接着来看下一句。');await continuation;app.utterances.at(-1).onend();
    assert.equal(app.utterances.at(-1).text,'第二句。');assert.equal(app.classroom.snapshot().playback.step_index,0);
});
test('partial failure never becomes durable history and retries reuse the idempotency key',async()=>{
    const app=setup();await app.load();const first=app.classroom.ask('请解释');await tick();
    app.turns[0].push('delta',{text:'部分内容。'});app.turns[0].push('error',{message:'测试超时'});await first;
    assert.equal(app.classroom.snapshot().messages.length,0);assert.equal(app.classroom.snapshot().phase,'error');
    const retry=app.classroom.ask('请解释');await tick();assert.equal(app.turns[1].message.message_id,app.turns[0].message.message_id);
    done(app.turns[1]);await retry;assert.equal(app.classroom.snapshot().messages.length,2);
});
test('empty audio queue at done can synchronously resume without cancelling a completed bridge or overlaying it',async()=>{
    const app=setup();await app.load();app.classroom.play();app.utterances[0].onend();
    const answer=app.classroom.ask('解释第二句');await tick();done(app.turns[0]);await answer;app.utterances.at(-1).onend();
    const bridge=app.classroom.continueLesson();await tick();app.turns[1].push('delta',{text:'自然衔接。'});await tick();
    app.utterances.at(-1).onend();assert.equal(app.classroom.snapshot().phase,'thinking');
    const cancelledBefore=app.cancels.length;done(app.turns[1],'自然衔接。');await bridge;
    assert.equal(app.cancels.length,cancelledBefore);assert.equal(app.utterances.at(-1).text,'第二句。');
    const eventNames=app.events.map(event=>event.type);assert.ok(eventNames.lastIndexOf('step')>eventNames.lastIndexOf('reply'));
});
test('voice toggle preserves actual teacher speaking and turning listening off clears the listening state',async()=>{
    const app=setup();await app.load();app.classroom.play();await app.classroom.toggleAutoVoice();
    assert.equal(app.classroom.snapshot().phase,'speaking');app.classroom.interrupt();app.voiceCallbacks().onSpeechStart();
    assert.equal(app.classroom.snapshot().phase,'listening');await app.classroom.toggleAutoVoice();assert.equal(app.classroom.snapshot().phase,'idle');
});
test('speaker mode gates before speech and does not reopen recognition between queued sentences',async()=>{
    const app=setup();await app.load();await app.classroom.toggleAutoVoice();app.classroom.play();
    const firstSpeech=app.voiceActions.findLastIndex(action=>action[0]==='speak');
    assert.deepEqual(app.voiceActions[firstSpeech-1],['teacher',true]);
    app.voiceActions.length=0;app.utterances.at(-1).onend();
    assert.ok(app.voiceActions.some(action=>action[0]==='speak' && action[1]==='第二句。'));
    assert.equal(app.voiceActions.some(action=>action[0]==='teacher' && action[1]===false),false);
});
test('streaming speech keeps echo gate through network gaps and releases on complete or interrupt',async()=>{
    const app=setup();await app.load();await app.classroom.toggleAutoVoice();
    const pending=app.classroom.ask('解释一下');await tick();app.turns[0].push('delta',{text:'老师的回答。'});await tick();
    app.voiceActions.length=0;app.utterances.at(-1).onend();
    assert.equal(app.classroom.snapshot().phase,'thinking');assert.equal(app.voiceActions.length,0);
    // Enabling midway through a streaming gap must use started, not active.
    await app.classroom.toggleAutoVoice();app.voiceActions.length=0;await app.classroom.toggleAutoVoice();
    const enableIndex=app.voiceActions.findIndex(action=>action[0]==='enable');
    assert.deepEqual(app.voiceActions[enableIndex-1],['teacher',true]);
    done(app.turns[0],'老师的回答。');await pending;
    assert.deepEqual(app.voiceActions.at(-1),['teacher',false]);
    app.voiceActions.length=0;app.classroom.play();app.classroom.interrupt();
    assert.deepEqual(app.voiceActions.at(-1),['teacher',false]);
});
test('voice modes require an explicit valid choice and propagate to controller and snapshots',async()=>{
    const app=setup();await app.load();assert.equal(app.classroom.snapshot().voiceMode,'speaker');
    assert.equal(app.classroom.setVoiceMode('invalid'),false);assert.equal(app.classroom.snapshot().voiceMode,'speaker');
    app.classroom.setVoiceMode('headphones');await app.classroom.toggleAutoVoice();
    assert.equal(app.voice.mode,'headphones');assert.equal(app.classroom.snapshot().voiceMode,'headphones');
    app.classroom.setVoiceMode('speaker');assert.equal(app.voice.mode,'speaker');
    assert.ok(app.events.some(event=>event.type==='voice' && event.mode==='speaker'));
});
test('real voice integration: teacher audio, delayed ASR and sentence gaps cannot submit questions in speaker mode',async()=>{
    const app=setup({realVoice:true});await app.load();await app.classroom.toggleAutoVoice();
    const old=app.recognitions.at(-1),lateResult=old.onresult;
    app.classroom.play();app.setRms(0.3);app.advance(3000);
    const item=[{transcript:'第一句。第二句。'}];item.isFinal=true;lateResult({resultIndex:0,results:[item]});
    old.result('老师声音的另一个识别版本');app.advance(2000);
    assert.equal(app.turns.length,0);assert.equal(app.voice.state,'teacher-speaking');
    app.utterances.at(-1).onend();app.advance(1500);
    assert.equal(app.turns.length,0);assert.equal(app.recognitions.length,1);
    app.classroom.end();assert.equal(app.timers.size,0);
});
test('real voice integration: click-to-interrupt waits for echo tail then submits the student question',async()=>{
    const app=setup({realVoice:true});await app.load();app.classroom.play();await app.classroom.toggleAutoVoice();
    assert.equal(app.recognitions.length,0);app.classroom.interrupt();app.setRms(0);
    app.advance(799);assert.equal(app.recognitions.length,0);
    app.advance(1);assert.equal(app.voice.state,'listening');
    app.recognitions.at(-1).result('这里为什么不对？');app.advance(1200);await tick();
    assert.equal(app.turns.length,1);assert.equal(app.turns[0].message.text,'这里为什么不对？');
    done(app.turns[0]);await tick();app.classroom.end();assert.equal(app.timers.size,0);
});
test('real voice integration: streaming gap stays gated until final response ends',async()=>{
    const app=setup({realVoice:true});await app.load();await app.classroom.toggleAutoVoice();
    const pending=app.classroom.ask('为什么？');await tick();app.turns[0].push('delta',{text:'第一段回答。'});await tick();
    app.utterances.at(-1).onend();app.setRms(0.25);app.advance(5000);
    assert.equal(app.voice.state,'teacher-speaking');assert.equal(app.turns.length,1);
    done(app.turns[0],'第一段回答。');await pending;
    assert.equal(app.voice.state,'echo-guard');app.setRms(0);app.advance(800);assert.equal(app.voice.state,'listening');
    app.classroom.end();
});
test('real voice integration: explicit headphone mode still supports acoustic interruption and followup',async()=>{
    const app=setup({realVoice:true});await app.load();app.classroom.setVoiceMode('headphones');
    await app.classroom.toggleAutoVoice();app.classroom.play();const recognition=app.recognitions.at(-1);
    app.setRms(0.1);app.advance(250);assert.equal(app.classroom.snapshot().phase,'listening');
    recognition.result('我没听懂循环的条件');app.setRms(0);app.advance(1200);await tick();
    assert.equal(app.turns.length,1);assert.equal(app.turns[0].message.text,'我没听懂循环的条件');
    done(app.turns[0]);await tick();app.classroom.end();
});
test('real voice integration: delayed utterance start and pending microphone permission cannot race the teacher gate',async()=>{
    const app=setup({realVoice:true,deferSpeechStart:true,deferMedia:true});await app.load();
    const enabling=app.classroom.toggleAutoVoice();app.classroom.play();app.resolveMedia();await enabling;
    assert.equal(app.voice.state,'teacher-speaking');assert.equal(app.recognitions.length,0);
    app.utterances[0].onstart();app.setRms(0.4);app.advance(2000);assert.equal(app.turns.length,0);
    app.classroom.end();
});
test('real voice integration: automatic next step never reopens ASR until the entire narration ends',async()=>{
    const app=setup({realVoice:true});await app.load();app.classroom.play();await app.classroom.toggleAutoVoice();
    app.utterances[0].onend();app.advance(1000);app.utterances[1].onend();app.advance(1000);
    assert.equal(app.utterances[2].text,'后续步骤。');assert.equal(app.recognitions.length,0);
    assert.equal(app.voice.state,'teacher-speaking');app.utterances[2].onend();
    assert.equal(app.voice.state,'echo-guard');assert.notEqual(app.classroom.snapshot().phase,'listening');
    app.advance(800);assert.equal(app.recognitions.length,1);assert.equal(app.classroom.snapshot().phase,'listening');
    app.classroom.end();
});
test('real voice integration: interrupting silent thinking preserves the already-ready listening state',async()=>{
    const app=setup({realVoice:true});await app.load();await app.classroom.toggleAutoVoice();
    const pending=app.classroom.ask('请讲清楚');await tick();assert.equal(app.classroom.snapshot().phase,'thinking');
    app.classroom.interrupt();assert.equal(app.classroom.snapshot().phase,'listening');
    assert.equal(await pending,undefined);app.classroom.end();
});

test('both the prepared lesson and streamed dialogue speak division while keeping visual and saved notation',async()=>{
    const app=setup();await app.load();
    const lesson='先算 `25 / 3 = 8`。';app.tutorState.steps[0].script=lesson;app.classroom.play();
    assert.match(app.utterances.at(-1).text,/除以/);assert.doesNotMatch(app.utterances.at(-1).text,/\//);
    assert.equal(app.events.findLast(event=>event.type==='speaking').text,lesson);
    assert.equal(app.document.getElementById('tutor-subtitle').textContent,lesson);
    const pending=app.classroom.ask('斜杠是什么意思？');await tick();
    const spokenBefore=app.utterances.length,answer='再算 `25 / 3 = 8`。';
    app.turns[0].push('delta',{text:'再算 `25 /'});await tick();assert.equal(app.utterances.length,spokenBefore);
    app.turns[0].push('delta',{text:' 3 = 8`。'});await tick();
    assert.match(app.utterances.at(-1).text,/除以/);assert.doesNotMatch(app.utterances.at(-1).text,/\//);
    assert.equal(app.events.findLast(event=>event.type==='partial').text,answer);
    done(app.turns[0],answer);await pending;
    assert.equal(app.classroom.snapshot().messages[1].text,answer);
    assert.equal(app.events.findLast(event=>event.type==='reply').reply.text,answer);
});

test('expanded symbol boundaries map to raw playback offsets sent to the tutor',async()=>{
    const app=setup();await app.load();const raw='25 / 3 = 8。后续步骤。';
    app.tutorState.steps[0].script=raw;app.classroom.play();const utterance=app.utterances.at(-1);
    assert.match(utterance.text,/除以/);utterance.onboundary({charIndex:utterance.text.indexOf('3')});
    assert.equal(app.classroom.snapshot().playback.spoken_chars,raw.indexOf('3'));
    const pending=app.classroom.ask('刚才除以是什么意思？');await tick();
    assert.equal(app.turns[0].message.playback.spoken_chars,raw.indexOf('3'));
    done(app.turns[0]);await pending;
});

test('late speech boundaries from an already completed sentence cannot rewind playback',async()=>{
    const app=setup();await app.load();app.classroom.play();const first=app.utterances[0];first.onend();
    const position=app.classroom.snapshot().playback.spoken_chars;
    first.onboundary({charIndex:0});assert.equal(app.classroom.snapshot().playback.spoken_chars,position);
});

test('late speech callbacks during a streaming gap cannot cancel or revive a completed sentence',async()=>{
    const app=setup();await app.load();app.tutorState.voiceOn=true;
    const pending=app.classroom.ask('请分两步讲解除法');await tick();
    const turn=app.turns[0];turn.push('delta',{text:'先算 25 / 3。'});await tick();
    const first=app.utterances[0];first.onend();assert.equal(app.classroom.snapshot().phase,'thinking');
    first.onstart();first.onerror();first.onend();assert.equal(app.classroom.snapshot().phase,'thinking');
    turn.push('delta',{text:'再算 8 % 3。'});await tick();
    assert.equal(app.utterances.length,2);assert.match(app.utterances[1].text,/取余/);
    done(turn,'先算 25 / 3。再算 8 % 3。');await pending;
    assert.equal(app.classroom.snapshot().messages[1].text,'先算 25 / 3。再算 8 % 3。');
});

test('a multi-character operator split across response deltas is never spoken as separate symbols',async()=>{
    const app=setup();await app.load();app.tutorState.voiceOn=true;const pending=app.classroom.ask('解释不等于');await tick();
    app.turns[0].push('delta',{text:'比较 a !'});await tick();assert.equal(app.utterances.length,0);
    app.turns[0].push('delta',{text:'= b。'});await tick();
    assert.match(app.utterances.at(-1).text,/不等于/);
    assert.equal(app.events.findLast(event=>event.type==='speaking').text,'比较 a != b。');
    done(app.turns[0],'比较 a != b。');await pending;
});

test('fenced C response is spoken without the formatting or language tag and retains division',async()=>{
    const app=setup();await app.load();app.tutorState.voiceOn=true;const pending=app.classroom.ask('给一个除法表达式');await tick();
    const answer='```c\nint a = 25 / 3;\n```';app.turns[0].push('delta',{text:answer});await tick();
    done(app.turns[0],answer);await pending;
    assert.match(app.utterances.at(-1).text,/除以/);assert.doesNotMatch(app.utterances.at(-1).text,/```/);
    assert.equal(app.classroom.snapshot().messages[1].text,answer);
});

test('echo reference includes the actual spoken operator phrase, not only raw punctuation',async()=>{
    const app=setup();await app.load();await app.classroom.toggleAutoVoice();
    app.tutorState.steps[0].script='25 / 3 = 8。';app.classroom.play();
    assert.match(app.voiceCallbacks().getSpokenText(),/除以/);
    assert.match(app.voiceCallbacks().getSpokenText(),/25 \/ 3/);
});

test('missing symbol speech component is visible and never pretends that an unconverted lesson was played',async()=>{
    const app=setup();await app.load();delete app.window.TutorSpeech;app.classroom.play();
    assert.equal(app.utterances.length,0);assert.equal(app.classroom.snapshot().phase,'error');
    assert.match(app.document.getElementById('tutor-live-status').textContent,/符号朗读组件未加载/);
});

test('local avatar prepares already-complete lesson sentences as one raw-preserving group',async()=>{
    const app=setup({avatar:true});await app.load();await app.classroom.connectAvatar({});
    const raw='先算 `25 / 3 = 8`。\n\n再算 `8 % 3 = 2`。';
    app.tutorState.steps[0].script=raw;app.classroom.play();app.document.getElementById('tutor-auto-next').checked=false;
    assert.equal(app.avatarParts.length,1);assert.equal(app.utterances.length,0);
    assert.equal(app.avatarParts[0].text,app.window.TutorSpeech.prepare(raw).text);
    assert.match(app.avatarParts[0].text,/除以/);assert.match(app.avatarParts[0].text,/取余/);
    assert.equal(app.classroom.snapshot().playback.spoken_chars,0);
    app.avatarParts[0].onstart();assert.equal(app.events.findLast(event=>event.type==='speaking').text,raw);
    assert.equal(app.classroom.snapshot().playback.spoken_chars,0);
    app.avatarParts[0].onend();assert.equal(app.avatarParts.length,1);
    assert.equal(app.classroom.snapshot().playback.spoken_chars,raw.length);
    assert.equal(app.document.getElementById('tutor-subtitle').textContent,raw);
});

test('narration progress starts only when sound starts and advances from real UTF-16 source boundaries',async()=>{
    const app=setup({deferSpeechStart:true});await app.load();const raw='😀先算 `25 / 3 = 8`。第二句。';
    app.tutorState.steps[0].script=raw;app.classroom.play();app.document.getElementById('tutor-auto-next').checked=false;
    assert.equal(app.events.filter(event=>event.type==='narration-progress').length,0);
    const first=app.utterances[0];first.onstart();
    const start=app.events.findLast(event=>event.type==='narration-progress');
    assert.equal(start.phase,'speaking');
    const startEventIndex=app.events.indexOf(start);
    assert.equal(app.events[startEventIndex-1].type,'phase');assert.equal(app.events[startEventIndex-1].phase,'speaking');
    assert.equal(start.kind,'step');assert.equal(start.started_chars,raw.indexOf('。')+1);assert.equal(start.completed_chars,0);
    assert.equal(start.revealed_chars,0);
    assert.equal(start.raw_text,raw);assert.equal(start.step_index,0);assert.equal(start.source_start,0);
    first.onboundary({charIndex:first.text.indexOf('3')});
    const boundary=app.events.findLast(event=>event.type==='narration-progress');
    assert.equal(boundary.source_offset,raw.indexOf('3'));assert.equal(boundary.completed_chars,raw.indexOf('3'));
    assert.equal(boundary.revealed_chars,raw.indexOf('3'),'Unknown charLength reveals only the actual boundary start');
    assert.equal(boundary.started_chars,start.started_chars);assert.equal(boundary.epoch,start.epoch);
    first.onend();const end=app.events.findLast(event=>event.type==='narration-progress');
    assert.equal(end.event,'end');assert.equal(end.completed_chars,start.started_chars);
    assert.equal(end.sentence_index,0);assert.equal(end.started_chars,start.started_chars);
    assert.equal(end.revealed_chars,start.started_chars);
    app.utterances[1].onstart();assert.equal(app.classroom.snapshot().narration_progress.started_chars,raw.length);
    assert.equal(app.classroom.snapshot().narration_progress.revealed_chars,start.started_chars);
});

test('merged avatar starts one sentence and only actual mapped boundaries reveal the next one',async()=>{
    const app=setup({avatar:true});await app.load();await app.classroom.connectAvatar({});
    const raw='先算 `25 / 3`。\n\n再算 `8 % 3`。';app.tutorState.steps[0].script=raw;
    app.classroom.play();app.document.getElementById('tutor-auto-next').checked=false;
    assert.equal(app.avatarParts.length,1);const part=app.avatarParts[0];part.onstart();
    const start=app.classroom.snapshot().narration_progress;
    assert.equal(start.started_chars,raw.indexOf('。')+1);assert.equal(start.completed_chars,0);
    assert.equal(start.revealed_chars,0);
    part.onboundary({charIndex:part.text.indexOf('再'),charLength:1});
    const boundary=app.classroom.snapshot().narration_progress;
    assert.equal(boundary.started_chars,raw.length);assert.equal(boundary.completed_chars,raw.indexOf('再'));
    assert.equal(boundary.revealed_chars,raw.indexOf('再')+1);assert.equal(raw.slice(0,boundary.revealed_chars).endsWith('再'),true);
    assert.equal(app.classroom.snapshot().playback.spoken_chars,raw.indexOf('再'));
    part.onend();assert.equal(app.classroom.snapshot().narration_progress.completed_chars,raw.length);
    assert.equal(app.classroom.snapshot().narration_progress.revealed_chars,raw.length);
});

test('word lengths reveal the real source span while expanded symbols and UTF-16 remain exact',async()=>{
    const app=setup({avatar:true});await app.load();await app.classroom.connectAvatar({});
    const raw='😀先算 `25 / 3`。未来的第二句。';app.tutorState.steps[0].script=raw;app.classroom.play();
    app.document.getElementById('tutor-auto-next').checked=false;
    const part=app.avatarParts[0];part.onstart();assert.equal(app.classroom.snapshot().narration_progress.revealed_chars,0);
    part.onboundary({charIndex:part.text.indexOf('先'),charLength:1});
    assert.equal(app.classroom.snapshot().narration_progress.revealed_chars,raw.indexOf('先')+1);
    const operator=part.text.indexOf('除以');part.onboundary({charIndex:operator,charLength:1});
    assert.equal(app.classroom.snapshot().narration_progress.revealed_chars,raw.indexOf('/'));
    part.onboundary({charIndex:part.text.indexOf('3'),charLength:1});
    const progress=app.classroom.snapshot().narration_progress;
    assert.equal(progress.revealed_chars,raw.indexOf('3')+2,'The ignored closing Markdown delimiter is safely mapped');
    assert.equal(raw.slice(0,progress.revealed_chars).includes('未来'),false);
    part.onboundary({charIndex:0,charLength:1});assert.equal(app.classroom.snapshot().narration_progress.revealed_chars,progress.revealed_chars);
    part.onend();assert.equal(app.classroom.snapshot().narration_progress.revealed_chars,raw.length);
});

test('without word boundaries a browser sentence reveals only at its real end',async()=>{
    const app=setup({deferSpeechStart:true});await app.load();app.classroom.play();
    app.document.getElementById('tutor-auto-next').checked=false;
    const first=app.utterances[0];first.onstart();assert.equal(app.classroom.snapshot().narration_progress.revealed_chars,0);
    first.onend();assert.equal(app.classroom.snapshot().narration_progress.revealed_chars,4);
    app.utterances[1].onstart();assert.equal(app.classroom.snapshot().narration_progress.revealed_chars,4);
    app.utterances[1].onend();assert.equal(app.classroom.snapshot().narration_progress.revealed_chars,8);
});

test('sentence boundary lengths never reveal the sentence before its words start',async()=>{
    const app=setup({deferSpeechStart:true});await app.load();app.classroom.play();
    const first=app.utterances[0];first.onstart();
    first.onboundary({name:'sentence',charIndex:0,charLength:first.text.length});
    assert.equal(app.classroom.snapshot().narration_progress.revealed_chars,0);
    first.onboundary({name:'word',charIndex:0,charLength:1});
    assert.equal(app.classroom.snapshot().narration_progress.revealed_chars,1);
});

test('progress carries the reply turn and stale callbacks cannot advance a different narration',async()=>{
    const app=setup({avatar:true});await app.load();await app.classroom.connectAvatar({});app.classroom.play();
    const old=app.avatarParts[0];old.onstart();const previous=app.classroom.snapshot().narration_progress;
    const pending=app.classroom.ask('合成问题');await tick();const turn=app.turns[0];
    turn.push('delta',{text:'第一句。第二句。'});await tick();const current=app.avatarParts[1];current.onstart();
    const progress=app.classroom.snapshot().narration_progress;
    assert.equal(progress.kind,'reply');assert.equal(progress.message_id,turn.message.message_id);
    assert.ok(progress.narration_id>previous.narration_id);assert.equal(progress.raw_text,'第一句。第二句。');
    const count=app.events.filter(event=>event.type==='narration-progress').length;
    old.onboundary({charIndex:old.text.length});old.onend();
    assert.equal(app.events.filter(event=>event.type==='narration-progress').length,count);
    assert.equal(app.classroom.snapshot().narration_progress.narration_id,progress.narration_id);
    app.classroom.interrupt();current.onboundary({charIndex:4});assert.equal(app.classroom.snapshot().narration_progress,null);
    await pending;
});

test('local avatar source groups are bounded and interruption resumes the current group without guessing heard words',async()=>{
    const app=setup({avatar:true});await app.load();await app.classroom.connectAvatar({});
    const sentence='甲'.repeat(125)+'。',raw=sentence.repeat(4);
    app.tutorState.steps[0].script=raw;app.classroom.play();
    const first=app.avatarParts[0];assert.equal(first.text,sentence.repeat(2));
    first.onstart();first.onend();const second=app.avatarParts[1];
    assert.equal(second.text,sentence.repeat(2));assert.equal(app.classroom.snapshot().playback.spoken_chars,252);
    assert.equal(app.classroom.snapshot().playback.sentence_index,2);
    second.onstart();app.classroom.interrupt();
    second.onend();first.onstart();first.onerror();
    assert.equal(app.classroom.snapshot().playback.spoken_chars,252);assert.equal(app.classroom.snapshot().phase,'interrupted');
    await app.classroom.continueLesson();assert.equal(app.avatarParts.at(-1).text,second.text);
    assert.equal(app.classroom.snapshot().playback.spoken_chars,252);assert.equal(app.utterances.length,0);
});

test('local avatar groups also respect symbol-expanded soft limits, without truncating a complete sentence',async()=>{
    const app=setup({avatar:true});await app.load();await app.classroom.connectAvatar({});
    const sentence='a += 1；'.repeat(16)+'。';
    const expanded=app.window.TutorSpeech.prepare(sentence).text;
    assert.ok(expanded.length<=320 && expanded.length*2>320);
    app.tutorState.steps[0].script=sentence.repeat(2);app.classroom.play();
    assert.equal(app.avatarParts[0].text,expanded);app.avatarParts[0].onend();
    assert.equal(app.avatarParts[1].text,expanded);assert.equal(app.classroom.snapshot().playback.spoken_chars,sentence.length);
});

test('local avatar streaming starts the first complete sentence immediately and groups only the accumulated queue',async()=>{
    const app=setup({avatar:true});await app.load();await app.classroom.connectAvatar({});app.tutorState.voiceOn=true;
    const pending=app.classroom.ask('请连续解释');await tick();const turn=app.turns[0];
    turn.push('delta',{text:'先算 `25 /'});await tick();assert.equal(app.avatarParts.length,0);
    turn.push('delta',{text:' 3 = 8`。'});await tick();assert.equal(app.avatarParts.length,1);
    const first=app.avatarParts[0];assert.match(first.text,/除以/);first.onstart();
    turn.push('delta',{text:'再算 8 % 3。然后得到 a = 2。'});await tick();assert.equal(app.avatarParts.length,1);
    first.onend();assert.equal(app.avatarParts.length,2);
    const group='再算 8 % 3。然后得到 a = 2。';
    assert.equal(app.avatarParts[1].text,app.window.TutorSpeech.prepare(group).text);
    const raw='先算 `25 / 3 = 8`。'+group;done(turn,raw);await pending;
    assert.equal(app.classroom.snapshot().messages[1].text,raw);assert.equal(app.utterances.length,0);
    app.avatarParts[1].onend();assert.equal(app.avatarParts.length,2);
});

test('local avatar streaming does not await a future sentence or read an incomplete quoted span',async()=>{
    const app=setup({avatar:true});await app.load();await app.classroom.connectAvatar({});app.tutorState.voiceOn=true;
    const pending=app.classroom.ask('字符串为什么不同？');await tick();const turn=app.turns[0];
    turn.push('delta',{text:'第一句。字符串 "a !='});await tick();assert.equal(app.avatarParts.length,1);
    app.avatarParts[0].onend();assert.equal(app.classroom.snapshot().phase,'thinking');assert.equal(app.avatarParts.length,1);
    turn.push('delta',{text:' b" 不会执行比较。'});await tick();assert.equal(app.avatarParts.length,2);
    const raw='第一句。字符串 "a != b" 不会执行比较。';done(turn,raw);await pending;
    assert.equal(app.avatarParts[1].text,app.window.TutorSpeech.prepare('字符串 "a != b" 不会执行比较。').text);
    assert.equal(app.classroom.snapshot().messages[1].text,raw);
});

test('local avatar echo guard spans grouped utterances and their stream gaps',async()=>{
    const app=setup({avatar:true});await app.load();await app.classroom.connectAvatar({});await app.classroom.toggleAutoVoice();
    const pending=app.classroom.ask('再讲一下');await tick();const turn=app.turns[0];
    turn.push('delta',{text:'第一句。第二句。'});await tick();assert.equal(app.avatarParts.length,1);
    assert.deepEqual(app.voiceActions.at(-1),['teacher',true]);app.voiceActions.length=0;
    app.avatarParts[0].onend();assert.equal(app.voiceActions.length,0);
    turn.push('delta',{text:'第三句。第四句。'});await tick();assert.equal(app.avatarParts.length,2);
    assert.equal(app.voiceActions.some(action=>action[0]==='teacher' && !action[1]),false);
    done(turn,'第一句。第二句。第三句。第四句。');await pending;
    app.avatarParts[1].onend();assert.deepEqual(app.voiceActions.at(-1),['teacher',false]);
});

test('a failed local-avatar streamed group stays temporary and obsolete callbacks cannot revive narration',async()=>{
    const app=setup({avatar:true});await app.load();await app.classroom.connectAvatar({});app.tutorState.voiceOn=true;
    const pending=app.classroom.ask('请解释');await tick();const turn=app.turns[0];
    turn.push('delta',{text:'临时第一句。临时第二句。'});await tick();const old=app.avatarParts[0];
    old.onstart();turn.push('error',{message:'合成流断开'});await pending;
    assert.equal(app.classroom.snapshot().phase,'error');assert.equal(app.classroom.snapshot().messages.length,0);
    old.onstart();old.onend();old.onerror();assert.equal(app.classroom.snapshot().phase,'error');
    assert.equal(app.avatarParts.length,1);assert.equal(app.utterances.length,0);
    const retry=app.classroom.ask('请解释');await tick();assert.equal(app.turns[1].message.message_id,turn.message.message_id);
    done(app.turns[1],'完整回答。');await retry;assert.equal(app.classroom.snapshot().messages.length,2);
});

test('local avatar keeps protected code intact beyond the soft limit but rejects the hard limit without truncation',async()=>{
    const app=setup({avatar:true});await app.load();await app.classroom.connectAvatar({});
    const protectedCode='`'+('a += 1;'.repeat(50))+'`。';
    app.tutorState.steps[0].script=protectedCode;app.classroom.play();
    assert.equal(app.avatarParts.length,1);assert.equal(app.avatarParts[0].text,app.window.TutorSpeech.prepare(protectedCode).text);
    const excessive='`'+('a += 1;'.repeat(500))+'`。';
    assert.ok(app.window.TutorSpeech.prepare(excessive).text.length>4000);
    app.tutorState.steps[0].script=excessive;app.classroom.play();
    assert.equal(app.avatarParts.length,1);assert.equal(app.classroom.snapshot().phase,'error');assert.equal(app.utterances.length,0);
    assert.equal(app.classroom.snapshot().playback.spoken_chars,0);
    assert.equal(app.document.getElementById('tutor-subtitle').textContent,excessive);
});

test('personal voice uses a shorter first raw group and bounded larger following groups',async()=>{
    const app=setup({avatar:true,avatarProfile:personalProfile});await app.load();await app.classroom.connectAvatar({});
    const sentence='甲'.repeat(19)+'。',raw=sentence.repeat(12);
    app.tutorState.steps[0].script=raw;app.classroom.play();app.document.getElementById('tutor-auto-next').checked=false;
    assert.equal(app.avatarParts[0].text,sentence);
    assert.equal(app.classroom.snapshot().playback.spoken_chars,0);
    app.avatarParts[0].onstart();app.avatarParts[0].onend();
    assert.equal(app.avatarParts[1].text,sentence.repeat(9));
    assert.equal(app.classroom.snapshot().playback.spoken_chars,sentence.length);
    app.avatarParts[1].onstart();app.avatarParts[1].onend();
    assert.equal(app.avatarParts[2].text,sentence.repeat(2));
    app.avatarParts[2].onstart();app.avatarParts[2].onend();
    assert.equal(app.classroom.snapshot().playback.spoken_chars,raw.length);
    assert.equal(app.avatarParts.map(part=>part.text).join(''),raw);
    assert.equal(app.utterances.length,0);
});

test('personal voice group limits account for expanded operators without changing the source',async()=>{
    const app=setup({avatar:true,avatarProfile:personalProfile});await app.load();await app.classroom.connectAvatar({});
    const sentence='a^b^c^d^e。',raw=sentence.repeat(4);
    const expanded=app.window.TutorSpeech.prepare(sentence).text;
    assert.ok(sentence.length*2<=32,'The source limit alone would allow two sentences');
    assert.ok(expanded.length<=48 && expanded.length*2>48,'The first spoken limit separates the sentences');
    assert.ok(expanded.length*3<=96,'The following spoken limit can group three complete sentences');
    app.tutorState.steps[0].script=raw;app.classroom.play();app.document.getElementById('tutor-auto-next').checked=false;
    assert.equal(app.avatarParts[0].text,expanded);
    app.avatarParts[0].onstart();app.avatarParts[0].onend();
    assert.equal(app.avatarParts[1].text,app.window.TutorSpeech.prepare(sentence.repeat(3)).text);
    assert.match(app.avatarParts[1].text,/按位异或/);
    app.avatarParts[1].onstart();app.avatarParts[1].onend();
    assert.equal(app.classroom.snapshot().playback.spoken_chars,raw.length);
    assert.equal(app.document.getElementById('tutor-subtitle').textContent,raw);
});

test('personal voice keeps an indivisible code span beyond soft limits and still rejects the hard limit',async()=>{
    const app=setup({avatar:true,avatarProfile:personalProfile});await app.load();await app.classroom.connectAvatar({});
    const code='`'+('a += 1;'.repeat(50))+'`。';
    const expanded=app.window.TutorSpeech.prepare(code).text;
    assert.ok(code.length>32 && expanded.length>48 && expanded.length<=4000);
    app.tutorState.steps[0].script=code;app.classroom.play();
    assert.equal(app.avatarParts.length,1);assert.equal(app.avatarParts[0].text,expanded);
    const excessive='`'+('a += 1;'.repeat(500))+'`。';
    assert.ok(app.window.TutorSpeech.prepare(excessive).text.length>4000);
    app.tutorState.steps[0].script=excessive;app.classroom.play();
    assert.equal(app.avatarParts.length,1);assert.equal(app.classroom.snapshot().phase,'error');
    assert.equal(app.classroom.snapshot().playback.spoken_chars,0);assert.equal(app.utterances.length,0);
});

test('personal voice starts a complete streaming sentence without waiting for future text',async()=>{
    const app=setup({avatar:true,avatarProfile:personalProfile});await app.load();await app.classroom.connectAvatar({});
    app.tutorState.voiceOn=true;const pending=app.classroom.ask('请说明计算过程');await tick();const turn=app.turns[0];
    turn.push('delta',{text:'先算 `25 /'});await tick();assert.equal(app.avatarParts.length,0);
    turn.push('delta',{text:' 3 = 8`。'});await tick();assert.equal(app.avatarParts.length,1);
    const first=app.avatarParts[0];assert.match(first.text,/除以/);first.onstart();
    first.onend();assert.equal(app.classroom.snapshot().phase,'thinking');
    turn.push('delta',{text:'再算 `8 % 3 = 2`。'});await tick();assert.equal(app.avatarParts.length,2);
    assert.match(app.avatarParts[1].text,/取余/);
    const raw='先算 `25 / 3 = 8`。再算 `8 % 3 = 2`。';done(turn,raw);await pending;
    assert.equal(app.classroom.snapshot().messages[1].text,raw);assert.equal(app.utterances.length,0);
});

test('personal voice reveals mapped raw text at genuine sentence ends, not at group start',async()=>{
    const app=setup({avatar:true,avatarProfile:personalProfile});await app.load();await app.classroom.connectAvatar({});
    const first='先算 `25 / 3`。',second='再算 `8 % 3`。',raw=first+second;
    app.tutorState.steps[0].script=raw;app.classroom.play();app.document.getElementById('tutor-auto-next').checked=false;
    const part=app.avatarParts[0];part.onstart();
    assert.equal(app.classroom.snapshot().narration_progress.revealed_chars,0);
    const firstEnd=app.window.TutorSpeech.prepare(first).text.length;
    part.onboundary({name:'sentence-end',charIndex:firstEnd,charLength:0});
    const progress=app.classroom.snapshot().narration_progress;
    assert.equal(progress.completed_chars,first.length);assert.equal(progress.revealed_chars,first.length);
    assert.equal(raw.slice(0,progress.revealed_chars),first);
    assert.equal(app.classroom.snapshot().playback.spoken_chars,first.length);
    part.onend();
    if(app.avatarParts.length>1){app.avatarParts[1].onstart();app.avatarParts[1].onend();}
    assert.equal(app.classroom.snapshot().narration_progress.revealed_chars,raw.length);
});

test('real personal phrase starts supply a caption without revealing future whiteboard text',async()=>{
    const app=setup({avatar:true,avatarProfile:personalProfile});await app.load();await app.classroom.connectAvatar({});
    const raw='先算 `25 / 3`。';app.tutorState.steps[0].script=raw;app.classroom.play();
    app.document.getElementById('tutor-auto-next').checked=false;
    const part=app.avatarParts[0];part.onstart();
    part.onboundary({name:'phrase-start',charIndex:0,charEnd:part.text.length,charLength:0});
    let progress=app.classroom.snapshot().narration_progress;
    assert.equal(progress.revealed_chars,0);assert.equal(progress.caption_start,0);
    assert.equal(progress.caption_end,raw.length);assert.equal(progress.boundary_name,'phrase-start');
    part.onboundary({name:'phrase-end',charIndex:part.text.length,charLength:0});
    progress=app.classroom.snapshot().narration_progress;
    assert.equal(progress.revealed_chars,raw.length);assert.equal(progress.boundary_name,'phrase-end');
    assert.equal(progress.caption_start,undefined);app.classroom.interrupt();
    part.onboundary({name:'phrase-start',charIndex:0,charEnd:part.text.length,charLength:0});
    assert.equal(app.classroom.snapshot().narration_progress,null);
});

test('silent prefetch freezes one complete queued group after real start without revealing it',async()=>{
    const app=setup({avatar:true,avatarProfile:personalProfile,avatarFeatures:{prepare_next_pcm:true}});
    await app.load();await app.classroom.connectAvatar({});
    const sentence='甲'.repeat(19)+'。',raw=sentence.repeat(12);
    app.tutorState.steps[0].script=raw;app.classroom.play();app.document.getElementById('tutor-auto-next').checked=false;
    assert.equal(app.avatarPreparations.length,0);const first=app.avatarParts[0];first.onstart();
    assert.equal(app.avatarPreparations.length,1);assert.equal(app.avatarPreparations[0].text,sentence.repeat(9));
    assert.equal(app.avatarParts.length,1);assert.equal(app.classroom.snapshot().playback.spoken_chars,0);
    assert.equal(app.classroom.snapshot().narration_progress.revealed_chars,0);
    const progressCount=app.events.filter(event=>event.type==='narration-progress').length;first.onstart();
    assert.equal(app.avatarPreparations.length,1);assert.equal(app.events.filter(event=>event.type==='narration-progress').length,progressCount+1);
    first.onend();assert.equal(app.avatarParts[1].utterance_id,app.avatarPreparations[0].utterance_id);
    assert.equal(app.avatarParts[1].text,app.avatarPreparations[0].text);assert.equal(app.avatarPreparations.length,1);
    app.avatarParts[1].onstart();assert.equal(app.avatarPreparations.length,2);
    assert.equal(app.avatarPreparations[1].text,sentence.repeat(2));app.classroom.interrupt();
});

test('streaming prefetch accepts complete later sentences but never an unfinished quote or code span',async()=>{
    const app=setup({avatar:true,avatarFeatures:{prepare_next_pcm:true}});await app.load();await app.classroom.connectAvatar({});
    app.tutorState.voiceOn=true;const pending=app.classroom.ask('继续解释');await tick();const turn=app.turns[0];
    turn.push('delta',{text:'当前句。'});await tick();const first=app.avatarParts[0];first.onstart();
    assert.equal(app.avatarPreparations.length,0);
    turn.push('delta',{text:'下一句 `25 /'});await tick();assert.equal(app.avatarPreparations.length,0);
    turn.push('delta',{text:' 3`。再后面'});await tick();assert.equal(app.avatarPreparations.length,1);
    assert.equal(app.avatarPreparations[0].text,app.window.TutorSpeech.prepare('下一句 `25 / 3`。').text);
    turn.push('delta',{text:'的话。'});await tick();assert.equal(app.avatarPreparations.length,1);
    assert.equal(app.classroom.snapshot().narration_progress.revealed_chars,0);
    first.onend();assert.equal(app.avatarParts[1].utterance_id,app.avatarPreparations[0].utterance_id);
    app.avatarParts[1].onstart();assert.equal(app.avatarPreparations.length,2);
    app.classroom.interrupt();await pending;
});

test('automatic step handoff preserves the prepared ID and never interrupts before its confirmed end',async()=>{
    const app=setup({avatar:true,avatarFeatures:{prepare_next_pcm:true}});await app.load();await app.classroom.connectAvatar({});
    app.classroom.play();const first=app.avatarParts[0],interrupts=app.avatarActions.filter(action=>action==='interrupt').length;
    const narration=app.classroom.snapshot().narration_id;first.onstart();
    assert.equal(app.avatarPreparations.length,1);assert.equal(app.avatarPreparations[0].text,'后续步骤。');
    assert.equal(app.tutorState.currentStep,0);assert.equal(app.document.getElementById('tutor-subtitle').textContent,'第一句。第二句。');
    assert.equal(app.avatarParts.length,1);app.voiceActions.length=0;first.onend();
    assert.equal(app.tutorState.currentStep,1);assert.equal(app.avatarParts.length,2);
    assert.equal(app.avatarParts[1].utterance_id,app.avatarPreparations[0].utterance_id);
    assert.ok(app.classroom.snapshot().narration_id>narration);
    assert.equal(app.avatarActions.filter(action=>action==='interrupt').length,interrupts);
    assert.equal(app.voiceActions.some(action=>action[0]==='teacher' && !action[1]),false);
    assert.equal(app.classroom.snapshot().playback.spoken_chars,0);
    assert.equal(app.classroom.snapshot().narration_progress,null);
    app.avatarParts[1].onstart();
    assert.equal(app.classroom.snapshot().narration_progress.revealed_chars,0);
    assert.equal(app.classroom.snapshot().narration_progress.completed_chars,0);
    assert.ok(app.classroom.snapshot().narration_progress.narration_id>narration);
    assert.equal(app.classroom.snapshot().narration_progress.raw_text,'后续步骤。');
    app.avatarParts[1].onend();
    assert.equal(app.classroom.snapshot().playback.spoken_chars,'后续步骤。'.length);
});

test('personal automatic step prefetch uses a regular complete group and keeps real source progress',async()=>{
    const app=setup({avatar:true,avatarProfile:personalProfile,avatarFeatures:{prepare_next_pcm:true}});
    await app.load();await app.classroom.connectAvatar({});
    const sentence='甲'.repeat(19)+'。',raw=sentence.repeat(12);
    app.tutorState.steps[0].script=sentence;app.tutorState.steps[1].script=raw;app.classroom.play();
    const first=app.avatarParts[0];assert.equal(first.text,sentence);assert.equal(app.avatarPreparations.length,0);
    first.onstart();const prepared=app.avatarPreparations[0];
    assert.equal(prepared.text,sentence.repeat(9));assert.equal(app.avatarParts.length,1);
    assert.equal(app.tutorState.currentStep,0);assert.equal(app.classroom.snapshot().narration_progress.revealed_chars,0);
    first.onend();const continued=app.avatarParts[1];
    assert.equal(continued.utterance_id,prepared.utterance_id);assert.equal(continued.text,prepared.text);
    assert.equal(app.tutorState.currentStep,1);assert.equal(app.classroom.snapshot().playback.spoken_chars,0);
    continued.onstart();assert.equal(app.classroom.snapshot().narration_progress.source_end,sentence.length*9);
    assert.equal(app.classroom.snapshot().narration_progress.revealed_chars,0);
    assert.equal(app.avatarPreparations[1].text,sentence.repeat(3));
    continued.onboundary({name:'sentence-end',charIndex:sentence.length,charLength:0});
    assert.equal(app.classroom.snapshot().narration_progress.revealed_chars,sentence.length);
    continued.onend();assert.equal(app.classroom.snapshot().playback.spoken_chars,sentence.length*9);
    const tail=app.avatarParts[2];assert.equal(tail.utterance_id,app.avatarPreparations[1].utterance_id);
    tail.onstart();assert.equal(app.classroom.snapshot().narration_progress.source_start,sentence.length*9);
    tail.onend();assert.equal(app.classroom.snapshot().playback.spoken_chars,raw.length);
    assert.equal(app.avatarParts.slice(1).map(part=>part.text).join(''),raw);
    assert.equal(app.document.getElementById('tutor-subtitle').textContent,raw);
});

test('personal manual step navigation discards the larger automatic prefetch and starts with a short group',async()=>{
    const app=setup({avatar:true,avatarProfile:personalProfile,avatarFeatures:{prepare_next_pcm:true}});
    await app.load();await app.classroom.connectAvatar({});
    const sentence='甲'.repeat(19)+'。',raw=sentence.repeat(12);
    app.tutorState.steps[0].script=sentence;app.tutorState.steps[1].script=raw;app.classroom.play();
    const first=app.avatarParts[0];first.onstart();const prepared=app.avatarPreparations[0];
    assert.equal(prepared.text,sentence.repeat(9));app.classroom.showStep(1);
    const manual=app.avatarParts[1];assert.equal(manual.text,sentence);
    assert.notEqual(manual.utterance_id,prepared.utterance_id);assert.equal(app.classroom.snapshot().playback.spoken_chars,0);
    first.onend();assert.equal(app.avatarParts.length,2);assert.equal(app.classroom.snapshot().playback.spoken_chars,0);
    manual.onstart();assert.equal(app.avatarPreparations[1].text,sentence.repeat(9));
    assert.equal(app.classroom.snapshot().narration_progress.source_end,sentence.length);
    manual.onend();assert.equal(app.classroom.snapshot().playback.spoken_chars,sentence.length);
    app.avatarParts[2].onstart();assert.equal(app.avatarPreparations[2].text,sentence.repeat(2));
    app.avatarParts[2].onend();app.avatarParts[3].onstart();app.avatarParts[3].onend();
    assert.equal(app.classroom.snapshot().playback.spoken_chars,raw.length);
    assert.equal(app.avatarParts.slice(1).map(part=>part.text).join(''),raw);
    assert.equal(app.document.getElementById('tutor-subtitle').textContent,raw);
});

test('manual step navigation and disabling automatic next reject a prepared cross-step handoff',async()=>{
    for(const manual of [false,true]) {
        const app=setup({avatar:true,avatarFeatures:{prepare_next_pcm:true}});await app.load();await app.classroom.connectAvatar({});
        app.classroom.play();const first=app.avatarParts[0];first.onstart();const preparedId=app.avatarPreparations[0].utterance_id;
        if(manual)app.classroom.showStep(1);else app.document.getElementById('tutor-auto-next').checked=false;
        first.onend();
        if(manual) {
            assert.equal(app.tutorState.currentStep,1);assert.notEqual(app.avatarParts[1].utterance_id,preparedId);
            assert.equal(app.classroom.snapshot().playback.spoken_chars,0);
        } else {assert.equal(app.tutorState.currentStep,0);assert.equal(app.avatarParts.length,1);}
        app.classroom.interrupt();
    }
});

test('optional preparation failure leaves current speech and the later ordinary speech path usable',async()=>{
    const app=setup({avatar:true,avatarProfile:personalProfile,avatarFeatures:{prepare_next_pcm:true},
        avatarPrepare:()=>Promise.reject(new Error('synthetic optional preparation failure'))});
    await app.load();await app.classroom.connectAvatar({});
    const sentence='甲'.repeat(19)+'。';app.tutorState.steps[0].script=sentence.repeat(3);app.classroom.play();
    app.document.getElementById('tutor-auto-next').checked=false;const first=app.avatarParts[0];first.onstart();await tick();
    assert.equal(app.classroom.snapshot().phase,'speaking');assert.equal(app.tutorState.voiceOn,true);assert.equal(app.avatarParts.length,1);
    first.onend();assert.equal(app.avatarParts[1].text,sentence.repeat(2));assert.equal(app.classroom.snapshot().phase,'thinking');
    app.avatarParts[1].onstart();app.avatarParts[1].onend();assert.equal(app.classroom.snapshot().playback.spoken_chars,sentence.length*3);
});

test('step and spoken text select installed cues and ignore any generated gesture property',async()=>{
    const app=setup({avatar:true,avatarFeatures:{semantic_motion:true},
        avatarMotion:{available:['explain','compare','summary'],fallback:'stable-pose'}});
    await app.load();await app.classroom.connectAvatar({});
    app.tutorState.steps[0]={type:'analysis',script:'对比两个条件。',gesture:'invented'};app.classroom.play();
    assert.equal(app.avatarParts[0].gesture,'compare');
    app.tutorState.steps[0]={type:'summary',script:'结束本题。',gesture:'point_left'};app.classroom.play();
    assert.equal(app.avatarParts[1].gesture,'summary');
    app.tutorState.steps[0]={type:'concept',script:'注意循环边界。',gesture:'compare'};app.classroom.play();
    assert.equal(app.avatarParts[2].gesture,undefined);app.classroom.interrupt();
});
