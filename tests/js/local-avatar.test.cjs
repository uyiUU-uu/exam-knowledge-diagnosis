'use strict';
const {test}=require('node:test'),assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const tick=()=>new Promise(resolve=>setImmediate(resolve));
function deferred() {let resolve,reject;const promise=new Promise((a,b)=>{resolve=a;reject=b;});return {promise,resolve,reject};}
function fixture({ready=true,reason='本地服务未启动',playFailure=false,autoTracks=true,iceComplete=true,remoteFailure=false,
    healthProfile,answerProfile=healthProfile,healthFeatures,answerFeatures=healthFeatures,healthMotion,answerMotion=healthMotion}={}) {
    let now=100000,timerId=0,sessionId=0;
    const timers=new Map(),requests=[],states=[],peers=[],bindings=new Map(),handlers=new Map();
    const videoEvents=new Map();
    const video={muted:true,paused:true,currentTime:0,srcObject:null,plays:0,pauses:0,
        addEventListener(type,fn){if(!videoEvents.has(type))videoEvents.set(type,new Set());videoEvents.get(type).add(fn);},
        removeEventListener(type,fn){videoEvents.get(type)?.delete(fn);},
        dispatch(type){for(const fn of videoEvents.get(type) || [])fn();},
        play(){this.plays++;if(playFailure)return Promise.reject(new Error('synthetic autoplay rejection'));this.paused=false;this.dispatch('playing');return Promise.resolve();},
        pause(){this.pauses++;this.paused=true;}};
    class MediaStream {
        constructor(){this.tracks=[];}addTrack(track){this.tracks.push(track);}getTracks(){return this.tracks;}
    }
    class Peer {
        constructor(options){this.options=options;this.iceGatheringState=iceComplete?'complete':'gathering';this.connectionState='new';this.tracks=[];this.transceivers=[];this.events=new Map();this.closed=false;peers.push(this);}
        addTransceiver(kind,options){this.transceivers.push([kind,options]);}
        async createOffer(){return {type:'offer',sdp:'synthetic local offer'};}
        async setLocalDescription(value){this.localDescription=value;}
        async setRemoteDescription(value){if(remoteFailure)throw new Error('synthetic invalid SDP answer');this.remoteDescription=value;if(autoTracks)this.deliverTracks();}
        deliverTracks(){for(const kind of ['audio','video']) {const track={kind,stops:0,stop(){this.stops++;}};this.tracks.push(track);this.ontrack?.({track});}}
        addEventListener(type,fn){this.events.set(type,fn);}removeEventListener(type,fn){if(this.events.get(type)===fn)this.events.delete(type);}
        getReceivers(){return this.tracks.map(track=>({track}));}
        close(){this.closed=true;this.connectionState='closed';}
    }
    const window={RTCPeerConnection:Peer,MediaStream,crypto:require('node:crypto').webcrypto,
        setTimeout(fn,ms){const id=++timerId;timers.set(id,{fn,at:now+ms});return id;},clearTimeout(id){timers.delete(id);}};
    const context={window,Date:{now:()=>now},Promise,Set,Error};vm.createContext(context);
    vm.runInContext(fs.readFileSync(path.join(__dirname,'../../frontend/js/local-avatar.js'),'utf8'),context);
    async function request(route,options={}) {
        const body=options.body?JSON.parse(options.body):null;requests.push({route,body,keepalive:options.keepalive});
        if(handlers.has(route))return handlers.get(route)({route,body,options});
        if(route==='/avatar/capabilities')return {ready,reason,...(healthProfile!==undefined?{profile:healthProfile}:{}),
            ...(healthFeatures!==undefined?{features:healthFeatures}:{}),...(healthMotion!==undefined?{motion:healthMotion}:{})};
        if(route==='/avatar/connect') {
            const id='synthetic-avatar-'+(++sessionId);bindings.set(id,{generation:0,status:'idle',speaking:false,utterance_id:null,duration_ms:1000});
            return {avatar_session_id:id,generation:0,type:'answer',sdp:'synthetic local answer',
                ...(answerProfile!==undefined?{profile:answerProfile}:{}),...(answerFeatures!==undefined?{features:answerFeatures}:{}),
                ...(answerMotion!==undefined?{motion:answerMotion}:{})};
        }
        const match=/^\/avatar\/([^/]+)\/(status|speak|prepare|interrupt|close)$/.exec(route);
        assert.ok(match,'Unexpected synthetic route: '+route);
        const [,id,action]=match,state=bindings.get(id);
        if(action==='status')return {...state};
        if(action==='speak'){Object.assign(state,{generation:body.generation,utterance_id:body.utterance_id,status:'queued',speaking:false});return {accepted:true};}
        if(action==='prepare')return {ok:true};
        if(action==='interrupt'){Object.assign(state,{generation:body.generation,status:'idle',speaking:false});return {cancelled:true};}
        return {closed:true};
    }
    const client=window.LocalAvatar.create({video,request,onState:state=>states.push({...state})});
    async function advance(ms) {
        const target=now+ms;let remaining=10000;
        while(remaining--) {
            const next=[...timers.entries()].filter(([,item])=>item.at<=target).sort((a,b)=>a[1].at-b[1].at)[0];
            if(!next)break;const [id,item]=next;now=item.at;timers.delete(id);item.fn();await tick();
        }
        assert.ok(remaining>0,'Runaway synthetic timers');now=target;await tick();
    }
    const activeId=()=>Array.from(bindings.keys()).at(-1);
    return {context,window,video,videoEvents,client,requests,states,peers,bindings,handlers,timers,advance,
        activeId,setStatus(value,id=activeId()){Object.assign(bindings.get(id),value);},
        async connect(){await client.connect('synthetic-tutor-session');return activeId();}};
}
function callbacks() {
    const events=[];
    return {events,onstart:()=>events.push('start'),onend:()=>events.push('end'),onerror:()=>events.push('error')};
}

function personalProfile(extra={}) {
    return {profile_id:'teacher_video_v1',voice:'personal-gpt-sovits',layout:'rgb-alpha-side-by-side-v1',
        width:540,height:720,frame_count:280,source_fps:25,...extra};
}

test('optional features and installed semantic cues are whitelisted and detached from worker metadata',async()=>{
    const features={prepare_next_pcm:true,semantic_motion:true,private:'private-worker-data'};
    const motion={available:['explain','summary'],fallback:'stable-pose',path:'private-worker-path'};
    const app=fixture({healthFeatures:features,healthMotion:motion});await app.connect();
    const snapshot=app.client.snapshot();assert.equal(JSON.stringify(snapshot.features),JSON.stringify({prepare_next_pcm:true,semantic_motion:true}));
    assert.equal(JSON.stringify(snapshot.motion),JSON.stringify({available:['explain','summary'],fallback:'stable-pose'}));
    snapshot.motion.available.push('question');features.prepare_next_pcm=false;
    assert.equal(app.client.snapshot().features.prepare_next_pcm,true);assert.equal(app.client.snapshot().motion.available.length,2);
    assert.ok(!JSON.stringify(app.states).includes('private-worker'));await app.client.disconnect();
    assert.equal(app.client.snapshot().features,undefined);assert.equal(app.client.snapshot().motion,undefined);
});

