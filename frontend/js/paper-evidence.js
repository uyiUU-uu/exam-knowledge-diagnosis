/* Original-paper evidence. Locations and teacher notes come only from saved data. */
(() => {
    'use strict';
    const object = value => value && typeof value === 'object' && !Array.isArray(value);
    const text = value => value == null ? '' : String(value);
    const identifier = value => typeof value === 'string' && value.trim() && value.length <= 512 && !/[\x00-\x1f\x7f]/.test(value) ? value : null;
    const pathIdentifier = value => identifier(value) && !/[\\/]/.test(value) && value !== '.' && value !== '..';
    const validBbox = value => Array.isArray(value) && value.length === 4
        && value.every(x => typeof x === 'number' && Number.isFinite(x) && x >= 0 && x <= 1)
        && value[0] < value[2] && value[1] < value[3];
    const canonicalStudent = value => /^[A-Za-z]*[-_]?\d+$/.test(text(value).trim()) ? text(value).trim().replace(/^[A-Za-z]*[-_]?/,'').replace(/^0+(?=\d)/,'') : text(value);
    function normalizePaper(input) {
        const context = object(input) && Object.prototype.hasOwnProperty.call(input,'paper') ? input : {};
        const paper = context === input ? input.paper : input;
        const absent = message => ({available:false,message,pages:[],regions:[],note:'',grading:''});
        if (!object(paper) || !identifier(paper.job_id)) return absent('当前题目未关联上传的原始试卷，可继续阅读已保存的题目与评分依据。');
        const ids = Object.fromEntries(['job_id','session_id','student_id','question_id'].map(key => [key,identifier(paper[key])]));
        if (Object.values(ids).some(value => !value) || !pathIdentifier(ids.job_id)) return absent('原卷关联信息不完整，暂时无法读取原卷。');
        if (context.student_id != null && canonicalStudent(context.student_id) !== canonicalStudent(ids.student_id)
            || context.exam_session_id != null && text(context.exam_session_id) !== ids.session_id
            || context.source_question_id != null && text(context.source_question_id) !== ids.question_id) {
            return absent('原卷与当前学生、考试或题目不一致，请重新选择题目。');
        }
        const seen = new Set();
        const pages = (Array.isArray(paper.pages) ? paper.pages : []).filter(page => object(page) && pathIdentifier(page.id) && !seen.has(page.id) && seen.add(page.id))
            .map(page => ({id:page.id,width:Number.isFinite(page.width) && page.width>0 ? page.width : null,height:Number.isFinite(page.height) && page.height>0 ? page.height : null}));
        if (!pages.length) return absent(text(paper.message || paper.reason) || '没有可关联的原卷页，请检查原卷是否仍然保留。');
        const sourceRegions = (Array.isArray(paper.regions) ? paper.regions : []).filter(region => object(region) && seen.has(region.page_id));
        const regions = sourceRegions.filter(region => validBbox(region.bbox))
            .map(region => ({page_id:region.page_id,bbox:[...region.bbox],note:text(region.note)}));
        const notes = [text(paper.note),...sourceRegions.map(region=>text(region.note))].filter((note,index,all)=>note && all.indexOf(note)===index);
        const grading = object(context.grading) ? context.grading : object(paper.grading) ? paper.grading : {};
        const pending = Boolean(grading.pending || grading.needs_review || grading.provisional || paper.pending);
        const verdict = {correct:'正确',incorrect:'需要纠正',partial:'部分正确',uncertain:'暂时无法判断'}[grading.verdict];
        const status = verdict || (pending ? '待教师复核 / 暂定判断' : grading.correct == null ? '' : grading.correct ? '作答正确' : '作答有误');
        const reason = text(grading.detail || grading.reason || grading.note || paper.grading_reason || (typeof paper.grading==='string'?paper.grading:''));
        return {...ids,source:text(paper.source),available:true,pages,regions,notes,label:text(paper.label || ids.question_id),exam_name:text(paper.exam_name),note:text(paper.note),
            grading:[status,reason].filter(Boolean).join('：'),pending,
            message:regions.length ? '高亮位置来自已保存的原卷定位。' : '本题尚未保存有效位置；已显示整页原卷，可切换页码对照。'};
    }
    function pageUrl(model,pageId,base='') {
        if (!model?.available || !model.pages.some(page => page.id === pageId)) return null;
        if (model.source === 'personal_check') return `${base.replace(/\/$/,'')}/api/paper-check/jobs/${encodeURIComponent(model.job_id)}/pages/${encodeURIComponent(pageId)}`;
        const query = [['student_id',model.student_id],['exam_session_id',model.session_id],['question_id',model.question_id]]
            .map(([key,value]) => `${key}=${encodeURIComponent(value)}`).join('&');
        return `${base.replace(/\/$/,'')}/api/tutor/paper/${encodeURIComponent(model.job_id)}/pages/${encodeURIComponent(pageId)}?${query}`;
    }
    const evidenceKey = input => JSON.stringify(normalizePaper(input));
    const api = {normalizePaper,validBbox,pageUrl,evidenceKey};
    if (typeof module === 'object' && module.exports) module.exports = api;
    if (typeof window === 'undefined' || typeof document === 'undefined') return;
    function create(host) {
        let model=null,key=null,owner=null,controller=null,blobUrl=null,revision=0,disposed=false,pageId=null,zoom=1,frame=null;
        const auth = () => JSON.stringify(['c_edu_token','c_edu_user_id','c_edu_role'].map(name => localStorage.getItem(name)));
        const el = (tag,className,content) => {const node=document.createElement(tag);if(className)node.className=className;if(content!=null)node.textContent=content;return node;};
        const shell=el('section','paper-evidence');shell.setAttribute('aria-label','当前题目的原始试卷与批注');
        const heading=el('div','paper-evidence-heading'),title=el('strong',null,'原卷对照 · 本题讲解');
        const exam=el('small'),toolbar=el('div','paper-evidence-toolbar'),pageLabel=el('label',null,'原卷页码 '),pages=el('select');
        pages.setAttribute('aria-label','原卷页码');pageLabel.append(pages);
        const zoomLabel=el('label',null,'缩放 '),zooms=el('select');zooms.setAttribute('aria-label','原卷缩放');
        for(const [value,label] of [[1,'适合宽度'],[1.5,'150%'],[2,'200%']]){const option=el('option',null,label);option.value=String(value);zooms.append(option);}
        zoomLabel.append(zooms);
        const locate=el('button',null,'定位本题');locate.type='button';
        const retry=el('button',null,'重试读取');retry.type='button';retry.hidden=true;
        toolbar.append(pageLabel,zoomLabel,locate,retry);heading.append(title,exam);
        const status=el('p','paper-evidence-status');status.setAttribute('role','status');status.setAttribute('aria-live','polite');
        const viewport=el('div','paper-evidence-viewport');viewport.tabIndex=0;viewport.setAttribute('aria-label','原始试卷，可滚动查看整页');
        const notes=el('div','paper-evidence-notes');
        shell.append(heading,toolbar,status,viewport,notes);host.append(shell);
        function release() {
            revision++;controller?.abort();controller=null;viewport.replaceChildren();frame=null;
            if(blobUrl){URL.revokeObjectURL(blobUrl);blobUrl=null;}
        }
        function clear() {
            release();model=null;key=null;owner=null;pageId=null;zoom=1;zooms.value='1';
            pages.replaceChildren();notes.replaceChildren();status.textContent='';exam.textContent='';toolbar.hidden=true;viewport.hidden=true;retry.hidden=true;
            host.dataset.paperState='empty';
        }
        function current(ticket) {
            if(disposed || ticket!==revision)return false;
            if(owner!==auth()){clear();return false;}
            return true;
        }
        function position() {
            if(!frame || !model)return;
            const region=model.regions.find(item=>item.page_id===pageId);
            if(region)viewport.scrollTop=Math.max(0,region.bbox[1]*frame.clientHeight-viewport.clientHeight*.25);
        }
        function paintNotes() {
            notes.replaceChildren();
            if(model.grading){const grade=el('p','paper-evidence-grade',`检查结果：${model.grading}`);notes.append(grade);}
            for(const note of model.notes)notes.append(el('p','paper-evidence-note',`原卷批注：${note}`));
            if(!model.notes.length)notes.append(el('p','paper-evidence-note','本题尚无已保存批注，可结合检查结果与讲解对照原卷。'));
        }
        async function load() {
            release();retry.hidden=true;const ticket=revision;
            if(!model?.available)return;
            if(owner!==auth()){clear();return;}
            const token=localStorage.getItem('c_edu_token');
            if(!token){status.textContent='请登录后读取原卷。';host.dataset.paperState='error';return;}
            controller=new AbortController();
            host.dataset.paperState='loading';viewport.hidden=false;status.textContent='正在读取当前学生的原始试卷…';
            try {
                const response=await fetch(pageUrl(model,pageId,typeof API_BASE==='undefined'?'':API_BASE),{
                    signal:controller.signal,cache:'no-store',headers:{Accept:'image/*',Authorization:`Bearer ${token}`}
                });
                if(!current(ticket))return;
                if(!response.ok)throw new Error(response.status===404?'原卷页已不可用，请重新选择或上传原卷。':response.status===401 || response.status===403?'当前账号无权读取这张原卷，请重新登录或选择自己的考试。':'原卷读取失败，请稍后重试。');
                const blob=await response.blob();if(!current(ticket))return;
                if(!/^image\/(?:png|jpeg|webp|gif|bmp)$/i.test(blob.type) || !blob.size || blob.size>50*1024*1024)throw new Error('原卷图片格式不可用，请重新上传清晰图片。');
                blobUrl=URL.createObjectURL(blob);frame=el('div','paper-evidence-page');frame.style.width=`${zoom*100}%`;
                const image=el('img');image.alt=`${model.exam_name || '考试原卷'}，第 ${model.pages.findIndex(page=>page.id===pageId)+1} 页，当前讲解第 ${model.label} 题`;
                image.onload=()=>{if(current(ticket)){host.dataset.paperState='ready';status.textContent=model.regions.some(region=>region.page_id===pageId)?model.message:'当前页没有本题的已保存定位，可切换其他页查看。';position();}};
                image.onerror=()=>{if(current(ticket)){release();host.dataset.paperState='error';status.textContent='原卷图片无法显示，请重试读取。';retry.hidden=false;}};
                frame.append(image);
                model.regions.filter(region=>region.page_id===pageId).forEach((region,index)=>{
                    const mark=el('div','paper-evidence-region');const [left,top,right,bottom]=region.bbox;
                    Object.assign(mark.style,{left:`${left*100}%`,top:`${top*100}%`,width:`${(right-left)*100}%`,height:`${(bottom-top)*100}%`});
                    mark.setAttribute('aria-label',`第 ${model.label} 题的原卷位置${region.note?'：'+region.note:''}`);
                    mark.append(el('span','paper-evidence-region-label',`第 ${model.label} 题${model.pending?' · 待复核':''}`));
                    if(region.note || model.grading)mark.append(el('span','paper-evidence-callout',region.note || `纠错批注：${model.grading}`));
                    frame.append(mark);
                });
                viewport.append(frame);image.src=blobUrl;
            } catch(error) {
                if(!current(ticket) || error.name==='AbortError')return;
                host.dataset.paperState='error';status.textContent=error.message || '原卷读取失败，请稍后重试。';retry.hidden=false;
            } finally {if(ticket===revision)controller=null;}
        }
        function render(input) {
            if(disposed)return null;
            const next=normalizePaper(input),nextKey=JSON.stringify(next),nextOwner=auth();
            if(nextKey===key && nextOwner===owner)return model;
            clear();model=next;key=nextKey;owner=nextOwner;status.textContent=model.message;
            toolbar.hidden=!model.available;viewport.hidden=!model.available;
            if(!model.available){host.dataset.paperState='unavailable';return model;}
            exam.textContent=[model.exam_name,`第 ${model.label} 题`].filter(Boolean).join(' · ');
            pageId=model.regions[0]?.page_id || model.pages[0].id;
            model.pages.forEach((page,index)=>{const option=el('option',null,`第 ${index+1} 页`);option.value=page.id;pages.append(option);});
            pages.value=pageId;locate.disabled=!model.regions.length;paintNotes();load();return model;
        }
        pages.onchange=()=>{if(!model?.pages.some(page=>page.id===pages.value))return;pageId=pages.value;load();};
        zooms.onchange=()=>{zoom=[1,1.5,2].includes(Number(zooms.value))?Number(zooms.value):1;if(frame)frame.style.width=`${zoom*100}%`;position();};
        locate.onclick=()=>{if(!model?.regions.length)return;const target=model.regions.find(region=>region.page_id===pageId) || model.regions[0];if(pageId!==target.page_id){pageId=target.page_id;pages.value=pageId;load();}else position();};
        retry.onclick=()=>load();
        const changed=event=>{if(event.key===null || ['c_edu_token','c_edu_user_id','c_edu_role'].includes(event.key))clear();};
        window.addEventListener('storage',changed);window.addEventListener('pagehide',clear);
        clear();
        return {render,clear,destroy(){if(disposed)return;clear();disposed=true;window.removeEventListener('storage',changed);window.removeEventListener('pagehide',clear);host.replaceChildren();}};
    }
    window.PaperEvidence={...api,create};
})();
