/* Personal paper: upload -> verify recognition -> correct -> discuss the original. */
(() => {
    'use strict';
    const outcomes = {correct:'正确',incorrect:'需要纠正',partial:'部分正确',uncertain:'暂时无法判断'};
    const stages = {queued:'等待识别',recognizing:'正在识别题目与作答',review:'核对识别结果',checking:'正在检查对错',grading:'正在检查对错',done:'纠错完成',failed:'处理失败'};
    const escape = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
    const text = value => value == null ? '' : typeof value === 'object' ? JSON.stringify(value) : String(value);
    const copy = value => JSON.parse(JSON.stringify(value));
    const validBox = box => Array.isArray(box) && box.length === 4 && box.every(n => typeof n === 'number' && Number.isFinite(n) && n >= 0 && n <= 1) && box[0] < box[2] && box[1] < box[3];
    function dragBox(start,end,rect) {
        if (!(rect?.width > 0) || !(rect?.height > 0)) return null;
        const point = p => [Math.max(0,Math.min(1,(p.x-rect.left)/rect.width)),Math.max(0,Math.min(1,(p.y-rect.top)/rect.height))];
        const [a,b] = [point(start),point(end)];
        const box = [Math.min(a[0],b[0]),Math.min(a[1],b[1]),Math.max(a[0],b[0]),Math.max(a[1],b[1])].map(n => Math.round(n*10000)/10000);
        return validBox(box) && (box[2]-box[0])*rect.width >= 5 && (box[3]-box[1])*rect.height >= 5 ? box : null;
    }
    function marksFor(questions,pageId,currentId) {
        return questions.filter(q => String(q.annotation?.page_id ?? q.page_id) === String(pageId) && validBox(q.annotation?.bbox ?? q.bbox)).map(q => ({id:String(q.id),label:text(q.label || q.id),bbox:(q.annotation?.bbox ?? q.bbox).slice(),selected:String(q.id) === String(currentId),verdict:outcomes[q.checking?.verdict] ? q.checking.verdict : 'uncertain',note:text(q.annotation?.note)}));
    }
    function confirmationQuestions(questions) {
        if (!questions.length) throw new Error('尚未录入题目，请点击「新增一题」对照原卷逐题录入后再检查。');
        return questions.map((q,index) => {
            if (!text(q.stem).trim()) throw new Error(`请补全第 ${q.label || index+1} 题的题干与要求。`);
            if (q.bbox != null && !validBox(q.bbox)) throw new Error(`第 ${q.label || index+1} 题的位置无效，请修正题框。`);
            return {id:q.id,label:text(q.label || index+1),type:q.type || 'short_answer',stem:text(q.stem).trim(),options:copy(q.options || {}),student_answer:text(q.student_answer),reference_answer:text(q.reference_answer),page_id:q.page_id,bbox:q.bbox ? q.bbox.slice() : null,content_complete:q.content_complete===true};
        });
    }
    function questionMarkup(q,review) {
        if (!q) return '<p class="pp-muted">尚无题目。请点击「新增一题」对照原卷逐题录入题干与作答。</p>';
        const verdict=outcomes[q.checking?.verdict] ? q.checking.verdict : 'uncertain';
        const optionFields=Object.entries(q.options || {}).map(([key,value]) => review ? `<label>选项 ${escape(key)}<textarea rows="2" data-pp-option="${escape(key)}">${escape(text(value))}</textarea></label>` : `<p><b>${escape(key)}.</b> ${escape(text(value))}</p>`).join('');
        const typeNames={single_choice:'单选',multi_choice:'多选',judge:'判断',fill:'填空',programming:'编程',short_answer:'简答'};
        const typeField=review ? `<label>题型<select data-pp-field="type">${Object.entries(typeNames).map(([value,name])=>`<option value="${value}" ${(q.type||'short_answer')===value ? 'selected' : ''}>${name}</option>`).join('')}</select></label>` : '';
        const choiceFields=review && ['single_choice','multi_choice'].includes(q.type) && !optionFields
            ? ['A','B','C','D'].map(key=>`<label>选项 ${key}<textarea rows="2" data-pp-option="${key}"></textarea></label>`).join('') : '';
        const warnings=(q.warnings || []).map(w => `<p class="pp-warning">${escape(text(w))}</p>`).join('')
            +(review && q.incomplete ? `<label class="pp-warning"><input type="checkbox" data-pp-complete ${q.content_complete ? 'checked' : ''}>我已补齐跨页题目的完整题干与作答；未补齐时保留为暂时无法判断。</label>` : '');
        return `<h3>第 ${escape(q.label || q.id)} 题 ${review ? '' : `<span class="pp-tag ${verdict}">${outcomes[verdict]}</span>`}</h3>${warnings}
            ${review ? `${typeField}<label>题干与题目要求<textarea rows="5" data-pp-field="stem">${escape(q.stem)}</textarea></label>${optionFields}${choiceFields}<label>识别到的学生作答<textarea rows="5" data-pp-field="student_answer" spellcheck="false">${escape(text(q.student_answer))}</textarea></label><details class="pp-reference"><summary>补充参考答案（选填）</summary><p class="pp-muted">只填写题目要求或可靠材料中的答案；不要将学生作答当作参考答案。无需评分标准。</p><textarea aria-label="参考答案（选填）" rows="3" data-pp-field="reference_answer">${escape(text(q.reference_answer))}</textarea></details>` : `<details><summary>题干与要求</summary><pre>${escape(q.stem)}</pre>${optionFields}</details><h4>我的原始作答</h4><pre>${escape(text(q.student_answer) || '（空白作答）')}</pre><h4>判断依据</h4><p>${escape(q.checking?.reason || '尚无可靠判断依据，请对照原卷确认。')}</p>${q.checking?.correction ? `<details><summary>${q.checking.reference_origin === 'model_derived' ? '查看推导的纠正建议' : '查看纠正建议'}</summary><pre>${escape(text(q.checking.correction))}</pre></details>` : ''}`}`;
    }
    if (typeof module !== 'undefined' && module.exports) module.exports={escape,validBox,dragBox,marksFor,confirmationQuestions,questionMarkup};
    if (typeof document === 'undefined') return;
    const root=document.getElementById('personal-paper-workspace');
    if (!root) return;
    root.classList.add('personal-paper');
    const section=document.getElementById('section-paper-check');
    const state={epoch:0,selection:0,owner:null,loaded:false,job:null,questions:[],currentId:null,pageId:null,status:null,timer:null,pending:false,drawing:false,images:new Map(),controllers:new Set(),imageEpoch:0,annotationDrafts:new Map(),loadPromise:null};
    const $=id=>document.getElementById(id);
    const owner=()=>localStorage.getItem('c_edu_token') || '';
    const visible=()=>section?.classList.contains('active') && !document.hidden;
    const url=path=>`${typeof API_BASE === 'string' ? API_BASE : ''}/api/paper-check${path}`;
    const stale=epoch=>epoch !== state.epoch || state.owner !== owner();
    const abort=()=>new DOMException('请求已取消','AbortError');
    function stopPoll(){clearTimeout(state.timer);state.timer=null;}
    function clearImages(){state.imageEpoch++;for(const src of state.images.values()) URL.revokeObjectURL(src);state.images.clear();}
    function reset(){
        stopPoll();state.epoch++;state.selection++;for(const controller of state.controllers)controller.abort();state.controllers.clear();clearImages();drag=null;suppressPaperClick=false;
        Object.assign(state,{owner:null,loaded:false,job:null,questions:[],currentId:null,pageId:null,status:null,pending:false,drawing:false,loadPromise:null});state.annotationDrafts.clear();root.textContent='';
    }
    async function request(path,options={},blob=false){
        const epoch=state.epoch,controller=new AbortController(),headers=new Headers(options.headers || {});
        if(state.owner)headers.set('Authorization',`Bearer ${state.owner}`);
        state.controllers.add(controller);
        try{
            const response=await fetch(url(path),{...options,headers,signal:controller.signal});
            if(stale(epoch))throw abort();
            const data=blob && response.ok ? await response.blob() : await response.json().catch(()=>({}));
            if(stale(epoch))throw abort();
            if(!response.ok){const detail=data.detail;throw new Error(typeof detail==='string' ? detail : Array.isArray(detail) ? detail.map(x=>x.msg).join('；') : `请求失败（${response.status}）`);}
            return data;
        } finally {state.controllers.delete(controller);}
    }
    const json=(method,value)=>({method,headers:{'Content-Type':'application/json'},body:JSON.stringify(value)});
    function error(message){if($('pp-error'))$('pp-error').textContent=message;}
    function current(){return state.questions.find(q=>String(q.id)===state.currentId) || state.questions[0];}
    function shell(){
        root.innerHTML=`<div class="pp-intro"><span class="pp-eyebrow">原卷纠错 · 逐题核对</span><h2>上传写完的试卷，一起弄懂每道题</h2><p>上传答卷 → 核对识别 → 原卷纠错 → 对照题框查看依据。只检查对错，不计分；不需要先建考试或填写学号。</p></div><div id="pp-error" role="alert"></div><section class="pp-upload"><h3>上传我的答卷</h3><p id="pp-capability" class="pp-muted" role="status">正在检查识别与纠错能力…</p><label for="pp-files">答卷图片或扫描 PDF（可多页）</label><input id="pp-files" type="file" accept="image/jpeg,image/png,image/webp,application/pdf" multiple><div class="pp-row"><button type="button" class="primary" data-pp-action="upload">上传并识别</button><span id="pp-files-note" class="pp-muted">请保留完整题干、题目要求与学生作答。</span></div></section><details class="pp-history"><summary>继续最近的答卷</summary><div id="pp-history-list">正在加载…</div><button type="button" data-pp-action="history">刷新记录</button></details><div id="pp-job"></div>`;
    }
    function capability(){
        const node=$('pp-capability');if(!node)return;
        const s=state.status;
        node.textContent=!s ? '暂时无法读取服务状态，请刷新后重试。' : '上传原卷后对照页面逐题录入题干与作答；系统只按参考答案核对客观题对错，编程题与简答题保留作答供人工对照。';
        node.classList.toggle('pp-warning',!s?.pdf_available);
        const upload=root.querySelector('[data-pp-action="upload"]');if(upload)upload.disabled=state.pending;
    }
    async function history(){
        const data=await request('/jobs');const list=$('pp-history-list');if(!list)return;
        list.innerHTML=(data.jobs || []).map(j=>`<button type="button" data-pp-action="open" data-id="${escape(j.id)}"><span>${escape(j.name || j.pages?.[0]?.filename || '我的答卷')}</span><small>${escape(stages[j.status] || j.status)}${j.created_at ? ` · ${escape(String(j.created_at).replace('T',' ').slice(0,16))}` : ''}</small></button>`).join('') || '<p class="pp-muted">还没有上传记录。</p>';
    }
    async function load(){
        if(state.owner !== owner())reset();state.owner=owner();
        if(!state.owner){root.innerHTML='<p class="pp-warning">请先登录，再上传和查看自己的答卷。</p>';return;}
        if(state.loaded){if(state.job)poll();return;}
        if(state.loadPromise)return state.loadPromise;
        shell();const epoch=state.epoch;
        state.loadPromise=(async()=>{
            const results=await Promise.allSettled([request('/status'),history()]);
            if(stale(epoch))return;
            if(results[0].status==='fulfilled')state.status=results[0].value;
            else error(results[0].reason.message);
            if(results[1].status==='rejected')$('pp-history-list').textContent='记录读取失败：'+results[1].reason.message;
            capability();state.loaded=true;
        })().finally(()=>{if(!stale(epoch))state.loadPromise=null;});
        return state.loadPromise;
    }
    function setJob(job,preserve=false){
        const changed=state.job?.id !== job.id;
        if(changed){clearImages();state.currentId=null;state.pageId=null;state.annotationDrafts.clear();}
        state.job=job;
        if(!preserve)state.questions=copy(job.questions || []);
        const q=current();state.currentId=q ? String(q.id) : null;
        if(changed || !(job.pages || []).some(p=>String(p.id)===state.pageId))state.pageId=String(q?.annotation?.page_id ?? q?.page_id ?? job.pages?.[0]?.id ?? '');
        renderJob();poll();
    }
    async function openJob(id){stopPoll();const epoch=state.epoch,ticket=++state.selection;const job=await request(`/jobs/${encodeURIComponent(id)}`);if(!stale(epoch) && ticket===state.selection)setJob(job);}
    function poll(){
        stopPoll();if(!visible() || !state.job || !['queued','recognizing','checking','grading'].includes(state.job.status))return;
        const id=state.job.id,epoch=state.epoch,ticket=state.selection;
        state.timer=setTimeout(async()=>{try{const job=await request(`/jobs/${encodeURIComponent(id)}`);if(!stale(epoch) && state.job?.id===id && ticket===state.selection)setJob(job);}catch(e){if(e.name!=='AbortError' && !stale(epoch) && ticket===state.selection)error(e.message+'；可点击“刷新当前答卷”重试。');}},1500);
    }
    function annotation(q){
        if(!q)return null;
        const key=String(q.id);
        if(!state.annotationDrafts.has(key))state.annotationDrafts.set(key,{page_id:q.annotation?.page_id ?? q.page_id,bbox:copy(q.annotation?.bbox ?? q.bbox ?? null),note:text(q.annotation?.note)});
        return state.annotationDrafts.get(key);
    }
    function annotationMarkup(q){
        const a=annotation(q);if(!a)return '';
        if(String(q.page_id)!==state.pageId)return '<section class="pp-annotation"><h4>本题的题框与批注</h4><p class="pp-muted">当前正在查看其他原卷页。请返回本题所在页后修正题框与批注。</p><button type="button" data-pp-action="return-page">返回本题所在页</button></section>';
        const coordinates=validBox(a.bbox) ? a.bbox.map(n=>Math.round(n*10000)/100) : ['','','',''];
        return `<section class="pp-annotation"><h4>本题的题框与批注</h4><p class="pp-muted">题框请包含题干、要求和作答。框选不会改变对错判断。</p><label>本题批注<textarea id="pp-note" rows="3" maxlength="2000">${escape(a.note)}</textarea></label><button type="button" data-pp-action="draw" aria-pressed="${state.drawing}">${state.drawing ? '取消框选' : '在当前原卷页重新框选'}</button><details><summary>键盘调整题框（页面百分比）</summary><div class="pp-coordinates">${['左','上','右','下'].map((label,i)=>`<label>${label}<input type="number" data-pp-coordinate="${i}" min="0" max="100" step="0.01" value="${coordinates[i]}"></label>`).join('')}</div></details><p id="pp-annotation-status" class="pp-muted" role="status">${validBox(a.bbox) ? '可拖拽重新框选，或保存文字批注。' : '此题没有可靠题框，请在原卷上补充定位。'}</p><button type="button" data-pp-action="save-annotation">保存题框与批注</button></section>`;
    }
    function renderJob(){
        const box=$('pp-job'),job=state.job;if(!box || !job)return;
        const review=job.status==='review',done=job.status==='done',q=current();
        state.drawing=false;
        const errors=[...(job.errors || []),...(job.warnings || [])].map(x=>`<p class="pp-warning">${escape(text(x))}</p>`).join('');
        box.innerHTML=`<section class="pp-task"><header class="pp-task-header"><div><span class="pp-eyebrow">当前答卷 · 不计分纠错</span><h3>${escape(stages[job.status] || job.status)}</h3></div><button type="button" data-pp-action="refresh">刷新当前答卷</button></header>${errors}${!review && !done ? `<p role="status">${job.status==='failed' ? escape(job.error || '处理失败，请检查服务配置或重新上传清晰图片。') : '请稍候，任务完成后会自动显示。'}</p>` : ''}${review || done ? `<p class="pp-guide">${review ? '请逐题核对题干、要求与实际作答。识别有误时在右侧修改，确认全部题目后再检查对错。' : '点击原卷题框或题号查看判断依据。暂时无法判断不代表答错。'}</p><nav class="pp-question-nav" aria-label="原卷题目">${state.questions.map(item=>`<button type="button" data-pp-action="select" data-id="${escape(item.id)}" class="${String(item.id)===state.currentId ? 'selected' : ''}" ${String(item.id)===state.currentId ? 'aria-current="true"' : ''}>第 ${escape(item.label || item.id)} 题${done ? ` · ${outcomes[item.checking?.verdict] || outcomes.uncertain}` : ''}</button>`).join('')}</nav>${review ? '<button type="button" class="pp-add" data-pp-action="add-question">＋ 新增一题（对照原卷录入）</button>' : ''}<div class="pp-columns"><section class="pp-original" aria-label="上传的原始答卷"><div class="pp-row"><h3>原始答卷</h3><label>页码<select id="pp-page">${(job.pages || []).map((p,i)=>`<option value="${escape(p.id)}" ${String(p.id)===state.pageId ? 'selected' : ''}>第 ${i+1} 页 · ${escape(p.filename || '')}</option>`).join('')}</select></label><label>缩放<select id="pp-zoom"><option value="100">100%</option><option value="125">125%</option><option value="150">150%</option><option value="200">200%</option></select></label></div><p id="pp-paper-hint" class="pp-muted" role="status">${q && !validBox(q.annotation?.bbox ?? q.bbox) ? '本题没有可靠题框，请手动框选完整题目。' : '点击题框切换题目；右侧可修正位置并保存批注。'}</p><div class="pp-image-scroll"><div id="pp-image" class="pp-image"><p>正在读取原卷…</p></div></div><div id="pp-paper-notes" class="pp-paper-notes"></div></section><aside class="pp-question" aria-label="当前题目与作答">${questionMarkup(q,review)}${annotationMarkup(q)}</aside></div>${review ? `<div class="pp-confirm"><label><input id="pp-confirm" type="checkbox">我已核对全部题干、题目要求与学生作答；选填的参考答案来自可靠材料。</label><button type="button" class="primary" data-pp-action="confirm">确认识别并检查对错</button></div>` : ''}` : ''}</section>`;
        if(review || done)showImage().catch(e=>{if(e.name!=='AbortError')error(e.message);});
    }
    function paintMarks(){
        const wrap=$('pp-image');if(!wrap?.querySelector('img'))return;
        wrap.querySelectorAll('.pp-box').forEach(node=>node.remove());
        const effective=state.questions.map(q=>state.annotationDrafts.has(String(q.id)) ? {...q,annotation:state.annotationDrafts.get(String(q.id))} : q);
        const marks=marksFor(effective,state.pageId,state.currentId);
        for(const mark of marks){
            const button=document.createElement('button');button.type='button';button.className=`pp-box ${mark.verdict}${mark.selected ? ' selected' : ''}`;button.dataset.ppAction='select';button.dataset.id=mark.id;button.setAttribute('aria-label',`第 ${mark.label} 题：${outcomes[mark.verdict]}${mark.note ? '，'+mark.note : ''}`);
            const [x1,y1,x2,y2]=mark.bbox;Object.assign(button.style,{left:`${x1*100}%`,top:`${y1*100}%`,width:`${(x2-x1)*100}%`,height:`${(y2-y1)*100}%`});
            const label=document.createElement('span');label.textContent=`第 ${mark.label} 题${state.job.status==='done' ? ' · '+outcomes[mark.verdict] : ''}`;button.append(label);wrap.append(button);
            if(mark.selected){
                const q=state.questions.find(item=>String(item.id)===mark.id);
                const content=[state.job.status==='done' && q?.checking?.reason ? `纠错批注：${text(q.checking.reason)}` : '',mark.note ? `我的批注：${mark.note}` : ''].filter(Boolean).join('\n');
                if(content){const note=document.createElement('span');note.className='pp-box-comment';note.textContent=content;note.title=content;button.append(note);}
            }
        }
        const notes=$('pp-paper-notes');if(notes)notes.innerHTML=marks.filter(m=>m.note || state.job.status==='done').map(m=>`<button type="button" data-pp-action="select" data-id="${escape(m.id)}" class="${m.selected ? 'selected' : ''}"><b>第 ${escape(m.label)} 题${state.job.status==='done' ? ' · '+outcomes[m.verdict] : ''}</b>${m.note ? `<span>${escape(m.note)}</span>` : ''}</button>`).join('');
    }
    async function showImage(){
        const jobId=state.job?.id,pageId=state.pageId,epoch=state.epoch,ticket=++state.imageEpoch;
        if(!pageId){if($('pp-image'))$('pp-image').textContent='未关联原卷页。';return;}
        let src=state.images.get(pageId);
        if(!src){const blob=await request(`/jobs/${encodeURIComponent(jobId)}/pages/${encodeURIComponent(pageId)}`,{},true);if(stale(epoch) || state.job?.id!==jobId)return;src=state.images.get(pageId);if(!src){src=URL.createObjectURL(blob);state.images.set(pageId,src);}}
        if(stale(epoch) || state.job?.id!==jobId || ticket!==state.imageEpoch || state.pageId!==pageId)return;
        const wrap=$('pp-image');if(!wrap)return;wrap.textContent='';const img=document.createElement('img');
        const page=state.job.pages.find(p=>String(p.id)===pageId);
        if(Number(page?.width)>0 && Number(page?.height)>0){img.width=Number(page.width);img.height=Number(page.height);}
        img.onerror=()=>{if(img.isConnected && !stale(epoch) && ticket===state.imageEpoch)wrap.textContent='原图读取失败，请刷新当前答卷重试。';};
        img.src=src;img.alt='上传的答卷原图，题框与批注叠加显示';img.draggable=false;wrap.append(img);paintMarks();
    }
    function readCoordinates(){
        const inputs=[...root.querySelectorAll('[data-pp-coordinate]')];
        if(inputs.every(input=>input.value===''))return null;
        const box=inputs.map(input=>input.value==='' ? NaN : Number(input.value)/100);
        if(!validBox(box))throw new Error('请填写四个 0 至 100 的坐标，并确保左小于右、上小于下。');
        return box;
    }
    function updateBox(box){
        const q=current(),a=annotation(q);if(!q || !a)return;
        a.bbox=box;a.page_id=state.pageId;
        root.querySelectorAll('[data-pp-coordinate]').forEach((input,i)=>{input.value=box ? Math.round(box[i]*10000)/100 : '';});
        if(state.job.status==='review'){q.bbox=box;q.page_id=state.pageId;}
        paintMarks();
        if($('pp-annotation-status'))$('pp-annotation-status').textContent='题框有修改，请保存题框与批注。';
    }
    const actions={
        upload:async()=>{
            const files=Array.from($('pp-files').files || []);if(!files.length)throw new Error('请先选择已写完的试卷图片。');
            const form=new FormData();files.forEach(file=>form.append('files',file));
            stopPoll();const ticket=++state.selection,job=await request('/jobs',{method:'POST',body:form});if(ticket!==state.selection)return;setJob(job);await history();$('pp-job')?.scrollIntoView({behavior:'smooth',block:'start'});
        },history,open:button=>openJob(button.dataset.id),refresh:()=>openJob(state.job.id),
        select:button=>{state.currentId=String(button.dataset.id);const q=current();state.pageId=String(annotation(q)?.page_id ?? q.page_id ?? state.pageId);renderJob();},
        'return-page':()=>{state.pageId=String(current().page_id);renderJob();},
        'add-question':()=>{
            const used=new Set(state.questions.map(item=>String(item.id)));let index=1;
            while(used.has(`q${String(index).padStart(3,'0')}`))index++;
            const qid=`q${String(index).padStart(3,'0')}`;
            const page=state.pageId || state.job.pages?.[0]?.id || 'p001';
            state.questions.push({id:qid,label:String(state.questions.length+1),type:'single_choice',stem:'',options:{},student_answer:'',reference_answer:'',page_id:page,bbox:null,confidence:0,warnings:[],incomplete:false,content_complete:true});
            state.currentId=qid;renderJob();
            const stem=root.querySelector('[data-pp-field="stem"]');if(stem)stem.focus();
        },
        confirm:async()=>{
            if(!$('pp-confirm').checked)throw new Error('请先核对全部识别内容，并勾选确认。');
            const questions=confirmationQuestions(state.questions),id=state.job.id;
            const job=await request(`/jobs/${encodeURIComponent(id)}/confirm`,json('POST',{questions}));if(state.job?.id===id)setJob(job);await history();
        },
        draw:()=>{
            state.drawing=!state.drawing;$('pp-image')?.classList.toggle('drawing',state.drawing);
            const button=root.querySelector('[data-pp-action="draw"]');button.textContent=state.drawing ? '取消框选' : '在当前原卷页重新框选';button.setAttribute('aria-pressed',String(state.drawing));
            $('pp-paper-hint').textContent=state.drawing ? '在原卷上拖拽，框住当前题目的题干、要求与作答。也可用右侧坐标输入。' : '点击题框选择题目。';
        },
        'save-annotation':async()=>{
            const q=current(),a=annotation(q),id=state.job.id,qid=String(q.id);a.bbox=readCoordinates();a.note=$('pp-note').value;a.page_id=state.pageId;
            const job=await request(`/jobs/${encodeURIComponent(id)}/questions/${encodeURIComponent(qid)}/annotation`,json('PUT',a));
            if(state.job?.id!==id)return;
            state.annotationDrafts.delete(qid);
            if(state.job.status==='review'){
                const saved=(job.questions || []).find(item=>String(item.id)===qid);if(saved)q.annotation=copy(saved.annotation || a);
                state.job=job;renderJob();
            }else setJob(job);
            if($('pp-annotation-status'))$('pp-annotation-status').textContent='题框与批注已保存，会随原卷一起展示。';
        }
    };
    root.addEventListener('click',async event=>{
        if(suppressPaperClick && $('pp-image')?.contains(event.target)){suppressPaperClick=false;return;}
        const button=event.target.closest('button[data-pp-action]');if(!button || !root.contains(button) || button.disabled || !actions[button.dataset.ppAction])return;
        if(state.pending)return;const epoch=state.epoch;state.pending=true;button.disabled=true;error('');
        try{await actions[button.dataset.ppAction](button);}catch(e){if(!stale(epoch) && e.name!=='AbortError')error(e.message);}finally{if(!stale(epoch)){state.pending=false;if(button.isConnected)button.disabled=false;capability();}}
    });
    root.addEventListener('input',event=>{
        const input=event.target,q=current();
        if(input.hasAttribute('data-pp-complete') && q){q.content_complete=input.checked;if($('pp-confirm'))$('pp-confirm').checked=false;}
        else if(input.dataset.ppField && q){q[input.dataset.ppField]=input.value;if($('pp-confirm'))$('pp-confirm').checked=false;}
        else if(input.dataset.ppOption && q){q.options[input.dataset.ppOption]=input.value;if($('pp-confirm'))$('pp-confirm').checked=false;}
        else if(input.id==='pp-note' && q){annotation(q).note=input.value;}
        else if(input.hasAttribute('data-pp-coordinate')){try{updateBox(readCoordinates());}catch(e){$('pp-annotation-status').textContent=e.message;}}
    });
    root.addEventListener('change',event=>{
        const input=event.target;
        if(input.id==='pp-page'){state.pageId=input.value;state.drawing=false;renderJob();}
        else if(input.dataset.ppField==='type'){const q=current();if(q){q.type=input.value;q.options=q.options || {};}renderJob();}
        else if(input.id==='pp-zoom'){$('pp-image').style.width=input.value+'%';}
        else if(input.id==='pp-files'){$('pp-files-note').textContent=input.files?.length ? `已选择 ${input.files.length} 个文件` : '请保留完整题干、题目要求与学生作答。';}
    });
    let drag=null,suppressPaperClick=false;
    root.addEventListener('pointerdown',event=>{
        const wrap=$('pp-image');if(!state.drawing || !wrap?.contains(event.target) || !wrap.querySelector('img')?.naturalWidth || event.button!==0)return;
        event.preventDefault();wrap.setPointerCapture(event.pointerId);drag={start:{x:event.clientX,y:event.clientY},rect:wrap.getBoundingClientRect(),pointer:event.pointerId};
        const preview=document.createElement('div');preview.className='pp-drag-preview';preview.id='pp-drag-preview';wrap.append(preview);
    });
    root.addEventListener('pointermove',event=>{
        if(!drag || event.pointerId!==drag.pointer)return;
        const box=dragBox(drag.start,{x:event.clientX,y:event.clientY},drag.rect),preview=$('pp-drag-preview');if(!box || !preview)return;
        Object.assign(preview.style,{left:box[0]*100+'%',top:box[1]*100+'%',width:(box[2]-box[0])*100+'%',height:(box[3]-box[1])*100+'%'});
    });
    root.addEventListener('pointerup',event=>{
        if(!drag || event.pointerId!==drag.pointer)return;
        const box=dragBox(drag.start,{x:event.clientX,y:event.clientY},drag.rect);drag=null;suppressPaperClick=true;$('pp-drag-preview')?.remove();
        if(box){updateBox(box);state.drawing=false;$('pp-image').classList.remove('drawing');const button=root.querySelector('[data-pp-action="draw"]');button.textContent='在当前原卷页重新框选';button.setAttribute('aria-pressed','false');$('pp-paper-hint').textContent='新题框已选好，请保存题框与批注。';}
    });
    root.addEventListener('pointercancel',()=>{drag=null;$('pp-drag-preview')?.remove();});
    document.addEventListener('visibilitychange',()=>{if(visible())poll();else stopPoll();});
    if(section)new MutationObserver(()=>{if(visible())load().catch(e=>error(e.message));else stopPoll();}).observe(section,{attributes:true,attributeFilter:['class']});
    window.addEventListener('pagehide',reset);window.addEventListener('storage',event=>{if(event.key==='c_edu_token')reset();});
    window.PersonalPaperUI={load,reset};
    if(visible())load().catch(e=>error(e.message));
})();