test('next-PCM preparation stays silent and does not replace the current media clock or callbacks',async()=>{
    const app=fixture({healthFeatures:{prepare_next_pcm:true}});const id=await app.connect(),cb=callbacks();
    app.video.currentTime=10;await app.client.speak({text:'当前讲解。',utterance_id:'current',...cb});
    app.setStatus({status:'speaking',speaking:true,generation:0,utterance_id:'current',duration_ms:2000});await app.advance(20);
    const first=await app.client.prepare({text:'下一段。',utterance_id:'prepared'});
    await app.client.prepare({text:'下一段。',utterance_id:'prepared'});
    assert.equal(first.ok,true);assert.equal(app.requests.filter(item=>item.route.endsWith('/prepare')).length,1);
    assert.deepEqual(cb.events,['start']);assert.equal(app.video.muted,false);
    app.setStatus({status:'ended',speaking:false});app.video.currentTime=12;await app.advance(250);assert.deepEqual(cb.events,['start','end']);
    await app.client.speak({text:'下一段。',utterance_id:'prepared'});
    assert.equal(app.requests.findLast(item=>item.route.endsWith('/speak')).body.utterance_id,'prepared');
    await app.client.disconnect();
});

test('failed or unsupported optional preparation never disconnects audible speech',async()=>{
    const legacy=fixture();await legacy.connect();assert.equal((await legacy.client.prepare({text:'旧服务。',utterance_id:'legacy'})).ok,false);
    assert.equal(legacy.requests.some(item=>item.route.endsWith('/prepare')),false);await legacy.client.disconnect();
    const app=fixture({healthFeatures:{prepare_next_pcm:true}});const id=await app.connect(),cb=callbacks();
    await app.client.speak({text:'正在讲解。',utterance_id:'playing',...cb});
    app.setStatus({status:'speaking',speaking:true,generation:0,utterance_id:'playing',duration_ms:2000});await app.advance(20);
    app.handlers.set(`/avatar/${id}/prepare`,()=>{const error=new Error('synthetic timeout');error.status=503;throw error;});
    assert.equal((await app.client.prepare({text:'下一组。',utterance_id:'next'})).ok,false);
    assert.equal(app.requests.filter(item=>item.route.endsWith('/prepare')).length,2);
    assert.equal(app.client.connected,true);assert.equal(app.video.muted,false);assert.deepEqual(cb.events,['start']);
    await app.client.disconnect();
});

test('pending preparation cannot delay speak or retry after an interrupt or after its group is consumed',async()=>{
    const app=fixture({healthFeatures:{prepare_next_pcm:true}});const id=await app.connect(),pending=deferred();
    app.handlers.set(`/avatar/${id}/prepare`,()=>pending.promise);
    const preparation=app.client.prepare({text:'下一句。',utterance_id:'next'});
    assert.equal((await app.client.prepare({text:'另一个槽。',utterance_id:'other'})).busy,true);
    await app.client.speak({text:'下一句。',utterance_id:'next'});
    assert.equal(app.requests.findLast(item=>item.route.endsWith('/speak')).body.utterance_id,'next');
    await app.client.interrupt();pending.resolve({ok:true});assert.equal((await preparation).cancelled,true);
    assert.equal(app.requests.filter(item=>item.route.endsWith('/prepare')).length,1);await app.client.disconnect();
});

test('semantic speech sends only a cue installed by the local worker',async()=>{
    const app=fixture({healthFeatures:{semantic_motion:true},healthMotion:{available:['compare'],fallback:'stable-pose'}});
    await app.connect();await app.client.speak({text:'对比两种循环。',utterance_id:'compare',gesture:'compare'});
    assert.equal(app.requests.findLast(item=>item.route.endsWith('/speak')).body.gesture,'compare');
    await app.client.speak({text:'总结。',utterance_id:'summary',gesture:'summary'});
    assert.equal('gesture' in app.requests.findLast(item=>item.route.endsWith('/speak')).body,false);
    await app.client.disconnect();
});

test('malformed or changed optional worker metadata cannot enable preparation or custom motion',async()=>{
    for(const value of [{healthFeatures:{prepare_next_pcm:'yes'}},
        {healthMotion:{available:['invented-gesture'],fallback:'stable-pose'}},
        {healthFeatures:{prepare_next_pcm:true},answerFeatures:{prepare_next_pcm:false}}]) {
        const app=fixture(value);await assert.rejects(app.client.connect('synthetic-session'),/配置异常|能力在连接/);
        assert.equal(app.client.connected,false);assert.equal(app.requests.some(item=>item.route.endsWith('/prepare')),false);
    }
});

test('local profile from authenticated health and offer is sanitized, detached and removed on disconnect',async()=>{
    const input=personalProfile({path:'D:/synthetic-private-reference',reference_audio:'private-reference'});
    const app=fixture({healthProfile:input});await app.connect();
    assert.equal(JSON.stringify(app.client.snapshot().profile),JSON.stringify(personalProfile()));
    assert.ok(app.states.some(state=>state.profile?.layout==='rgb-alpha-side-by-side-v1' && state.connecting));
    input.width=240;const state=app.client.snapshot();state.profile.height=320;
    assert.equal(app.client.snapshot().profile.width,540);assert.equal(app.client.snapshot().profile.height,720);
    assert.ok(!JSON.stringify(app.states).includes('synthetic-private-reference'));
    assert.ok(!JSON.stringify(app.requests).includes('private-reference'));
    await app.client.disconnect();assert.equal(app.client.snapshot().profile,undefined);
});

test('malformed or odd profile metadata prevents creating peer media',async()=>{
    for(const extra of [{profile_id:[]},{voice:{}},{layout:[]},{width:541},{height:721},
        {frame_count:1},{frame_count:301},{source_fps:24},{width:true}]) {
        const app=fixture({healthProfile:personalProfile(extra)});
        await assert.rejects(app.client.connect('synthetic-session'),/配置异常/);
        assert.equal(app.peers.length,0);assert.equal(app.video.srcObject,null);assert.equal(app.timers.size,0);
        assert.equal(app.client.snapshot().profile,undefined);
    }
});

