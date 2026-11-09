/* Evidence-backed explanations, durable follow-ups and an interruptible browser teacher. */
(() => {
    'use strict';
    const $ = id => document.getElementById(id);
    const state = {session:null, context:{}, source:{}, messages:[], photo:null, options:null,
        epoch:0, busy:false, explaining:false, speech:0, recognition:null, failedMessage:null,
        turn:0, controller:null, activeMessage:null, phase:'idle', autoVoice:false, voiceMode:'speaker', needsBridge:false,
        playback:{step_index:0,sentence_index:0,spoken_chars:0}, narration:null, narrationProgress:null, lastSpokenText:''};
    const core=window.TutorRealtimeCore;
    let automaticVoice=null;
    let localAvatar=null;
    let avatarConnectTicket=0;
    let originalPaper=null;
    // Every local request prepares audio and lip features. Batch only complete
    // sentences already in memory, so short lessons do not re-prepare per line.
    // These are soft limits: an indivisible code/string span stays intact, while
    // the service's hard spoken-text limit is checked without truncating it.
    const AVATAR_GROUP_SOURCE_CHARS=256, AVATAR_GROUP_SPOKEN_CHARS=320, AVATAR_MAX_SPOKEN_CHARS=4000;
    const escape = value => String(value ?? '').replace(/[&<>"']/g,c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    async function request(path, options={}) {
        const response = await fetch(`${API_BASE}/api/tutor${path}`, options);
        const result = await response.json().catch(() => ({}));
        if (!response.ok) {const error=new Error(result.detail || `HTTP ${response.status}`);error.status=response.status;throw error;}
        return result;
    }
    const post = data => ({method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data)});
    const defaultStudent = () => localStorage.getItem('c_edu_role') === 'student' ? currentStudentId() : null;
    const snapshot = () => ({session:state.session,context:state.context,messages:state.messages,steps:tutorState.steps,index:tutorState.currentStep,source:tutorState.scriptSource,
        phase:state.phase,autoVoice:state.autoVoice,voiceMode:state.voiceMode,playback:{...state.playback},
        epoch:state.epoch,turn_id:state.turn,narration_id:state.speech,narration_progress:state.narrationProgress?{...state.narrationProgress}:null,
        avatar:localAvatar?.snapshot() || {connected:false,connecting:false}});
    const emit = (type, extra={}) => window.dispatchEvent(new CustomEvent('tutor-classroom',{detail:{type,...snapshot(),...extra}}));
    function live(text) { $('tutor-live-status').textContent = text; emit('status',{text}); }
    function phase(value,text) {state.phase=value;emit('phase',{phase:value,text});}
    const listeningPhase = () => state.autoVoice && ['listening','hearing','submitted'].includes(automaticVoice?.state)?'listening':'idle';
    function stop() {
        state.speech++;
        state.narration=null;
        state.narrationProgress=null;
        localAvatar?.interrupt().catch(()=>{});
        if (window.speechSynthesis) window.speechSynthesis.cancel();
        automaticVoice?.setTeacherSpeaking(false);
        $('tutor-avatar').classList.remove('speaking');
        phase(listeningPhase()==='listening'?'listening':'interrupted');
        live(state.autoVoice && state.voiceMode==='speaker' && automaticVoice?.state==='echo-guard'
            ?'讲解已暂停，正在等待外放尾音消退；看到“正在听你说”后再开口，也可直接输入问题。'
            :'讲解已暂停，可以继续提问。');
    }
    function interrupt() {
        const previous=state.activeMessage, session=state.session;
        state.turn++;state.controller?.abort();state.controller=null;state.activeMessage=null;
        state.busy=false;$('tutor-send').disabled=false;state.failedMessage=null;
        stop();
        if(previous && session)request(`/sessions/${session}/messages/cancel`,post({message_id:previous})).catch(()=>{});
    }
    function nextSpeechPart(narration,useAvatar) {
        let part=narration.queue.shift(), prepared=window.TutorSpeech.prepare(part.text);
        if(!useAvatar)return {part,prepared};
        // Personalized neural speech costs more than Windows TTS. Keep its
        // first group short without splitting an atomic sentence/code span.
        const personal=localAvatar?.snapshot().profile?.voice==='personal-gpt-sovits';
        const sourceLimit=personal?(narration.started?192:32):AVATAR_GROUP_SOURCE_CHARS;
        const spokenLimit=personal?(narration.started?320:48):AVATAR_GROUP_SPOKEN_CHARS;
        // Never wait for future deltas and never slice a sentence, operator,
        // quote or code fence. Raw offsets are from the original narration,
        // including any whitespace-only parts omitted from the speaking queue.
        while(narration.queue.length) {
            const next=narration.queue[0];
            if(next.end-part.start>sourceLimit)break;
            const text=narration.text.slice(part.start,next.end), candidate=window.TutorSpeech.prepare(text);
            if(candidate.text.length>spokenLimit)break;
            narration.queue.shift();part={...part,text,end:next.end};prepared=candidate;
        }
        if(prepared.text.length>AVATAR_MAX_SPOKEN_CHARS)throw new RangeError('数字人朗读片段过长，请拆成更小的步骤。');
        return {part,prepared};
    }
    function speechGesture(narration,part) {
        const info=localAvatar?.snapshot();
        if(!info?.features?.semantic_motion)return undefined;
        const type=narration.kind==='step'?tutorState.steps[narration.step_index]?.type:'';
        const text=part.text;
        const cue=type==='summary' || /总结|归纳|记住这|最后回顾/.test(text)?'summary'
            : /对比|相比|区别|分别来看/.test(text)?'compare'
            : /注意|关键|不能|一定要|特别留意/.test(text)?'emphasize'
            : /左边|看这里|这一行|图中/.test(text)?'point_left'
            : /[？?]|想一想|你觉得/.test(text) || ['question','check'].includes(type)?'question'
            : /首先|其次|第[一二三四五六七八九十]步|分成|依次/.test(text)?'enumerate'
            : 'explain';
        // Text selects an installed cue; generated prompts cannot manufacture
        // motion. Omitting an unavailable cue keeps the worker's stable pose.
        return info.motion?.available.includes(cue)?cue:undefined;
    }
    function avatarGroup(narration) {
        const group=nextSpeechPart(narration,true);
        return {...group,utterance_id:`u_${crypto.randomUUID().replace(/-/g,'')}`,
            gesture:speechGesture(narration,group.part),step_index:narration.step_index,
            epoch:narration.epoch,session:state.session,token:narration.token};
    }
    function prepareNextSpeech(narration) {
        if(narration!==state.narration || narration.token!==state.speech || !narration.active
            || !narration.audible || narration.prefetched || narration.nextStepPrepared
            || !localAvatar?.connected || !localAvatar.snapshot().features?.prepare_next_pcm
            || !localAvatar.prepare)return;
        let group;
        try {
            if(narration.queue.length) {
                const planned={...narration,queue:[...narration.queue]};
                group=avatarGroup(planned);narration.queue=planned.queue;narration.prefetched=group;
            } else if(narration.kind==='step' && narration.complete && narration.next
                && tutorState.voiceOn && $('tutor-auto-next').checked) {
                const index=narration.step_index+1,step=tutorState.steps[index];
                if(!step)return;
                const text=step.script || '',parts=core.sentences(text,true).parts;
                // This continues audible speech and has its preparation time
                // covered by the current group. Use the regular group size;
                // a fresh/manual step still starts with the shorter first group.
                const planned={text,queue:parts.map((part,index)=>({...part,index})).filter(part=>part.text.trim()),
                    step_index:index,kind:'step',started:true,epoch:narration.epoch,token:narration.token};
                if(!planned.queue.length)return;
                group=avatarGroup(planned);narration.nextStepPrepared=group;
            }
            if(group?.prepared.text.trim())
                Promise.resolve(localAvatar.prepare({text:group.prepared.text,utterance_id:group.utterance_id})).catch(()=>{});
        } catch(error) {
            // Optional preparation cannot interrupt audible media. Conversion
            // errors will be reported by the regular playback path if needed.
        }
    }
    function narrationProgress(narration,part,event,sourceOffset,revealedOffset=sourceOffset,caption=null,boundaryName=null) {
        // Positions always refer to the original UTF-16 source, even when C
        // operators expand into several spoken characters or parts are grouped.
        const offset=Math.min(part.end,Math.max(part.start,sourceOffset));
        const sentences=core.sentences(narration.text,true).parts;
        const sentenceIndex=sentences.findIndex(sentence=>sentence.text.trim()
            && (event==='end' || offset===part.end?sentence.end>=offset:sentence.end>offset));
        const index=sentenceIndex<0?Math.max(0,sentences.length-1):sentenceIndex;
        const sentence=sentences[index] || part;
        const previous=state.narrationProgress?.narration_id===narration.token?state.narrationProgress:null;
        const completed=event==='end'?part.end:offset;
        // A real group start reveals its first sentence only. The next sentence
        // requires an actual boundary, or the group's confirmed audio end.
        const started=event==='end'?part.end:Math.min(part.end,sentence.end);
        // Reveal only the real current word's source span. A sentence start
        // carries its range for navigation, but exposes none of its future text.
        const revealed=event==='end'?part.end:Math.min(part.end,Math.max(part.start,revealedOffset));
        state.narrationProgress={epoch:narration.epoch,narration_id:narration.token,turn_id:narration.turn,
            message_id:narration.message_id,kind:narration.kind,step_index:narration.step_index,event,
            raw_text:narration.text,source_start:part.start,source_end:part.end,source_offset:offset,
            sentence_index:index,sentence_start:sentence.start,sentence_end:sentence.end,
            started_chars:Math.max(previous?.started_chars || 0,started),
            revealed_chars:Math.max(previous?.revealed_chars || 0,revealed),
            completed_chars:Math.max(previous?.completed_chars || 0,completed),
            ...(caption?{caption_start:caption.start,caption_end:caption.end}:{} ),
            ...(['phrase-start','phrase-end','sentence-end'].includes(boundaryName)?{boundary_name:boundaryName}:{})};
        emit('narration-progress',state.narrationProgress);
    }
    function pumpSpeech() {
        const narration=state.narration;
        if(!narration || narration.token!==state.speech || narration.active)return;
        if(!narration.queue.length && !narration.prefetched) {
            if(narration.complete) {
                const handoff=narration.nextStepPrepared;
                if(handoff && narration.next && tutorState.voiceOn && $('tutor-auto-next').checked) {
                    state.narration=null;showStep(handoff.step_index,0,handoff);return;
                }
                state.narration=null;automaticVoice?.setTeacherSpeaking(false);
                $('tutor-avatar').classList.remove('speaking');phase(listeningPhase());
                const completed=narration.kind==='reply'?'答疑结束；听懂后点击“听懂了，继续讲”，也可以继续追问。':'这一段讲完了，可以继续提问。';
                live(completed+(state.autoVoice && state.voiceMode==='speaker'?'请等“正在听你说”出现后再开口。':''));
                if(narration.next && tutorState.voiceOn && $('tutor-auto-next').checked) {
                    narration.next();
                }
            // Keep the microphone gate across sentence and streaming gaps. Reopening
            // ASR between utterances can capture the teacher's acoustic tail.
            } else {$('tutor-avatar').classList.remove('speaking');phase('thinking');}
            return;
        }
        const useAvatar=Boolean(localAvatar?.connected);
        if(!tutorState.voiceOn || !useAvatar && !window.speechSynthesis) {
            state.narration=null;automaticVoice?.setTeacherSpeaking(false);phase('idle');return;
        }
        const voice=useAvatar?null:window.speechSynthesis.getVoices().find(v=>/zh|cmn/i.test(v.lang));
        if(!useAvatar && !voice) {state.narration=null;automaticVoice?.setTeacherSpeaking(false);phase('idle');live('当前设备没有中文朗读声音，请阅读文字或安装中文声音。');return;}
        if(!window.TutorSpeech?.prepare) {
            stop();phase('error');live('符号朗读组件未加载，请刷新页面；白板文字仍可阅读。');return;
        }
        let part, prepared,group;
        try {
            do {
                if(useAvatar) {
                    group=narration.prefetched || avatarGroup(narration);narration.prefetched=null;
                    ({part,prepared}=group);
                } else ({part,prepared}=nextSpeechPart(narration,false));
                if(!prepared.text.trim() && narration.kind==='step')state.playback.spoken_chars=part.end;
            } while(!prepared.text.trim() && narration.queue.length);
        } catch(error) {
            stop();phase('error');live('这段文字无法安全转换为朗读内容，请阅读白板或重新生成讲解。');return;
        }
        if(!prepared.text.trim()) {pumpSpeech();return;}
        const utterance=useAvatar?{}:new SpeechSynthesisUtterance(prepared.text);
        narration.utterance=utterance;
        narration.active=true;narration.started=true;narration.audible=false;utterance.lang='zh-CN';utterance.voice=voice;
        // Echo filtering needs what was actually spoken as well as the original
        // notation. Display, evidence and stored dialogue always keep raw text.
        state.lastSpokenText=(state.lastSpokenText+' '+part.text+' '+prepared.text).slice(-2400);
        // Gate before queuing speech, not onstart: browser callbacks can arrive late.
        automaticVoice?.setTeacherSpeaking(true);
        if(narration.kind==='step')state.playback={step_index:tutorState.currentStep,sentence_index:part.index,spoken_chars:part.start};
        utterance.onstart=()=>{
            if(narration!==state.narration || narration.token!==state.speech || narration.utterance!==utterance || !narration.active)return;
            narration.audible=true;
            $('tutor-avatar').classList.add('speaking');phase('speaking');
            narrationProgress(narration,part,'start',part.start);
            live(state.autoVoice && state.voiceMode==='speaker'
                ?'老师正在讲解；外放防回声已暂停识别，点击“打断提问”后再开口。'
                :'老师正在讲解，可以打断提问。');emit('speaking',{text:part.text});
            if(useAvatar)prepareNextSpeech(narration);
        };
        utterance.onboundary=event=>{
            if(narration!==state.narration || narration.token!==state.speech
                || !narration.active || narration.utterance!==utterance)return;
            const charIndex=Number.isFinite(event.charIndex)?Math.max(0,Math.floor(event.charIndex)):0;
            // A sentence boundary may carry the entire sentence's length,
            // which is a navigation span rather than a word already spoken.
            const charLength=event.name!=='sentence' && Number.isFinite(event.charLength)
                ?Math.max(0,Math.floor(event.charLength)):0;
            const offset=part.start+prepared.sourceOffset(charIndex);
            const revealed=part.start+prepared.sourceOffset(charIndex+charLength);
            if(narration.kind==='step')state.playback.spoken_chars=Math.max(state.playback.spoken_chars,offset);
            const caption=event.name==='phrase-start' && Number.isInteger(event.charEnd)
                && event.charEnd>charIndex && event.charEnd<=prepared.text.length
                ?{start:offset,end:part.start+prepared.sourceOffset(event.charEnd)}:null;
            narrationProgress(narration,part,'boundary',offset,revealed,caption,event.name);
        };
        utterance.onend=()=>{
            if(narration!==state.narration || narration.token!==state.speech || narration.utterance!==utterance || !narration.active)return;
            narration.active=false;
            if(narration.kind==='step')state.playback.spoken_chars=part.end;
            narrationProgress(narration,part,'end',part.end);
            $('tutor-avatar').classList.remove('speaking');pumpSpeech();
        };
        utterance.onerror=()=>{
            if(narration!==state.narration || narration.token!==state.speech || narration.utterance!==utterance || !narration.active)return;
            stop();tutorState.voiceOn=false;phase('error');live(useAvatar?'数字人播报失败，已停止声音；文字回答仍保留。可重新连接，或断开后手动选择普通朗读。':'语音播放失败，文字回答仍保留；可重试朗读。');
        };
        try {
            if(useAvatar) {
                localAvatar.speak({text:prepared.text,utterance_id:group.utterance_id,gesture:group.gesture,onstart:utterance.onstart,
                    onboundary:utterance.onboundary,onend:utterance.onend,onerror:utterance.onerror}).catch(utterance.onerror);
                phase('thinking');live(localAvatar.snapshot().features?.prepare_next_pcm
                    ?'本地数字人正在准备语音和口型，已完成的下一片段会静默预备；步骤将在当前声音结束后切换。'
                    :'本地数字人正在准备这段语音和口型，片段切换仍需短暂准备。');
            } else window.speechSynthesis.speak(utterance);
        }
        catch(error) {utterance.onerror();}
    }
    function beginSpeech(kind='reply',next=null,handoff=null) {
        if(!handoff)stop();state.narration={token:state.speech,epoch:state.epoch,turn:state.turn,message_id:state.activeMessage,
            step_index:tutorState.currentStep,kind,next,queue:[],active:false,started:false,audible:false,
            prefetched:handoff,nextStepPrepared:null,complete:false,text:'',queued:0};
    }
    function appendSpeech(text,complete=false,fromOffset=0) {
        const narration=state.narration;if(!narration)return;
        narration.text+=text;narration.complete=complete;
        const chunks=core.sentences(narration.text,complete).parts;
        for(let i=narration.queued;i<chunks.length;i++) {
            const part=chunks[i];if(part.end>fromOffset && part.text.trim())narration.queue.push({...part,index:i});
        }
        narration.queued=chunks.length;pumpSpeech();prepareNextSpeech(narration);
    }
    function speak(text,next,kind='reply',fromOffset=0,handoff=null) {
        beginSpeech(kind,next,handoff);appendSpeech(text,true,handoff?handoff.part.end:fromOffset);
    }
    function showStep(index,fromOffset=0,handoff=null) {
        if (index < 0 || index >= tutorState.steps.length) return;
        const validHandoff=handoff && handoff.step_index===index && handoff.epoch===state.epoch
            && handoff.session===state.session && handoff.token===state.speech && !state.activeMessage
            && (tutorState.steps[index].script || '').slice(handoff.part.start,handoff.part.end)===handoff.part.text
            && localAvatar?.connected && tutorState.voiceOn && $('tutor-auto-next').checked;
        if(!validHandoff){handoff=null;if(state.activeMessage)interrupt();else stop();}
        else {
            // A new source step needs its own caption/progress identity even
            // though the remote audio generation and prepared ID stay valid.
            state.speech++;state.narrationProgress=null;handoff={...handoff,token:state.speech};
        }
        tutorState.currentStep = index;
        state.playback={step_index:index,sentence_index:0,spoken_chars:fromOffset};
        const step = tutorState.steps[index];
        $('tutor-subtitle').textContent = step.script || '';
        $('tutor-step-code').hidden = !step.code; $('tutor-step-code').textContent = step.code || '';
        $('tutor-step-indicator').textContent = `第 ${index+1} / ${tutorState.steps.length} 步`;
        emit('step');
        speak(step.script || '', index + 1 < tutorState.steps.length ? () => showStep(index+1) : null,'step',fromOffset,handoff);
    }
    function renderMessages() {
        const box = $('tutor-messages'); box.replaceChildren();
        for (const message of state.messages) {
            const element = document.createElement('div'); element.className = `tutor-message ${message.role}`;
            const label = document.createElement('small'); label.textContent = message.role === 'user' ? '我的追问' : (message.source === 'llm' ? '老师 · 模型回答' : '老师 · 现有依据');
            const content = document.createElement('div'); content.textContent = message.text;
            element.append(label,content); box.append(element);
        }
        box.scrollTop = box.scrollHeight;
        emit('messages');
    }
    function renderEvidence(context) {
        originalPaper?.destroy();originalPaper=null;
        const box = $('tutor-evidence'); box.replaceChildren(); box.style.display = 'block';
        const origin = {personal_paper_check:'我的原卷纠错',graded_exam:'已批改试卷',question_bank:'题库',wrongbook:'错题记录',manual:'手动录入'}[context.origin] || '当前题目';
        const fields = [ ['讲解依据', `${origin} · ${context.source_question_id || '手动题目'} · 知识点 ${(context.kp_ids || []).join('、') || '待确定'}`],
            [context.answer_origin === 'student_supplied' ? '本轮录入 / 补充作答' : '学生原始作答', context.student_answer == null ? '原记录没有保存作答，可补充后重新生成讲解。' : String(context.student_answer) || '（未作答）'],
            ['参考答案', !context.reference_answer ? '未提供；可根据题目自身要求独立推导。' : String(context.reference_answer)] ];
        for (const [label,text] of fields) {
            const div = document.createElement('div'); div.className = 'tutor-evidence-detail';
            div.textContent = `${label}：${text}`; box.append(div);
        }
        if(window.PaperEvidence){
            const host=document.createElement('div');host.className='tutor-original-paper';box.append(host);
            originalPaper=window.PaperEvidence.create(host);originalPaper.render(context);
            if(!context.paper)host.style.height='auto';
        }
        const grading = context.grading || {};
        const verdict={correct:'正确',incorrect:'需要纠正',partial:'部分正确',uncertain:'暂时无法判断'}[grading.verdict];
        $('tutor-grading-result').textContent = verdict ? `${verdict} · ${grading.detail || grading.reason || ''}` : grading.pending || grading.needs_review || grading.provisional
            ? '本题待复核 / 暂定判断；讲解不会修改正式成绩。'
            : (grading.correct == null ? '' : (grading.correct ? '作答正确' : '作答有误') + ' · ' + (grading.detail || grading.reason || '详见批改报告'));
    }
    function renderPractice() {
        const list = $('tutor-practice-list'); list.replaceChildren();
        tutorState.exercises.forEach((exercise,index) => {
            const card = document.createElement('div'); card.className = 'card';
            const stem = document.createElement('p'); stem.textContent = `练习 ${index+1}：${exercise.stem}`; card.append(stem);
            if (exercise.options) {
                const entries = Array.isArray(exercise.options) ? exercise.options.map((value,i) => [String.fromCharCode(65+i),value]) : Object.entries(exercise.options);
                entries.forEach(([key,text]) => {
                    const label = document.createElement('label'); label.style.display = 'block';
                    const input = document.createElement('input'); input.type='radio'; input.name=`tutor-ex-${index}`; input.value=key;
                    label.append(input,document.createTextNode(` ${key}：${text}`)); card.append(label);
                });
            } else {
                const input = document.createElement('textarea'); input.id=`tutor-ex-in-${index}`; input.rows=3; input.style.width='100%'; card.append(input);
            }
            const button = document.createElement('button'); button.type='button'; button.textContent='提交练习';
            const feedback = document.createElement('div'); feedback.id=`tutor-ex-fb-${index}`; feedback.style.whiteSpace='pre-wrap';
            button.onclick = async () => {
                const answer = card.querySelector('input:checked')?.value ?? card.querySelector('textarea')?.value ?? '';
                if (!answer.trim()) { feedback.textContent='请先作答'; return; }
                const epoch = state.epoch; button.disabled=true;
                try {
                    const data = await request('/practice/check',post({exercise_id:exercise.id,student_input:answer,student_id:state.context.student_id || null}));
                    if (epoch === state.epoch) feedback.textContent=(data.correct == null ? '待人工评价' : data.correct ? '回答正确' : '还需要改进')+'\n'+(data.feedback_steps || []).join('\n');
                } catch(error) { if (epoch === state.epoch) feedback.textContent=error.message; }
                finally { button.disabled=false; }
            };
            card.append(button,feedback); list.append(card);
        });
        $('tutor-step-practice').style.display = tutorState.exercises.length ? 'block':'none';
    }
    function display(data) {
        if(state.session && state.session!==(data.session_id || data.id))disconnectAvatar();
        state.session = data.session_id || data.id;
        state.context = data.evidence || data.context;
        state.needsBridge=false;state.lastSpokenText='';
        state.messages = data.messages || []; state.failedMessage=null; renderMessages();
        tutorState.steps=data.script.steps || []; tutorState.kpIds=state.context.kp_ids || [];
        tutorState.scriptSource=data.script.source; tutorState.exercises=data.exercises || [];
        $('tutor-question-text').value=state.context.question_text || '';
        $('tutor-options').value=optionsText(state.context.options);
        $('tutor-answer').value=state.context.student_answer ?? '';
        $('tutor-answer').readOnly=state.context.answer_origin==='stored';
        $('tutor-reference').value=state.context.reference_answer ?? '';
        $('tutor-reference').readOnly=Boolean(state.context.source_question_id && state.context.reference_answer != null);
        $('tutor-student-id').value=state.context.student_id || '';
        const newClassroom=Boolean(window.LiveLesson?.openCurrent);
        $('tutor-step-classroom').style.display=newClassroom?'none':'block';
        if($('tutor-classroom-entry'))$('tutor-classroom-entry').hidden=!newClassroom;
        if($('tutor-text-fallback-toggle'))$('tutor-text-fallback-toggle').textContent='文字解析与配套练习';
        $('tutor-chat-status').textContent=data.script.source === 'llm' ? '可围绕当前题目连续追问。'
            :data.script.source === 'local_rule' ? '本题由本地 C 运算规则逐步验算；可继续追问，开放式问答使用已配置的讲解模型。'
            :'当前使用离线依据讲解；开放式问答需配置讲解模型。';
        // A new/restored explanation is silent until the student presses play.
        // Do not inherit the previous lesson's automatic narration setting.
        tutorState.voiceOn=false;$('tutor-auto-next').checked=false;$('tutor-voice-btn').textContent='朗读';
        renderEvidence(state.context); tutorRenderStepsNav(); showStep(0); renderPractice();
        emit('ready');
    }
    function enterDefaultClassroom() {
        if(!window.LiveLesson?.openCurrent)return;
        try {window.LiveLesson.openCurrent({autoConnect:false,discussion:true});}
        catch(error) {
            $('tutor-step-classroom').style.display='block';
            $('tutor-photo-status').textContent='讲解已生成；新版课堂暂未打开，可阅读下方文字解析或重新进入课堂。';
        }
    }
    async function explain(context={},entryOptions={}) {
        if (state.explaining || state.busy) return;
        if (state.photo && !$('tutor-ocr-confirm').checked) { $('tutor-photo-status').textContent='请先对照原图核对题目和作答，并勾选确认。'; return; }
        const text=$('tutor-question-text').value.trim();
        if (!text && !context.source_question_id && !state.source.source_question_id) { $('tutor-photo-status').textContent='请先输入题目或从错题本进入。'; return; }
        stop(); state.explaining=true;
        const epoch=++state.epoch; $('tutor-photo-status').textContent='正在依据题目和你的作答生成讲解…';
        try {
            const lines=$('tutor-options').value.split('\n').map(x=>x.trim()).filter(Boolean);
            const options=lines.length ? Object.fromEntries(lines.map((line,i)=>{const match=line.match(/^([A-Z])[：:]\s*(.*)$/);return match?[match[1],match[2]]:[String.fromCharCode(65+i),line];})) : null;
            const data=await request('/explain',post({question_text:text,options,
                student_answer:$('tutor-answer').value,reference_answer:$('tutor-reference').value || null,
                student_id:$('tutor-student-id').value || defaultStudent() || null,...state.source,...context}));
            if (epoch !== state.epoch) return;
            display(data);state.explaining=false;$('tutor-photo-status').textContent='讲解已生成';
            if(entryOptions.openClassroom!==false)enterDefaultClassroom();
            await history();return data;
        } catch(error) { if (epoch === state.epoch) $('tutor-photo-status').textContent='生成失败：'+error.message; }
        finally { if (epoch === state.epoch) state.explaining=false; }
    }
    async function ask(text,intent='question',options={}) {
        if (state.explaining) {live('初始讲解仍在生成，请稍后提问。');return;}
        text=String(text ?? $('tutor-followup').value).trim();
        if (!text) return;
        if (!state.session) { $('tutor-chat-status').textContent='请先生成讲解。'; return; }
        const retry=state.failedMessage?.text===text && state.failedMessage?.intent===intent?state.failedMessage:null;
        interrupt();state.busy=true;const epoch=state.epoch,turn=state.turn,session=state.session;
        const controller=new AbortController();state.controller=controller;
        if(state.recognition) {const manual=state.recognition;state.recognition=null;manual.abort();}
        if(!options.fromVoice && state.autoVoice)automaticVoice?.reset();
        phase('thinking');$('tutor-chat-status').textContent='老师正在结合本题、当前讲解位置与之前的对话回答…';
        const message=retry || {text,intent,playback:{...state.playback,spoken_chars:Math.min(20000,state.playback.spoken_chars)},message_id:crypto.randomUUID().replace(/-/g,'')};
        state.activeMessage=message.message_id;state.failedMessage=message;
        let partial='',reply=null;
        emit('partial',{text:''});
        beginSpeech('reply',options.resume?resumeLesson:null);phase('thinking');
        try {
            const response=await fetch(`${API_BASE}/api/tutor/sessions/${session}/messages/stream`,{...post(message),signal:controller.signal});
            await core.readEvents(response,(event,data)=>{
                if(epoch!==state.epoch || turn!==state.turn || controller.signal.aborted)return;
                if(event==='delta') {
                    partial+=data.text;emit('partial',{text:partial});appendSpeech(data.text);
                }
                if(event==='done') {
                    reply=data.reply;
                    if(!state.messages.some(m=>m.role==='assistant' && m.message_id===message.message_id))
                        state.messages.push({role:'user',text,message_id:message.message_id},reply);
                    state.failedMessage=null;state.needsBridge=intent!=='continue';renderMessages();
                    state.activeMessage=null;state.busy=false;
                    $('tutor-followup').value='';
                    $('tutor-chat-status').textContent=reply.source==='llm'?'回答完成；可以继续追问，听懂后点击继续讲。':'已整理当前题目的已有依据；模型服务暂不可用。';
                    emit('reply',{reply});history();
                    // Cached replies and offline fallbacks may have no delta events.
                    if(!partial)appendSpeech(reply.text,true);
                    else appendSpeech('',true);
                }
            },controller.signal);
            if(epoch===state.epoch && turn===state.turn)return reply;
        } catch(error) {
            if(epoch===state.epoch && turn===state.turn && error.name!=='AbortError') {
                stop();phase('error');$('tutor-chat-status').textContent=error.message+'；未完成的内容仅是临时字幕，可以重新发送。';
                emit('partial',{text:partial?partial+'\n（回答未完成，请重试）':''});live($('tutor-chat-status').textContent);
            }
        } finally {
            if(epoch===state.epoch && turn===state.turn) {
                state.busy=false;state.controller=null;state.activeMessage=null;$('tutor-send').disabled=false;
                if(!state.narration && state.phase!=='error')phase(listeningPhase());
            }
        }
    }
    function resumeLesson() {
        if(!state.session || !tutorState.steps.length)return;
        const index=state.playback.step_index, offset=state.playback.spoken_chars;
        const text=tutorState.steps[index]?.script || '';
        tutorState.voiceOn=true;$('tutor-auto-next').checked=true;
        if(offset>=text.length) {
            if(index+1<tutorState.steps.length)showStep(index+1);
            else {phase(listeningPhase());live('本题讲解已完成，可以继续追问或做配套练习。');}
        } else showStep(index,offset);
    }
    async function continueLesson() {
        if(state.explaining)return;
        if(state.needsBridge) {
            tutorState.voiceOn=true;$('tutor-auto-next').checked=true;
            return ask('我已经听懂刚才的答疑，请简短衔接后继续讲解。','continue',{resume:true});
        }
        interrupt();resumeLesson();
    }
    async function toggleAutoVoice() {
        if(state.autoVoice || automaticVoice?.enabled) {disableAutoVoice();return false;}
        if(!state.session) {live('请先生成或选择本题讲解，再开启语音对话。');return false;}
        if(!window.RealtimeVoice) {live('语音组件未加载，请刷新页面；仍可用文字提问。');return false;}
        const epoch=state.epoch;
        automaticVoice ||= window.RealtimeVoice.create({
            onSpeechStart:()=>{interrupt();phase('listening');live('已停止讲解，正在听你的问题；说完稍作停顿即可。');},
            onTranscript:text=>{
                if(!state.autoVoice || !state.session || document.hidden)return;
                emit('dictation',{text,submitted:true,auto:true});
                const intent=/^(?:我(?:已经)?(?:明白|听懂|理解)了[，,。 ]*)?(?:继续(?:讲解|讲|说)?|接着(?:讲|说)|往下讲)[。！! ]*$/.test(text.trim())?'continue':'question';
                if(intent==='continue')continueLesson();else ask(text,'question',{fromVoice:true});
            },
            onTranscriptPreview:text=>emit('dictation',{text}),
            onStatus:text=>{live(text);emit('voice',{enabled:Boolean(automaticVoice?.enabled),mode:state.voiceMode,text});},
            onState:info=>{state.autoVoice=Boolean(info.enabled);emit('voice',{enabled:state.autoVoice,mode:state.voiceMode,listening:Boolean(info.listening)});
                if(info.listening && !state.busy && !state.narration)phase('listening');},
            getSpokenText:()=>state.lastSpokenText
        });
        automaticVoice.setMode(state.voiceMode);
        automaticVoice.setTeacherSpeaking(Boolean(state.narration?.started || state.narration?.active));
        const enabled=await automaticVoice.enable();
        if(epoch!==state.epoch || document.hidden) {automaticVoice.disable();return false;}
        state.autoVoice=Boolean(enabled);emit('voice',{enabled:state.autoVoice,mode:state.voiceMode});
        if(enabled) {tutorState.voiceOn=true;automaticVoice.setTeacherSpeaking(Boolean(state.narration?.started || state.narration?.active));
            phase(state.narration?.active?'speaking':state.busy?'thinking':listeningPhase());}
        return state.autoVoice;
    }
    function disableAutoVoice() {
        automaticVoice?.disable();state.autoVoice=false;emit('voice',{enabled:false,mode:state.voiceMode});
        if(state.phase==='listening')phase('idle');
    }
    function setVoiceMode(mode) {
        if(mode!=='speaker' && mode!=='headphones')return false;
        state.voiceMode=mode;
        automaticVoice?.setMode(mode);
        emit('voice',{enabled:state.autoVoice,mode});
        return true;
    }
    async function history() {
        const epoch=state.epoch;
        try {
            const data=await request('/sessions'); if (epoch !== state.epoch) return;
            const box=$('tutor-history'); box.replaceChildren();
            const title=document.createElement('p'); title.textContent='最近的讲解课堂'; box.append(title);
            if (!data.sessions.length) { title.textContent='还没有讲解记录：从错题本进入，或在下方输入题目与作答。'; return; }
            const select=document.createElement('select');
            const prompt=document.createElement('option'); prompt.textContent='选择一轮讲解继续追问'; prompt.value=''; select.append(prompt);
            data.sessions.forEach(item => { const option=document.createElement('option'); option.value=item.id; option.textContent=`${item.question_text} · ${item.message_count/2} 次追问`; select.append(option); });
            select.onchange=async () => {
                if (!select.value || state.busy || state.explaining) return;
                end(); const epoch=++state.epoch;
                try { const data=await request(`/sessions/${select.value}`); if (epoch===state.epoch) { state.source={source_question_id:data.context.source_question_id,exam_session_id:data.context.exam_session_id,paper_check_job_id:data.context.paper_check_job_id}; state.options=data.context.options; clearPhoto(); display(data); enterDefaultClassroom(); } }
                catch(error) {if(epoch===state.epoch)$('tutor-chat-status').textContent=error.message;}
            };
            box.append(select);
        } catch(error) { if (epoch === state.epoch) $('tutor-history').textContent=error.message; }
    }
    async function capabilities() {
        const epoch=state.epoch;
        try {
            const data=await request('/status'); if (epoch !== state.epoch) return;
            const box=$('tutor-capabilities'); box.replaceChildren();
            const text=document.createElement('p'); text.textContent=`拍照识题：${data.vision_available ? '参数已配置，请检测连接并核对识别结果':'待配置完整视觉密钥'}；讲解与追问：${data.llm_available ? '参数已配置，尚不代表连接成功':'离线依据模式，待录入完整密钥'}。生成讲解后进入文字答疑课堂，可对照原卷逐步阅读并随时追问。`; box.append(text);
            if (data.can_configure) {
                const details=document.createElement('details'); const summary=document.createElement('summary'); summary.textContent='管理员：配置识题与讲解模型'; details.append(summary);
                const form=document.createElement('form');
                const preset=document.createElement('button');preset.type='button';preset.textContent='一键填入 DeepSeek 参数（不包含密钥）';form.append(preset);
                for (const field of Object.keys(data.config)) {
                    const label=document.createElement('label'); label.className='tutor-field';
                    label.textContent=field.replace('TUTOR_LLM','讲解').replace('TUTOR_VISION','识题').replace('_API_KEY','密钥').replace('_BASE_URL','接口地址').replace('_MODEL','模型名称');
                    const input=document.createElement('input'); input.name=field; input.maxLength=2000;
                    input.type=field.endsWith('API_KEY')?'password':'text'; input.autocomplete='off';
                    input.value=field.endsWith('API_KEY')?'':data.config[field];
                    input.placeholder=field.endsWith('API_KEY')?(data.config[field]?'已配置，留空保留':'输入服务密钥'):field.endsWith('BASE_URL')?'https://你的服务地址/v1':'服务提供的模型名称';
                    label.append(input);form.append(label);
                }
                const button=document.createElement('button');button.textContent='保存并应用'; form.append(button);
                const result=document.createElement('p');result.setAttribute('role','status');form.append(result);
                const values=()=>Object.fromEntries(new FormData(form));
                const validate=()=>{const keys=Object.entries(values()).filter(([field,value])=>field.endsWith('API_KEY') && value);if(keys.some(([,value])=>/[\s＊•…\x00-\x1f\x7f]|\.\.\./.test(value))){result.textContent='密钥含空白、控制字符或省略标记，请复制完整原始密钥；未保存，也未向服务发送请求。';return false;}if(keys.some(([,value])=>value.includes('*')))result.textContent='实际输入含星号，疑似展示掩码；服务商验证通过后才保存，失败保留原配置。不要删除或猜测字符。';return true;};
                preset.onclick=()=>{for(const prefix of ['TUTOR_LLM','TUTOR_VISION']){form.elements.namedItem(prefix+'_BASE_URL').value='https://api.deepseek.com';form.elements.namedItem(prefix+'_MODEL').value='deepseek-flash';}result.textContent='地址与模型已填入；请在密钥框输入完整 Key。不要复制带星号的展示值。';};
                for(const [kind,label] of [['llm','检测讲解连接'],['vision','检测识题连接']]){
                    const check=document.createElement('button');check.type='button';check.textContent=label;check.style.marginLeft='8px';
                    check.onclick=async()=>{if(!validate())return;check.disabled=true;result.textContent='正在发送一条合成测试请求，不上传学生数据；可能产生少量 API 用量…';
                        try{const response=await request('/config/check',post({kind,values:values()}));result.textContent=response.message;}
                        catch(error){result.textContent=error.message;}finally{check.disabled=false;}};
                    form.append(check);
                }
                form.onsubmit=async event => {
                    event.preventDefault(); if(!validate())return;button.disabled=true;
                    try { await request('/config',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({values:values()})}); await capabilities(); }
                    catch(error){result.textContent=error.message;} finally{button.disabled=false;}
                };
                details.append(form);box.append(details);
            } else if (!data.llm_available || !data.vision_available) {
                const hint=document.createElement('p');hint.textContent='请管理员配置完整密钥。若打不开管理员设置，可在项目文件夹双击“一键配置DeepSeek.cmd”，在本机私密输入；它不会要求你将密钥发到聊天。配置说明：';
                const link=document.createElement('a');link.href=`${API_BASE}/api/tutor/guide`;link.target='_blank';link.textContent='讲解服务接入说明'; hint.append(link);box.append(hint);
            }
        } catch(error) { if (epoch===state.epoch) $('tutor-capabilities').textContent=error.message; }
    }
    function clearPhoto() {
        if (state.photo) URL.revokeObjectURL(state.photo);
        state.photo=null; $('tutor-photo-preview').hidden=true; $('tutor-ocr-confirm-wrap').hidden=true; $('tutor-ocr-confirm').checked=false;
    }
    function optionsText(options) {
        if (!options) return '';
        return (Array.isArray(options)?options.map((value,i)=>[String.fromCharCode(65+i),value]):Object.entries(options)).map(([key,text])=>`${key}:${text}`).join('\n');
    }
    async function gradedQuestions() {
        const epoch=state.epoch;
        const box=$('tutor-graded-questions');box.textContent='正在读取已批改题目…';
        try {
            const data=await request(`/questions?student_id=${encodeURIComponent($('tutor-student-id').value || defaultStudent() || '')}`);
            if (epoch!==state.epoch)return;box.replaceChildren();
            if (!data.questions.length){box.textContent='没有保存题目明细的批改记录，可上传答卷完成批改后再进入。';return;}
            for (const q of data.questions){
                const card=document.createElement('article');card.className='card';
                const title=document.createElement('p');title.textContent=`${q.question_id}：${q.stem}`;
                const answer=document.createElement('pre');answer.style.whiteSpace='pre-wrap';answer.textContent=`参考答案：${q.reference_answer ?? '等待教师确认'}`;
                const detail=document.createElement('button');detail.type='button';detail.textContent='详见解析';detail.onclick=()=>window.LiveLesson.detail(q.question_id,q.student_id,q.exam_session_id);
                const video=document.createElement('button');video.type='button';video.className='primary';video.textContent='互动讲解';video.onclick=()=>window.LiveLesson.startQuestion(q.question_id,q.student_id,q.exam_session_id);
                card.append(title,answer,detail,document.createTextNode(' '),video);box.append(card);
            }
        }catch(error){if(epoch===state.epoch)box.textContent=error.message;}
    }
    async function photo(input) {
        const file=input.files?.[0]; if (!file || state.busy || state.explaining) return;
        reset(); $('tutor-manual-area').style.display='block';
        state.photo=URL.createObjectURL(file); $('tutor-photo-preview').src=state.photo; $('tutor-photo-preview').hidden=false;
        $('tutor-photo-status').textContent='正在识别题目与实际作答…'; const epoch=state.epoch;
        const form=new FormData();form.append('file',file);
        try {
            const data=await request('/photo',{method:'POST',body:form}); if(epoch!==state.epoch)return;
            if (!data.ok) throw new Error(data.reason || '识别失败');
            state.options=data.options; $('tutor-options').value=optionsText(data.options); $('tutor-question-text').value=data.ocr_text;
            $('tutor-answer').value=data.student_answer || '';
            $('tutor-ocr-confirm-wrap').hidden=false; tutorRenderValidation(data.validation);
            $('tutor-photo-status').textContent='请核对题目、选项和作答；看不清的 [?] 请手动补全。';
        } catch(error){if(epoch===state.epoch){$('tutor-ocr-confirm-wrap').hidden=false;$('tutor-photo-status').textContent=error.message+'；可以对照原图手动输入题目与作答，核对后勾选确认。';}}
    }
    function reset() {
        originalPaper?.destroy();originalPaper=null;
        disconnectAvatar();
        emit('reset');
        interrupt();disableAutoVoice();state.epoch++;state.session=null;state.context={};state.source={};state.options=null;
        state.needsBridge=false;state.lastSpokenText='';state.playback={step_index:0,sentence_index:0,spoken_chars:0};phase('idle');
        state.messages=[];state.busy=false;state.explaining=false;state.failedMessage=null;
        if(state.recognition){state.recognition.abort();state.recognition=null;}
        clearPhoto(); renderMessages(); $('tutor-send').disabled=false;
        $('tutor-question-text').value='';$('tutor-options').value='';$('tutor-answer').value='';$('tutor-reference').value='';$('tutor-evidence').style.display='none';
        $('tutor-answer').readOnly=false;$('tutor-reference').readOnly=false;
        $('tutor-history').replaceChildren();$('tutor-capabilities').textContent='请进入课堂检查服务状态。';$('tutor-graded-questions').replaceChildren();
        $('tutor-student-id').value=defaultStudent() || '';
        $('tutor-step-classroom').style.display='none';$('tutor-step-practice').style.display='none';
        if($('tutor-classroom-entry'))$('tutor-classroom-entry').hidden=true;
        $('tutor-chat-status').textContent='';$('tutor-photo-status').textContent='';$('tutor-followup').value='';
    }
    function openQuestion(id,sid,examSession,answer,embedded=false) {
        reset();state.source={source_question_id:id,exam_session_id:examSession || null};
        $('tutor-student-id').value=String(sid || defaultStudent() || '');$('tutor-answer').value=answer ?? '';
        if (!embedded) gotoTab('tutor');$('tutor-manual-area').style.display='block';return explain({}, {openClassroom:!embedded});
    }
    function openPaperQuestion(jobId,questionId) {
        reset();state.source={paper_check_job_id:jobId,source_question_id:questionId};
        $('tutor-manual-area').style.display='block';
        return explain({student_id:defaultStudent() || null,exam_session_id:null}, {openClassroom:false});
    }
    const originalInit=window.initTutorTab;
    window.initTutorTab=() => {const sid=$('tutor-student-id'),previous=sid.value;originalInit();sid.disabled=localStorage.getItem('c_edu_role')==='student';if(!sid.disabled&&!previous)sid.value='';capabilities();history();};
    window.tutorExplain=explain;window.tutorUploadPhoto=photo;window.tutorShowStep=showStep;
    window.tutorRenderPractice=renderPractice;
    window.tutorRenderValidation=data=>{$('tutor-validation').textContent=data?`${data.level==='error'?'请补全题目':'识别提示'}：${(data.issues || []).join('；') || '请核对题目和选项'}`:'';};
    window.tutorRenderStepsNav=()=>{const box=$('tutor-steps-nav');box.replaceChildren();tutorState.steps.forEach((step,index)=>{const button=document.createElement('button');button.type='button';button.textContent=`${index+1}.${stepTypeLabel(step.type)}`;button.onclick=()=>showStep(index);box.append(button);});};
    window.tutorToggleVoice=() => {tutorState.voiceOn=!tutorState.voiceOn;$('tutor-voice-btn').textContent=tutorState.voiceOn?'静音':'朗读';if(tutorState.voiceOn)resumeLesson();else stop();};
    $('tutor-chat-form').onsubmit=event=>{event.preventDefault();ask();};
    $('tutor-question-text').addEventListener('input',() => {state.source={};state.options=null;$('tutor-answer').readOnly=false;$('tutor-reference').readOnly=false;if(state.photo)$('tutor-ocr-confirm').checked=false;});
    $('tutor-answer').addEventListener('input',() => {if(state.photo)$('tutor-ocr-confirm').checked=false;});
    $('tutor-options').addEventListener('input',() => {if(state.photo)$('tutor-ocr-confirm').checked=false;});
    const Recognition=window.SpeechRecognition || window.webkitSpeechRecognition;
    $('tutor-mic').disabled=!Recognition;$('tutor-mic').title=Recognition?'识别后请核对文字，再发送':'当前浏览器不支持语音输入，请使用文字';
    $('tutor-mic').onclick=() => {
        if(state.recognition){state.recognition.stop();return;}
        if(state.explaining){$('tutor-chat-status').textContent='初始讲解正在生成，请稍后输入语音。';return;}
        disableAutoVoice();interrupt();const recognition=new Recognition();state.recognition=recognition;recognition.lang='zh-CN';recognition.interimResults=true;
        const epoch=state.epoch;
        $('tutor-mic').textContent='停止语音输入';
        $('tutor-chat-status').textContent='正在听你说话，识别后请核对文字再发送。';
        recognition.onresult=event=>{if(epoch===state.epoch && state.recognition===recognition){$('tutor-followup').value=Array.from(event.results).map(r=>r[0].transcript).join('');emit('dictation',{text:$('tutor-followup').value});}};
        recognition.onerror=()=>{if(epoch===state.epoch && state.recognition===recognition){$('tutor-chat-status').textContent='语音输入不可用，请检查麦克风权限或输入文字。';emit('micstatus',{text:$('tutor-chat-status').textContent});}};
        recognition.onend=()=>{if(state.recognition===recognition)state.recognition=null;if(epoch===state.epoch){$('tutor-mic').textContent='语音输入';emit('micend');}};
        try {recognition.start();} catch(error) {state.recognition=null;$('tutor-mic').textContent='语音输入';$('tutor-chat-status').textContent='语音输入启动失败，可继续使用文字追问。';}
    };
    function end() {interrupt();disconnectAvatar();disableAutoVoice();state.recognition?.abort();state.recognition=null;
        tutorState.voiceOn=false;$('tutor-auto-next').checked=false;$('tutor-voice-btn').textContent='朗读';phase('idle');}
    new MutationObserver(()=>{if(!$('section-tutor').classList.contains('active'))end();}).observe($('section-tutor'),{attributes:true,attributeFilter:['class']});
    window.addEventListener('pagehide',()=>{end();clearPhoto();});
    document.addEventListener('visibilitychange',()=>{if(document.hidden)end();});
    window.addEventListener('storage',event=>{if(event.key==='c_edu_token')reset();});
    async function connectAvatar(video) {
        if(!state.session)throw new Error('请先生成本题讲解。');
        if(!window.LocalAvatar)throw new Error('数字人组件未加载，请刷新页面。');
        stop();phase('idle');live('正在连接本地数字人；不会自动播报或开启麦克风。');
        const closing=disconnectAvatar(),ticket=avatarConnectTicket;
        await closing;if(ticket!==avatarConnectTicket)return false;
        const epoch=state.epoch,session=state.session;
        const avatar=window.LocalAvatar.create({video,request,onState:info=>{
            if(localAvatar!==avatar)return;
            emit('avatar',{avatar:info});
            if(info.error && !info.connected && !info.connecting){
                tutorState.voiceOn=false;state.narration=null;automaticVoice?.setTeacherSpeaking(false);
                $('tutor-avatar').classList.remove('speaking');phase('error');live(info.error+' 文字仍可阅读；可重新连接或手动选择普通朗读。');
            }
        }});localAvatar=avatar;
        try {
            const result=await avatar.connect(session);
            if(ticket!==avatarConnectTicket || localAvatar!==avatar || epoch!==state.epoch || session!==state.session){await avatar.destroy();return false;}
            live('本地数字人音视频已连接。点击“开始讲解”后播放；可打断追问，本人形象在本机渲染，不是真人通话。');return result;
        }catch(error){await avatar.destroy();if(localAvatar===avatar)localAvatar=null;emit('avatar');throw error;}
    }
    function disconnectAvatar() {
        avatarConnectTicket++;
        const avatar=localAvatar;localAvatar=null;
        if(!avatar)return Promise.resolve();
        state.speech++;state.narration=null;automaticVoice?.setTeacherSpeaking(false);
        state.narrationProgress=null;
        $('tutor-avatar').classList.remove('speaking');emit('avatar');
        return avatar.destroy();
    }
    window.TutorClassroom={openQuestion,openPaperQuestion,ask,stop,interrupt,continueLesson,toggleAutoVoice,setVoiceMode,reset,gradedQuestions,snapshot,showStep,
        connectAvatar,disconnectAvatar,
        play(index=tutorState.currentStep){tutorState.voiceOn=true;$('tutor-auto-next').checked=true;showStep(index);},
        microphone(){if(Recognition)$('tutor-mic').click();},
        end,
        microphoneAvailable:Boolean(Recognition)};
})();
