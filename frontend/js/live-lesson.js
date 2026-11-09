/* Default lesson whiteboard; local media connects silently, speech stays opt-in. */
(() => {
    'use strict';
    const classroom = window.TutorClassroom;
    let active=false, loading=false, generation=0, submission=0, avatarAction=0, timer=null, started=0, previousFocus=null, mode='live', discussion=false;
    let phase='idle', autoVoice=false, voiceListening=false, voiceMode='speaker', replyDisplay='', voiceTogglePending=false, voiceModePending=false;
    let avatarPending=false, captionTrack=null, readReplies=false;
    // Keep generated text in the classroom, but reveal the live board only from
    // actual speech events. Media reconnects and message renders cannot unlock it.
    const heardSteps=new Map();
    const heardReplies=new Map();
    let replyNarration=null, lastData=null, compositor=null, compositorState={ready:false}, composingVideo=null, connectedProfile=null, compositorAccepted=false;
    const dialog=document.createElement('dialog');dialog.id='live-lesson';dialog.className='live-lesson';
    dialog.setAttribute('aria-labelledby','lesson-title');
    dialog.innerHTML=`<header class="lesson-header"><button type="button" data-lesson="close" class="lesson-return" aria-label="结束课堂，返回批改结果"><span aria-hidden="true">‹</span> 返回批改</button><div class="lesson-heading"><span class="lesson-kicker">C LANGUAGE · ONE-TO-ONE</span><strong id="lesson-title">实时互动讲解</strong><small id="lesson-mode"></small></div><span id="lesson-phase" data-phase="idle" role="status" aria-live="polite">准备就绪</span><span id="lesson-time" aria-label="本次课堂时长">00:00</span><button type="button" data-lesson="fullscreen" class="lesson-fullscreen" aria-label="切换全屏">全屏</button></header>
        <div id="lesson-status" role="status" aria-live="polite"></div>
        <main class="lesson-content"><section id="lesson-original-paper" class="lesson-original-paper" aria-label="原卷与当前题目批注" hidden></section><div class="lesson-study"><section class="lesson-pinned-question" aria-label="本题题目，讲解时保持显示"><span class="lesson-tag">本题</span><h2 id="lesson-question">正在读取题目…</h2><pre id="lesson-options"></pre><small id="lesson-original-status" class="lesson-original-status"></small></section><details id="lesson-question-panel" class="lesson-question"><summary><span class="lesson-tag">作答与评分依据</span><span id="lesson-question-preview">核对我的作答与参考答案</span><span id="lesson-grade"></span><span class="lesson-question-toggle">展开依据</span></summary><div class="lesson-question-body"><div class="lesson-answers"><div class="lesson-answer"><small>我的作答</small><pre id="lesson-answer"></pre></div><div class="lesson-answer reference"><small>参考答案</small><pre id="lesson-reference"></pre></div></div><small class="lesson-evidence-note">待复核 / 暂定判断不代表最终成绩。</small></div></details>
        <section class="lesson-board" aria-labelledby="lesson-board-title"><div class="lesson-board-toolbar"><span class="lesson-tag">C 语言 · 课件白板</span><span class="lesson-board-hint">随讲解逐步呈现</span><button type="button" data-lesson="read-analysis">阅读完整解析</button></div><div id="lesson-paper" class="lesson-paper" tabindex="0" aria-label="讲解白板，可滚动阅读"><h2 id="lesson-board-title">思路分析</h2><p id="lesson-reveal-hint" class="lesson-reveal-hint">点击“开始讲解”，完成一个推导，显示一条板书。</p><div id="lesson-steps"></div></div><div class="lesson-subtitle"><span class="lesson-subtitle-label">当前讲解</span><p id="lesson-subtitle" tabindex="0" aria-live="polite">等待老师开始讲解…</p></div></section></div>
        <aside class="lesson-rail" id="lesson-rail" aria-label="AI讲解老师画面"><section class="lesson-teacher" id="lesson-teacher" aria-label="本地数字人"><div class="lesson-presenter-stage"><video id="lesson-avatar-video" class="lesson-avatar-video composited-source" playsinline muted hidden aria-label="本人形象的AI合成数字人实时视频"></video><canvas id="lesson-avatar-canvas" class="lesson-avatar-canvas" hidden aria-label="去除背景的本人形象，AI合成讲解老师"></canvas><div id="lesson-presenter-placeholder" role="status"><strong>本地数字人老师</strong><span>连接后显示本人视频形象</span></div><div class="lesson-teacher-caption"><div><strong>C 语言 · 一对一辅导</strong><span id="lesson-avatar-label">等待本地数字人连接</span></div><span class="lesson-ai-badge">AI 合成</span></div><span id="lesson-media-state" class="lesson-media-state">尚未连接数字人</span></div></section></aside><p id="lesson-captions" class="lesson-captions" aria-label="当前语音字幕" aria-live="off" hidden></p></main>
        <footer class="lesson-footer"><div class="lesson-controls"><div class="lesson-main-actions"><button type="button" data-lesson="play" class="primary">开始讲解</button><button type="button" data-lesson="pause" class="lesson-interrupt">打断提问</button><button type="button" data-lesson="auto-voice" aria-pressed="false" aria-describedby="lesson-voice-help">开启自动语音对话</button><button type="button" data-lesson="video" class="primary" hidden>进入互动讲解</button></div><div class="lesson-avatar-actions" id="lesson-avatar-actions"><button type="button" data-lesson="connect-avatar">连接本地数字人</button><button type="button" data-lesson="disconnect-avatar" hidden>断开数字人</button></div><div class="lesson-step-navigation"><button type="button" data-lesson="previous" aria-label="上一讲解步骤">上一步</button><span id="lesson-step-count" aria-label="当前讲解步骤"></span><button type="button" data-lesson="next" aria-label="下一讲解步骤">下一步</button></div></div>
        <section id="lesson-dialogue" class="lesson-dialogue" aria-labelledby="lesson-chat-title"><div class="lesson-dialogue-heading"><h2 id="lesson-chat-title">没听懂？随时问老师</h2><div class="lesson-prompts" aria-label="提问提示"><button type="button" data-lesson="prompt-why">我错在哪一步？</button><button type="button" data-lesson="prompt-example">举个小例子</button><button type="button" data-lesson="prompt-hint">给我一个提示</button></div></div><form id="lesson-form"><label class="lesson-input"><span class="sr-only">向老师提问</span><textarea id="lesson-input" rows="1" maxlength="4000" autocomplete="off" placeholder="输入你的问题，例如：为什么 25 / 3 等于 8？"></textarea></label><div class="lesson-compose-actions"><button type="button" data-lesson="mic">语音输入</button><button id="lesson-send" class="primary" type="submit">发送提问</button></div></form><div class="lesson-extras"><p class="lesson-dialogue-hint">围绕本题连续追问 · 外放时先点“打断提问”再开口</p><details id="lesson-history" class="lesson-extra-panel"><summary>答疑记录</summary><div class="lesson-extra-body"><h3>课堂答疑记录</h3><button type="button" data-lesson="read-replies">阅读完整回答</button><div id="lesson-messages" role="log" aria-label="课堂对话记录"></div><div id="lesson-reply" role="region" aria-label="老师对追问的回答" hidden></div></div></details><details id="lesson-settings" class="lesson-settings lesson-extra-panel"><summary>语音与隐私</summary><div class="lesson-extra-body"><h3>语音设置与隐私</h3><label id="lesson-voice-mode-wrap" class="lesson-voice-mode">语音模式 <select id="lesson-voice-mode" aria-describedby="lesson-voice-help"><option value="speaker">外放防回声（默认）</option><option value="headphones">耳机开口打断（必须耳机）</option></select></label><p id="lesson-voice-help" class="lesson-voice-help"></p><p class="lesson-privacy-note">AI 合成数字人不是真人通话。本人视频、音色合成与渲染留在本机；问答文字仍使用已配置的模型。课堂仅显示透明视频，声音与麦克风需主动开启。</p><small class="lesson-persona-note" id="lesson-persona-note">等待本人视频形象 · 非真人通话</small></div></details></div></section></footer>`;
    document.body.append(dialog);
    const $=id=>document.getElementById(id);
    const button=action=>dialog.querySelector(`[data-lesson="${action}"]`);
    const paperView=window.PaperEvidence?.create($('lesson-original-paper'));
    let paperContext=null;
    function renderPaper(context){
        // Context objects survive speech and message updates. Do not fetch the
        // same original again whenever a sentence or playback state changes.
        if(context===paperContext)return;
        paperContext=context;
        const paper=paperView?.render(context);
        const available=Boolean(paper?.available);
        $('lesson-original-paper').hidden=!available;
        $('lesson-original-status').hidden=available;
        $('lesson-original-status').textContent=paper?.message || '当前题目未关联上传原卷，以下讲解依据为已保存的题目与作答。';
        dialog.classList.toggle('has-original-paper',available);
    }
    function clearPaper(){
        paperView?.clear();paperContext=null;
        $('lesson-original-paper').hidden=true;$('lesson-original-status').textContent='';
        dialog.classList.remove('has-original-paper');
    }
    const isVideoProfile=p=>Boolean(p && !Array.isArray(p) && p.profile_id==='teacher_video_v1'
        && p.layout==='rgb-alpha-side-by-side-v1' && Number.isSafeInteger(p.width) && Number.isSafeInteger(p.height)
        && p.width>=64 && p.height>=64 && p.width<=1920 && p.height<=1920 && !(p.width%2) && !(p.height%2)
        && p.width*p.height<=1048576 && Number.isSafeInteger(p.frame_count) && p.frame_count>=1 && p.frame_count<=18000
        && Number.isFinite(p.source_fps) && p.source_fps>=1 && p.source_fps<=60);
    function prepareCompositor(){
        if(!window.AvatarCompositor || compositor)return;
        const component=window.AvatarCompositor.create({video:$('lesson-avatar-video'),canvas:$('lesson-avatar-canvas'),videoOnly:true,onState:info=>{
            if(compositor!==component)return;
            compositorState=info;
            if(info.fallback)clearCaptions();
            if(active)paintAvatar(classroom.snapshot().avatar || {});
        }});
        compositor=component;
        component.load().then(()=>{if(compositor===component && active && mode==='live')setAvatar();}).catch(()=>{if(compositor===component && active)setAvatar();});
    }
    function paintAvatar(info){
        const connected=Boolean(info.connected),connecting=Boolean(info.connecting || avatarPending && !connected);
        const packed=isVideoProfile(info.profile || connectedProfile);
        const transparent=Boolean(connected && packed && compositorAccepted && compositorState.ready
            && compositorState.transparent && compositorState.mode==='video');
        // Only a fully composited transparent frame is presentable. The raw RTC
        // source stays invisible even during load, failure or legacy callbacks.
        $('lesson-avatar-video').hidden=!connected;
        $('lesson-avatar-video').classList.add('composited-source');
        $('lesson-avatar-canvas').hidden=!transparent;
        const placeholder=$('lesson-presenter-placeholder');placeholder.hidden=transparent;
        placeholder.textContent=connected
            ?!packed?'当前形象配置不支持透明视频，请切换本人视频形象。'
                :compositorState.fallback?'透明画面暂不可用，可重新连接；仍可阅读与提问。':'正在准备本人透明视频画面…'
            :connecting?'正在连接本地数字人…':'本地数字人老师 · 连接后显示本人视频形象';
        const failure=compositorState.fallback?' · 透明画面不可用，已停止显示画面':'';
        $('lesson-media-state').textContent=(connected
            ?transparent?'本地实时音视频 · AI 合成':'音视频已连接 · 等待透明画面'
            :connecting?'正在连接本地数字人':'尚未连接数字人')+failure;
    }
    for(const [current,other] of [['lesson-history','lesson-settings'],['lesson-settings','lesson-history']]){
        $(current).addEventListener('toggle',()=>{if($(current).open)$(other).open=false;});
    }
    button('mic').disabled=!classroom.microphoneAvailable;
    button('mic').title='语音识别需要麦克风授权，识别后请核对并发送。';
    button('auto-voice').disabled=!classroom.microphoneAvailable;
    if(!classroom.microphoneAvailable)button('auto-voice').title='当前浏览器不支持语音识别，可使用文字追问。';
    const phaseLabels={idle:'准备就绪',listening:'正在听你说',thinking:'正在理解',speaking:'老师正在讲',interrupted:'已打断',error:'需要处理'};
    function setPhase(value){
        phase=Object.prototype.hasOwnProperty.call(phaseLabels,value)?value:'idle';
        if(phase!=='speaking')clearCaptions();
        $('lesson-phase').textContent=phase==='speaking' && autoVoice && voiceMode==='speaker'?'老师正在讲（识别暂停）':['idle','interrupted','listening'].includes(phase) && autoVoice && voiceMode==='speaker' && !voiceListening?'等待识别恢复':phaseLabels[phase];$('lesson-phase').dataset.phase=phase;
        $('lesson-teacher').classList.toggle('speaking',phase==='speaking');
        $('lesson-send').textContent=['thinking','speaking'].includes(phase)?'打断并发送':'发送提问';
    }
    function setVoice(enabled){
        autoVoice=Boolean(enabled);const toggle=button('auto-voice');
        if(!autoVoice)voiceListening=false;
        toggle.textContent=autoVoice?'关闭自动语音对话':'开启自动语音对话';toggle.setAttribute('aria-pressed',String(autoVoice));
        toggle.disabled=loading || voiceTogglePending || !classroom.microphoneAvailable;
        $('lesson-voice-mode').disabled=loading || voiceTogglePending || voiceModePending || !classroom.microphoneAvailable;
        button('mic').disabled=loading || autoVoice || !classroom.microphoneAvailable;
        button('mic').title=autoVoice?(voiceMode==='speaker'?'外放模式：点击“打断提问”后等待“正在听你说”再开口；关闭自动语音后可单次识别。':'耳机模式：必须佩戴耳机后开口；关闭自动语音后可单次识别。'):'语音识别需要麦克风授权，识别后请核对并发送。';
        setPhase(phase);
    }
    function setVoiceMode(value){
        voiceMode=value==='headphones'?'headphones':'speaker';$('lesson-voice-mode').value=voiceMode;
        const privacy='自动语音需主动开启并授权麦克风。识别可能使用浏览器厂商服务；本系统不保存录音，问答文字会保存，可随时关闭。';
        $('lesson-voice-help').textContent=(voiceMode==='speaker'?'外放防回声：老师讲话时暂停识别。想插话请先点击“打断提问”，等待“正在听你说”再开口，或等讲完恢复识别后再问；尾音等待约800毫秒，实际以状态为准。':'耳机开口打断：必须佩戴耳机，开口可打断，停顿后自动提交。此模式不保证全双工回声消除，勿用扬声器外放。')+privacy;
        setVoice(autoVoice);
    }
    function voiceEnabledStatus(){
        return voiceMode==='speaker'?'外放防回声已开启：老师讲话时暂停识别；点击“打断提问”后等待“正在听你说”再开口，或等讲完恢复识别后再问。尾音等待约800毫秒，实际以状态为准。':'耳机开口打断已开启：必须佩戴耳机；开口可打断，停顿后自动发送，不保证全双工回声消除。';
    }
    function status(text){$('lesson-status').textContent=text || '';}
    function setAvailability(){
        $('lesson-input').disabled=loading || mode==='detail';
        $('lesson-send').disabled=loading || mode==='detail';
        button('pause').disabled=loading;
        for(const action of ['prompt-why','prompt-example','prompt-hint'])button(action).disabled=loading;
        setVoice(autoVoice);
    }
    function setAvatar(info=classroom.snapshot().avatar || {}) {
        const connected=Boolean(info.connected),connecting=Boolean(info.connecting || avatarPending && !connected),videoVisible=connected;
        if(!connected)connectedProfile=null;
        else if(info.profile)connectedProfile={...info.profile};
        if(connected && connectedProfile)info={...info,profile:connectedProfile};
        const dynamic=isVideoProfile(info.profile);
        const profileKey=connected?JSON.stringify(info.profile || 'unsupported'):'disconnected';
        if(compositorState.ready && active && mode==='live' && composingVideo!==profileKey){
            composingVideo=profileKey;
            compositorAccepted=false;
            const accepted=compositor.setProfile?.(connected && dynamic?info.profile:null);
            compositorAccepted=Boolean(connected && dynamic && accepted===true);
            if(compositorAccepted)compositor.start();
            else if(!connected || !dynamic)compositor.stop({portrait:false});
        }
        paintAvatar(info);
        $('lesson-teacher').classList.toggle('has-video',videoVisible);
        const personal=connected && info.profile?.voice==='personal-gpt-sovits';
        const semantic=info.features?.semantic_motion===true;
        const motionCount=semantic && Array.isArray(info.motion?.available)?info.motion.available.length:0;
        const motionLabel=semantic?(motionCount?`已载入${motionCount}类本人动作`:'稳定姿态 · 待补录语义动作'):'原片动作复用';
        $('lesson-avatar-label').textContent=connected?(dynamic?'本人视频底片 · 实时AI口型':'当前形象不支持透明视频'):connecting?'正在协商本机音视频连接':'等待本地数字人连接';
        $('lesson-persona-note').textContent=connected?(dynamic?`${motionLabel} · ${personal?'本人音色复刻':'系统合成音色'} · 非真人通话`:'请切换本人视频形象 · 旧照片形象已停用'):connecting?'音视频尚未就绪 · 不显示旧照片':'待连接本人视频形象 · 非真人通话';
        const motionDescription=semantic?'讲解内容只选择已人工登记的本人录制动作，动作正向播放一次后保持姿态；缺少对应动作时保持稳定身体，不循环旧手势，也不从零生成手势。':'身体与头部动作来自本人提供的视频循环复用，不随解题语义生成新手势；待机冻结画面。';
        $('lesson-persona-note').title=connected && dynamic?motionDescription+'口型与讲解语音实时合成，不是真人视频通话。':'当前课堂仅显示经过透明合成的本人视频；等待或异常时不显示旧照片、原视频背景或双画面。';
        const privacy=dialog.querySelector('.lesson-privacy-note');
        if(privacy)privacy.textContent=connected && dynamic?
            `AI 合成数字人不是真人通话。本人视频、${personal?'音色复刻与':'系统合成声音与'}渲染留在本机；问答文字仍使用已配置的模型。${motionDescription}${personal?'本人音色为AI合成，字幕跟随真实音频边界。':'声音仍是系统合成音色。'}`:
            'AI 合成数字人不是真人通话。本人视频、音色合成与渲染留在本机；问答文字仍使用已配置的模型。课堂只显示透明视频，连接前或画面异常时不回退旧照片。声音和麦克风需主动开启。';
        $('lesson-media-state').dataset.connected=String(connected);
        if(connected)dialog.querySelector('.lesson-privacy-note').textContent+=` 本地形象渲染：LiveTalking / MuseTalk。${personal?'个人音色合成：GPT-SoVITS。':''}`;
        button('connect-avatar').disabled=connecting || connected || !classroom.connectAvatar || loading;
        button('connect-avatar').textContent=connecting?'正在连接…':connected?'数字人已连接':'连接本地数字人';
        button('disconnect-avatar').hidden=!connected && !connecting;
        button('disconnect-avatar').textContent=connecting?'取消连接':'断开数字人';
        button('play').disabled=loading || connecting || !(classroom.snapshot().steps || []).length;
    }
    function displayReply(text){
        replyDisplay=text || '';
        const latest=discussion?classroom.snapshot().messages?.at(-1):null;
        $('lesson-reply').hidden=!replyDisplay || Boolean(latest && latest.role!=='user' && latest.text===replyDisplay);
        $('lesson-reply').textContent=replyDisplay?`老师回答：\n${replyDisplay}`:'';
        scrollDiscussion();
    }
    function scrollDiscussion(){
        if(!discussion)return;
        const history=$('lesson-history').querySelector('.lesson-extra-body');
        if(history)history.scrollTop=history.scrollHeight;
    }
    function clearCaptions(reset=true){
        $('lesson-captions').textContent='';$('lesson-captions').hidden=true;
        if(reset)captionTrack=null;
    }
    function sourceBoundary(raw,index){
        // Speech positions are UTF-16 offsets. Never cut an emoji/surrogate pair.
        return Number.isInteger(index) && index>=0 && index<=raw.length
            && !(index>0 && index<raw.length && raw.charCodeAt(index-1)>=0xD800
                && raw.charCodeAt(index-1)<=0xDBFF && raw.charCodeAt(index)>=0xDC00 && raw.charCodeAt(index)<=0xDFFF);
    }
    function boardItems(step){
        const raw=String(step.script || ''), end=raw.trimEnd().length;
        if(!Array.isArray(step.board_items) || !end)return [];
        return step.board_items.flatMap(item=>{
            if(!item || typeof item.text!=='string' || !item.text.trim() || !['text','code'].includes(item.kind))return [];
            const after=item.reveal_after==null?end:item.reveal_after;
            // Board strings have their own length. Only a valid source-script
            // completion marker decides when to reveal each whole item.
            return sourceBoundary(raw,after) && after>0
                ?[{text:item.text,kind:item.kind,after}]:[];
        });
    }
    function boardTitle(step){
        const title=typeof step.board_title==='string'?step.board_title.trim():'';
        return title && title.length<=40 && !/[\r\n]/.test(title)?title:'解题步骤';
    }
    function captionProgress(d,raw,limit,completed){
        const key=`${generation}:${d.epoch}:${d.turn_id}:${d.narration_id}`;
        if(captionTrack?.key!==key){clearCaptions();captionTrack={key,cursor:0,lastEnd:0,closedThrough:0};}
        if(d.event==='end' || ['phrase-end','sentence-end'].includes(d.boundary_name)){
            // End is a real audio completion, not a timer guessed from text.
            captionTrack.closedThrough=Math.max(captionTrack.closedThrough,d.event==='end'?limit:completed);
            clearCaptions(false);return;
        }
        if(phase!=='speaking')return;
        let start,end;
        if(Object.prototype.hasOwnProperty.call(d,'caption_start') || Object.prototype.hasOwnProperty.call(d,'caption_end')){
            start=d.caption_start;end=d.caption_end;
            // These optional spans come from a real phrase-start PCM marker.
            // They describe only the current phrase; they do not unlock board text.
            if(!sourceBoundary(raw,start) || !sourceBoundary(raw,end) || end<=start)return;
            if(Number.isInteger(d.source_start) && start<d.source_start || Number.isInteger(d.source_end) && end>d.source_end)return;
            if(!sourceBoundary(raw,d.source_offset) || d.source_offset<start || d.source_offset>end)return;
        }else{
            // Ordinary onstart contains a sentence envelope, not heard words.
            // Only genuine boundary positions can populate a legacy subtitle.
            if(d.event!=='boundary')return;
            end=Number.isInteger(d.revealed_chars)?Math.min(limit,d.revealed_chars):completed;
            start=sourceBoundary(raw,d.sentence_start)?d.sentence_start:0;
            if(!sourceBoundary(raw,end) || end<=start)return;
        }
        if(end<=captionTrack.closedThrough || start<captionTrack.cursor || end<captionTrack.lastEnd)return;
        captionTrack.cursor=start;captionTrack.lastEnd=end;
        // Bounded, original-text cues. The tail of an oversized heard range is
        // shown once; no timer cycles through future words or generated replies.
        const chars=Array.from(raw.slice(start,end).trim()).slice(-48);
        const text=chars.slice(0,24).join('')+(chars.length>24?'\n'+chars.slice(24).join(''):'');
        $('lesson-captions').textContent=text;$('lesson-captions').hidden=!text;
    }
    function revealProgress(d){
        const current=classroom.snapshot();
        if(mode!=='live' || !active || loading || !['start','boundary','end'].includes(d.event))return;
        if(d.epoch!==current.epoch || d.narration_id!==current.narration_id)return;
        if(current.turn_id!=null && d.turn_id!==current.turn_id)return;
        if(Object.prototype.hasOwnProperty.call(d,'session') && d.session!==current.session)return;
        if(['interrupted','error','listening'].includes(phase))return;
        const raw=String(d.raw_text || ''), limit=Number(d.revealed_chars ?? d.started_chars), completed=Number(d.completed_chars);
        if(!Number.isInteger(limit) || !sourceBoundary(raw,completed) || limit<0 || limit>raw.length || completed<0 || completed>limit)return;
        if(d.kind==='step'){
            const index=d.step_index;
            if(!Number.isInteger(index) || index!==current.index || raw!==(current.steps || [])[index]?.script)return;
            const previous=heardSteps.get(index), same=previous?.raw===raw;
            heardSteps.set(index,{raw,completed:Math.max(same?previous.completed:0,completed)});
        }else if(d.kind==='reply'){
            if(replyNarration!==d.narration_id){replyNarration=d.narration_id;displayReply('');}
            // A stream can append new text, never retract text already heard.
            if(limit<replyDisplay.length || !raw.startsWith(replyDisplay))return;
            displayReply(raw.slice(0,limit));
            heardReplies.set(d.message_id || `${d.turn_id}:${d.narration_id}`,replyDisplay);
        }else return;
        render(current);
        const sentence=raw.slice(d.sentence_start,Math.min(limit,d.sentence_end)).trim();
        $('lesson-subtitle').textContent=sentence || '等待实际语音进度…';
        captionProgress(d,raw,limit,completed);
    }
    function render(data=classroom.snapshot()) {
        if (!active || loading) return;
        lastData=data;
        const c=data.context || {}, steps=data.steps || [];
        renderPaper(c);
        if(Object.prototype.hasOwnProperty.call(data,'voiceMode'))setVoiceMode(data.voiceMode);
        if(data.phase)setPhase(data.phase);
        if(Object.prototype.hasOwnProperty.call(data,'autoVoice'))setVoice(data.autoVoice);
        setAvatar(data.avatar || {});
        $('lesson-question').textContent=c.question_text || '当前题目';
        $('lesson-question-preview').textContent='核对我的作答与参考答案';
        $('lesson-options').textContent=c.options ? (Array.isArray(c.options)?c.options.map((v,i)=>[String.fromCharCode(65+i),v]):Object.entries(c.options)).map(([k,v])=>`${k}：${v}`).join('\n'):'';
        $('lesson-answer').textContent=c.student_answer ?? '未保存原始作答';
        $('lesson-reference').textContent=c.reference_answer || '未提供参考答案；请结合题目要求与推导核对';
        const g=c.grading || {};
        const verdict={correct:'正确',incorrect:'需要纠正',partial:'部分正确',uncertain:'暂时无法判断'}[g.verdict];
        $('lesson-grade').textContent=verdict || (g.pending || g.needs_review || g.provisional ? '本题待复核 / 暂定判断' : g.correct == null ? '详见评分依据' : g.correct ? '作答正确' : '作答有误');
        $('lesson-mode').textContent=mode==='detail'?'已保存的题目与评分依据，不修改正式成绩':data.source==='llm'?'AI老师 · 模型讲解 · 可打断追问（非真人通话）'
            :data.source==='local_rule'?'AI老师 · 本地规则逐步解题 · 可围绕本题追问（非真人通话）'
            :'AI老师 · 离线依据讲解（开放问答需配置模型）';
        if(mode==='live' && data.avatar?.connected)$('lesson-mode').textContent='本地动态数字人 · AI合成音视频 · 可打断追问（非真人通话）';
        if(discussion)$('lesson-mode').textContent='对照当前题目与原始作答 · 文字讨论';
        $('lesson-title').textContent=mode==='detail'?'详见解析':discussion?'对照原卷 · 一对一答疑':'实时互动讲解';
        const index=mode==='detail'?steps.length-1:(data.index || 0);
        $('lesson-step-count').textContent=steps.length?`${index+1} / ${steps.length}`:'尚无讲解';
        const board=$('lesson-steps');board.replaceChildren();
        let boardNumber=0;
        steps.forEach((step,i)=>{
            const heard=heardSteps.get(i), completed=heard?.raw===step.script?heard.completed:0;
            const items=mode==='live'?boardItems(step).filter(item=>discussion || completed>=item.after):[];
            if(mode==='live' && !items.length)return;
            const card=document.createElement('article');card.className='lesson-board-step'+(i===index?' current':'');
            if(i===index)card.setAttribute('aria-current','step');
            const title=document.createElement('h3');title.textContent=`${++boardNumber}. ${mode==='live'?boardTitle(step):typeof stepTypeLabel==='function'?stepTypeLabel(step.type):'讲解'}`;
            card.append(title);
            if(mode==='detail'){
                const text=document.createElement('p');text.textContent=step.script || '';card.append(text);
                if(step.code){const code=document.createElement('pre');code.textContent=step.code;card.append(code);}
            }else{
                for(const item of items){
                    const line=document.createElement(item.kind==='code'?'pre':'p');
                    line.className='lesson-board-line';line.textContent=item.text;card.append(line);
                }
            }
            board.append(card);
        });
        if(mode==='detail' && c.grading){
            const evidence=document.createElement('article');evidence.className='lesson-board-step current';
            const title=document.createElement('h3');title.textContent=c.assessment_mode==='correctness'?'检查结果与依据':'评分与运行依据';evidence.append(title);
            const lines=[g.detail || g.reason || g.note || '请结合参考答案检查作答'];
            for(const d of Object.values(g.dimensions || {}))lines.push(`${d.name || d.dim_id}：${d.score == null?'待评分':Math.round(d.score*100)+'%'}；${d.note || (d.issues || []).join('；') || '暂无更多说明'}`);
            if(g.sandbox)lines.push(g.sandbox.executed?`隔离测试：${g.sandbox.passed_cases || 0} / ${g.sandbox.total_cases || 0} 通过`:`未运行隔离测试：${g.sandbox.reason || '运行环境未启用'}`);
            const text=document.createElement('p');text.textContent=lines.join('\n');evidence.append(text);board.append(evidence);
        }
        // Scroll only the explanation paper, never its ancestors or the pinned
        // question/presenter scene (scrollIntoView can move overflow:hidden ancestors).
        if(mode==='live' && !discussion)$('lesson-paper').scrollTop=$('lesson-paper').scrollHeight;
        $('lesson-reveal-hint').hidden=mode==='detail' || board.children.length>0;
        $('lesson-reveal-hint').textContent=heardSteps.size && !steps.some(step=>boardItems(step).length)
            ?'此讲解尚无板书，可点击“阅读完整解析”查看。'
            :phase==='speaking'?'老师正在讲解，完成一个推导后显示完整板书…':'点击“开始讲解”，随推导逐步显示板书。';
        button('read-analysis').hidden=mode==='detail';button('read-analysis').disabled=loading;
        button('previous').disabled=loading || index<=0;
        button('next').disabled=loading || index>=steps.length-1;
        button('play').disabled=loading || Boolean(data.avatar?.connecting) || !steps.length;
        for(const name of ['previous','next','play','pause','auto-voice'])button(name).hidden=mode==='detail' || discussion;
        button('video').hidden=mode!=='detail';
        $('lesson-phase').hidden=mode==='detail';$('lesson-voice-help').hidden=mode==='detail';$('lesson-voice-mode-wrap').hidden=mode==='detail';
        $('lesson-form').hidden=mode==='detail';$('lesson-history').hidden=mode==='detail';$('lesson-teacher').hidden=mode==='detail' || discussion;$('lesson-avatar-actions').hidden=mode==='detail' || discussion;
        $('lesson-dialogue').hidden=mode==='detail';
        $('lesson-rail').hidden=mode==='detail' || discussion;dialog.dataset.mode=mode;
        setAvailability();
        if(discussion)$('lesson-history').open=true;
        $('lesson-board-title').textContent=mode==='detail'?'解题步骤与评分依据':discussion?'一起讨论这道题':'思路分析';
        $('lesson-messages').replaceChildren();
        button('read-replies').disabled=!(data.messages || []).some(message=>message.role!=='user' && message.text);
        button('read-replies').textContent=readReplies?'已显示完整回答':'阅读完整回答';
        for(const message of data.messages || []){
            let text=String(message.text || '');
            if(mode==='live' && !discussion && message.role!=='user' && !readReplies){
                // History is not an accidental back door for unspoken stream text.
                let visible=0;
                for(const heard of heardReplies.values()){
                    if(text.startsWith(heard))visible=Math.max(visible,heard.length);
                }
                text=visible?text.slice(0,visible):'回答已准备，播报后逐句显示';
            }
            const p=document.createElement('p');p.textContent=`${message.role==='user'?'我':'老师'}：${text}`;$('lesson-messages').append(p);
        }
        scrollDiscussion();
    }
    function open(nextMode,options={}){
        if(active)close();
        classroom.end();
        mode=nextMode;active=true;avatarPending=false;generation++;submission++;avatarAction++;previousFocus=document.activeElement;
        discussion=options.discussion===true;dialog.classList.toggle('text-discussion',discussion);clearPaper();
        clearCaptions();
        replyDisplay='';readReplies=false;voiceTogglePending=false;voiceModePending=false;setPhase('idle');setVoice(false);setVoiceMode(classroom.snapshot().voiceMode);
        heardSteps.clear();heardReplies.clear();replyNarration=null;lastData=null;composingVideo=null;compositorAccepted=false;
        if(!discussion)prepareCompositor();
        setAvatar();
        $('lesson-reply').hidden=true;$('lesson-reply').textContent='';button('play').textContent='开始讲解';$('lesson-input').value='';$('lesson-steps').replaceChildren();
        $('lesson-question').textContent='正在读取题目…';$('lesson-options').textContent='';$('lesson-answer').textContent='';$('lesson-reference').textContent='';$('lesson-grade').textContent='';
        $('lesson-question-preview').textContent='核对我的作答与参考答案';$('lesson-question-panel').open=mode==='detail';
        $('lesson-history').open=false;$('lesson-settings').open=false;
        $('lesson-title').textContent=mode==='detail'?'详见解析':'实时互动讲解';$('lesson-mode').textContent='正在准备课堂';$('lesson-subtitle').textContent='等待老师开始讲解…';$('lesson-reveal-hint').hidden=mode==='detail';button('read-analysis').hidden=mode==='detail';
        for(const name of ['previous','next','play'])button(name).disabled=true;
        button('video').hidden=true;button('video').onclick=null;
        for(const name of ['previous','next','play','pause','auto-voice'])button(name).hidden=mode==='detail' || discussion;
        $('lesson-phase').hidden=mode==='detail';$('lesson-voice-help').hidden=mode==='detail';$('lesson-voice-mode-wrap').hidden=mode==='detail';
        $('lesson-form').hidden=mode==='detail';$('lesson-history').hidden=mode==='detail';$('lesson-teacher').hidden=mode==='detail' || discussion;$('lesson-avatar-actions').hidden=mode==='detail' || discussion;
        $('lesson-dialogue').hidden=mode==='detail';
        $('lesson-rail').hidden=mode==='detail' || discussion;dialog.dataset.mode=mode;
        $('lesson-board-title').textContent=mode==='detail'?'解题步骤与评分依据':discussion?'一起讨论这道题':'思路分析';
        setAvailability();dialog.showModal();document.body.classList.add('lesson-open');
        if(typeof revisionInput!=='undefined'){revisionInput.value='';revisionResult.textContent='';revisionButton.disabled=false;}
        started=Date.now();timer=setInterval(()=>{const s=Math.floor((Date.now()-started)/1000);$('lesson-time').textContent=`${String(Math.floor(s/60)).padStart(2,'0')}:${String(s%60).padStart(2,'0')}`;},1000);
        $('lesson-time').textContent='00:00';status('读取当前题目和已保存的原始作答…');
    }
    function close(restoreFocus=true){
        active=false;loading=false;avatarPending=false;generation++;submission++;avatarAction++;clearInterval(timer);timer=null;classroom.end();
        discussion=false;dialog.classList.remove('text-discussion');clearPaper();
        clearCaptions();
        compositor?.destroy();compositor=null;compositorState={ready:false};composingVideo=null;connectedProfile=null;compositorAccepted=false;
        voiceTogglePending=false;voiceModePending=false;setVoice(false);setPhase('idle');
        if(document.fullscreenElement===dialog)document.exitFullscreen().catch(()=>{});
        dialog.close();document.body.classList.remove('lesson-open');if(restoreFocus)previousFocus?.focus();
    }
    async function startQuestion(id,sid,session,answer,options={}){
        open('live',options);loading=true;const ticket=generation;
        setAvailability();setAvatar();
        const data=await classroom.openQuestion(id,sid,session,answer,true);
        if(ticket!==generation || !active)return;
        loading=false;setAvailability();
        if(!data){status($('tutor-photo-status').textContent || '讲解暂不可用，请结束课堂后重试。');return;}
        render();if(discussion)status('围绕原卷框中的本题进行文字答疑；可以追问，也可以说出你修改后的答案。');else await connectLocalAvatar();
    }
    async function startPaperQuestion(jobId,questionId){
        open('live',{discussion:true});loading=true;const ticket=generation;
        setAvailability();setAvatar();
        try {
            const data=await classroom.openPaperQuestion(jobId,questionId);
            if(ticket!==generation || !active)return;
            loading=false;setAvailability();
            if(!data){status($('tutor-photo-status').textContent || '讲解暂不可用，请关闭后重试。');return;}
            render();status('请对照原卷高亮的本题。可以直接提问，也可以修改答案后再次检查。');
        }catch(error){if(ticket===generation && active){loading=false;setAvailability();status(error.message || '原卷答疑暂不可用，请重试。');}}
    }
    async function detail(id,sid,session,answer){
        open('detail');loading=true;const ticket=generation;
        setAvailability();
        try {
            const response=await fetch(`${API_BASE}/api/tutor/question/detail`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({source_question_id:id,student_id:sid || null,exam_session_id:session || null,student_answer:answer ?? null})});
            const data=await response.json();if(!response.ok)throw new Error(data.detail || '解析读取失败');
            if(ticket!==generation || !active)return;loading=false;
            render({context:data.evidence,steps:data.steps,messages:[],source:data.source});
            button('video').onclick=()=>startQuestion(id,sid,session,answer,{discussion:!!data.evidence?.paper});
            status('以下解析来自保存的评分依据；待复核题目请以教师确认结果为准。');
        }catch(error){if(ticket===generation && active){loading=false;setAvailability();status(error.message);}}
    }
    function openCurrent(options={}){
        if(!classroom.snapshot().session){$('tutor-photo-status').textContent='请先生成讲解或选择最近的讲解课堂。';return;}
        open('live',options);render();status(discussion?'请对照原卷高亮的本题，可直接发送文字提问。':'点击“开始讲解”打开声音；外放时点击“打断提问”后等到“正在听你说”再开口，佩戴耳机后可选择耳机模式。文字提问始终可用。');
        if(options.autoConnect===true && !discussion)return connectLocalAvatar();
    }
    async function connectLocalAvatar(){
        if(!active || loading || mode!=='live' || avatarPending || classroom.snapshot().avatar?.connected)return;
        const ticket=generation,request=++avatarAction;avatarPending=true;setAvatar();
        status('正在连接本地数字人；不会开启麦克风或自动播放讲解。收到真实音视频后才显示已连接。');
        try {
            if(!classroom.connectAvatar)throw new Error('数字人组件未加载，请刷新页面。');
            await classroom.connectAvatar($('lesson-avatar-video'));
            if(ticket!==generation || request!==avatarAction || !active)return;
            avatarPending=false;render();
            status(classroom.snapshot().avatar?.connected
                ?'本地数字人已连接。点击“开始讲解”打开声音；白板随实际播报显示。麦克风需另行主动开启。'
                :'尚未建立可播放的音视频连接；可重新连接，或点击“阅读完整解析”继续学习。');
        }catch(error){
            if(ticket===generation && request===avatarAction && active){
                avatarPending=false;setAvatar();
                status('本地数字人暂未连接：'+(error.message || '请先启动本地数字人服务。')+' 可重试连接，或点击“阅读完整解析”；普通朗读需手动点击“开始讲解”。');
            }
        }
    }
    dialog.addEventListener('cancel',event=>{event.preventDefault();close();});
    // Native close events are queued. A detail -> live transition may reopen the
    // same dialog before the old event arrives; only clean up a closed dialog.
    dialog.addEventListener('close',()=>{if(active && !dialog.open)close();});
    window.addEventListener('pagehide',()=>{if(active)close(false);});
    dialog.addEventListener('click',async event=>{
        const action=event.target.closest('[data-lesson]')?.dataset.lesson;
        if(action==='close')close();
        if(action==='fullscreen'){if(document.fullscreenElement===dialog)document.exitFullscreen().catch(()=>{});else dialog.requestFullscreen?.().catch(()=>status('当前浏览器不支持全屏，仍可在课堂窗口学习。'));}
        if(loading || mode!=='live')return;
        if(action==='read-replies'){
            readReplies=true;render();$('lesson-history').open=true;
            status('答疑记录已展开，可阅读完整回答。');return;
        }
        if(action==='read-analysis'){
            const saved=lastData;
            if(!saved)return;
            const context=saved.context || {};
            open('detail');render(saved);status('完整解析阅读模式：显示所有步骤，不与实时讲解进度混用。');
            button('video').hidden=!context.source_question_id;
            button('video').onclick=()=>context.paper_check_job_id
                ?startPaperQuestion(context.paper_check_job_id,context.source_question_id)
                :startQuestion(context.source_question_id,context.student_id,context.exam_session_id,context.student_answer,{discussion:true});
            return;
        }
        const prompts={'prompt-why':'我的作答具体错在哪一步？','prompt-example':'请用一个小例子解释这道题。','prompt-hint':'请给我一个提示，让我自己继续推导。'};
        if(prompts[action]){$('lesson-input').value=prompts[action];$('lesson-input').focus();status('已填入提问，你可以修改后点击“发送提问”。');return;}
        const s=classroom.snapshot();
        if(action==='connect-avatar' && !discussion) {
            await connectLocalAvatar();return;
        }
        if(action==='disconnect-avatar') {
            const ticket=generation,request=++avatarAction;avatarPending=false;
            classroom.interrupt();await classroom.disconnectAvatar?.();if(ticket===generation && request===avatarAction && active){setAvatar();status('数字人已断开。文字仍可阅读；需要普通语音时，请手动点击“开始讲解”。');}return;
        }
        if(action==='play'){
            const ticket=generation;
            try{await classroom.continueLesson();}catch(error){if(ticket===generation && active)status(error.message || '继续讲解失败，请稍候重试。');}
        }
        if(action==='previous')classroom.showStep(s.index-1);
        if(action==='next')classroom.showStep(s.index+1);
        if(action==='pause'){classroom.interrupt();$('lesson-input').focus();}
        if(action==='mic'){classroom.microphone();status('语音识别后请核对文字，再发送给老师。');}
        if(action==='auto-voice' && !voiceTogglePending){
            const ticket=generation;voiceTogglePending=true;setVoice(autoVoice);
            try{const enabled=await classroom.toggleAutoVoice();if(ticket===generation && active){setVoiceMode(classroom.snapshot().voiceMode);setVoice(enabled);status(enabled?voiceEnabledStatus():'自动语音已关闭，仍可文字提问或单次语音识别。');}}
            catch(error){if(ticket===generation && active)status(error.message || '麦克风暂不可用，可继续文字提问。');}
            finally{if(ticket===generation && active){voiceTogglePending=false;setVoice(classroom.snapshot().autoVoice);}}
        }
    });
    $('lesson-voice-mode').onchange=async()=>{
        const requested=$('lesson-voice-mode').value;
        if(!active || loading || mode!=='live' || voiceModePending){setVoiceMode(classroom.snapshot().voiceMode);return;}
        const ticket=generation;voiceModePending=true;setVoiceMode(classroom.snapshot().voiceMode);
        try{
            await classroom.setVoiceMode(requested==='headphones'?'headphones':'speaker');
            if(ticket===generation && active){setVoiceMode(classroom.snapshot().voiceMode);status(autoVoice?voiceEnabledStatus():voiceMode==='speaker'?'已选择外放防回声；开启后老师讲话时暂停识别，点击打断后等到“正在听你说”再开口，或等讲完恢复识别后再问。':'已选择耳机开口打断；必须佩戴耳机后开启，不保证全双工回声消除。');}
        }catch(error){if(ticket===generation && active)status(error.message || '语音模式切换失败，请稍候重试。');}
        finally{if(ticket===generation && active){voiceModePending=false;setVoiceMode(classroom.snapshot().voiceMode);}}
    };
    $('lesson-form').onsubmit=async event=>{
        event.preventDefault();const text=$('lesson-input').value.trim();if(!text || loading)return;
        const ticket=generation, request=++submission;$('lesson-input').value='';displayReply('');clearCaptions();
        status('老师正在结合本题、讲解进度与之前的对话理解问题；可继续打断或追问。');
        try{
            const reply=await classroom.ask(text);
            if(ticket!==generation || request!==submission || !active)return;
            if(reply && discussion)displayReply(reply.text || '');
            if(reply)status(discussion?'回答完成，可以继续追问，也可以修改作答后再次检查。':reply.source==='llm'?'回答完成，可以继续追问；点击“听懂了，继续讲”由老师衔接后续内容。':'已整理已有评分依据；开放问答需要配置讲解模型。');
            else if(!['listening','interrupted'].includes(phase))status($('tutor-chat-status').textContent || '本轮已停止或暂不可用，可继续提问。');
        }catch(error){if(ticket===generation && request===submission && active)status(error.message || '回答失败，请稍候重试。');}
    };
    window.addEventListener('tutor-classroom',event=>{
        const d=event.detail;if(!active)return;
        if(['ready','step','failed','error'].includes(d.type) || d.type==='avatar' && !d.avatar?.connected)clearCaptions();
        if(d.type==='reset'){clearPaper();if(!loading)close();return;}
        if(loading || mode!=='live')return;
        if(d.type==='avatar'){setAvatar(d.avatar || {});if(d.avatar?.connected)$('lesson-mode').textContent='本地动态数字人 · AI合成音视频 · 可打断追问（非真人通话）';else render(d);}
        if(['ready','step','messages'].includes(d.type))render(d);
        if(d.type==='status')status(d.text);
        if(d.type==='phase'){setPhase(d.phase);if(d.text)status(d.text);}
        if(d.type==='voice'){
            setVoiceMode(d.mode ?? d.voiceMode ?? classroom.snapshot().voiceMode);setVoice(d.enabled);
            if(Object.prototype.hasOwnProperty.call(d,'listening')){voiceListening=autoVoice && Boolean(d.listening);setPhase(phase);}
            if(d.text)status(d.text);
        }
        if(d.type==='speaking')setPhase('speaking');
        if(d.type==='narration-progress')revealProgress(d);
        if(d.type==='step')displayReply('');
        if(d.type==='partial'){
            if(discussion)displayReply(d.text || '');
            else if(!replyDisplay)$('lesson-subtitle').textContent='正在准备回答，播报后逐句显示…';
        }
        if(d.type==='reply')button('play').textContent='听懂了，继续讲';
        if(d.type==='dictation'){
            if(d.submitted){submission++;$('lesson-input').value='';displayReply('');clearCaptions();}
            else $('lesson-input').value=d.text;
        }
        if(d.type==='micstatus')status(d.text);
    });
    const entry=$('tutor-classroom-entry');
    const enter=document.createElement('button');enter.type='button';enter.className='primary';enter.textContent='重新进入新版课堂';enter.onclick=()=>openCurrent({autoConnect:false,discussion:true});
    if(entry){
        const text=document.createElement('button');text.id='tutor-text-fallback-toggle';text.type='button';text.textContent='文字解析与配套练习';
        text.onclick=()=>{
            const panel=$('tutor-step-classroom'),show=panel.style.display==='none';
            if(show)classroom.end();panel.style.display=show?'block':'none';
            text.textContent=show?'收起文字解析与练习':'文字解析与配套练习';
        };
        entry.append(enter,document.createTextNode(' '),text);
    }else $('tutor-step-classroom').prepend(enter);
    function resultControls(report,root){
        const card=document.createElement('div');card.className='card';
        const title=document.createElement('h3');title.textContent='逐题答案与讲解';card.append(title);
        const snapshots=report.question_snapshots || {};
        const results=[...(report.objective?.results || []),...(report.programming || []),...(report.short_answer || [])];
        for(const q of results){
            const snap=snapshots[q.question_id] || {};
            const row=document.createElement('article');row.className='lesson-result-row';
            const stem=document.createElement('p');stem.textContent=`${q.question_id}：${snap.stem || '查看本题解析与作答依据'}`;
            const answer=document.createElement('pre');answer.style.whiteSpace='pre-wrap';answer.textContent=`参考答案：${snap.reference_answer ?? snap.answer ?? q.expected ?? '点击解析查看 / 等待教师确认'}`;
            const analysis=document.createElement('button');analysis.type='button';analysis.textContent='详见解析';
            const video=document.createElement('button');video.type='button';video.textContent='互动讲解';video.className='primary';
            const args=[q.question_id,report.student_id,report.session_id || null,report.submitted_answers?.[q.question_id] ?? q.given];
            analysis.onclick=()=>detail(...args);video.onclick=()=>startQuestion(...args,{discussion:true});
            row.append(stem,answer,analysis,document.createTextNode(' '),video);card.append(row);
        }
        if(results.length)root.append(card);
    }
    function questionControls(root,id,sid,session,answer){
        const row=document.createElement('div');row.className='lesson-controls';row.style.marginTop='12px';
        const analysis=document.createElement('button');analysis.type='button';analysis.textContent='详见解析';analysis.onclick=()=>detail(id,sid,session,answer);
        const video=document.createElement('button');video.type='button';video.className='primary';video.textContent='互动讲解';video.onclick=()=>startQuestion(id,sid,session,answer,{discussion:true});
        row.append(analysis,video);root.append(row);
    }
    window.lessonFromWrongbook=(index,video)=>{
        const q=window.currentWrongbookItems?.[index];if(!q)return;
        const sid=document.getElementById('wb-student').value;
        (video?startQuestion:detail)(q.question_id,sid,null,q.student_answer);
    };
    const revision=document.createElement('section');revision.className='lesson-revision';
    const revisionLabel=document.createElement('label');revisionLabel.textContent='修改后的作答（原卷原答案会保留）';
    const revisionInput=document.createElement('textarea');revisionInput.rows=2;revisionInput.maxLength=20000;revisionLabel.append(revisionInput);
    const revisionButton=document.createElement('button');revisionButton.type='button';revisionButton.textContent='检查修改后的答案';
    const revisionResult=document.createElement('p');revisionResult.setAttribute('role','status');
    revision.append(revisionLabel,revisionButton,revisionResult);$('lesson-dialogue').append(revision);
    revisionButton.onclick=async()=>{
        const answer=revisionInput.value.trim(),session=classroom.snapshot().session,ticket=generation;
        if(!answer || !session){revisionResult.textContent='请先选择原卷题目并填写修改后的作答。';return;}
        revisionButton.disabled=true;revisionResult.textContent='正在依据原题要求检查…';
        try{
            const response=await fetch(`${API_BASE}/api/tutor/sessions/${encodeURIComponent(session)}/recheck`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({answer})});
            const data=await response.json();if(!response.ok)throw new Error(data.detail || '检查失败');
            if(ticket!==generation || !active)return;
            const labels={correct:'正确',incorrect:'需要纠正',partial:'部分正确',uncertain:'暂时无法判断'};
            revisionResult.textContent=`${labels[data.checking.verdict]}：${data.checking.reason}\n${data.checking.correction}`;
        }catch(error){if(ticket===generation && active)revisionResult.textContent=error.message;}
        finally{if(ticket===generation)revisionButton.disabled=false;}
    };
    window.LiveLesson={startDiscussion:(id,sid,session,answer)=>startQuestion(id,sid,session,answer,{discussion:true}),startPaperQuestion,startQuestion,detail,openCurrent,close,resultControls,questionControls};
})();