test('offer profile mismatch closes the new binding before setting remote media',async()=>{
    for(const answer of [null,personalProfile({voice:'windows'}),personalProfile({frame_count:279})]) {
        const app=fixture({healthProfile:personalProfile(),answerProfile:answer});
        await assert.rejects(app.client.connect('synthetic-session'),/连接中发生变化/);
        assert.equal(app.peers[0].closed,true);assert.equal(app.peers[0].remoteDescription,undefined);
        assert.equal(app.video.srcObject,null);assert.equal(app.video.muted,true);assert.equal(app.timers.size,0);
        assert.equal(app.client.snapshot().profile,undefined);
        assert.ok(app.requests.some(item=>item.route.endsWith('/close')));
    }
});

test('malformed offer descriptor closes its known binding without exposing private fields',async()=>{
    const app=fixture({healthProfile:personalProfile(),answerProfile:personalProfile({voice:'private-reference'})});
    await assert.rejects(app.client.connect('synthetic-session'),/配置异常/);
    assert.equal(app.peers[0].closed,true);assert.equal(app.video.srcObject,null);
    assert.ok(app.requests.some(item=>item.route.endsWith('/close')));
    assert.ok(!JSON.stringify(app.states).includes('private-reference'));
});

test('cancelling a personal-profile negotiation never publishes its late descriptor or adopts its tracks',async()=>{
    const app=fixture({healthProfile:personalProfile()}),answer=deferred();
    app.handlers.set('/avatar/connect',()=>answer.promise);
    const pending=app.client.connect('synthetic-session'),failed=assert.rejects(pending,/连接已取消/);await tick();
    await app.client.disconnect();
    answer.resolve({avatar_session_id:'cancelled-personal-worker',generation:0,type:'answer',sdp:'synthetic answer',
        profile:personalProfile({reference_audio:'private-cancelled-reference'})});await failed;
    assert.equal(app.client.snapshot().profile,undefined);assert.equal(app.video.srcObject,null);
    assert.equal(app.peers[0].closed,true);assert.equal(app.peers[0].remoteDescription,undefined);
    assert.ok(app.requests.some(item=>item.route==='/avatar/cancelled-personal-worker/close'));
    assert.ok(!app.states.some(state=>state.profile));assert.equal(app.timers.size,0);
});

test('personal sentence-end reveals only at its real receiver clock and zero length stays valid',async()=>{
    const app=fixture({healthProfile:personalProfile()});await app.connect();app.video.currentTime=10;
    const cb=callbacks(), ends=[];
    await app.client.speak({text:'第一句。第二句。',utterance_id:'personal-ends',...cb,onboundary:event=>ends.push({...event})});
    app.setStatus({status:'speaking',speaking:true,generation:0,utterance_id:'personal-ends',duration_ms:2400,
        speech_boundaries:[{name:'sentence-end',char_index:4,length:0,audio_offset_ms:1100},
            {name:'sentence-end',char_index:8,length:0,audio_offset_ms:2200}]});await app.advance(20);
    await app.advance(5000);assert.deepEqual(ends,[],'timer waiting cannot reveal future audio');
    app.video.currentTime=11.09;await app.advance(250);assert.equal(ends.length,0);
    app.video.currentTime=11.11;await app.advance(250);assert.equal(ends.length,1);
    assert.equal(ends[0].name,'sentence-end');assert.equal(ends[0].charLength,0);assert.equal(ends[0].charIndex,4);
    await app.client.interrupt();app.video.currentTime=15;await app.advance(500);
    assert.equal(ends.length,1);assert.deepEqual(cb.events,['start']);assert.equal(app.video.muted,true);
    await app.client.disconnect();
});

test('positive-length personal sentence-end is rejected instead of revealing a whole sentence early',async()=>{
    const app=fixture();await app.connect();const cb=callbacks(), ends=[];
    await app.client.speak({text:'第一句。',utterance_id:'bad-personal-end',...cb,onboundary:event=>ends.push(event)});
    app.setStatus({status:'speaking',speaking:true,generation:0,utterance_id:'bad-personal-end',duration_ms:1500,
        speech_boundaries:[{name:'sentence-end',char_index:0,length:4,audio_offset_ms:1100}]});await app.advance(20);
    assert.deepEqual(ends,[]);assert.deepEqual(cb.events,['error']);assert.equal(app.client.connected,false);
    assert.equal(app.video.muted,true);
});

test('personal preparation may take longer than a short-text estimate but remains within its 120-second limit',async()=>{
    for(const profile of [personalProfile(),personalProfile({profile_id:'teacher_photo_v1',layout:'rgb-video-v1',frame_count:1})]) {
        const app=fixture({healthProfile:profile});await app.connect();const cb=callbacks();
        await app.client.speak({text:'好。',utterance_id:'slow-personal-preparation',...cb});
        app.setStatus({status:'preparing',speaking:false,duration_ms:0});await app.advance(119000);
        assert.equal(app.client.connected,true);assert.deepEqual(cb.events,[]);assert.equal(app.video.muted,true);
        app.video.currentTime=10;app.setStatus({status:'speaking',speaking:true,duration_ms:2000});await app.advance(250);
        assert.deepEqual(cb.events,['start']);assert.equal(app.video.muted,false);
        app.setStatus({status:'ended',speaking:false});app.video.currentTime=12.01;await app.advance(250);
        assert.deepEqual(cb.events,['start','end']);assert.equal(app.client.connected,true);await app.client.disconnect();
    }
});

test('personal preparation exceeding 120 seconds fails closed without pretending any audio was heard',async()=>{
    const app=fixture({healthProfile:personalProfile()});await app.connect();const cb=callbacks(),boundaries=[];
    await app.client.speak({text:'好。',utterance_id:'preparation-deadline',...cb,onboundary:event=>boundaries.push(event)});
    app.setStatus({status:'preparing',speaking:false,duration_ms:0});await app.advance(120500);
    assert.deepEqual(cb.events,['error']);assert.deepEqual(boundaries,[]);
    assert.match(app.client.snapshot().error,/语音准备超时/);assert.equal(app.client.connected,false);
    assert.equal(app.video.muted,true);assert.equal(app.video.srcObject,null);assert.equal(app.timers.size,0);
});

test('Windows preparation retains the existing bounded text estimate rather than gaining the personal allowance',async()=>{
    for(const [text,waitMs] of [['好。',30500],['字'.repeat(80),56500]]) {
        const app=fixture({healthProfile:personalProfile({voice:'windows'})});await app.connect();const cb=callbacks();
        await app.client.speak({text,utterance_id:'windows-preparation',...cb});
        app.setStatus({status:'preparing',speaking:false,duration_ms:0});
        if(text.length===80){await app.advance(31000);assert.equal(app.client.connected,true);assert.deepEqual(cb.events,[]);}
        await app.advance(text.length===80?waitMs-31000:waitMs);
        assert.deepEqual(cb.events,['error']);assert.match(app.client.snapshot().error,/语音准备超时/);
        assert.equal(app.video.muted,true);assert.equal(app.timers.size,0);
    }
});

