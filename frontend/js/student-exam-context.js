/* Classic script: authenticated student context shared by diagnosis, tasks and practice. */
(function () {
    let sessions = [], loadedFor = null, inFlight = null, revision = 0;
    const account = () => localStorage.getItem('c_edu_user_id');
    const key = () => 'c_edu_exam_session:' + account();
    const isStudent = () => localStorage.getItem('c_edu_role') === 'student';

    function render(message = '') {
        const box = document.getElementById('student-exam-context');
        if (!box) return;
        box.style.display = isStudent() ? '' : 'none';
        if (!isStudent()) { box.innerHTML = ''; return; }
        box.innerHTML = `<label for="student-exam-select"><b>当前考试</b></label>
            <select id="student-exam-select" aria-describedby="student-exam-message" onchange="StudentExamFlow.select(this.value)" ${sessions.length ? '' : 'disabled'}>
                ${sessions.length ? sessions.map(s => `<option value="${esc(s.id)}" ${s.id === activeFlowSessionId ? 'selected' : ''}>${esc(s.name || s.title || '未命名考试')} · ${esc(s.updated_at || s.created_at || '')}</option>`).join('') : '<option value="">暂无已批改考试</option>'}
            </select>
            <button type="button" onclick="StudentExamFlow.refresh()">刷新考试</button>
            <p id="student-exam-message" role="status" style="font-size:13px;color:#64748b;margin:8px 0 0;">${esc(message || (sessions.length ? '诊断、学习任务和复测使用当前考试的本人记录。' : '教师发布并批改你的答卷后，考试会出现在这里。'))}</p>`;
    }

    function activate(id) {
        const previous = activeFlowSessionId;
        const chosen = sessions.find(s => String(s.id) === String(id));
        const next = chosen ? chosen.id : null;
        if (previous !== next) selectFlowSession(next);
        activeFlowSessionStudents = chosen ? [chosen.student_id || account()] : [];
        if (chosen) localStorage.setItem(key(), chosen.id);
        else localStorage.removeItem(key());
        if (previous !== activeFlowSessionId) {
            resetPracticeState();
            for (const panel of document.querySelectorAll('[data-exam-result]')) panel.innerHTML = '';
        }
        render();
        return activeFlowSessionId;
    }

    async function ensure(force = false) {
        if (!isStudent()) return activeFlowSessionId;
        const owner = account();
        const authContext = currentAuthContext();
        if (loadedFor === owner && !force) return activeFlowSessionId;
        if (inFlight) return inFlight;
        const requestRevision = revision;
        const request = (async () => {
            render('正在获取你的考试…');
            try {
                const response = await fetch(`${API_BASE}/api/my/exam-sessions?limit=50`);
                if (!response.ok) {
                    const error = await response.json().catch(() => ({}));
                    throw new Error(error.detail || '考试加载失败（HTTP ' + response.status + '）');
                }
                const data = await response.json();
                // A logout/account switch invalidates even an already-running response.
                if (requestRevision !== revision || authContext !== currentAuthContext() || owner !== account() || !isStudent()) return null;
                sessions = (Array.isArray(data.sessions) ? data.sessions : []).filter(s => s && s.id);
                loadedFor = owner;
                const stored = localStorage.getItem(key());
                return activate(sessions.some(s => s.id === stored) ? stored : (data.latest_session_id || sessions[0]?.id));
            } catch (error) {
                if (requestRevision !== revision || authContext !== currentAuthContext() || owner !== account()) return null;
                sessions = []; selectFlowSession(null); resetPracticeState();
                render(error.message);
                throw error;
            }
        })();
        inFlight = request;
        try { return await request; }
        finally { if (inFlight === request) inFlight = null; }
    }

    function reloadCurrent() {
        const tab = document.querySelector('.nav-tab[aria-selected="true"]');
        const name = tab?.id?.replace(/^tab-/, '');
        if (name && TAB_LOADERS[name]) return TAB_LOADERS[name]();
    }

    async function select(id) {
        if (!sessions.some(s => String(s.id) === String(id))) return;
        activate(id);
        // Discard unfinished questions when the exam context changes.
        resetPracticeState();
        return reloadCurrent();
    }

    async function refresh() {
        try { await ensure(true); return reloadCurrent(); }
        catch (_) { /* ensure displays a recoverable error beside the refresh button */ }
    }

    function reset() {
        revision++; sessions = []; loadedFor = null; inFlight = null;
        selectFlowSession(null); flowSessionsLoaded = false;
        resetPracticeState();
        for (const id of ['my-diagnosis-header', 'my-diagnosis-weak', 'my-diagnosis-priority', 'learning-tasks-header', 'learning-tasks-stages', 'learning-progress-header', 'learning-progress-compare', 'learning-progress-resolved', 'learning-progress-unresolved', 'learning-progress-next', 'practice-area']) {
            const element = document.getElementById(id); if (element) element.innerHTML = '';
        }
        for (const select of document.querySelectorAll('select[data-filled]')) {
            select.removeAttribute('data-filled'); select.innerHTML = '<option value="">请选择学生</option>';
        }
        render();
    }

    window.StudentExamFlow = {ensure, select, refresh, reset, render};
})();

