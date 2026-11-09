/* Paper grading: recognition is a draft; a teacher explicitly confirms every answer. */
(() => {
    'use strict';
    const types = {single_choice:'单选题', multi_choice:'多选题', judge:'判断题', fill:'填空题', programming:'C 编程题', short_answer:'简答题'};
    const statuses = {queued:'排队中', recognizing:'正在识别', review:'等待识别确认', grading:'正在批改', done:'批改完成', failed:'处理失败'};
    const checkLabels = {correct:'正确',partial:'部分正确',wrong:'需要纠正',pending:'暂时无法判断'};
    const outcome = q => (q.noScore ? checkLabels : resultLabels)[q.status];
    const resultLabels = {correct:'已掌握',partial:'部分得分',wrong:'需巩固',pending:'待教师复核'};
    const escape = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
    const clone = value => JSON.parse(JSON.stringify(value));
    const answerText = value => value == null ? '' : typeof value === 'object' ? JSON.stringify(value,null,2) : String(value);
    const validBbox = value => Array.isArray(value) && value.length === 4 && value.every(x => typeof x === 'number' && Number.isFinite(x) && x >= 0 && x <= 1) && value[0] < value[2] && value[1] < value[3];
    const annotationKey = entry => JSON.stringify([String(entry.sheet_id),String(entry.question_id),String(entry.page_id)]);
    function itemRegions(item) {
        const regions = Array.isArray(item.regions) && item.regions.length ? item.regions : [{page_id:item.page_id,bbox:item.bbox}];
        return regions.filter(region => region && region.page_id != null).map(region => ({...item,...region}));
    }
    function sheetPageIds(sheet) {
        return (sheet.page_ids?.length ? sheet.page_ids : (sheet.items || []).flatMap(item => itemRegions(item).map(region => region.page_id))).map(String);
    }
    function normalizedDrag(start,end,rect) {
        if (!rect || !(rect.width > 0) || !(rect.height > 0)) return null;
        const point = p => [Math.max(0,Math.min(1,(p.x-rect.left)/rect.width)),Math.max(0,Math.min(1,(p.y-rect.top)/rect.height))];
        const [a,b] = [point(start),point(end)];
        const box = [Math.min(a[0],b[0]),Math.min(a[1],b[1]),Math.max(a[0],b[0]),Math.max(a[1],b[1])].map(n => Math.round(n*10000)/10000);
        return validBbox(box) && (box[2]-box[0])*rect.width >= 5 && (box[3]-box[1])*rect.height >= 5 ? box : null;
    }
    function replaceAnnotation(entries,entry) {
        const key = annotationKey(entry);
        return [...(entries || []).filter(existing => annotationKey(existing) !== key),{sheet_id:entry.sheet_id,question_id:entry.question_id,page_id:entry.page_id,bbox:entry.bbox ? entry.bbox.slice() : null,note:String(entry.note || '')}];
    }
    // Build from persisted grading evidence only. A recognition box is a location, not a new grade.
    function resultModel(job, knowledge = [], selection = {}) {
        const reports = Array.isArray(job.result?.reports) ? job.result.reports : [];
        const students = reports.map((report, reportIndex) => {
            const pending = new Set((report.needs_review || []).map(x => String(x.question_id)));
            const entries = [...(report.objective?.results || []), ...(report.programming || []), ...(report.short_answer || [])];
            const sheetIds = new Set((report.scan_source?.sheet_ids || []).map(String));
            const sheets = (job.sheets || []).filter(sheet => sheetIds.size ? sheetIds.has(String(sheet.id)) : String(sheet.student_id) === String(report.student_id));
            const sourceItems = sheets.flatMap(sheet => (sheet.items || []).flatMap(item => itemRegions(item).filter(region => sheetPageIds(sheet).includes(String(region.page_id))).map(region => ({...region,sheet_id:sheet.id}))));
            const pageIds = new Set(sheets.flatMap(sheetPageIds));
            const annotations = (job.annotations || []).filter(entry => sheets.some(sheet => String(sheet.id) === String(entry.sheet_id) && (sheet.items || []).some(item => String(item.question_id) === String(entry.question_id)) && sheetPageIds(sheet).includes(String(entry.page_id))));
            const questions = (job.exam?.questions?.length ? job.exam.questions : Object.values(report.question_snapshots || {})).map((original, index) => {
                const q = {...original, ...(report.question_snapshots?.[original.id] || {})};
                const id = String(q.id);
                const item = entries.find(x => String(x.question_id) === id) || {};
                const maximum = Number(q.score ?? item.max_score ?? 1);
                const max = Number.isFinite(maximum) && maximum > 0 ? maximum : 1;
                const value = item.score != null ? Number(item.score) : item.overall != null ? Number(item.overall) * max : null;
                const unresolved = pending.has(id) || !!item.needs_review || !!item.pending || !item.question_id || value == null || !Number.isFinite(value) || value < 0 || value > max;
                const noScore = q.assessment_mode === 'correctness' || job.exam?.assessment_mode === 'correctness';
                const verdict = q.checking?.verdict;
                const status = noScore ? ({correct:'correct',incorrect:'wrong',partial:'partial',uncertain:'pending'}[verdict] || 'pending') : unresolved ? 'pending' : value >= max ? 'correct' : value > 0 ? 'partial' : 'wrong';
                const ocrSources = sourceItems.filter(source => String(source.question_id) === id && pageIds.has(String(source.page_id)));
                const notes = annotations.filter(entry => String(entry.question_id) === id);
                const sources = ocrSources.map(source => {
                    const annotation = notes.find(entry => annotationKey(entry) === annotationKey(source));
                    return {...source,...(annotation && validBbox(annotation.bbox) ? {bbox:annotation.bbox.slice(),manual:true} : {}),note:annotation?.note || ''};
                });
                for (const annotation of notes) if (!sources.some(source => annotationKey(source) === annotationKey(annotation))) sources.push({...annotation,manual:validBbox(annotation.bbox)});
                const seenSources = new Set();
                const uniqueSources = sources.filter(source => { const key = `${annotationKey(source)}/${JSON.stringify(source.bbox || null)}`; if (seenSources.has(key)) return false; seenSources.add(key); return true; });
                const source = uniqueSources.find(x => validBbox(x.bbox) && String(x.answer || '').trim()) || uniqueSources.find(x => validBbox(x.bbox)) || uniqueSources[0] || null;
                const kpId = q.kp_id ?? q.kp_ids?.[0];
                const kp = knowledge.find(k => String(k.id) === String(kpId));
                const review = (report.needs_review || []).find(x => String(x.question_id) === id);
                return {id,index,question:q,item,max,score:noScore || unresolved ? null : value,status,noScore,source,sources:uniqueSources,annotations:notes,
                    label:answerText(q.label || index + 1),type:types[q.type] || '题目',kp:kp?.name || (kpId != null ? `知识点 ${kpId}` : '未关联知识点'),
                    answer:answerText(report.submitted_answers?.[id] ?? item.given),reference:answerText(q.reference_answer == null || q.reference_answer === '' ? (q.answer == null || q.answer === '' ? (noScore ? q.checking?.correction : '') : q.answer) : q.reference_answer),
                    evidence:q.checking?.reason || review?.reason || item.detail || item.note || (unresolved ? '尚无可确认的评分证据，请由教师复核。' : '请结合下方评分维度与参考答案核对。')};
            });
            return {reportIndex,report,studentId:String(report.student_id),questions,sheets,pages:(job.pages || []).filter(page => pageIds.has(String(page.id))),
                points:questions.reduce((sum,q) => sum + (q.score ?? 0),0),maximum:questions.reduce((sum,q) => sum + q.max,0),
                noScore:job.exam?.assessment_mode === 'correctness',pending:questions.filter(q => q.status === 'pending').length,needsWork:questions.filter(q => ['partial','wrong'].includes(q.status)).length};
        });
        const student = students.find(x => x.studentId === selection.studentId) || students[0] || null;
        const question = student?.questions.find(x => x.id === selection.questionId) || student?.questions[0] || null;
        const preferredPage = question?.source?.page_id;
        const pageId = student?.pages.some(x => x.id === selection.pageId) ? selection.pageId : student?.pages.find(x => String(x.id) === String(preferredPage))?.id || student?.pages[0]?.id || null;
        const filter = ['all','needs-work','pending'].includes(selection.filter) ? selection.filter : 'all';
        const filtered = (student?.questions || []).filter(q => filter === 'all' || (filter === 'pending' ? q.status === 'pending' : ['partial','wrong'].includes(q.status)));
        return {students,student,question,pageId,filter,filtered};
    }
    function pageMarks(model,pageId) {
        if (!model.student?.pages.some(page => String(page.id) === String(pageId))) return [];
        return (model.student?.questions || []).flatMap(q => q.sources.filter(source => String(source.page_id) === String(pageId) && validBbox(source.bbox)).map(source => ({
            questionId:q.id,studentId:model.student.studentId,label:q.label,status:q.status,selected:model.question?.id === q.id,
            text:q.noScore ? outcome(q) : q.status === 'pending' ? '待复核' : `${q.score.toFixed(2)} / ${q.max}`,bbox:source.bbox.slice(),kp:q.kp,evidence:q.evidence,note:source.note || '',manual:!!source.manual
        })));
    }
    function pageCallouts(model,pageId) {
        const marks = pageMarks(model,pageId), seen = new Set();
        const entries = marks.filter(mark => { if (seen.has(mark.questionId)) return false; seen.add(mark.questionId); return true; }).map(mark => ({...mark,top:mark.bbox[1]})).sort((a,b) => a.top-b.top);
        // Space the margin notes without moving their question's evidence rectangle.
        let previous = -.13;
        for (const entry of entries) { entry.top = Math.max(entry.top,previous+.13); previous = entry.top; }
        const overflow = Math.max(0,(entries.at(-1)?.top || 0)-.87);
        if (overflow) entries.forEach((entry,index) => { entry.top = Math.max(index*.13,entry.top-overflow); });
        return entries;
    }
    function annotationTarget(model) {
        const q = model.question, student = model.student;
        if (!q || !student || !student.pages.some(page => String(page.id) === String(model.pageId))) return null;
        const sheet = student.sheets.find(sheet => (sheet.items || []).some(item => String(item.question_id) === q.id) && sheetPageIds(sheet).includes(String(model.pageId)));
        if (!sheet) return null;
        const target = {sheet_id:sheet.id,question_id:q.id,page_id:model.pageId};
        return {...target,...q.annotations.find(entry => annotationKey(entry) === annotationKey(target)),bbox:q.annotations.find(entry => annotationKey(entry) === annotationKey(target))?.bbox || null,note:q.annotations.find(entry => annotationKey(entry) === annotationKey(target))?.note || ''};
    }
    function annotationEditor(model,draft) {
        const saved = annotationTarget(model);
        if (!saved) return '<section class="scan-annotation-editor"><h5>原卷批注</h5><p class="scan-note">当前页未关联此题，选择本题的原卷页后可添加批注。</p></section>';
        const entry = draft && annotationKey(draft) === annotationKey(saved) ? draft : saved;
        const coords = validBbox(entry.bbox) ? entry.bbox.map(n => Math.round(n*10000)/100) : ['','','',''];
        return `<section class="scan-annotation-editor" data-annotation-key="${escape(annotationKey(saved))}"><h5>教师原卷批注</h5><label for="scan-annotation-note">本题在当前页的批注<textarea id="scan-annotation-note" rows="3" maxlength="2000" placeholder="例如：这里先做整数除法，请在原作答旁检查余数。">${escape(entry.note)}</textarea></label><p class="scan-note">批注保存后会与当前题目及本页原卷一起展示和讲解。</p><div class="scan-row"><button type="button" data-action="draw-location">在原卷框选 / 修正位置</button><button type="button" data-action="clear-location">清除手动定位</button></div><details class="scan-coordinate-inputs"><summary>用键盘设置位置（页面百分比）</summary><div>${['左边','上边','右边','下边'].map((label,i) => `<label for="scan-annotation-coord-${i}">${label}<input id="scan-annotation-coord-${i}" data-annotation-coord="${i}" type="number" min="0" max="100" step="0.01" value="${coords[i]}"></label>`).join('')}</div></details><p id="scan-annotation-state" class="scan-note" role="status">${entry.dirty ? '有未保存的批注。' : validBbox(entry.bbox) ? '已保存手动定位。' : '可仅保存文字；没有手动定位时使用可靠的识别位置。'}</p><button type="button" class="primary" data-action="save-annotation">保存本题批注与定位</button></section>`;
    }
    function resultDetail(model, sessionId, draft) {
        const q = model.question;
        if (!q) return '<div class="scan-empty">暂无题目评分记录。</div>';
        const attributes = `data-question="${escape(q.id)}" data-student="${escape(model.student.studentId)}" data-session="${escape(sessionId)}"`;
        const dimensions = Object.values(q.item.dimensions || {}).map(d => `<li><span>${escape(d.name || d.dim_id || '评分维度')}</span><strong>${d.score == null || !Number.isFinite(Number(d.score)) ? '未评分' : `${Math.round(Number(d.score)*100)}%`}</strong><p>${escape(d.note || '无补充说明')}</p></li>`).join('');
        const sandbox = q.item.sandbox;
        return `<div class="scan-detail-heading"><span class="scan-eyebrow">当前题目 · ${escape(q.type)}</span><h4>第 ${escape(q.label)} 题 <span class="scan-result-tag ${q.status}">${outcome(q)}</span></h4><p class="scan-note">${escape(q.kp)}${q.noScore ? ' · 不计分纠错' : ` · ${q.max} 分`}</p></div>
            <details class="scan-question-statement"><summary><span>完整题目</span><span>${escape(q.question.stem || q.question.content || '题干未保存，请对照原卷。')}</span></summary><pre>${escape(q.question.stem || q.question.content || '题干未保存，请对照原卷。')}</pre>${Object.entries(q.question.options || {}).map(([key,value]) => `<p class="scan-option"><b>${escape(key)}.</b> ${escape(answerText(value))}</p>`).join('')}</details>
            <div class="scan-answer-pair"><section><h5>学生作答</h5><pre>${escape(q.answer || '（空白作答）')}</pre></section><section class="scan-reference-answer"><h5>${q.noScore && q.question.checking?.reference_origin === 'model_derived' ? '推导的纠正建议（非教师标准）' : '参考依据'}</h5><pre>${escape(q.reference || '未提供参考答案；请结合题目要求和判断依据讨论。')}</pre></section></div>
            <section class="scan-discussion-card"><h5>围绕框中的这道题，一起讨论</h5><p>对照你的作答，逐步解释依据；可以随时提问、追问或提交修改后的答案。</p><button type="button" class="primary" data-action="tutor" ${attributes}>进入一对一答疑</button></section>
            <section class="scan-detail-section"><div class="scan-section-line"><h5>判断依据</h5><strong class="scan-score ${q.status}">${q.noScore ? outcome(q) : q.score == null ? '未确认' : `${q.score.toFixed(2)} / ${q.max} 分`}</strong></div><p>${escape(q.evidence)}</p>${q.status === 'pending' ? '<p class="scan-pending-note">本题依据尚不充分，请核对原卷与题目要求；不能把无法判断当成错误。</p>' : ''}${sandbox ? `<p class="scan-note">${sandbox.executed ? `已执行测试：${Number(sandbox.passed_cases || 0)} / ${Number(sandbox.total_cases || 0)} 通过` : escape(sandbox.reason || '未执行代码测试；不能仅凭静态检查证明程序正确。')}</p>` : ''}${dimensions ? `<details class="scan-dimensions"><summary>查看评分维度</summary><ul>${dimensions}</ul></details>` : ''}<button type="button" class="scan-analysis-button" data-action="analysis" ${attributes}>详见解析 <span aria-hidden="true">↗</span></button></section>${annotationEditor(model,draft)}`;
    }
    function workspaceMarkup(model, job, view = {}) {
        if (!model.student) return '<div class="scan-empty">暂未生成学生评分报告，请刷新任务或进入复核查看。</div>';
        const s = model.student;
        return `<section class="scan-results-workspace" aria-label="试卷批改结果工作台"><header class="scan-results-header"><div><span class="scan-eyebrow">批改结果 · ${escape(job.exam?.name || '纸质答卷')}</span><h3>看见作答，找到下一步</h3></div><label class="scan-student-picker">查看学生<select id="scan-result-student">${model.students.map(x => `<option value="${escape(x.studentId)}" ${x.studentId === s.studentId ? 'selected' : ''}>学号 ${escape(x.studentId)}</option>`).join('')}</select></label></header>
            <div class="scan-result-summary">${s.noScore ? `<div><span>检查结果</span><strong>不计分</strong></div>` : `<div><span>已确认得分</span><strong>${s.points.toFixed(2)} <small>/ ${s.maximum}</small></strong></div>`}<div><span>需要巩固</span><strong>${s.needsWork}<small> 题</small></strong></div><div class="${s.pending ? 'scan-summary-pending' : ''}"><span>待教师复核</span><strong>${s.pending}<small> 题</small></strong></div>${s.noScore ? '' : '<button type="button" data-action="resume">复核与薄弱点</button>'}<button type="button" data-action="refresh-job">刷新检查结果</button></div>
            <div class="scan-results-columns"><nav class="scan-question-nav" aria-label="题目与知识点导航"><div class="scan-panel-title"><h4>题目导航</h4><span>${s.questions.length} 题</span></div><label class="sr-only" for="scan-result-filter">筛选题目</label><select id="scan-result-filter"><option value="all" ${model.filter === 'all' ? 'selected' : ''}>全部题目</option><option value="needs-work" ${model.filter === 'needs-work' ? 'selected' : ''}>需要巩固</option><option value="pending" ${model.filter === 'pending' ? 'selected' : ''}>待教师复核</option></select><div class="scan-nav-items">${model.filtered.map(q => `<button type="button" class="scan-question-link ${q.status} ${model.question?.id === q.id ? 'selected' : ''}" data-action="select-question" data-question="${escape(q.id)}" data-student="${escape(s.studentId)}" ${model.question?.id === q.id ? 'aria-current="true"' : ''}><span class="scan-nav-heading"><b>第 ${escape(q.label)} 题</b><span class="scan-status-dot" aria-hidden="true"></span></span><span class="scan-nav-kp">${escape(q.kp)}</span><span class="scan-nav-meta">${outcome(q)}${q.score == null ? '' : ` · ${q.score.toFixed(2)} / ${q.max}`}</span></button>`).join('') || '<p class="scan-empty">没有符合筛选条件的题目。</p>'}</div></nav>
                <section class="scan-paper-panel" aria-label="学生原始答卷"><div class="scan-panel-title"><h4>原始答卷</h4><span id="scan-paper-location" role="status"></span></div><div class="scan-paper-toolbar"><label class="scan-page-picker"><span class="sr-only">原卷页码</span><select id="scan-page-select">${s.pages.map((p,i) => `<option value="${escape(p.id)}" ${p.id === model.pageId ? 'selected' : ''}>第 ${i+1} 页 · ${escape(p.filename || p.id)}</option>`).join('') || '<option value="">没有可关联的原卷页</option>'}</select></label><label class="scan-mark-toggle"><input id="scan-result-marks" type="checkbox" ${view.marks !== false ? 'checked' : ''}>显示原卷批注</label><button type="button" data-action="export-annotated-page">导出本页批注图</button><div class="scan-zoom-controls" aria-label="原卷缩放"><button type="button" data-action="zoom-out" aria-label="缩小原卷">−</button><button type="button" data-action="zoom-reset" aria-label="恢复原卷缩放">${view.zoom || 100}%</button><button type="button" data-action="zoom-in" aria-label="放大原卷">＋</button></div></div><div class="scan-image-wrap scan-result-paper" id="scan-image-wrap"><p class="scan-note">正在读取原图…</p></div><p class="scan-paper-hint" id="scan-result-location-note"></p><div class="scan-paper-legend"><span class="correct">● 正确</span><span class="partial">● 部分正确</span><span class="wrong">● 需要纠正</span><span class="pending">● 暂时无法判断</span></div></section>
                <aside class="scan-question-detail" aria-label="当前题目解析与讲解">${resultDetail(model,job.result.session_id,view.annotationDraft)}</aside></div></section>`;
    }
    if (typeof module === 'object' && module.exports) { module.exports = {resultModel,pageMarks,pageCallouts,resultDetail,workspaceMarkup,validBbox,itemRegions,annotationTarget,annotationEditor,annotationKey,replaceAnnotation,normalizedDrag}; return; }
    const root = document.getElementById('scan-workspace');
    if (!root) return;
    const $ = id => document.getElementById(id);
    const state = {loaded:false, owner:null, exams:[], bank:[], kps:[], students:[], status:{}, job:null, editor:null, timer:null, urls:new Map(), preview:0, epoch:0, jobTicket:0, controllers:new Set(), annotationDrafts:new Map(), drawing:false, workspace:{studentId:null,questionId:null,filter:'all',pageId:null,zoom:100,marks:true}};
    const active = () => !document.hidden && document.getElementById('section-exam-process').classList.contains('active');
    const apiUrl = path => `${typeof API_BASE === 'string' ? API_BASE : ''}/api/scan${path}`;
    async function request(path, options = {}, blob = false) {
        const controller = new AbortController();
        state.controllers.add(controller);
        const timer = setTimeout(() => controller.abort(), 90000);
        try {
            const response = await fetch(apiUrl(path), {...options, signal:controller.signal});
            if (!response.ok) {
                let message = `请求失败（${response.status}）`;
                try { const body = await response.json(); message = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail || body); } catch (_) { /* Keep HTTP status. */ }
                throw new Error(message);
            }
            return blob ? response.blob() : response.json();
        } catch (error) {
            if (error.name === 'AbortError') throw new Error('请求已中断或超时，请重新打开任务查看处理结果。');
            throw error;
        } finally { clearTimeout(timer); state.controllers.delete(controller); }
    }
    const post = (path, value) => request(path, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(value)});
    function error(message) { const box = $('scan-error'); if (box) box.textContent = message || ''; }
    function warnings(items) { return (items || []).length ? `<div class="scan-notice scan-warn">${items.map(x => escape(typeof x === 'string' ? x : JSON.stringify(x))).join('<br>')}</div>` : ''; }
    function stopPolling() { clearTimeout(state.timer); state.timer = null; }
    function releaseImages() { state.preview++; for (const url of state.urls.values()) URL.revokeObjectURL(url); state.urls.clear(); }
    function reset() {
        state.epoch++; stopPolling(); releaseImages();
        for (const controller of state.controllers) controller.abort();
        state.loaded = false; state.owner = null; state.exams = []; state.bank = []; state.kps = []; state.students = []; state.job = null; state.editor = null;
        state.annotationDrafts.clear(); state.drawing = false; state.annotationSaving = false;
        state.workspace = {studentId:null,questionId:null,filter:'all',pageId:null,zoom:100,marks:true};
        root.replaceChildren();
    }
    function layout() {
        root.innerHTML = `<details id="scan-preparation" class="scan-preparation" open><summary><span>准备与上传</span><small>选择试卷 → 上传答卷 → 核对识别</small></summary><div class="card"><h3>① 确认题目要求（无需评分标准）</h3><div id="scan-capability" role="status">正在检查识别能力…</div>
            <div class="scan-row"><label>选择已确认的试卷<select id="scan-exam-select"><option value="">请选择试卷</option></select></label>
            <button data-action="new">新建试卷 / 从题库选题</button><button data-action="copy">查看并复制编辑</button></div>
            <div class="scan-row scan-actions"><label>上传已写完的试卷（图片或 PDF）<input id="scan-exam-files" type="file" multiple accept=".jpg,.jpeg,.png,.webp,.pdf,image/jpeg,image/png,image/webp,application/pdf"></label><button data-action="extract">识别答卷题目并开始纠错</button></div>
            <p class="scan-note">可直接上传已写完的试卷。识别后核对题干要求与作答；不要求评分标准、分值或知识点，参考答案选填。</p>
            <div id="scan-editor"></div></div>
            <div class="card"><h3>② 上传学生纸质答卷</h3><div class="scan-row"><label>学号（可选，仅上传同一学生多页时填写）<input id="scan-student-id" autocomplete="off" placeholder="整班上传留空；识别后逐份确认学号"></label><button data-action="template">下载可打印答题模板 PDF</button></div>
            <label class="scan-actions">拍照图片 / 扫描 PDF，可多选<input id="scan-answer-files" type="file" multiple accept=".jpg,.jpeg,.png,.webp,.pdf,image/jpeg,image/png,image/webp,application/pdf"></label>
            <p id="scan-file-summary" class="scan-note">请拍全纸张四角，保持清晰、平整；同一学生可上传多页。每次最多 20 个文件、共 40 页。</p>
            <div class="scan-row scan-actions"><button class="primary" data-action="upload">上传并识别作答</button><span class="scan-note">识别完成后先确认，再批改。</span></div></div></details>
            <div id="scan-error" class="scan-error" role="alert" aria-live="polite"></div><div id="scan-job" aria-live="polite"></div>
            <details class="card"><summary>最近的扫描任务 · 可继续未完成的确认</summary><div id="scan-history"></div><button data-action="history">刷新任务</button></details>`;
    }
    function renderCapabilities() {
        const s = state.status;
        $('scan-capability').innerHTML = `<div class="scan-notice ${s.vision_available ? '' : 'scan-warn'}">${s.vision_available ? '普通试卷 / 手写作答识别已启用。请核对原图，尤其注意代码中的符号、缩进和换行。' : '普通试卷与手写文字的自动识别尚未配置。管理员配置图像识别服务后可启用；当前可上传原图并手工录入、校正作答。'}<br>${s.omr_available ? '本地定位模板选择题识别可用。' : '本地选择题识别暂不可用。'} ${s.pdf_available ? '支持多页 PDF。' : 'PDF 转图暂不可用，请使用 JPG / PNG 图片。'}${s.reason ? `<br>${escape(s.reason)}` : ''}</div>`;
        const extractionButton = root.querySelector('[data-action="extract"]');
        extractionButton.disabled = !s.vision_available;
        extractionButton.title = s.vision_available ? '' : '需要管理员配置图像识别服务；可先从题库选题或手动建立试卷';
    }
    function renderExams(selected) {
        const select = $('scan-exam-select'); if (!select) return;
        const id = selected || select.value;
        select.innerHTML = '<option value="">请选择试卷</option>' + state.exams.map(e => `<option value="${escape(e.id)}">${escape(e.name)} · ${(e.questions || []).length} 题</option>`).join('');
        select.value = id;
    }
    async function refreshHistory() {
        const data = await request('/jobs');
        $('scan-history').innerHTML = (data.jobs || []).map(job => `<div class="scan-history"><span>${escape(job.exam_name || job.name || job.id)}<br><small>${escape(statuses[job.status] || job.status)} · ${escape(job.created_at || '')}</small></span><button data-action="open-job" data-id="${escape(job.id)}">查看 / 继续</button></div>`).join('') || '<p class="scan-note">尚无扫描任务。上传后，处理进度和确认草稿会保存在这里。</p>';
    }
    async function load() {
        const owner = localStorage.getItem('c_edu_token') || '';
        if (state.owner !== owner) reset();
        state.owner = owner;
        if (state.loaded) { if (state.job && ['queued','recognizing','grading'].includes(state.job.status)) poll(state.job.id); return; }
        const epoch = state.epoch;
        layout();
        try {
            const result = await Promise.all([request('/status'),request('/bank'),request('/exams')]);
            if (epoch !== state.epoch) return;
            [state.status] = result; state.bank = result[1].questions || []; state.kps = result[1].knowledge_points || [];
            state.students = result[1].student_ids || []; state.exams = result[2].exams || [];
            state.loaded = true; renderCapabilities(); renderExams();
            await refreshHistory();
        } catch (e) { if (epoch === state.epoch) { $('scan-capability').innerHTML = '<div class="scan-notice scan-warn">扫描服务加载失败。请确认已登录教师账号，或稍后重试。 <button data-action="reload">重新加载</button></div>'; error(e.message); } }
    }
    function newQuestion(index) { return {id:`Q${String(index + 1).padStart(3,'0')}`,label:String(index + 1),type:'single_choice',stem:'',options:{A:'',B:'',C:'',D:''},answer:'',reference_answer:'',kp_id:'',score:5,equivalents:[],key_points:[],test_cases:[]}; }
    function normalizeQuestion(q, index) {
        const copy = {...newQuestion(index),...clone(q)};
        if (copy.type === 'choice') copy.type = 'single_choice';
        if (!types[copy.type]) copy.type = 'short_answer';
        copy.stem = copy.stem || copy.content || copy.question || '';
        copy.kp_id = q.kp_id ?? (q.kp_ids || [])[0] ?? '';
        copy.reference_answer = copy.reference_answer || copy.ref || '';
        if (Array.isArray(copy.options)) copy.options = Object.fromEntries(copy.options.map((v,i) => [String.fromCharCode(65+i),v]));
        if (!copy.options || typeof copy.options !== 'object') copy.options = {};
        if (Array.isArray(copy.answer)) copy.answer = copy.answer.join(',');
        copy.test_cases = Array.isArray(copy.test_cases) ? copy.test_cases : [];
        return copy;
    }
    function kpOptions(value) { return '<option value="">选择知识点</option>' + state.kps.map(k => `<option value="${escape(k.id)}" ${String(k.id) === String(value) ? 'selected' : ''}>${escape(k.name)} (${escape(k.id)})</option>`).join(''); }
    function field(i, key, label, value, multiline = false, extra = '') {
        const name = `scan-q-${i}-${key}`;
        return `<label for="${escape(name)}">${label}${multiline ? `<textarea id="${escape(name)}" data-q="${i}" data-field="${escape(key)}" rows="${key === 'reference_answer' ? 5 : 3}" ${extra}>${escape(value)}</textarea>` : `<input id="${escape(name)}" data-q="${i}" data-field="${escape(key)}" value="${escape(value)}" ${extra}>`}</label>`;
    }
    function renderEditor() {
        const editor = state.editor;
        if (!editor) { $('scan-editor').innerHTML = ''; return; }
        $('scan-editor').innerHTML = `<div class="scan-notice">请确认原卷题干和任务要求。此流程只检查对错，不要求分值；参考答案与知识点选填。没有参考答案时，由独立批改模型依据题目要求检查，不能可靠判断时保留为无法判断。</div>${warnings(editor.warnings)}
            <label>试卷名称<input id="scan-edit-name" value="${escape(editor.name)}" maxlength="120"></label>
            <details class="scan-question"><summary>从现有题库选题（${state.bank.length} 题）</summary><div class="scan-bank-list">${state.bank.map((q,i) => `<label class="scan-check"><input type="checkbox" data-bank="${i}"><span>${escape(q.id)} · ${escape(types[q.type] || q.type)} · ${escape((q.stem || q.content || '').slice(0,110))}</span></label>`).join('') || '暂无题库题目，可手动添加。'}</div><button class="scan-actions" data-action="add-bank">加入勾选题目</button></details>
            ${editor.questions.map((q,i) => `<details open class="scan-question"><summary>第 ${i+1} 题 · ${escape(q.id)} · ${escape(types[q.type])}</summary><div class="scan-grid">
                ${field(i,'id','题目编号',q.id)}${field(i,'label','纸面题号',q.label)}
                <label>题型<select data-q="${i}" data-field="type">${Object.entries(types).map(([v,t]) => `<option value="${v}" ${q.type === v ? 'selected' : ''}>${t}</option>`).join('')}</select></label>

                <div class="scan-wide">${field(i,'stem','题干',q.stem,true)}</div>
                <label class="scan-wide">对应知识点<select data-q="${i}" data-field="kp_id">${kpOptions(q.kp_id)}</select></label>
                ${['single_choice','multi_choice'].includes(q.type) ? Object.keys(q.options).concat(['A','B','C','D']).filter((v,j,a) => a.indexOf(v) === j).sort().map(k => field(i,`option:${k}`,`选项 ${escape(k)}`,q.options[k] || '')).join('') : ''}
                <div class="scan-wide">${field(i,['programming','short_answer'].includes(q.type) ? 'reference_answer' : 'answer',q.type === 'judge' ? '参考答案（选填：true / false）' : q.type === 'multi_choice' ? '参考答案（选填，如 A,C）' : '参考答案（选填）',['programming','short_answer'].includes(q.type) ? q.reference_answer || q.answer : q.answer,['programming','short_answer'].includes(q.type),q.type === 'programming' ? 'class="scan-code" spellcheck="false"' : '')}</div>
                ${q.type === 'fill' ? `<div class="scan-wide">${field(i,'equivalents','可接受的等价答案（每行一个）',(q.equivalents || []).join('\n'),true)}</div>` : ''}
                ${q.type === 'short_answer' ? `<div class="scan-wide">${field(i,'key_points','评分要点（每行一个）',(q.key_points || []).map(x => typeof x === 'object' ? x.text || x.point || '' : x).join('\n'),true)}</div>` : ''}
                ${q.type === 'programming' ? `<div class="scan-wide"><p class="scan-note">测试用例（标准输入与期望输出）；代码执行能力由服务器沙箱决定。</p>${q.test_cases.map((t,j) => `<div class="scan-grid"><label>输入 ${j+1}<textarea data-q="${i}" data-test="${j}" data-field="input" class="scan-code">${escape(t.input || t.stdin || '')}</textarea></label><label>期望输出 ${j+1}<textarea data-q="${i}" data-test="${j}" data-field="expected_output" class="scan-code">${escape(t.expected_output || t.output || t.stdout || '')}</textarea></label></div>`).join('')}<button data-action="add-test" data-q="${i}">添加测试用例</button></div>` : ''}
                </div><button class="scan-actions" data-action="remove-question" data-q="${i}">移除此题</button></details>`).join('') || '<div class="scan-empty">从题库勾选题目，或点击下方手动添加。</div>'}
            <div class="scan-row"><button data-action="add-question">手动添加一道题</button></div>
            <label class="scan-check"><input id="scan-exam-confirm" type="checkbox"><span>我已核对题干和题目要求；选填的参考答案来自可靠材料，不将学生作答当作标准答案。</span></label>
            <div class="scan-row"><button class="primary" data-action="save-exam">确认题目并继续</button><button data-action="close-editor">收起编辑器</button></div>`;
    }
    function captureEditor() {
        if (!state.editor) return;
        state.editor.name = $('scan-edit-name').value;
        root.querySelectorAll('[data-q][data-field]').forEach(input => {
            const q = state.editor.questions[Number(input.dataset.q)]; if (!q) return;
            const key = input.dataset.field;
            if (input.dataset.test !== undefined) q.test_cases[Number(input.dataset.test)][key] = input.value;
            else if (key.startsWith('option:')) q.options[key.slice(7)] = input.value;
            else if (['equivalents','key_points'].includes(key)) q[key] = input.value.split('\n').map(s => s.trim()).filter(Boolean);
            else q[key] = input.value;
        });
    }
    function validateQuestions() {
        const editor = state.editor;
        if (!editor.name.trim()) throw new Error('请填写试卷名称。');
        if (!editor.questions.length) throw new Error('请至少添加一道题。');
        const ids = new Set();
        return editor.questions.map((q,i) => {
            const value = clone(q); value.id = value.id.trim(); value.stem = value.stem.trim(); value.score = 1; value.kp_id = String(q.kp_id ?? '').trim() === '' ? null : Number(q.kp_id);
            if (!value.id || ids.has(value.id)) throw new Error(`第 ${i+1} 题的编号为空或重复。`); ids.add(value.id);
            if (!value.stem) throw new Error(`请补全第 ${i+1} 题的题干。`);
            if (!Number.isFinite(value.score) || value.score <= 0) throw new Error(`请填写第 ${i+1} 题的有效分值。`);
            if (value.kp_id != null && !state.kps.some(k => Number(k.id) === value.kp_id)) throw new Error(`请为第 ${i+1} 题选择知识点。`);
            return value;
        });
    }
    function selectedExam() {
        const exam = state.exams.find(e => e.id === $('scan-exam-select').value);
        if (!exam) throw new Error('请先确认题目要求，或上传整张已写完的试卷识别题目。');
        return exam;
    }
    function fileForm(inputId) {
        const files = Array.from($(inputId).files || []);
        if (!files.length) throw new Error('请先选择拍照图片或扫描 PDF。');
        if (files.length > 20) throw new Error('每次最多上传 20 个文件，请分批处理。');
        const form = new FormData(); let total = 0;
        for (const file of files) {
            if (!/\.(jpe?g|png|webp|pdf)$/i.test(file.name)) throw new Error(`不支持 ${file.name}，请选择 JPG、PNG、WEBP 或 PDF。`);
            if (!state.status.pdf_available && /\.pdf$/i.test(file.name)) throw new Error('当前 PDF 转图不可用，请先转换为图片上传。');
            if (file.size > 20 * 1024 * 1024) throw new Error(`${file.name} 超过 20 MB，请压缩或拆分后上传。`);
            total += file.size; form.append('files',file);
        }
        if (total > 80 * 1024 * 1024) throw new Error('本次文件总量超过 80 MB，请分批上传。');
        return form;
    }
    async function openJob(id) {
        stopPolling(); releaseImages(); error('');
        const epoch = state.epoch, ticket = ++state.jobTicket;
        if (state.job?.id !== id) { state.annotationDrafts.clear(); state.drawing = false; state.workspace = {studentId:null,questionId:null,filter:'all',pageId:null,zoom:100,marks:true}; }
        const job = await request(`/jobs/${encodeURIComponent(id)}`);
        if (epoch !== state.epoch || ticket !== state.jobTicket) return;
        state.job = job;
        renderJob();
        if (state.job.status === 'done' && active()) root.querySelector('.scan-results-workspace')?.scrollIntoView({behavior:'smooth',block:'start'});
        if (['queued','recognizing','grading'].includes(state.job.status)) poll(id);
    }
    function poll(id) {
        stopPolling(); if (!active()) return;
        const epoch = state.epoch;
        state.timer = setTimeout(async () => {
            try {
                const job = await request(`/jobs/${encodeURIComponent(id)}`);
                if (epoch !== state.epoch || !state.job || state.job.id !== id) return;
                state.job = job; renderJob();
                if (['queued','recognizing','grading'].includes(job.status)) poll(id);
                else { await refreshHistory(); if (job.status === 'done' && job.result?.session_id && typeof flowSetStep === 'function') flowSetStep(3); }
            } catch (e) { if (epoch === state.epoch) error(`进度更新中断：${e.message} 请在最近任务中重新打开；后台处理不会因此取消。`); }
        }, 1500);
    }
    async function resumeResult(sessionId) {
        if (typeof flowLoadSessions === 'function') { flowSessionsLoaded = false; await flowLoadSessions(); }
        if (typeof flowResumeSession === 'function') await flowResumeSession(sessionId);
        if (typeof flowSetStep === 'function') flowSetStep(3);
    }
    function renderResults(job) {
        return resultModel(job,state.kps).students.map(s => `<details class="scan-question"><summary>学号 ${escape(s.studentId)} · ${s.noScore ? '不计分纠错' : `已确认 ${s.points.toFixed(2)} / ${s.maximum} 分`} · 待复核 ${s.pending} 题</summary><div class="scan-score-table-wrap"><table class="scan-score-table"><thead><tr><th scope="col">题目</th><th scope="col">知识点</th><th scope="col">评分状态</th><th scope="col">${s.noScore ? '判断' : '得分'}</th><th scope="col">操作</th></tr></thead><tbody>${s.questions.map(q => `<tr><td>第 ${escape(q.label)} 题</td><td>${escape(q.kp)}</td><td><span class="scan-result-tag ${q.status}">${outcome(q)}</span></td><td>${q.noScore ? outcome(q) : q.score == null ? '待复核' : `${q.score.toFixed(2)} / ${q.max}`}</td><td><button type="button" data-action="select-question" data-question="${escape(q.id)}" data-student="${escape(s.studentId)}">查看作答</button></td></tr>`).join('')}</tbody></table></div></details>`).join('');
    }
    function workspaceModel() { return resultModel(state.job || {},state.kps,state.workspace); }
    function currentDraft(model = workspaceModel()) {
        const target = annotationTarget(model);
        if (!target) return null;
        const key = `${state.job.id}/${annotationKey(target)}`;
        return state.annotationDrafts.get(key) || {...target};
    }
    function updateAnnotationDraft(patch) {
        const draft = currentDraft(); if (!draft) throw new Error('请先选择与本题关联的原卷页。');
        const next = {...draft,...patch,dirty:true};
        state.annotationDrafts.set(`${state.job.id}/${annotationKey(next)}`,next);
        if ($('scan-annotation-state')) $('scan-annotation-state').textContent = '有未保存的批注。';
        return next;
    }
    function refreshAnnotationEditor() {
        const panel = root.querySelector('.scan-question-detail');
        if (panel) panel.innerHTML = resultDetail(workspaceModel(),state.job.result.session_id,currentDraft());
    }
    function renderWorkspace(job) {
        const model = workspaceModel();
        state.workspace.studentId = model.student?.studentId || null;
        state.workspace.questionId = model.question?.id || null;
        state.workspace.pageId = model.pageId;
        state.workspace.filter = model.filter;
        return workspaceMarkup(model,job,{...state.workspace,annotationDraft:currentDraft(model)});
    }
    function selectResultQuestion(questionId,studentId,pageId) {
        if (!state.job?.result) return;
        const before = workspaceModel();
        const student = before.students.find(x => x.studentId === String(studentId)) || before.student;
        const question = student?.questions.find(x => x.id === String(questionId));
        if (!question) return;
        state.drawing = false;
        state.workspace.studentId = student.studentId; state.workspace.questionId = question.id;
        state.workspace.pageId = student.pages.find(page => String(page.id) === String(pageId))?.id || student.pages.find(page => String(page.id) === String(question.source?.page_id))?.id || student.pages[0]?.id || null;
        const matches = state.workspace.filter === 'all' || (state.workspace.filter === 'pending' ? question.status === 'pending' : ['wrong','partial'].includes(question.status));
        if (!matches) state.workspace.filter = 'all';
        renderJob();
        root.querySelector('.scan-question-link.selected')?.focus({preventScroll:true});
    }
    function renderJob() {
        const job = state.job; const box = $('scan-job'); if (!job || !box) return;
        if (job.extracted_exam && !state.editor && ['review','done'].includes(job.status)) {
            state.editor = {...job.extracted_exam,questions:(job.extracted_exam.questions || []).map(normalizeQuestion)};
            renderEditor();
        }
        const header = `<h3>③ ${escape(statuses[job.status] || job.status)}</h3>${warnings(job.warnings)}`;
        if (['queued','recognizing','grading'].includes(job.status)) {
            const value = Number(job.progress); const progress = Number.isFinite(value) ? Math.max(0,Math.min(100,value <= 1 ? value*100 : value)) : 0;
            box.innerHTML = `<div class="card">${header}<progress class="scan-progress" max="100" value="${progress}"></progress><p class="scan-note">可以离开页面；下次从最近扫描任务继续。${job.status === 'grading' ? '正在生成逐题评分与复核任务。' : '识别出的答案会先进入确认页面。'}</p></div>`; return;
        }
        if (job.status === 'failed') { box.innerHTML = `<div class="card">${header}<div class="scan-error">${escape(job.error || '处理失败，请检查图片后重新上传。')}</div><button data-action="refresh-job">重新读取任务</button></div>`; return; }
        if (job.status === 'done' && job.result?.session_id) {
            if ($('scan-preparation')) $('scan-preparation').open = false;
            box.innerHTML = `${warnings(job.warnings)}${renderWorkspace(job)}<details class="card scan-result-secondary"><summary>全部学生逐题汇总 · ${job.result.reports?.length || 0} 份答卷</summary>${renderResults(job)}</details>`; setupPreview(); return;
        }
        if (job.extracted_exam) { box.innerHTML = `<div class="card">${header}<p>试卷识别已完成。请在上方编辑器补全并确认评分标准，再上传学生答卷。</p><button data-action="restore-exam">将识别结果载入编辑器</button>${previewMarkup(job)}</div>`; setupPreview(); return; }
        const sheets = job.sheets || [];
        box.innerHTML = `<div class="card">${header}<p class="scan-note">点击“查看原图”定位该题；更正学号和作答后逐题确认。空白答案也需要确认，避免漏页被误判为未作答。</p>
            <div class="scan-review-grid"><div>${sheets.map((sheet,si) => `<div class="scan-question"><label>第 ${si+1} 份答卷 · 学号<input data-sheet="${si}" data-student value="${escape(sheet.student_id)}" autocomplete="off" placeholder="请填写准确学号"></label><p class="scan-note" id="scan-sid-warning-${si}"></p>
                ${(sheet.items || []).map((item,ii) => reviewItem(item,si,ii,job.exam)).join('')}</div>`).join('') || '<div class="scan-empty">没有识别出可确认的题目，请检查试卷设置或重新上传清晰图片。</div>'}</div><div class="scan-preview">${previewMarkup(job)}</div></div>
            <div class="scan-footer"><p id="scan-confirm-count" role="status"></p><div class="scan-row"><button data-action="save-draft">保存核对草稿</button><button data-action="confirm-all">已逐题核对，确认全部作答</button><button class="primary" data-action="grade" id="scan-grade-button">确认后检查对错</button></div><p class="scan-note">暂时离开前请保存草稿。修改已确认答案会取消该题确认。相同学号的多页答卷会合并；重复题目的冲突须先处理。</p></div></div>`;
        updateReviewState(); setupPreview();
    }
    function reviewItem(item,si,ii,exam) {
        const q = (exam?.questions || []).find(x => x.id === item.question_id) || {};
        const confidence = Number(item.confidence); const known = item.confidence !== null && item.confidence !== undefined && Number.isFinite(confidence);
        const low = !known || confidence < .85 || (item.warnings || []).length > 0;
        return `<article class="scan-review-item ${low ? 'low' : ''} ${item.confirmed ? 'confirmed' : ''}" id="scan-review-${si}-${ii}"><div class="scan-row"><strong>${escape(q.label || item.question_id)} · ${escape(types[q.type] || '作答')}</strong><span class="scan-badge">${known ? `识别置信度 ${Math.round(confidence*100)}%` : '待人工录入'}</span><button data-action="locate" data-sheet="${si}" data-item="${ii}">查看原图</button></div><p>${escape(q.stem || '')}</p>
            <details><summary>题目参考依据</summary><p class="scan-note">${escape(state.kps.find(k => Number(k.id) === Number(q.kp_id))?.name || `知识点 ${q.kp_id ?? '?'}`)}</p><pre style="white-space:pre-wrap">${escape(q.reference_answer || q.answer || '未设置')}</pre></details>${warnings(item.warnings)}
            <label>识别作答（可修正）<textarea data-sheet="${si}" data-item="${ii}" data-answer rows="${q.type === 'programming' ? 9 : 3}" ${q.type === 'programming' ? 'class="scan-code" spellcheck="false"' : ''}>${escape(item.answer)}</textarea></label>
            <label class="scan-check"><input type="checkbox" data-sheet="${si}" data-item="${ii}" data-confirm ${item.confirmed ? 'checked' : ''}><span>已核对原图，确认此题作答${!item.answer ? '（当前为空白）' : ''}</span></label></article>`;
    }
    function previewMarkup(job) {
        return `<label>试卷原图<select id="scan-page-select">${(job.pages || []).map(p => `<option value="${escape(p.id)}">${escape(p.filename || p.id)}</option>`).join('')}</select></label><div class="scan-image-wrap" id="scan-image-wrap"><p class="scan-note" style="padding:20px;line-height:1.6">正在读取原图…</p></div><p class="scan-note">红框为识别出的题目区域。未定位的题目请对照整页查看。</p>`;
    }
    async function showPage(pageId, bbox) {
        const job = state.job; if (!job || !pageId) return;
        if (job.status === 'done' && job.result && !workspaceModel().student?.pages.some(page => String(page.id) === String(pageId))) throw new Error('当前学生没有关联此页原卷。');
        const ticket = ++state.preview;
        try {
            const key = `${job.id}/${pageId}`;
            let url = state.urls.get(key);
            if (!url) {
                const blob = await request(`/jobs/${encodeURIComponent(job.id)}/pages/${encodeURIComponent(pageId)}`,{},true);
                if (ticket !== state.preview) return;
                url = URL.createObjectURL(blob); state.urls.set(key,url);
            }
            if (ticket !== state.preview || !$('scan-image-wrap')) return;
            const wrap = $('scan-image-wrap'); wrap.replaceChildren();
            const result = job.status === 'done' && !!job.result;
            const canvas = document.createElement('div'); canvas.style.position = 'relative';
            if (result) { canvas.className = 'scan-paper-canvas'; canvas.style.width = `${state.workspace.zoom}%`; }
            wrap.append(canvas);
            const sheet = result ? document.createElement('div') : canvas;
            if (result) { sheet.className = 'scan-paper-sheet'; canvas.append(sheet); }
            const image = document.createElement('img'); image.src = url; image.alt = '学生答卷原始扫描图'; sheet.append(image);
            image.onload = () => {
                if (ticket !== state.preview || !result) return;
                layoutPaperMargin(canvas,image);
                const question = workspaceModel().question;
                const source = question?.sources.find(item => item.page_id === pageId && validBbox(item.bbox));
                if (!source) return;
                const [x0,y0,x1,y1] = source.bbox;
                wrap.scrollTop = Math.max(0,canvas.offsetTop + sheet.offsetTop + (y0+y1)/2 * image.clientHeight - wrap.clientHeight/2);
                wrap.scrollLeft = Math.max(0,canvas.offsetLeft + sheet.offsetLeft + (x0+x1)/2 * image.clientWidth - wrap.clientWidth/2);
            };
            image.onerror = () => { if (ticket === state.preview) { wrap.textContent = '原图无法显示，请刷新任务后重试；不会用其他学生的答卷代替。'; } };
            if (result) {
                state.workspace.pageId = pageId;
                const model = workspaceModel();
                const marks = pageMarks(model,pageId);
                const margin = document.createElement('div'); margin.className = 'scan-paper-margin'; margin.setAttribute('aria-label','本页题目批注'); canvas.append(margin);
                if (state.workspace.marks) for (const item of marks) {
                    const [x0,y0,x1,y1] = item.bbox;
                    const mark = document.createElement('button'); mark.type = 'button';
                    mark.className = `scan-paper-mark ${item.status} ${item.selected ? 'selected' : ''}`;
                    mark.dataset.action = 'select-question'; mark.dataset.question = item.questionId; mark.dataset.student = item.studentId; mark.dataset.page = pageId;
                    mark.setAttribute('aria-label',`第 ${item.label} 题，${resultLabels[item.status]}，${item.text}，查看此题`);
                    Object.assign(mark.style,{left:`${x0*100}%`,top:`${y0*100}%`,width:`${(x1-x0)*100}%`,height:`${(y1-y0)*100}%`});
                    const badge = document.createElement('span'); badge.textContent = `第 ${item.label} 题 · ${item.text}`; mark.append(badge); sheet.append(mark);
                }
                if (state.workspace.marks) for (const item of pageCallouts(model,pageId)) {
                    const callout = document.createElement('button'); callout.type = 'button';
                    callout.className = `scan-paper-callout ${item.status} ${item.selected ? 'selected' : ''}`;
                    callout.dataset.action = 'select-question'; callout.dataset.question = item.questionId; callout.dataset.student = item.studentId; callout.dataset.page = pageId;
                    callout.style.top = `${item.top*100}%`;
                    callout.dataset.anchor = item.bbox[1];
                    const title = document.createElement('strong'); title.textContent = `第 ${item.label} 题 · ${item.text}`;
                    const kp = document.createElement('span'); kp.textContent = item.kp;
                    const evidence = document.createElement('span'); evidence.textContent = item.evidence;
                    callout.append(title,kp,evidence);
                    if (item.note) { const note = document.createElement('span'); note.className = 'scan-paper-teacher-note'; note.textContent = `教师：${item.note}`; callout.append(note); }
                    margin.append(callout);
                }
                if (!state.workspace.marks || !marks.length) { const note = document.createElement('p'); note.textContent = state.workspace.marks ? '本页暂无可靠题目定位。' : '原卷批注已隐藏。'; margin.append(note); }
                const unlocated = model.student.questions.filter(q => !q.sources.some(source => String(source.page_id) === String(pageId) && validBbox(source.bbox)) && q.annotations.some(entry => String(entry.page_id) === String(pageId) && entry.note));
                if (state.workspace.marks && unlocated.length) {
                    const list = document.createElement('div'); list.className = 'scan-unlocated-notes';
                    for (const q of unlocated) { const note = document.createElement('button'); note.type = 'button'; note.dataset.action = 'select-question'; note.dataset.question = q.id; note.dataset.student = model.student.studentId; note.dataset.page = pageId; note.textContent = `第 ${q.label} 题（未定位）· ${q.annotations.filter(entry => String(entry.page_id) === String(pageId)).map(entry => entry.note).filter(Boolean).join('；')}`; list.append(note); }
                    wrap.append(list);
                }
                setupLocationDrawing(sheet,image,ticket);
                refreshAnnotationEditor();
                const pageIndex = model.student?.pages.findIndex(p => p.id === pageId) ?? -1;
                if ($('scan-paper-location')) $('scan-paper-location').textContent = `第 ${pageIndex+1} 页${marks.length ? ` · ${marks.length} 处题目定位` : ''}`;
                if ($('scan-result-location-note')) $('scan-result-location-note').textContent = !model.question?.source || !validBbox(model.question.source.bbox)
                    ? '当前题目没有可靠定位，可使用右侧框选或键盘输入补全位置。'
                    : marks.some(x => x.selected) ? '原卷旁显示得分、知识点和评分依据；点击题框或批注可查看本题，并基于这张原卷讲解。'
                    : '当前题目位于另一原卷页；点击左侧题目可返回对应页面。';
            } else if (validBbox(bbox)) {
                const [x0,y0,x1,y1] = bbox;
                const mark = document.createElement('div'); mark.className = 'scan-bbox'; Object.assign(mark.style,{left:`${x0*100}%`,top:`${y0*100}%`,width:`${(x1-x0)*100}%`,height:`${(y1-y0)*100}%`}); canvas.append(mark);
            }
            if ($('scan-page-select')) $('scan-page-select').value = pageId;
        } catch (e) { if (ticket === state.preview) { const wrap = $('scan-image-wrap'); if (wrap) wrap.textContent = `原图加载失败：${e.message}`; } }
    }
    function layoutPaperMargin(canvas,image) {
        const margin = canvas.querySelector?.('.scan-paper-margin'); if (!margin) return;
        let bottom = 0;
        for (const callout of margin.querySelectorAll('.scan-paper-callout')) {
            const top = Math.max(Number(callout.dataset.anchor)*image.clientHeight,bottom);
            callout.style.top = `${top}px`; bottom = top+callout.offsetHeight+10;
        }
        margin.style.minHeight = `${Math.max(image.clientHeight,bottom)}px`;
    }
    function setupLocationDrawing(sheet,image,ticket) {
        if (!sheet.addEventListener) return;
        let start = null, ghost = null;
        const clear = () => { ghost?.remove(); ghost = null; start = null; };
        sheet.addEventListener('pointerdown',event => {
            if (!state.drawing || ticket !== state.preview || event.button !== 0) return;
            event.preventDefault(); start = {x:event.clientX,y:event.clientY};
            sheet.setPointerCapture?.(event.pointerId);
            ghost = document.createElement('div'); ghost.className = 'scan-draft-bbox'; sheet.append(ghost);
        });
        sheet.addEventListener('pointermove',event => {
            if (!start || !ghost) return;
            const box = normalizedDrag(start,{x:event.clientX,y:event.clientY},image.getBoundingClientRect());
            if (box) Object.assign(ghost.style,{left:`${box[0]*100}%`,top:`${box[1]*100}%`,width:`${(box[2]-box[0])*100}%`,height:`${(box[3]-box[1])*100}%`});
        });
        sheet.addEventListener('pointerup',event => {
            if (!start) return;
            const box = normalizedDrag(start,{x:event.clientX,y:event.clientY},image.getBoundingClientRect());
            clear();
            if (!box) { if ($('scan-annotation-state')) $('scan-annotation-state').textContent = '区域太小，请重新框选。'; return; }
            state.drawing = false; sheet.classList.remove('drawing');
            updateAnnotationDraft({bbox:box}); refreshAnnotationEditor();
            const preview = document.createElement('div'); preview.className = 'scan-draft-bbox'; Object.assign(preview.style,{left:`${box[0]*100}%`,top:`${box[1]*100}%`,width:`${(box[2]-box[0])*100}%`,height:`${(box[3]-box[1])*100}%`}); sheet.append(preview);
        });
        sheet.addEventListener('pointercancel',clear);
        sheet.addEventListener('keydown',event => { if (event.key === 'Escape') { clear(); state.drawing = false; sheet.classList.remove('drawing'); } });
    }
    function setupPreview() { const page = $('scan-page-select'); if (page?.value) showPage(page.value); else if ($('scan-image-wrap')) { $('scan-image-wrap').textContent = state.job?.result ? '没有可与当前学生关联的原卷页。评分记录仍可查看，请教师核对原始扫描任务。' : '暂无原图。'; if ($('scan-result-location-note')) $('scan-result-location-note').textContent = '不会自动展示其他学生的原卷。'; } }
    function zoomPaper(delta, reset = false) {
        state.workspace.zoom = reset ? 100 : Math.max(75,Math.min(200,state.workspace.zoom + delta));
        const canvas = root.querySelector('.scan-paper-canvas'); if (canvas) canvas.style.width = `${state.workspace.zoom}%`;
        const image = root.querySelector('.scan-paper-sheet img'); if (canvas && image) layoutPaperMargin(canvas,image);
        const button = root.querySelector('[data-action="zoom-reset"]'); if (button) button.textContent = `${state.workspace.zoom}%`;
    }
    function draftCoordinates() {
        const values = [0,1,2,3].map(index => $(`scan-annotation-coord-${index}`)?.value ?? '');
        if (values.every(value => String(value).trim() === '')) return null;
        const box = values.map(value => String(value).trim() === '' ? NaN : Number(value)/100);
        if (!validBbox(box)) throw new Error('请填写 0–100 的完整位置，左边小于右边、上边小于下边；或清除手动定位。');
        return box;
    }
    async function saveAnnotation() {
        if (state.annotationSaving) throw new Error('批注正在保存，请稍候。');
        const draft = currentDraft(); if (!draft) throw new Error('当前题目尚未关联本页原卷。');
        const entry = {...draft,note:$('scan-annotation-note')?.value || '',bbox:draftCoordinates()};
        const jobId = state.job.id, epoch = state.epoch, ticket = state.jobTicket;
        const key = `${jobId}/${annotationKey(entry)}`;
        const pendingDraft = {...entry,dirty:true};
        state.annotationDrafts.set(key,pendingDraft);
        state.annotationSaving = true;
        try {
            await request(`/jobs/${encodeURIComponent(jobId)}/annotations`,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({annotations:replaceAnnotation(state.job.annotations,entry)})});
            if (epoch !== state.epoch || ticket !== state.jobTicket || state.job?.id !== jobId) return;
            const refreshed = await request(`/jobs/${encodeURIComponent(jobId)}`);
            if (epoch !== state.epoch || ticket !== state.jobTicket || state.job?.id !== jobId) return;
            if (state.annotationDrafts.get(key) === pendingDraft) state.annotationDrafts.delete(key);
            state.job = refreshed; state.drawing = false; renderJob();
            if ($('scan-annotation-state') && !currentDraft()?.dirty && annotationKey(currentDraft() || {}) === annotationKey(entry)) $('scan-annotation-state').textContent = '批注与定位已保存，重新打开任务后仍可查看。';
        } finally { if (epoch === state.epoch) state.annotationSaving = false; }
    }
    async function exportAnnotatedPage() {
        const model = workspaceModel(), pageId = model.pageId, jobId = state.job?.id, epoch = state.epoch;
        if (currentDraft()?.dirty) throw new Error('请先保存当前批注与定位，再导出批注图。');
        const image = root.querySelector('.scan-paper-sheet img');
        if (!image?.complete || !image.naturalWidth) throw new Error('原图尚未加载，请稍后导出。');
        const width = image.naturalWidth, height = image.naturalHeight;
        const scale = Math.max(1,width/1100), margin = Math.round(350*scale), padding = Math.round(20*scale), line = Math.round(22*scale);
        const marks = pageMarks(model,pageId);
        const entries = pageCallouts(model,pageId);
        const located = new Set(entries.map(entry => entry.questionId));
        for (const q of model.student.questions) if (!located.has(q.id) && q.annotations.some(entry => String(entry.page_id) === String(pageId) && entry.note)) entries.push({questionId:q.id,label:q.label,status:q.status,text:q.noScore ? outcome(q) : q.score == null ? '待复核' : `${q.score.toFixed(2)} / ${q.max}`,kp:q.kp,evidence:q.evidence,note:q.annotations.filter(entry => String(entry.page_id) === String(pageId)).map(entry => entry.note).filter(Boolean).join('；')});
        const output = document.createElement('canvas');
        const ctx = output.getContext('2d'); if (!ctx) throw new Error('浏览器不支持批注图导出。');
        const wrapLines = text => {
            const lines = []; let current = '';
            for (const char of String(text || '')) {
                if (char === '\n' || (current && ctx.measureText(current+char).width > margin-2*padding)) { lines.push(current); current = char === '\n' ? '' : char; }
                else current += char;
            }
            if (current) lines.push(current); return lines;
        };
        ctx.font = `${Math.round(15*scale)}px sans-serif`;
        const cards = entries.map(entry => ({...entry,lines:[`第 ${entry.label} 题 · ${entry.text}`,entry.kp,entry.evidence,...(entry.note ? [`教师：${entry.note}`] : []),...(entry.status === 'pending' ? ['判断依据不足，请核对原卷。'] : []),...(!entry.bbox ? ['本题尚未定位，请对照整页查看。'] : [])].flatMap(wrapLines)}));
        output.width = width+margin; output.height = Math.max(height,cards.reduce((sum,entry) => sum+entry.lines.length*line+2*padding,2*padding));
        ctx.fillStyle = '#ffffff'; ctx.fillRect(0,0,output.width,output.height); ctx.drawImage(image,0,0,width,height);
        ctx.fillStyle = '#f2f5fa'; ctx.fillRect(width,0,margin,output.height);
        ctx.font = `${Math.round(15*scale)}px sans-serif`; ctx.textBaseline = 'top'; ctx.lineWidth = 3*scale;
        const colors = {correct:'#27825c',partial:'#977022',wrong:'#ba5261',pending:'#8b6a26'};
        for (const mark of marks) { const [x0,y0,x1,y1] = mark.bbox; ctx.strokeStyle = colors[mark.status]; ctx.setLineDash(mark.status === 'pending' ? [9*scale,5*scale] : []); ctx.strokeRect(x0*width,y0*height,(x1-x0)*width,(y1-y0)*height); }
        ctx.setLineDash([]); let y = padding;
        for (const card of cards) {
            ctx.fillStyle = colors[card.status];
            if (card.bbox) { ctx.strokeStyle = colors[card.status]; ctx.beginPath(); ctx.moveTo(card.bbox[2]*width,(card.bbox[1]+card.bbox[3])/2*height); ctx.lineTo(width+padding/2,y+line/2); ctx.stroke(); }
            for (let index=0;index<card.lines.length;index++) { ctx.fillStyle = index ? '#334155' : colors[card.status]; ctx.fillText(card.lines[index],width+padding,y); y+=line; }
            y+=2*padding;
        }
        const blob = await new Promise(resolve => output.toBlob(resolve,'image/png'));
        if (!blob) throw new Error('批注图导出失败，请稍后重试。');
        if (state.job?.id !== jobId || state.epoch !== epoch) return;
        const url = URL.createObjectURL(blob), anchor = document.createElement('a'); anchor.href = url; anchor.download = `${jobId}-${model.student.studentId}-${pageId}-批注.png`.replace(/[<>:"/\\|?*]/g,'_'); anchor.click(); setTimeout(() => URL.revokeObjectURL(url),1000);
    }
    function lessonAction(name, button) {
        const action = name === 'startQuestion' && window.LiveLesson?.startDiscussion ? window.LiveLesson.startDiscussion : window.LiveLesson?.[name];
        if (typeof action !== 'function') throw new Error('讲解课堂尚未加载，请刷新页面后重试。');
        const model = workspaceModel();
        const student = model.students.find(s => s.studentId === button.dataset.student);
        const question = student?.questions.find(q => q.id === button.dataset.question);
        return action(button.dataset.question,button.dataset.student,button.dataset.session,question?.answer);
    }
    function updateReviewState() {
        const sheets = state.job?.sheets || []; let total = 0; let checked = 0; let missing = false;
        sheets.forEach((sheet,si) => {
            const sid = String(sheet.student_id || '').trim(); const node = $(`scan-sid-warning-${si}`);
            const unknown = state.students.length && !state.students.map(String).includes(sid);
            if (node) { node.textContent = !sid ? '尚未确认学号，不能批改。请根据原卷填写。' : unknown ? '该学号未在当前学生名单中找到，请再次核对；服务器会检查班级权限。' : '请与原卷和本班学生名单核对，避免关联到其他学生。'; node.style.color = !sid || unknown ? '#b45309' : ''; }
            if (!sid) missing = true;
            (sheet.items || []).forEach((item,ii) => { total++; if (item.confirmed) checked++; const row = $(`scan-review-${si}-${ii}`); if (row) row.classList.toggle('confirmed',!!item.confirmed); });
        });
        if ($('scan-confirm-count')) $('scan-confirm-count').textContent = `已确认 ${checked} / ${total} 道作答${missing ? ' · 请补全学号' : ''}`;
        if ($('scan-grade-button')) $('scan-grade-button').disabled = !total || checked !== total || missing;
    }
    const actions = {
        tutor: button => lessonAction('startQuestion',button),
        analysis: button => lessonAction('detail',button),
        'select-question': button => selectResultQuestion(button.dataset.question,button.dataset.student,button.dataset.page),
        'zoom-in': () => zoomPaper(25),
        'zoom-out': () => zoomPaper(-25),
        'zoom-reset': () => zoomPaper(0,true),
        'save-annotation': saveAnnotation,
        'export-annotated-page': exportAnnotatedPage,
        'draw-location': () => {
            if (!currentDraft()) throw new Error('请先选择此题关联的原卷页。');
            state.drawing = !state.drawing;
            const sheet = root.querySelector('.scan-paper-sheet'); if (sheet) { sheet.classList.toggle('drawing',state.drawing); sheet.tabIndex = 0; sheet.focus({preventScroll:true}); sheet.scrollIntoView({behavior:'smooth',block:'nearest'}); }
            if ($('scan-annotation-state')) $('scan-annotation-state').textContent = state.drawing ? '请在原卷上按住并拖出题目区域，松开后点保存。按 Esc 退出；也可展开键盘位置输入。' : '框选已退出。';
        },
        'clear-location': () => { state.drawing = false; root.querySelector('.scan-paper-sheet')?.classList.remove('drawing'); updateAnnotationDraft({bbox:null}); refreshAnnotationEditor(); },
        reload: () => { state.loaded = false; return load(); },
        new: () => { if (state.editor) { $('scan-editor').scrollIntoView({behavior:'smooth',block:'start'}); return; } state.editor = {name:'',questions:[]}; renderEditor(); },
        copy: () => { const exam = selectedExam(); state.editor = {name:`${exam.name}（副本）`,questions:exam.questions.map(normalizeQuestion)}; renderEditor(); },
        'close-editor': () => { captureEditor(); $('scan-editor').hidden = true; },
        'add-question': () => { captureEditor(); const used = new Set(state.editor.questions.map(q => q.id)); let i = state.editor.questions.length; while (used.has(newQuestion(i).id)) i++; state.editor.questions.push(newQuestion(i)); renderEditor(); },
        'remove-question': button => { captureEditor(); state.editor.questions.splice(Number(button.dataset.q),1); renderEditor(); },
        'add-test': button => { captureEditor(); state.editor.questions[Number(button.dataset.q)].test_cases.push({input:'',expected_output:''}); renderEditor(); },
        'add-bank': () => { captureEditor(); root.querySelectorAll('[data-bank]:checked').forEach(input => { const q = state.bank[Number(input.dataset.bank)]; if (!state.editor.questions.some(x => x.id === q.id)) state.editor.questions.push(normalizeQuestion(q,state.editor.questions.length)); }); renderEditor(); },
        'save-exam': async () => {
            captureEditor(); const questions = validateQuestions();
            if (!$('scan-exam-confirm').checked) throw new Error('请核对题干要求，并勾选确认。');
            const reuseUpload = state.job?.kind === 'extract_exam' && $('scan-exam-files')?.files?.length;
            const exam = await post('/exams',{name:state.editor.name.trim(),questions,assessment_mode:'correctness'});
            state.exams.unshift(exam); renderExams(exam.id); state.editor = null; renderEditor();
            if (reuseUpload) { const form=fileForm('scan-exam-files'); form.append('exam_id',exam.id); const sid=$('scan-student-id').value.trim(); if(sid)form.append('student_id',sid); const job=await request('/jobs',{method:'POST',body:form}); await openJob(job.id); await refreshHistory(); } else $('scan-exam-select').scrollIntoView({behavior:'smooth',block:'center'});
        },
        extract: async () => {
            const form = fileForm('scan-exam-files');
            if (state.editor) throw new Error('请先保存当前试卷草稿，再识别另一份试卷。');
            const job = await request('/extract-exam',{method:'POST',body:form}); await openJob(job.id); await refreshHistory();
        },
        template: async () => {
            const exam = selectedExam(); const sid = $('scan-student-id').value.trim();
            const blob = await request(`/exams/${encodeURIComponent(exam.id)}/template?student_id=${encodeURIComponent(sid)}`,{},true);
            const url = URL.createObjectURL(blob); const anchor = document.createElement('a'); anchor.href = url; anchor.download = `${exam.name.replace(/[<>:"/\\|?*]/g,'_')}-答题模板.pdf`; anchor.click(); setTimeout(() => URL.revokeObjectURL(url),1000);
        },
        upload: async () => {
            const exam = selectedExam(); const form = fileForm('scan-answer-files'); form.append('exam_id',exam.id);
            const sid = $('scan-student-id').value.trim(); if (sid) form.append('student_id',sid);
            const job = await request('/jobs',{method:'POST',body:form}); await openJob(job.id); await refreshHistory();
        },
        history: refreshHistory,
        'open-job': button => openJob(button.dataset.id),
        'refresh-job': () => openJob(state.job.id),
        'restore-exam': () => { state.editor = {...state.job.extracted_exam,questions:(state.job.extracted_exam.questions || []).map(normalizeQuestion)}; $('scan-editor').hidden = false; renderEditor(); },
        locate: button => { const item = state.job.sheets[Number(button.dataset.sheet)].items[Number(button.dataset.item)]; const pageId = item.page_id || state.job.pages?.[0]?.id; return showPage(pageId,item.bbox); },
        'confirm-all': () => { if (!state.job?.sheets) return; state.job.sheets.forEach(s => s.items.forEach(i => { i.confirmed = true; })); root.querySelectorAll('[data-confirm]').forEach(input => { input.checked = true; }); updateReviewState(); },
        'save-draft': async () => {
            const sheets = state.job.sheets.map(s => ({id:s.id,student_id:s.student_id || '',items:s.items.map(i => ({question_id:i.question_id,answer:i.answer,confirmed:!!i.confirmed}))}));
            state.job = await request(`/jobs/${encodeURIComponent(state.job.id)}/draft`,{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({sheets})});
            renderJob(); $('scan-confirm-count').textContent += ' · 草稿已保存';
        },
        grade: async () => {
            const sheets = (state.job.sheets || []).map(sheet => ({id:sheet.id,student_id:String(sheet.student_id || '').trim(),items:sheet.items.map(i => ({question_id:i.question_id,answer:i.answer,confirmed:!!i.confirmed}))}));
            if (!sheets.length || sheets.some(s => !s.student_id || !s.items.length || s.items.some(i => !i.confirmed))) throw new Error('请填写每份答卷的学号，并确认全部作答后再批改。');
            const job = await post(`/jobs/${encodeURIComponent(state.job.id)}/confirm`,{sheets});
            state.job = {...state.job,...job}; renderJob(); poll(state.job.id);
        },
        resume: () => resumeResult(state.job.result.session_id)
    };
    root.addEventListener('click',async event => {
        const button = event.target.closest('button[data-action]'); if (!button || !root.contains(button) || button.disabled) return;
        const action = actions[button.dataset.action]; if (!action) return;
        const epoch = state.epoch; error(''); button.disabled = true;
        try { if (['new','copy','add-question'].includes(button.dataset.action)) $('scan-editor').hidden = false; await action(button); }
        catch (e) { if (epoch === state.epoch) error(e.message); }
        finally { if (button.isConnected) button.disabled = false; updateReviewState(); }
    });
    root.addEventListener('input',event => {
        const input = event.target;
        if (input.id === 'scan-annotation-note') updateAnnotationDraft({note:input.value});
        else if (input.matches('[data-annotation-coord]')) { try { updateAnnotationDraft({bbox:draftCoordinates()}); } catch (_) { if ($('scan-annotation-state')) $('scan-annotation-state').textContent = '请补全四个有效坐标后保存。'; } }
        else if (input.matches('[data-answer]')) {
            const si = Number(input.dataset.sheet), ii = Number(input.dataset.item); const item = state.job.sheets[si].items[ii];
            item.answer = input.value; item.confirmed = false;
            const check = root.querySelector(`[data-confirm][data-sheet="${si}"][data-item="${ii}"]`); if (check) check.checked = false; updateReviewState();
        } else if (input.matches('[data-student]')) { state.job.sheets[Number(input.dataset.sheet)].student_id = input.value; updateReviewState(); }
        else if (input.closest('#scan-editor') && input.id !== 'scan-exam-confirm' && $('scan-exam-confirm')) $('scan-exam-confirm').checked = false;
    });
    root.addEventListener('change',event => {
        const input = event.target;
        if (input.matches('[data-confirm]')) { state.job.sheets[Number(input.dataset.sheet)].items[Number(input.dataset.item)].confirmed = input.checked; updateReviewState(); }
        else if (input.id === 'scan-page-select') { state.drawing = false; showPage(input.value).catch(e => error(e.message)); }
        else if (input.id === 'scan-result-student') { state.drawing = false; state.workspace.studentId = input.value; state.workspace.questionId = null; state.workspace.pageId = null; state.workspace.filter = 'all'; renderJob(); }
        else if (input.id === 'scan-result-filter') { state.workspace.filter = input.value; renderJob(); $('scan-result-filter')?.focus({preventScroll:true}); }
        else if (input.id === 'scan-result-marks') { state.workspace.marks = input.checked; setupPreview(); }
        else if (input.matches('[data-q][data-field="type"]')) { captureEditor(); renderEditor(); }
        else if (input.id === 'scan-answer-files') { const files = Array.from(input.files || []); $('scan-file-summary').textContent = files.length ? `已选择 ${files.length} 个文件 · ${(files.reduce((n,f) => n+f.size,0)/1024/1024).toFixed(1)} MB` : '请选择图片或扫描 PDF。'; }
    });
    document.addEventListener('visibilitychange',() => { if (!active()) stopPolling(); else if (state.job && ['queued','recognizing','grading'].includes(state.job.status)) poll(state.job.id); });
    new MutationObserver(() => { if (!active()) stopPolling(); }).observe(document.getElementById('section-exam-process'),{attributes:true,attributeFilter:['class']});
    window.addEventListener('pagehide',reset);
    window.addEventListener('storage',event => { if (event.key === 'c_edu_token') reset(); });
    async function showQuestionPaper({jobId,studentId,questionId,pageId} = {}) {
        await load();
        if (jobId && state.job?.id !== jobId) await openJob(jobId);
        if (jobId && state.job?.id !== jobId) throw new Error('扫描任务已切换，请重新打开此原卷。');
        if (!state.job?.result) throw new Error('尚无可查看的原卷批改结果。');
        const model = workspaceModel(), student = model.students.find(entry => entry.studentId === String(studentId));
        if (!student || !student.questions.some(q => q.id === String(questionId))) throw new Error('此学生或题目未关联当前扫描任务。');
        selectResultQuestion(questionId,studentId,pageId);
    }
    window.ScanUI = {load,reset,showQuestionPaper};
})();