test('a short text with long genuine PCM uses its actual duration rather than the 30-second preparation estimate',async()=>{
    const app=fixture({healthProfile:personalProfile()});await app.connect();const cb=callbacks(),boundaries=[];
    app.video.currentTime=10;
    await app.client.speak({text:'好',utterance_id:'long-real-pcm',...cb,onboundary:event=>boundaries.push({...event})});
    app.setStatus({status:'speaking',speaking:true,duration_ms:45000,
        speech_boundaries:[{name:'sentence-end',char_index:1,length:0,audio_offset_ms:44000}]});await app.advance(20);
    app.video.currentTime=45;await app.advance(35000);
    assert.equal(app.client.connected,true);assert.deepEqual(cb.events,['start']);assert.deepEqual(boundaries,[]);
    app.setStatus({status:'ended',speaking:false});app.video.currentTime=54.9;await app.advance(9000);
    assert.deepEqual(cb.events,['start']);assert.equal(boundaries.length,1);assert.equal(app.video.muted,false);
    app.video.currentTime=55;await app.advance(1000);
    assert.deepEqual(cb.events,['start','end']);assert.equal(app.client.connected,true);assert.equal(app.video.muted,true);
    await app.client.disconnect();
});

test('a truly stalled playback fails after actual PCM duration plus tail grace, without fabricated boundaries or end',async()=>{
    const app=fixture({healthProfile:personalProfile()});await app.connect();const cb=callbacks(),boundaries=[];
    app.video.currentTime=10;
    await app.client.speak({text:'好。',utterance_id:'stalled-real-clock',...cb,onboundary:event=>boundaries.push(event)});
    app.setStatus({status:'speaking',speaking:true,duration_ms:2000,
        speech_boundaries:[{name:'sentence-end',char_index:2,length:0,audio_offset_ms:1800}]});await app.advance(20);
    await app.advance(6500);assert.equal(app.client.connected,true);assert.deepEqual(cb.events,['start']);
    await app.advance(750);
    assert.deepEqual(cb.events,['start','error']);assert.deepEqual(boundaries,[]);
    assert.match(app.client.snapshot().error,/播放停滞或结束确认超时/);
    assert.equal(app.video.muted,true);assert.equal(app.video.srcObject,null);assert.equal(app.timers.size,0);
});

test('missing, nonnumeric or unbounded speaking duration is rejected before speech start',async()=>{
    for(const duration of [undefined,null,'1000',false,0,-1,NaN,Infinity,1800001]) {
        const app=fixture({healthProfile:personalProfile()});await app.connect();const cb=callbacks(),boundaries=[];
        await app.client.speak({text:'好。',utterance_id:'invalid-actual-duration',...cb,onboundary:event=>boundaries.push(event)});
        app.setStatus({status:'speaking',speaking:true,duration_ms:duration});await app.advance(20);
        assert.deepEqual(cb.events,['error']);assert.deepEqual(boundaries,[]);
        assert.match(app.client.snapshot().error,/有效音频时长/);assert.equal(app.client.connected,false);
        assert.equal(app.video.muted,true);assert.equal(app.timers.size,0);
    }
});

test('the declared PCM duration cannot change during playback to extend the watchdog or mark an earlier end',async()=>{
    for(const duration of [1000,400000]) {
        const app=fixture();await app.connect();const cb=callbacks();
        await app.client.speak({text:'好。',utterance_id:'changed-duration',...cb});
        app.setStatus({status:'speaking',speaking:true,duration_ms:2000});await app.advance(20);
        app.setStatus({status:'ended',speaking:false,duration_ms:duration});app.video.currentTime=10;await app.advance(250);
        assert.deepEqual(cb.events,['start','error']);assert.match(app.client.snapshot().error,/时长在播报中发生变化/);
        assert.equal(app.client.connected,false);assert.equal(app.video.muted,true);
    }
});

test('a boundary beyond the verified actual PCM is rejected instead of being retained as future text',async()=>{
    const app=fixture();await app.connect();const cb=callbacks(),boundaries=[];
    await app.client.speak({text:'好。',utterance_id:'outside-actual-pcm',...cb,onboundary:event=>boundaries.push(event)});
    app.setStatus({status:'speaking',speaking:true,duration_ms:1000,
        speech_boundaries:[{name:'sentence-end',char_index:2,length:0,audio_offset_ms:1001}]});await app.advance(20);
    assert.deepEqual(cb.events,['error']);assert.deepEqual(boundaries,[]);assert.equal(app.video.muted,true);
});

test('a late old-generation response with invalid duration cannot revive its watchdog or damage new speech',async()=>{
    const app=fixture({healthProfile:personalProfile()}),old=callbacks(),fresh=callbacks(),pending=deferred();
    const id=await app.connect();
    await app.client.speak({text:'旧。',utterance_id:'old-duration',...old});
    app.setStatus({status:'speaking',speaking:true,duration_ms:2000});await app.advance(20);
    app.handlers.set(`/avatar/${id}/status`,()=>pending.promise);await app.advance(250);
    await app.client.interrupt();app.handlers.delete(`/avatar/${id}/status`);
    await app.client.speak({text:'新。',utterance_id:'new-duration',...fresh});
    app.setStatus({status:'speaking',speaking:true,generation:1,utterance_id:'new-duration',duration_ms:4000});
    pending.resolve({status:'ended',speaking:false,generation:0,utterance_id:'old-duration',duration_ms:null});await tick();
    await app.advance(250);assert.deepEqual(old.events,['start']);assert.deepEqual(fresh.events,['start']);
    await app.advance(6500);assert.equal(app.client.connected,true);assert.deepEqual(fresh.events,['start']);
    app.setStatus({status:'ended',speaking:false});app.video.currentTime=4.01;await app.advance(250);
    assert.deepEqual(fresh.events,['start','end']);assert.deepEqual(old.events,['start']);await app.client.disconnect();
});

test('disconnect drops pending playback metadata and old deadlines without reporting a speech error',async()=>{
    const app=fixture(),pending=deferred(),cb=callbacks(),id=await app.connect();
    await app.client.speak({text:'好。',utterance_id:'disconnected-duration',...cb});
    app.setStatus({status:'speaking',speaking:true,duration_ms:2000});await app.advance(20);
    app.handlers.set(`/avatar/${id}/status`,()=>pending.promise);await app.advance(250);await app.client.disconnect();
    pending.resolve({status:'ended',speaking:false,generation:0,utterance_id:'disconnected-duration',duration_ms:0});await tick();
    await app.advance(120000);assert.deepEqual(cb.events,['start']);assert.equal(app.timers.size,0);
    assert.equal(app.video.muted,true);assert.equal(app.video.srcObject,null);
});