function diagnosisEvidenceHTML(data, kind = 'session') {
    const evidence = data.evidence_metadata || data.evidence || {};
    const model = data.model_metadata || data.model_context || {};
    const count = evidence.evidence_count ?? evidence.record_count ?? data.evidence_count;
    const time = evidence.updated_at || evidence.graded_at || data.graded_at || data.session?.updated_at;
    const modelState = model.ready === false ? '当前模型尚未就绪，请等待训练完成后核查估计。' : (model.stale ? '新增作答尚未纳入当前模型，估计等待模型更新。' : '模型估计依据已训练版本；新增评分和练习记录另在考试诊断中展示。');
    if (kind === 'model') return `<div class="diagnosis-evidence" style="font-size:13px;color:#475569;padding:10px;background:#f1f5f9;border-radius:8px;">
        <b>模型估计掌握度</b> · 版本：${esc(model.version || model.model_version || '未提供')} · 训练时间：${esc(model.trained_at || '未提供')} · 训练证据量：${esc(model.record_count ?? model.training_record_count ?? '未提供')}
        <div>${modelState}</div></div>`;
    const latestSnapshot = data.reassessments?.[data.reassessments.length - 1];
    return `<div class="diagnosis-evidence" style="font-size:13px;color:#475569;padding:10px;background:#f1f5f9;border-radius:8px;">
        <b>本次考试评分与练习证据</b> · 更新：${esc(time || '未提供')} · 证据量：${esc(count ?? '未提供')} · 快照：${esc(evidence.snapshot_id || data.snapshot_id || latestSnapshot?.id || '当前记录')}
        <div>百分比表示当前考试及练习的知识点表现；模型估计掌握度以已训练版本为准。</div></div>`;
}

async function authenticatedDownload(url, fallbackName = '导出文件') {
    const response = await fetch(url);
    if (!response.ok) {
        const error = await response.json().catch(() => ({}));
        throw new Error(error.detail || '下载失败（HTTP ' + response.status + '）');
    }
    const disposition = response.headers.get('Content-Disposition') || '';
    const encoded = disposition.match(/filename\*=UTF-8''([^;]+)/i);
    const plain = disposition.match(/filename="?([^";]+)"?/i);
    let filename = fallbackName;
    try { if (encoded) filename = decodeURIComponent(encoded[1]); else if (plain) filename = plain[1]; } catch (_) {}
    const objectURL = URL.createObjectURL(await response.blob());
    const link = document.createElement('a');
    link.href = objectURL; link.download = filename; document.body.appendChild(link);
    try { link.click(); }
    finally { link.remove(); setTimeout(() => URL.revokeObjectURL(objectURL), 1000); }
}
