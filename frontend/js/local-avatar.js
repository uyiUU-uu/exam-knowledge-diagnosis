/* Loopback avatar worker through the authenticated lesson API. No keys or uploads. */
(() => {
    'use strict';
    const delay=(fn,ms)=>window.setTimeout(fn,ms), clear=id=>window.clearTimeout(id);
    const PERSONAL_PREPARATION_LIMIT_MS=120000,PLAYBACK_TAIL_GRACE_MS=5000,MAX_DURATION_MS=1800000;
    const GESTURES=new Set(['neutral','explain','question','enumerate','emphasize','point_left','compare','summary','listen']);
    function checkedFeatures(value) {
        if(value==null)return null;
        if(typeof value!=='object' || Array.isArray(value)
            || ['prepare_next_pcm','semantic_motion'].some(key=>key in value && typeof value[key]!=='boolean'))
            throw new Error('数字人能力配置异常，已停止连接。');
        return Object.fromEntries(['prepare_next_pcm','semantic_motion'].filter(key=>key in value).map(key=>[key,value[key]]));
    }
    function checkedMotion(value) {
        if(value==null)return null;
        if(typeof value!=='object' || !Array.isArray(value.available) || value.available.length>GESTURES.size
            || value.available.some(cue=>!GESTURES.has(cue)) || new Set(value.available).size!==value.available.length
            || value.fallback!=='stable-pose')throw new Error('数字人动作配置异常，已停止连接。');
        return {available:[...value.available],fallback:'stable-pose'};
    }
    function checkedDuration(value) {
        if(!Number.isFinite(value) || value<=0 || value>MAX_DURATION_MS)
            throw new Error('数字人未返回有效音频时长，已停止播报。');
        return value;
    }
    function checkedProfile(value) {
        if(value==null)return null;
        if(!value || !['teacher_photo_v1','teacher_video_v1'].includes(value.profile_id)
            || !['windows','personal-gpt-sovits'].includes(value.voice)
            || !['rgb-video-v1','rgb-alpha-side-by-side-v1'].includes(value.layout)
            || !Number.isInteger(value.width) || value.width<240 || value.width>720
            || !Number.isInteger(value.height) || value.height<320 || value.height>960
            || value.width%2 || value.height%2
            || !Number.isInteger(value.frame_count) || value.frame_count<1 || value.frame_count>300
            || value.source_fps!==25
            || (value.profile_id==='teacher_video_v1')!==(value.layout==='rgb-alpha-side-by-side-v1')
            || value.profile_id==='teacher_video_v1' && value.frame_count<2
            || value.profile_id==='teacher_photo_v1' && value.frame_count!==1)
            throw new Error('数字人形象配置异常，已停止连接。');
        return Object.fromEntries(['profile_id','voice','layout','width','height','frame_count','source_fps'].map(key=>[key,value[key]]));
    }
    function create({video,request,onState=()=>{}}) {
        let pc=null,stream=null,binding=null,connected=false,connecting=false,generation=0;
        let epoch=0,pollTimer=null,current=null,commands=Promise.resolve(),lastError='',playing=false;
        let trackKinds=new Set(),readyWait=null,readyTimer=null,cancelGather=null;
        let profile=null,features=null,motion=null,preparedSlot=null;
        const snapshot=()=>({connected,connecting,generation,provider:'musetalk',local_only:true,error:lastError,
            ...(profile?{profile:{...profile}}:{}),...(features?{features:{...features}}:{}),
            ...(motion?{motion:{...motion,available:[...motion.available]}}:{})});
        const publish=()=>onState(snapshot());
        const post=value=>({method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(value)});
        // Keep receiving/playing muted live media on interruption so buffered
        // old speech cannot be replayed when a new utterance unmutes the track.
        const quiet=()=>{video.muted=true;};
        function releaseMedia() {
            quiet();video.pause();stream?.getTracks().forEach(track=>track.stop());
            pc?.getReceivers?.().forEach(receiver=>receiver.track?.stop());
            if(pc){pc.ontrack=null;pc.onconnectionstatechange=null;pc.close();}
            video.srcObject=null;pc=null;stream=null;playing=false;trackKinds=new Set();
        }
        function invalidateCurrent() {if(current)current.cancelled=true;current=null;}
        async function disconnect() {
            const old=binding;epoch++;binding=null;connected=false;connecting=false;profile=null;features=null;motion=null;preparedSlot=null;
            unlisten();
            cancelGather?.();cancelGather=null;
            clear(pollTimer);clear(readyTimer);pollTimer=null;readyTimer=null;
            invalidateCurrent();readyWait?.reject(new Error('数字人连接已取消。'));readyWait=null;
            releaseMedia();publish();
            if(old)await request(`/avatar/${old}/close`,{...post({}),keepalive:true}).catch(()=>{});
        }
        async function failure(error,part=current) {
            if(part && part.cancelled)return;
            lastError=error?.message || '数字人连接已断开，请阅读文字或手动选择普通朗读。';
            const callback=part?.onerror;
            await disconnect();callback?.(new Error(lastError));publish();
        }
        const validPart=part=>connected && part===current && !part.cancelled && part.generation===generation;
        function receiveBoundaries(part,state) {
            if(part.boundaries!==null || !Array.isArray(state.speech_boundaries))return;
            const boundaries=state.speech_boundaries;
            let previous=-1;
            if(boundaries.length>8000 || !boundaries.every(boundary=>{
                const valid=boundary && Number.isInteger(boundary.char_index) && boundary.char_index>=0
                    && boundary.char_index<=part.text.length && Number.isInteger(boundary.length)
                    && (['sentence-end','phrase-start','phrase-end'].includes(boundary.name)?boundary.length===0:boundary.length>0)
                    && boundary.char_index+boundary.length<=part.text.length
                    && Number.isFinite(boundary.audio_offset_ms) && boundary.audio_offset_ms>=previous
                    && boundary.audio_offset_ms>=0 && boundary.audio_offset_ms<=part.durationMs
                    && ['word','sentence','sentence-end','phrase-start','phrase-end'].includes(boundary.name)
                    && (boundary.name!=='phrase-start' || Number.isInteger(boundary.char_end)
                        && boundary.char_end>boundary.char_index && boundary.char_end<=part.text.length
                        && !/[\uDC00-\uDFFF]/.test(part.text[boundary.char_index] || '')
                        && !/[\uDC00-\uDFFF]/.test(part.text[boundary.char_end] || ''));
                if(valid)previous=boundary.audio_offset_ms;return valid;
            }))throw new Error('数字人语音边界数据异常，已停止播报。');
            part.boundaries=boundaries.map(boundary=>({...boundary}));
        }
        function reportBoundaries(part) {
            if(!validPart(part) || !part.started || !Number.isFinite(part.mediaStart)
                || !Number.isFinite(video.currentTime))return;
            const heardMilliseconds=Math.max(0,video.currentTime-part.mediaStart)*1000;
            while(part.boundaries && part.boundaryIndex<part.boundaries.length) {
                const boundary=part.boundaries[part.boundaryIndex];
                if(boundary.audio_offset_ms>heardMilliseconds)break;
                part.boundaryIndex++;
                part.onboundary?.({charIndex:boundary.char_index,charLength:boundary.length,
                    name:boundary.name,elapsedTime:boundary.audio_offset_ms/1000,
                    ...(boundary.name==='phrase-start'?{charEnd:boundary.char_end}:{})});
                if(!validPart(part))return;
            }
        }
        function queueCommand(operation) {
            const next=commands.catch(()=>{}).then(operation);
            commands=next;return next;
        }
        function readyIfPossible() {
            if(!readyWait || !playing || !trackKinds.has('audio') || !trackKinds.has('video'))return;
            const waiting=readyWait;readyWait=null;clear(readyTimer);readyTimer=null;waiting.resolve();
        }
        const onPlaying=()=>{playing=true;readyIfPossible();};
        let listening=false;
        const listen=()=>{if(!listening){video.addEventListener('playing',onPlaying);listening=true;}};
        const unlisten=()=>{if(listening){video.removeEventListener('playing',onPlaying);listening=false;}};
        function schedulePoll(ms=250) {
            clear(pollTimer);if(connected)pollTimer=delay(poll,ms);
        }
        async function poll() {
            if(!connected || !binding)return;
            const ticket=epoch,oldBinding=binding,part=current;
            try {
                const state=await request(`/avatar/${oldBinding}/status`);
                if(ticket!==epoch || !connected)return;
                if(part && validPart(part)) {
                    // Preparation remains bounded, but its text estimate must
                    // never cut off an already confirmed, longer real PCM.
                    if(!part.started && Date.now()-part.created>part.preparationLimit)
                        throw new Error('数字人语音准备超时；已停止声音，文字讲解仍可阅读。');
                    if(state.generation===part.generation && state.utterance_id===part.id) {
                        if(state.status==='error')throw new Error('数字人语音合成或视频生成失败，请重新连接。');
                        if(['speaking','ended'].includes(state.status)) {
                            const duration=checkedDuration(state.duration_ms);
                            if(part.durationMs!==null && part.durationMs!==duration)
                                throw new Error('数字人音频时长在播报中发生变化，已停止播报。');
                            part.durationMs=duration;
                            receiveBoundaries(part,state);
                        }
                        if(state.status==='speaking' && state.speaking===true && !part.started) {
                            part.started=true;video.muted=false;
                            await video.play();if(!validPart(part))return;
                            part.mediaStart=video.currentTime;
                            part.startedAt=Date.now();
                            part.onstart?.();
                        }
                        // Only the receiver's real media clock can advance text.
                        // Poll timers schedule checks; their wall time never
                        // estimates the location of a word in merged speech.
                        reportBoundaries(part);if(!validPart(part))return;
                        if(state.status==='ended' && part.started && !state.speaking) {
                            // Worker "end" means last packet sent, not heard.
                            // Wait on the receiver's real media clock. Starting
                            // at the observed start is intentionally conservative
                            // (up to one polling interval of extra silence).
                            const duration=part.durationMs;
                            if(Number.isFinite(part.mediaStart) && Number.isFinite(video.currentTime)
                                && video.currentTime-part.mediaStart>=duration/1000) {
                                current=null;video.muted=true;part.onend?.();
                            }
                        } else if(state.status==='ended' && !part.started) {
                            throw new Error('未确认收到完整数字人声音，请重新连接；不会将本句标为已讲完。');
                        }
                    }
                    // This wall-clock guard can only fail closed. It cannot
                    // reveal a word, synthesize a boundary or report "heard".
                    // A genuine receiver-clock-confirmed end above wins even
                    // when a browser delivered this poll unusually late.
                    if(validPart(part) && part.started && Number.isFinite(part.startedAt)
                        && Date.now()-part.startedAt>part.durationMs+PLAYBACK_TAIL_GRACE_MS)
                        throw new Error('数字人音频播放停滞或结束确认超时；已停止声音，文字讲解仍可阅读。');
                }
                schedulePoll(current?100:20000);
            } catch(error) {
                if(ticket!==epoch)return;
                // An interrupt updates the bridge generation before the worker;
                // a brief old-status response must not revive or finish speech.
                if(error.status===409 && (!part || ++part.staleRetries<8)){schedulePoll(250);return;}
                await failure(error,part);
            }
        }
        async function gather(peer,ticket) {
            if(peer.iceGatheringState==='complete')return;
            await new Promise((resolve,reject)=>{
                const cleanup=()=>{clear(timer);peer.removeEventListener('icegatheringstatechange',changed);cancelGather=null;};
                const timer=delay(()=>{cleanup();reject(new Error('本机视频连接协商超时，请重新连接。'));},8000);
                const changed=()=>{
                    if(ticket!==epoch || peer.iceGatheringState==='complete'){
                        cleanup();
                        if(ticket!==epoch)reject(new Error('数字人连接已取消。'));else resolve();
                    }
                };
                cancelGather=()=>{cleanup();reject(new Error('数字人连接已取消。'));};
                peer.addEventListener('icegatheringstatechange',changed);changed();
            });
        }
        async function connect(tutorSession) {
            if(connected || connecting)await disconnect();
            if(!window.RTCPeerConnection || !window.MediaStream)throw new Error('当前浏览器不支持实时视频，请使用新版浏览器。');
            const ticket=++epoch;connecting=true;lastError='';generation=0;listen();publish();
            try {
                let health;
                try {health=await request('/avatar/capabilities');}
                catch(error) {
                    if(error.status===404)throw new Error('后端尚未加载本地数字人接口，请重启项目服务后重试。');
                    throw error;
                }
                if(ticket!==epoch)throw new Error('数字人连接已取消。');
                if(!health.ready)throw new Error(health.reason || '请先启动本地数字人服务。');
                const expectedProfile=checkedProfile(health.profile);
                const expectedFeatures=checkedFeatures(health.features),expectedMotion=checkedMotion(health.motion);
                // Same-machine media does not need an external STUN/TURN service.
                const peer=new window.RTCPeerConnection({iceServers:[]});pc=peer;
                stream=new window.MediaStream();video.srcObject=stream;video.muted=true;
                peer.addTransceiver('audio',{direction:'recvonly'});peer.addTransceiver('video',{direction:'recvonly'});
                peer.ontrack=event=>{
                    if(ticket!==epoch || pc!==peer)return;
                    trackKinds.add(event.track.kind);stream.addTrack(event.track);
                    event.track.onended=()=>{if(ticket===epoch && connected)failure(new Error('数字人音视频轨道已结束。'));};
                    video.play().then(readyIfPossible).catch(()=>{
                        if(ticket===epoch)readyWait?.reject(new Error('浏览器阻止视频播放，请重新点击连接。'));
                    });readyIfPossible();
                };
                peer.onconnectionstatechange=()=>{
                    if(ticket!==epoch || pc!==peer)return;
                    if(['failed','closed','disconnected'].includes(peer.connectionState))
                        failure(new Error('本机数字人视频连接已断开，请重新连接。'));
                };
                await peer.setLocalDescription(await peer.createOffer());await gather(peer,ticket);
                if(ticket!==epoch)throw new Error('数字人连接已取消。');
                const answer=await request('/avatar/connect',post({tutor_session_id:tutorSession,type:'offer',sdp:peer.localDescription.sdp}));
                if(ticket!==epoch){await request(`/avatar/${answer.avatar_session_id}/close`,post({})).catch(()=>{});throw new Error('数字人连接已取消。');}
                binding=answer.avatar_session_id;generation=answer.generation;
                profile=checkedProfile(answer.profile);
                features=checkedFeatures(answer.features);motion=checkedMotion(answer.motion);
                if(JSON.stringify(profile)!==JSON.stringify(expectedProfile))
                    throw new Error('数字人形象在连接中发生变化，请重新连接。');
                if(JSON.stringify(features)!==JSON.stringify(expectedFeatures) || JSON.stringify(motion)!==JSON.stringify(expectedMotion))
                    throw new Error('数字人能力在连接中发生变化，请重新连接。');
                publish();
                const ready=new Promise((resolve,reject)=>{readyWait={resolve,reject};readyTimer=delay(()=>reject(new Error('未收到可播放的数字人视频与音频，请检查本地服务。')),15000);});
                // Remote SDP may fail before await ready is reached. Its later
                // cancellation must not create an unhandled rejection.
                ready.catch(()=>{});
                // Install the readiness waiter before setting the answer: ontrack
                // and playing can arrive synchronously during negotiation.
                await peer.setRemoteDescription({type:answer.type,sdp:answer.sdp});readyIfPossible();await ready;
                if(ticket!==epoch)throw new Error('数字人连接已取消。');
                connecting=false;connected=true;publish();schedulePoll(250);return snapshot();
            } catch(error) {
                if(ticket===epoch){lastError=error.message;await disconnect();publish();}
                throw error;
            }
        }
        function interrupt() {
            quiet();invalidateCurrent();preparedSlot=null;
            if(!connected || !binding)return Promise.resolve();
            const ticket=epoch,oldBinding=binding,next=++generation;publish();
            return queueCommand(async()=>{
                if(ticket!==epoch || next!==generation)return;
                await request(`/avatar/${oldBinding}/interrupt`,post({generation:next}));
            }).catch(async error=>{if(ticket===epoch)await failure(error);});
        }
        function prepare({text,utterance_id}) {
            if(!connected || !features?.prepare_next_pcm || !utterance_id)return Promise.resolve({ok:false,supported:false});
            if(preparedSlot) {
                if(preparedSlot.id===utterance_id && preparedSlot.text===text)return preparedSlot.promise;
                return Promise.resolve({ok:false,busy:true});
            }
            const slot={id:utterance_id,text,generation,ticket:epoch,binding};preparedSlot=slot;
            const valid=()=>connected && preparedSlot===slot && slot.ticket===epoch && slot.generation===generation;
            slot.promise=(async()=>{
                // Preparation has its own lane: a slow or failed optional
                // request cannot block speak, mute current media or disconnect.
                for(let attempt=0;attempt<2 && valid();attempt++) {
                    try {
                        const result=await request(`/avatar/${slot.binding}/prepare`,post({text,utterance_id,generation:slot.generation}));
                        return valid()?{ok:result.ok===true}:{ok:false,cancelled:true};
                    } catch(error) {
                        if(!valid())return {ok:false,cancelled:true};
                        if(attempt || ![409,502,503,504].includes(error.status))break;
                    }
                }
                return {ok:false};
            })();
            return slot.promise;
        }
        function speak({text,utterance_id,gesture,onstart,onboundary,onend,onerror}) {
            if(!connected)return Promise.reject(new Error('请先连接本地数字人。'));
            preparedSlot=null;
            const part={text,id:utterance_id || `u_${window.crypto.randomUUID().replace(/-/g,'')}`,
                generation,onstart,onboundary,onend,onerror,created:Date.now(),started:false,cancelled:false,staleRetries:0,
                preparationLimit:profile?.voice==='personal-gpt-sovits'?PERSONAL_PREPARATION_LIMIT_MS:
                    Math.min(180000,Math.max(30000,text.length*700)),durationMs:null,startedAt:null,
                boundaries:null,boundaryIndex:0};
            current=part;const ticket=epoch,oldBinding=binding;
            return queueCommand(async()=>{
                if(ticket!==epoch || !validPart(part))return;
                const cue=features?.semantic_motion && GESTURES.has(gesture) && motion?.available.includes(gesture)?gesture:null;
                await request(`/avatar/${oldBinding}/speak`,post({text,utterance_id:part.id,generation:part.generation,...(cue?{gesture:cue}:{})}));
                if(validPart(part))schedulePoll(20);
            }).catch(async error=>{if(ticket===epoch && validPart(part))await failure(error,part);});
        }
        async function destroy(){unlisten();await disconnect();}
        return {connect,disconnect,destroy,interrupt,prepare,speak,snapshot,get connected(){return connected;}};
    }
    window.LocalAvatar={create};
})();