test('an actually heard end can complete on a delayed poll but watchdog time alone never completes it',async()=>{
    const app=fixture(),pending=deferred(),cb=callbacks(),id=await app.connect();
    await app.client.speak({text:'好。',utterance_id:'late-confirmed-end',...cb});
    app.setStatus({status:'speaking',speaking:true,duration_ms:1000});await app.advance(20);
    app.handlers.set(`/avatar/${id}/status`,()=>pending.promise);await app.advance(250);
    await app.advance(10000);assert.deepEqual(cb.events,['start'],'time spent waiting has not invented heard completion');
    app.video.currentTime=1.01;
    pending.resolve({status:'ended',speaking:false,generation:0,utterance_id:'late-confirmed-end',duration_ms:1000});await tick();
    assert.deepEqual(cb.events,['start','end']);assert.equal(app.client.connected,true);await app.client.disconnect();
});
test('missing local service fails visibly without creating peer media or leaving timers',async()=>{
    const app=fixture({ready:false});await assert.rejects(app.client.connect('synthetic-session'),/本地服务未启动/);
    assert.equal(app.client.connected,false);assert.equal(app.client.snapshot().connecting,false);
    assert.equal(app.peers.length,0);assert.equal(app.video.srcObject,null);assert.equal(app.timers.size,0);
    assert.match(app.client.snapshot().error,/本地服务未启动/);
});
test('unsupported browser never starts a local connection request',async()=>{
    const app=fixture();delete app.window.RTCPeerConnection;
    await assert.rejects(app.client.connect('synthetic-session'),/不支持实时视频/);
    assert.equal(app.requests.length,0);assert.equal(app.client.connected,false);
});
test('connection waits for audio, video and playback and remains muted before speech',async()=>{
    const app=fixture({autoTracks:false});const pending=app.client.connect('synthetic-session');await tick();
    assert.equal(app.client.snapshot().connecting,true);assert.equal(app.client.connected,false);
    app.peers[0].deliverTracks();await pending;
    assert.equal(app.client.connected,true);assert.equal(app.video.muted,true);
    assert.deepEqual(Array.from(app.peers[0].options.iceServers),[]);
    assert.equal(app.peers[0].transceivers.length,2);await app.client.disconnect();assert.equal(app.timers.size,0);
});
test('video readiness timeout closes peer, tracks and local binding',async()=>{
    const app=fixture({autoTracks:false});const pending=app.client.connect('synthetic-session');const failure=assert.rejects(pending,/未收到可播放/);
    await tick();await app.advance(15000);await failure;
    assert.equal(app.client.connected,false);assert.equal(app.peers[0].closed,true);
    assert.equal(app.video.srcObject,null);assert.equal(app.video.muted,true);
    assert.ok(app.requests.some(item=>item.route.endsWith('/close')));assert.equal(app.timers.size,0);
});
test('disconnect during negotiation closes a late server-created avatar session',async()=>{
    const app=fixture(),answer=deferred();app.handlers.set('/avatar/connect',()=>answer.promise);
    const pending=app.client.connect('synthetic-session');const failed=assert.rejects(pending,/连接已取消/);await tick();
    await app.client.disconnect();answer.resolve({avatar_session_id:'late-binding',generation:0,type:'answer',sdp:'synthetic answer'});await failed;
    assert.ok(app.requests.some(item=>item.route==='/avatar/late-binding/close'));
    assert.equal(app.client.connected,false);assert.equal(app.video.srcObject,null);assert.equal(app.peers[0].closed,true);
});
test('generation interruption mutes immediately and cannot revive callbacks from old status',async()=>{
    const app=fixture();await app.connect();const cb=callbacks();await app.client.speak({text:'合成问题',utterance_id:'old-turn',...cb});
    app.setStatus({status:'speaking',speaking:true,generation:0,utterance_id:'old-turn'});await app.advance(20);
    assert.deepEqual(cb.events,['start']);assert.equal(app.video.muted,false);
    const oldPauses=app.video.pauses;await app.client.interrupt();assert.equal(app.video.muted,true);
    assert.equal(app.video.pauses,oldPauses,'Interrupt drains old buffered media without pausing the video clock');
    assert.equal(app.client.snapshot().generation,1);
    app.setStatus({status:'ended',speaking:false,generation:0,utterance_id:'old-turn'});await app.advance(500);
    assert.deepEqual(cb.events,['start']);await app.client.disconnect();
});
test('interrupt while a status request is pending discards its late speaking response',async()=>{
    const app=fixture();const id=await app.connect(),status=deferred();const cb=callbacks();
    await app.client.speak({text:'合成问题',utterance_id:'old-turn',...cb});app.handlers.set(`/avatar/${id}/status`,()=>status.promise);
    await app.advance(20);await app.client.interrupt();status.resolve({status:'speaking',speaking:true,generation:0,utterance_id:'old-turn'});await tick();
    assert.deepEqual(cb.events,[]);assert.equal(app.video.muted,true);await app.client.disconnect();
});
test('old queued speech is skipped after generation is incremented',async()=>{
    const app=fixture();await app.connect();const cb=callbacks();
    const speaking=app.client.speak({text:'不应发送',utterance_id:'old-turn',...cb});const interrupted=app.client.interrupt();await Promise.all([speaking,interrupted]);
    assert.equal(app.requests.filter(item=>item.route.endsWith('/speak')).length,0);
    assert.equal(app.requests.filter(item=>item.route.endsWith('/interrupt')).length,1);
    assert.deepEqual(cb.events,[]);await app.client.disconnect();
});
test('disconnect suppresses late polling and releases its playback listener',async()=>{
    const app=fixture();const id=await app.connect(),status=deferred();const cb=callbacks();
    await app.client.speak({text:'合成问题',utterance_id:'old-turn',...cb});app.handlers.set(`/avatar/${id}/status`,()=>status.promise);
    await app.advance(20);await app.client.disconnect();status.resolve({status:'speaking',speaking:true,generation:0,utterance_id:'old-turn'});await tick();
    app.video.dispatch('playing');assert.deepEqual(cb.events,[]);assert.equal(app.video.srcObject,null);assert.equal(app.video.muted,true);
    assert.equal(app.client.connected,false);assert.equal(app.timers.size,0);
    assert.equal(app.videoEvents.get('playing')?.size || 0,0);
    assert.ok(app.peers[0].tracks.every(track=>track.stops>0));
});
test('worker synthesis error stops audio and reports exactly one speech failure',async()=>{
    const app=fixture();await app.connect();const cb=callbacks();await app.client.speak({text:'合成问题',utterance_id:'bad-turn',...cb});
    app.setStatus({status:'error',speaking:false,generation:0,utterance_id:'bad-turn'});await app.advance(20);
    assert.deepEqual(cb.events,['error']);assert.equal(app.client.connected,false);
    assert.equal(app.video.muted,true);assert.equal(app.video.srcObject,null);assert.equal(app.timers.size,0);
});
test('packet end does not truncate sound before the receiver media clock completes its duration',async()=>{
    const app=fixture();await app.connect();const cb=callbacks();app.video.currentTime=10;
    await app.client.speak({text:'合成问题',utterance_id:'clock-turn',...cb});
    app.setStatus({status:'speaking',speaking:true,generation:0,utterance_id:'clock-turn',duration_ms:2000});await app.advance(20);
    app.setStatus({status:'ended',speaking:false,duration_ms:2000});app.video.currentTime=11.9;await app.advance(250);
    assert.deepEqual(cb.events,['start']);assert.equal(app.video.muted,false);
    app.video.currentTime=12;await app.advance(250);
    assert.deepEqual(cb.events,['start','end']);assert.equal(app.video.muted,true);
    await app.advance(500);assert.deepEqual(cb.events,['start','end']);await app.client.disconnect();
});
test('SAPI sentence boundaries follow receiver media time and never wall-clock waiting',async()=>{
    const app=fixture();await app.connect();const cb=callbacks(),boundaries=[];app.video.currentTime=10;
    await app.client.speak({text:'第一句。第二句。',utterance_id:'timed-turn',...cb,onboundary:event=>boundaries.push({...event})});
    app.setStatus({status:'speaking',speaking:true,generation:0,utterance_id:'timed-turn',duration_ms:2200,
        speech_boundaries:[{name:'sentence',char_index:0,length:4,audio_offset_ms:400},
            {name:'sentence',char_index:4,length:4,audio_offset_ms:1200}]});await app.advance(20);
    assert.deepEqual(cb.events,['start']);assert.equal(boundaries.length,0);
    await app.advance(5000);assert.equal(boundaries.length,0,'A stalled media clock cannot unlock words');
    app.video.currentTime=10.41;await app.advance(250);assert.equal(boundaries.length,1);assert.equal(boundaries[0].charIndex,0);
    app.setStatus({status:'ended',speaking:false});app.video.currentTime=11.19;await app.advance(250);assert.equal(boundaries.length,1);
    app.video.currentTime=11.21;await app.advance(250);assert.equal(boundaries.length,2);assert.equal(boundaries[1].charIndex,4);
    assert.deepEqual(cb.events,['start']);app.video.currentTime=12.21;await app.advance(250);
    assert.deepEqual(cb.events,['start','end']);await app.advance(250);assert.equal(boundaries.length,2);
    await app.client.disconnect();
});

test('personal phrase captions carry genuine spans only when the receiver reaches their PCM starts',async()=>{
    const app=fixture();await app.connect();const cb=callbacks(),boundaries=[];app.video.currentTime=10;
    await app.client.speak({text:'第一句。第二句。',utterance_id:'phrase-clock',...cb,onboundary:event=>boundaries.push({...event})});
    app.setStatus({status:'speaking',speaking:true,generation:0,utterance_id:'phrase-clock',duration_ms:2000,
        speech_boundaries:[{name:'phrase-start',char_index:0,char_end:4,length:0,audio_offset_ms:400},
            {name:'phrase-end',char_index:4,length:0,audio_offset_ms:1000},
            {name:'phrase-start',char_index:4,char_end:8,length:0,audio_offset_ms:1400}]});
    await app.advance(20);await app.advance(3000);assert.equal(boundaries.length,0);
    app.video.currentTime=10.41;await app.advance(250);
    assert.equal(boundaries.length,1);assert.equal(boundaries[0].name,'phrase-start');
    assert.equal(boundaries[0].charIndex,0);assert.equal(boundaries[0].charEnd,4);assert.equal(boundaries[0].charLength,0);
    app.video.currentTime=11.01;await app.advance(250);assert.equal(boundaries[1].name,'phrase-end');
    await app.client.interrupt();app.video.currentTime=12;await app.advance(250);assert.equal(boundaries.length,2);
    await app.client.disconnect();
});

test('invalid personal phrase spans fail closed rather than showing future text',async()=>{
    for(const span of [{char_end:99},{char_end:true},{char_end:0},{char_index:1,char_end:3}]) {
        const app=fixture();await app.connect();const cb=callbacks(),boundaries=[];
        await app.client.speak({text:'😀。',utterance_id:'bad-phrase',...cb,onboundary:event=>boundaries.push(event)});
        app.setStatus({status:'speaking',speaking:true,generation:0,utterance_id:'bad-phrase',duration_ms:2000,
            speech_boundaries:[{name:'phrase-start',char_index:0,char_end:3,length:0,audio_offset_ms:400,...span}]});
        await app.advance(20);assert.deepEqual(cb.events,['error']);assert.deepEqual(boundaries,[]);
        assert.equal(app.client.connected,false);
    }
});
test('interrupt fences a queued SAPI boundary and missing timing stays conservative',async()=>{
    const app=fixture();await app.connect();const cb=callbacks(),boundaries=[];
    await app.client.speak({text:'第一句。第二句。',utterance_id:'old-timing',...cb,onboundary:event=>boundaries.push(event.charIndex)});
    app.setStatus({status:'speaking',speaking:true,generation:0,utterance_id:'old-timing',duration_ms:2000,
        speech_boundaries:[{name:'sentence',char_index:4,length:4,audio_offset_ms:1000}]});await app.advance(20);
    await app.client.interrupt();app.video.currentTime=5;await app.advance(500);assert.deepEqual(boundaries,[]);
    const legacy=callbacks();await app.client.speak({text:'新的句子。',utterance_id:'legacy-timing',...legacy,onboundary:event=>boundaries.push(event.charIndex)});
    app.setStatus({status:'speaking',speaking:true,generation:1,utterance_id:'legacy-timing',duration_ms:1000,speech_boundaries:undefined});await app.advance(20);
    app.setStatus({status:'ended',speaking:false});app.video.currentTime=6.01;await app.advance(250);
    assert.deepEqual(legacy.events,['start','end']);assert.deepEqual(boundaries,[]);await app.client.disconnect();
});
test('invalid SAPI positions fail without revealing invented boundaries',async()=>{
    const app=fixture();await app.connect();const cb=callbacks(),boundaries=[];
    await app.client.speak({text:'合成问题',utterance_id:'bad-timing',...cb,onboundary:event=>boundaries.push(event)});
    app.setStatus({status:'speaking',speaking:true,generation:0,utterance_id:'bad-timing',duration_ms:2000,
        speech_boundaries:[{name:'word',char_index:100,length:4,audio_offset_ms:500}]});await app.advance(20);
    assert.deepEqual(cb.events,['error']);assert.deepEqual(boundaries,[]);assert.equal(app.client.connected,false);
});
test('unobserved playback or missing duration never pretends that an avatar sentence was heard',async()=>{
    for(const observedStart of [false,true]) {
        const app=fixture();await app.connect();const cb=callbacks();await app.client.speak({text:'合成问题',utterance_id:'unconfirmed-turn',...cb});
        if(observedStart) {app.setStatus({status:'speaking',speaking:true,generation:0,utterance_id:'unconfirmed-turn'});await app.advance(20);}
        app.setStatus({status:'ended',speaking:false,generation:0,utterance_id:'unconfirmed-turn',duration_ms:undefined});await app.advance(observedStart?250:20);
        assert.equal(cb.events.includes('end'),false);assert.equal(cb.events.at(-1),'error');
        assert.equal(app.client.connected,false);assert.equal(app.video.muted,true);
    }
});
test('generation conflict retries are bounded instead of polling indefinitely',async()=>{
    const app=fixture();const id=await app.connect(),cb=callbacks();await app.client.speak({text:'合成问题',utterance_id:'conflict-turn',...cb});
    app.handlers.set(`/avatar/${id}/status`,()=>{const error=new Error('synthetic generation conflict');error.status=409;throw error;});
    await app.advance(1800);assert.deepEqual(cb.events,['error']);assert.equal(app.client.connected,false);
    assert.equal(app.requests.filter(item=>item.route.endsWith('/status')).length,8);assert.equal(app.timers.size,0);
});
test('disconnect during ICE gathering promptly cancels negotiation and its timer',async()=>{
    const app=fixture({iceComplete:false});const pending=app.client.connect('synthetic-session');const cancelled=assert.rejects(pending,/连接已取消/);await tick();
    assert.equal(app.timers.size,1);await app.client.disconnect();
    assert.equal(app.timers.size,0);await cancelled;assert.equal(app.peers[0].closed,true);
});
test('malformed SDP answer rejects cleanly without an unhandled readiness rejection',async()=>{
    const app=fixture({remoteFailure:true});await assert.rejects(app.client.connect('synthetic-session'),/invalid SDP answer/);
    await tick();assert.equal(app.client.connected,false);assert.equal(app.video.srcObject,null);assert.equal(app.timers.size,0);
});
test('late peer-state and track-ended callbacks cannot turn a disconnected avatar into a new failure',async()=>{
    const app=fixture();await app.connect();const peer=app.peers[0],oldConnection=peer.onconnectionstatechange,oldEnded=peer.tracks[0].onended;
    await app.client.disconnect();const statesBefore=app.states.length,requestsBefore=app.requests.length;
    peer.connectionState='failed';oldConnection();oldEnded();await tick();
    assert.equal(app.states.length,statesBefore);assert.equal(app.requests.length,requestsBefore);
    assert.equal(app.client.snapshot().error,'');assert.equal(app.video.muted,true);assert.equal(app.timers.size,0);
});
test('a delayed play promise cannot deliver speech start after disconnection',async()=>{
    const app=fixture();await app.connect();const cb=callbacks(),playing=deferred();app.video.play=()=>playing.promise;
    await app.client.speak({text:'合成问题',utterance_id:'late-play',...cb});
    app.setStatus({status:'speaking',speaking:true,generation:0,utterance_id:'late-play'});await app.advance(20);
    await app.client.disconnect();playing.resolve();await tick();
    assert.deepEqual(cb.events,[]);assert.equal(app.video.muted,true);assert.equal(app.video.srcObject,null);assert.equal(app.timers.size,0);
});
function classroomFixture({features,motion,profile}={}) {
    const app=fixture(),elements=new Map(),events=[],browserSpeech=[],instances=[];
    class Element {
        constructor(){this.value='';this.style={};this.children=[];this.checked=false;this.hidden=false;this.disabled=false;const names=new Set(['active']);this.classList={add:x=>names.add(x),remove:x=>names.delete(x),contains:x=>names.has(x)};}
        append(...items){this.children.push(...items);}replaceChildren(...items){this.children=items;}setAttribute(){}addEventListener(){}focus(){}scrollIntoView(){}click(){return this.onclick?.();}
    }
    const document={hidden:false,getElementById:id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);},createElement:()=>new Element(),createTextNode:text=>({textContent:text}),addEventListener(){}};
    const create=app.window.LocalAvatar.create;app.window.LocalAvatar.create=options=>{const avatar=create(options);instances.push(avatar);return avatar;};
    app.window.speechSynthesis={cancel(){},getVoices:()=>[{lang:'zh-CN'}],speak(utterance){browserSpeech.push(utterance);utterance.onstart?.();}};
    app.window.addEventListener=()=>{};app.window.dispatchEvent=event=>events.push(event.detail);
    const tutorState={voiceOn:false,steps:[],exercises:[],currentStep:0};
    const fetch=async(url,options={})=>{
        const route=url.replace(/^\/api\/tutor/,'');
        if(route==='/explain')return {ok:true,json:async()=>({session_id:'synthetic-tutor-session',evidence:{question_text:'25 / 3',kp_ids:[]},script:{source:'llm',steps:[{type:'example',script:'25 / 3 = 8。后续步骤。'}]},exercises:[]})};
        if(route==='/sessions')return {ok:true,json:async()=>({sessions:[]})};
        if(route.endsWith('/messages/stream')) {
            const message=JSON.parse(options.body),bytes=new TextEncoder().encode(`event: done\ndata: ${JSON.stringify({reply:{role:'assistant',source:'llm',message_id:message.message_id,text:'合成答疑：25 / 3 = 8。'}})}\n\n`);let read=false;
            return {ok:true,headers:new Headers({'content-type':'text/event-stream'}),body:{getReader:()=>({async read(){if(read)return {done:true};read=true;return {done:false,value:bytes};},async cancel(){},releaseLock(){}})}};
        }
        const value=await app.requestsRequest(route,options);return {ok:true,json:async()=>value};
    };
    // Keep the request fixture private to this test harness; there is no real fetch.
    app.requestsRequest=async(route,options={})=>{
        const body=options.body?JSON.parse(options.body):null;app.requests.push({route,body});
        if(app.handlers.has(route))return app.handlers.get(route)({route,body,options});
        const metadata={...(features?{features}:{}),...(motion?{motion}:{}),...(profile?{profile}:{})};
        if(route==='/avatar/capabilities')return {ready:true,...metadata};
        if(route==='/avatar/connect'){const id='classroom-avatar-'+(app.bindings.size+1);app.bindings.set(id,{generation:0,status:'idle',speaking:false,duration_ms:1000});return {avatar_session_id:id,generation:0,type:'answer',sdp:'synthetic answer',...metadata};}
        const match=/^\/avatar\/([^/]+)\/(status|speak|prepare|interrupt|close)$/.exec(route);assert.ok(match,'Unexpected synthetic classroom route: '+route);
        const [,id,action]=match,state=app.bindings.get(id);
        if(action==='status')return {...state};
        if(action==='speak'){Object.assign(state,{...body,status:'queued',speaking:false});return {accepted:true};}
        if(action==='prepare')return {ok:true};
        if(action==='interrupt'){Object.assign(state,{generation:body.generation,status:'idle',speaking:false});return {cancelled:true};}
        return {closed:true};
    };
    Object.assign(app.context,{document,fetch,tutorState,API_BASE:'',localStorage:{getItem:()=>null},currentStudentId:()=>null,stepTypeLabel:x=>x,
        crypto:require('node:crypto').webcrypto,AbortController,TextDecoder,TextEncoder,Uint8Array,DOMException,
        CustomEvent:class{constructor(type,options){this.type=type;this.detail=options.detail;}},SpeechSynthesisUtterance:class{constructor(text){this.text=text;}},MutationObserver:class{observe(){}},URL});
    for(const file of ['tutor-speech.js','tutor-realtime-core.js','tutor-classroom.js'])vm.runInContext(fs.readFileSync(path.join(__dirname,'../../frontend/js',file),'utf8'),app.context);
    return {...app,classroom:app.window.TutorClassroom,document,tutorState,events,browserSpeech,instances,
        async load(){document.getElementById('tutor-question-text').value='25 / 3';await app.window.tutorExplain();}};
}
test('connected avatar narration and dialogue never start browser TTS or duplicate voices',async()=>{
    const app=classroomFixture();await app.load();await app.classroom.connectAvatar(app.video);app.classroom.play();await tick();
    assert.equal(app.browserSpeech.length,0);assert.ok(app.requests.some(item=>item.route.endsWith('/speak') && /除以/.test(item.body.text)));
    assert.equal(app.classroom.snapshot().playback.spoken_chars,0);
    await app.classroom.ask('合成提问');await tick();assert.equal(app.browserSpeech.length,0);
    assert.ok(app.requests.filter(item=>item.route.endsWith('/speak')).length>=2);await app.classroom.disconnectAvatar();
});
test('avatar failure never silently falls back to browser TTS while a later sentence remains queued',async()=>{
    const app=classroomFixture();await app.load();await app.classroom.connectAvatar(app.video);app.classroom.play();await tick();
    const speech=app.requests.findLast(item=>item.route.endsWith('/speak'));app.setStatus({status:'error',speaking:false,generation:speech.body.generation,utterance_id:speech.body.utterance_id});
    await app.advance(20);assert.equal(app.browserSpeech.length,0);assert.equal(app.tutorState.voiceOn,false);
    assert.equal(app.classroom.snapshot().phase,'error');assert.equal(app.classroom.snapshot().avatar.connected,false);
    await app.classroom.ask('合成后续提问');assert.equal(app.browserSpeech.length,0);await app.classroom.disconnectAvatar();
});
test('concurrent classroom connects close obsolete peers rather than orphaning a second audio stream',async()=>{
    const app=classroomFixture();await app.load();const first=app.classroom.connectAvatar(app.video),second=app.classroom.connectAvatar(app.video);
    const settled=await Promise.allSettled([first,second]);
    assert.equal(settled.filter(item=>item.status==='fulfilled' && item.value && item.value.connected).length,1);
    assert.equal(app.instances.filter(instance=>instance.connected).length,1);
    await app.classroom.disconnectAvatar();assert.ok(app.peers.every(peer=>peer.closed));
});
test('connected avatar does not require or call the browser speech synthesis engine',async()=>{
    const app=classroomFixture();await app.load();await app.classroom.connectAvatar(app.video);delete app.window.speechSynthesis;
    app.classroom.play();await tick();assert.ok(app.requests.some(item=>item.route.endsWith('/speak')));
    assert.equal(app.browserSpeech.length,0);assert.notEqual(app.classroom.snapshot().phase,'error');await app.classroom.disconnectAvatar();
});

test('real avatar adapter automatically hands a prepared step over at receiver end without a new generation',async()=>{
    const app=classroomFixture({features:{prepare_next_pcm:true,semantic_motion:true},
        motion:{available:['explain','summary'],fallback:'stable-pose'},profile:personalProfile()});
    await app.load();await app.classroom.connectAvatar(app.video);
    app.tutorState.steps=[{type:'analysis',script:'当前完整短句。'},{type:'summary',script:'下一步完整短句。'}];
    app.video.currentTime=10;app.classroom.play();await tick();
    const first=app.requests.findLast(item=>item.route.endsWith('/speak'));
    app.setStatus({status:'speaking',speaking:true,generation:first.body.generation,utterance_id:first.body.utterance_id,duration_ms:1000});
    await app.advance(20);
    const prepared=app.requests.findLast(item=>item.route.endsWith('/prepare'));
    assert.equal(prepared.body.text,'下一步完整短句。');assert.equal(app.tutorState.currentStep,0);
    const interrupts=app.requests.filter(item=>item.route.endsWith('/interrupt')).length;
    app.setStatus({status:'ended',speaking:false});app.video.currentTime=11.1;await app.advance(250);
    const next=app.requests.findLast(item=>item.route.endsWith('/speak'));
    assert.equal(next.body.utterance_id,prepared.body.utterance_id);
    assert.equal(next.body.generation,first.body.generation);assert.equal(next.body.gesture,'summary');
    assert.equal(app.requests.filter(item=>item.route.endsWith('/interrupt')).length,interrupts);
    assert.equal(app.tutorState.currentStep,1);assert.equal(app.classroom.snapshot().narration_progress,null);
    app.setStatus({status:'speaking',speaking:true,generation:next.body.generation,utterance_id:next.body.utterance_id,duration_ms:1000});
    await app.advance(250);
    assert.equal(app.classroom.snapshot().narration_progress.raw_text,'下一步完整短句。');
    assert.equal(app.classroom.snapshot().narration_progress.revealed_chars,0);
    assert.equal(app.classroom.snapshot().narration_progress.completed_chars,0);
    assert.equal(app.browserSpeech.length,0);await app.classroom.disconnectAvatar();
});
