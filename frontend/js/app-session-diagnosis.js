/* Extracted classic script; see FRONTEND_FLOW_GUIDE.md for load order. */
// ==================== 新增：教师/学生新页面加载器 ====================

// 教师端：班级分析
async function loadClassAnalysis() {
    const sessionId = activeFlowSessionId;
    if (!sessionId) {
        document.getElementById('class-analysis-weak').innerHTML = '<div class="card"><p style="color:#888;padding:20px;">请先在「考试处理」中创建或选择考试会话</p></div>';
        return;
    }
    try {
        const [res, codeRes, remediationRes] = await Promise.all([fetch(`${API_BASE}/api/exam-sessions/${encodeURIComponent(sessionId)}/diagnosis`), fetch(`${API_BASE}/api/grade/class-code-failures?session_id=${encodeURIComponent(sessionId)}`), fetch(`${API_BASE}/api/teacher/code-remediation-stats`)]);
        const d = await res.json();
        if (!res.ok) throw new Error(d.detail || 'HTTP ' + res.status);
        const code = codeRes.ok ? await codeRes.json() : { evaluated_programs: 0, failure_types: {} };
        const remediation = remediationRes.ok ? await remediationRes.json() : { created: 0, unfinished_students: [] };
        renderClassAnalysis(d, code, remediation);
    } catch (e) {
        document.getElementById('class-analysis-weak').innerHTML = errorHTML('加载班级分析失败：' + e.message);
    }
}

function renderClassAnalysis(d, code = {}, remediation = {}) {
    const weak = d.class_weak_kps || [];
    const groups = d.students || [];
    const pending = d.pending_review_total || 0;

    // 使用统一抬头组件
    renderExamHeader(d.session, d.status, 'class-analysis-header', `${d.student_count}人 · ${pending}待复核`);

    // 班级共性薄弱点
    const weakHtml = weak.slice(0, 10).map(w => `
        <div style="display:flex;justify-content:space-between;align-items:center;padding:10px;border-bottom:1px solid #eee;">
            <span>#${w.kp_id} ${esc(w.kp_name)}</span>
            <span>本次平均表现 <b>${Math.round(w.avg_mastery * 100)}%</b> · ${w.student_count}人</span>
        </div>
    `).join('') || '<p style="padding:20px;color:#888;">暂无班级共性薄弱点</p>';
    document.getElementById('class-analysis-weak').innerHTML = `<div class="card">${weakHtml}</div>`;

    // 薄弱模式自动分组（按薄弱KP集合聚类简化版）
    const groupMap = {};
    groups.forEach(s => {
        const key = (s.root_causes || []).map(r => r.kp_id).sort().join(',') || 'other';
        if (!groupMap[key]) groupMap[key] = { kps: new Set(), kpIds: new Set(), students: [] };
        (s.root_causes || []).forEach(r => { groupMap[key].kps.add(r.kp_name); groupMap[key].kpIds.add(r.kp_id); });
        groupMap[key].students.push(s.student_id);
    });
    const groupHtml = Object.entries(groupMap).map(([key, g]) => `
        <div class="card" style="margin-bottom:12px;">
            <div class="card-title">分组：${Array.from(g.kps).join('、')} <span class="tag">${g.students.length}人</span></div>
            <div style="font-size:13px;color:#666;">${g.students.slice(0, 10).join(', ')}${g.students.length > 10 ? '...' : ''}</div>
            ${g.kpIds.size ? `<button type="button" class="btn-primary" data-students="${esc(g.students.join(','))}" data-kps="${esc(Array.from(g.kpIds).join(','))}" onclick="assignGroupHomework(this)" style="margin-top:9px;width:auto;padding:6px 10px;">向本组下发补弱练习</button>` : ''}
        </div>
    `).join('');
    document.getElementById('class-analysis-groups').innerHTML = groupHtml || '<div class="card"><p style="color:#888;padding:20px;">暂无分组数据</p></div>';

    // 待复核统计
    const labels = { wrong_answer: '答案错误', timeout: '运行超时', runtime_error: '运行错误', resource_limit: '资源限制' };
    const failures = Object.entries(code.failure_types || {}).map(([kind, count]) => `<div style="margin:6px 0;"><span style="display:inline-block;width:86px;">${labels[kind] || esc(kind)}</span><span style="display:inline-block;height:8px;width:${Math.min(180, count * 18)}px;background:#ef5350;border-radius:4px;"></span> ${count}</div>`).join('') || '<div style="color:#888;font-size:13px;margin-top:10px;">暂无动态判题数据</div>';
    const advice = (code.failure_types || {}).timeout ? '建议加强循环边界、时间复杂度与算法优化训练。' : ((code.failure_types || {}).runtime_error ? '建议重点复习数组边界、指针安全与输入处理。' : '建议结合错题继续观察算法逻辑与边界条件。');
    const pendingRemediation = (remediation.unfinished_students || []).map(x => `<span style="display:inline-block;background:#fff3e0;color:#e65100;padding:3px 7px;border-radius:9px;margin:3px;font-size:12px;">${esc(x.student_id)} · ${esc(x.stage)}</span>`).join('') || '<span style="color:#888;font-size:12px;">暂无待跟进学生</span>';
    document.getElementById('class-analysis-pending').innerHTML = `
        <div class="card">
            <div style="display:flex;gap:20px;flex-wrap:wrap;">
                <div class="stat-card weak"><div class="stat-value">${pending}</div><div class="stat-label">待复核题目总数</div></div>
                <div class="stat-card"><div class="stat-value">${d.student_count || 0}</div><div class="stat-label">参考学生数</div></div>
                <div class="stat-card"><div class="stat-value">${d.practice_total || 0}</div><div class="stat-label">练习提交总数</div></div>
            </div>
            <div style="margin-top:14px;border-top:1px solid #eee;padding-top:10px;"><b>编程题失败类型（已动态评测 ${code.evaluated_programs || 0} 份）</b>${failures}<div style="font-size:12px;color:#666;margin-top:7px;">教学建议：${advice}</div></div>
            <div style="margin-top:14px;border-top:1px solid #eee;padding-top:10px;"><b>专项训练成效</b><div style="display:flex;gap:14px;flex-wrap:wrap;margin:8px 0;font-size:13px;"><span>创建 ${remediation.created || 0}</span><span>完成率 ${Math.round((remediation.completion_rate || 0)*100)}%</span><span>前测 ${remediation.baseline_average == null ? '—' : Math.round(remediation.baseline_average*100)+'%'}</span><span>后测 ${remediation.posttest_average == null ? '—' : Math.round(remediation.posttest_average*100)+'%'}</span><span>达标率 ${remediation.pass_rate == null ? '—' : Math.round(remediation.pass_rate*100)+'%'}</span></div><div style="font-size:12px;color:#666;">待教师跟进：${pendingRemediation}</div></div>
        </div>
    `;
}

async function assignGroupHomework(button) {
    const studentIds = (button.dataset.students || '').split(',').filter(Boolean);
    const kpIds = (button.dataset.kps || '').split(',').filter(Boolean).map(Number);
    if (!studentIds.length || !kpIds.length) return;
    const title = `针对性补弱练习（${studentIds.length}人）`;
    button.disabled = true;
    const oldText = button.textContent;
    button.textContent = '发布中...';
    try {
        const r = await fetch(`${API_BASE}/api/homework/targeted`, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({title, student_ids:studentIds, kp_ids:kpIds, question_count:6})});
        const d = await r.json();
        if (!r.ok) throw new Error(d.detail || '发布失败');
        button.textContent = `已发布 ${d.question_count} 题给 ${d.student_count} 人`;
        setTimeout(() => { button.textContent = oldText; button.disabled = false; }, 2500);
    } catch (e) {
        button.textContent = oldText;
        button.disabled = false;
        alert('定向作业发布失败：' + e.message);
    }
}

// 教师端：学生干预 - 选择学生
async function loadInterventionSelect() {
    const sessionId = activeFlowSessionId;
    if (!sessionId) {
        document.getElementById('intervention-student').innerHTML = '<option>请先选择考试会话</option>';
        return;
    }
    try {
        const res = await fetch(`${API_BASE}/api/exam-sessions/${encodeURIComponent(sessionId)}/diagnosis`);
        const d = await res.json();
        const students = (d.students || []).map(s => s.student_id);
        const sel = document.getElementById('intervention-student');
        sel.innerHTML = students.length
            ? '<option value="">选择学生...</option>' + students.map(s => `<option value="${esc(s)}">${esc(s)}</option>`).join('')
            : '<option value="">本次考试无学生</option>';
    } catch (e) {
        document.getElementById('intervention-student').innerHTML = '<option value="">加载失败</option>';
    }
}

async function loadInterventionStudent() {
    const sessionId = activeFlowSessionId;
    const studentId = document.getElementById('intervention-student').value;
    if (!sessionId || !studentId) return;
    try {
        const res = await fetch(`${API_BASE}/api/exam-sessions/${encodeURIComponent(sessionId)}/students/${encodeURIComponent(studentId)}/diagnosis`);
        const d = await res.json();
        renderInterventionDetail(d, studentId);
    } catch (e) {
        document.getElementById('intervention-detail').innerHTML = errorHTML('加载学生干预详情失败：' + e.message);
    }
}

function renderInterventionDetail(d, studentId) {
    const mastery = d.mastery || {};
    const rootCauses = d.root_causes || [];
    const learningPath = d.learning_path || [];
    const progress = d.progress_compare || [];
    const pending = d.pending_review || 0;

    // 使用统一抬头组件
    renderExamHeader(d.session, d.status, 'intervention-detail-header', `学生：${studentId}`);

    const masteryHtml = Object.entries(mastery).map(([kp, score]) => `
        <div style="display:flex;justify-content:space-between;padding:6px 0;border-bottom:1px solid #f0f0f0;">
            <span>#${kp} ${d.kp_name || ''}</span>
            <span>${Math.round(score * 100)}%</span>
        </div>
    `).join('') || '<p style="color:#888;padding:10px;">暂无掌握度数据</p>';

    const rootHtml = rootCauses.map(r => `
        <div class="card" style="margin-bottom:8px;">
            <div style="font-weight:600;">#${r.kp_id} ${esc(r.kp_name || '')}</div>
            <div style="font-size:13px;color:#666;">${esc(r.reason || '')}</div>
        </div>
    `).join('') || '<p style="color:#888;">暂无前置薄弱候选分析</p>';

    const pathHtml = learningPath.map(p => `
        <div style="padding:8px;background:#f8f9fb;border-radius:6px;margin-bottom:6px;">
            <div style="font-weight:600;">步骤 ${p.step}：#${p.kp_id} ${esc(p.kp_name)}</div>
            <div style="font-size:12px;color:#666;">${p.role || ''}</div>
        </div>
    `).join('') || '<p style="color:#888;">暂无学习路径</p>';

    const progressHtml = progress.map(p => `
        <div style="display:flex;justify-content:space-between;padding:8px;background:#f8f9fb;border-radius:6px;margin-bottom:6px;">
            <span>#${p.kp_id} ${esc(p.kp_name)}</span>
            <span>${p.delta >= 0 ? '+' : ''}${Math.round(p.delta * 100)}% (${p.practice_correct}/${p.practice_count})</span>
        </div>
    `).join('') || '<p style="color:#888;">暂无进步对比数据</p>';

    document.getElementById('intervention-detail').innerHTML = `
        <div class="card"><div class="card-title">知识点表现</div>${masteryHtml}</div>
        <div class="card"><div class="card-title">前置薄弱候选分析</div>${rootHtml}</div>
        <div class="card"><div class="card-title">推荐学习路径</div>${pathHtml}</div>
        <div class="card"><div class="card-title">进步对比</div>${progressHtml}</div>
        ${pending > 0 ? `<div class="card" style="background:#fff3e0;border:1px solid #ffe0b2;"><div class="card-title">⚠️ 该生有 ${pending} 道题待复核，诊断结果为暂定</div></div>` : ''}
    `;
}

// 学生端：我的诊断
function currentStudentId() {
    const logged = localStorage.getItem('c_edu_user_id');
    return localStorage.getItem('c_edu_role') === 'student' ? logged : (activeFlowSessionStudents[0] || null);
}

async function loadMyDiagnosis() {
    const sessionId = await StudentExamFlow.ensure();
    const studentId = currentStudentId();
    if (!sessionId || !studentId) {
        document.getElementById('my-diagnosis-header').innerHTML = '<div class="card"><p style="color:#888;padding:20px;">暂无你的已批改考试。请联系教师确认答卷已发布，或点击上方“刷新考试”。</p></div>';
        return;
    }
    try {
        const res = await fetch(`${API_BASE}/api/exam-sessions/${encodeURIComponent(sessionId)}/students/${encodeURIComponent(studentId)}/diagnosis`);
        if (!res.ok) throw new Error(res.status === 404 ? '未找到与当前学号匹配的考试数据，请联系教师确认学号和考试会话。' : 'HTTP ' + res.status);
        const d = await res.json();
        if (sessionId !== activeFlowSessionId || studentId !== currentStudentId()) return;
        renderMyDiagnosis(d, studentId);
    } catch (e) {
        document.getElementById('my-diagnosis-header').innerHTML = errorHTML('加载我的诊断失败：' + e.message);
    }
}

function renderMyDiagnosis(d, studentId) {
    const mastery = d.mastery || {};
    const rootCauses = d.root_causes || [];
    const learningPath = d.learning_path || [];
    const pending = d.pending_review || 0;
    const provisional = d.provisional;

    // 头部状态：明确给学生“下一步”，而非只展示掌握度图表。
    renderExamHeader(d.session, d.status, 'my-diagnosis-header', `学生：${studentId} · ${pending}待复核`);
    document.getElementById('my-diagnosis-header').insertAdjacentHTML('beforeend', diagnosisEvidenceHTML(d));
    document.getElementById('my-diagnosis-header').insertAdjacentHTML('beforeend', `
        <div style="margin-top:12px;">
            <button type="button" id="student-report-export" data-student-id="${esc(studentId)}"
                onclick="exportGradeReportFromButton(this)">下载本次考试评分报告</button>
        </div>`);
    const first = learningPath[0];
    if (first) document.getElementById('my-diagnosis-header').insertAdjacentHTML('beforeend', `
        <div style="margin-top:12px;padding:12px;border-radius:8px;background:#eef3ff;">
            <b>你现在最优先补：${esc(first.kp_name || ('知识点 #' + first.kp_id))}</b>
            <span style="color:#56627a;"> · 建议用时约 25 分钟</span>
            <button class="btn-primary" onclick="gotoTab('learning-tasks')" style="float:right;width:auto;padding:6px 12px;">开始本轮练习</button>
        </div>`);

    // 薄弱知识点与前置薄弱候选
    const weakHtml = Object.entries(mastery)
        .filter(([_, score]) => score < 0.6)
        .sort((a, b) => a[1] - b[1])
        .map(([kp, score]) => {
            const root = rootCauses.find(r => r.kp_id == kp);
            return `
                <div class="card" style="margin-bottom:10px;border-left:3px solid ${score < 0.4 ? '#e53935' : '#ffb300'};">
                    <div style="display:flex;justify-content:space-between;">
                        <span style="font-weight:600;">#${kp} ${esc(root?.kp_name || '')}</span>
                        <span style="font-size:20px;font-weight:700;color:${score < 0.4 ? '#e53935' : '#ffb300'}">${Math.round(score * 100)}%</span>
                    </div>
                    ${root ? `<div style="font-size:13px;color:#666;margin-top:4px;">前置薄弱候选：${esc(root.reason || '')}</div>` : ''}
                </div>
            `;
        }).join('') || '<div class="card"><p style="color:#888;padding:20px;">🎉 暂无明显薄弱知识点</p></div>';
    document.getElementById('my-diagnosis-weak').innerHTML = weakHtml;

    // 优先补救顺序
    const priorityHtml = learningPath.slice(0, 5).map((p, i) => `
        <div style="display:flex;align-items:center;gap:12px;padding:10px;background:#f8f9fb;border-radius:8px;margin-bottom:8px;">
            <span style="width:28px;height:28px;border-radius:50%;background:#1a237e;color:#fff;display:flex;align-items:center;justify-content:center;font-weight:700;">${i + 1}</span>
            <div style="flex:1;">
                <div style="font-weight:600;">#${p.kp_id} ${esc(p.kp_name)}</div>
                <div style="font-size:12px;color:#666;">${p.role || ''} · 本次表现 ${Math.round((mastery[p.kp_id] || 0) * 100)}%</div>
            </div>
            <button class="btn-primary" onclick="gotoTab('learning-tasks')" style="padding:4px 12px;">开始学习</button>
        </div>
    `).join('') || '<p style="color:#888;padding:20px;">暂无补救建议</p>';
    document.getElementById('my-diagnosis-priority').innerHTML = priorityHtml;
}

// 学生端：学习任务
async function loadLearningTasks() {
    const sessionId = await StudentExamFlow.ensure();
    const studentId = currentStudentId();
    if (!sessionId || !studentId) {
        document.getElementById('learning-tasks-header').innerHTML = '<div class="card"><p style="color:#888;padding:20px;">暂无你的已批改考试，请联系教师或刷新考试列表。</p></div>';
        return;
    }
    try {
        const res = await fetch(`${API_BASE}/api/exam-sessions/${encodeURIComponent(sessionId)}/students/${encodeURIComponent(studentId)}/diagnosis`);
        if (!res.ok) throw new Error(res.status === 404 ? '未找到与当前学号匹配的学习任务。' : 'HTTP ' + res.status);
        const d = await res.json();
        if (sessionId !== activeFlowSessionId || studentId !== currentStudentId()) return;
        renderLearningTasks(d, studentId);
    } catch (e) {
        document.getElementById('learning-tasks-header').innerHTML = errorHTML('加载学习任务失败：' + e.message);
    }
}

function renderLearningTasks(d, studentId) {
    const stages = d.stages || [];
    const provisional = d.provisional;

    // 使用统一抬头组件
    renderExamHeader(d.session, d.status, 'learning-tasks-header', `学生：${studentId}`);
    document.getElementById('learning-tasks-header').insertAdjacentHTML('beforeend', diagnosisEvidenceHTML(d));

    if (stages.length) {
        renderLearningStages(stages, 'learning-tasks-stages', false);
    } else {
        document.getElementById('learning-tasks-stages').innerHTML = '<div class="card"><p style="color:#888;padding:20px;">暂无学习任务</p></div>';
    }
}

// 学生端：学习进步
async function loadLearningProgress() {
    const sessionId = await StudentExamFlow.ensure();
    const studentId = currentStudentId();
    if (!sessionId || !studentId) {
        document.getElementById('learning-progress-header').innerHTML = '<div class="card"><p style="color:#888;padding:20px;">暂无你的已批改考试，请联系教师或刷新考试列表。</p></div>';
        return;
    }
    try {
        const res = await fetch(`${API_BASE}/api/exam-sessions/${encodeURIComponent(sessionId)}/students/${encodeURIComponent(studentId)}/diagnosis`);
        if (!res.ok) throw new Error(res.status === 404 ? '未找到与当前学号匹配的进步数据。' : 'HTTP ' + res.status);
        const d = await res.json();
        if (sessionId !== activeFlowSessionId || studentId !== currentStudentId()) return;
        renderLearningProgress(d, studentId);
    } catch (e) {
        document.getElementById('learning-progress-header').innerHTML = errorHTML('加载学习进步失败：' + e.message);
    }
}

function renderLearningProgress(d, studentId) {
    const progress = d.progress_compare || [];
    const mastery = d.mastery || {};
    const provisional = d.provisional;

    // 使用统一抬头组件
    renderExamHeader(d.session, d.status, 'learning-progress-header', `学生：${studentId}`);
    document.getElementById('learning-progress-header').insertAdjacentHTML('beforeend', diagnosisEvidenceHTML(d));

    // 掌握度变化对比
    const compareHtml = progress.map(p => {
        const baseline = Math.round(p.baseline * 100);
        const current = Math.round(p.current * 100);
        const delta = Math.round(p.delta * 100);
        return `
            <div style="padding:12px;background:#f8f9fb;border-radius:8px;margin-bottom:8px;border-left:3px solid ${delta >= 0 ? '#43a047' : '#e53935'};">
                <div style="display:flex;justify-content:space-between;">
                    <span style="font-weight:600;">#${p.kp_id} ${esc(p.kp_name)}</span>
                    <span style="color:${delta >= 0 ? '#2e7d32' : '#c62828'};font-weight:700;">${delta >= 0 ? '+' : ''}${delta}%</span>
                </div>
                <div style="display:flex;gap:20px;margin-top:8px;font-size:13px;color:#666;">
                    <span>基线：${baseline}%</span>
                    <span>当前：${current}%</span>
                    <span>练习：${p.practice_correct}/${p.practice_count}</span>
                </div>
            </div>
        `;
    }).join('') || '<p style="color:#888;padding:20px;">暂无进步对比数据（需完成练习后生成）</p>';
    document.getElementById('learning-progress-compare').innerHTML = compareHtml;

    // 已解决的薄弱点（掌握度提升 >= 10% 或达到达标线）
    const resolved = progress.filter(p => p.delta >= 0.1 || p.current >= 0.7);
    const resolvedHtml = resolved.map(p => `
        <div style="padding:10px;background:#e8f5e9;border-radius:6px;margin-bottom:6px;">
            <div style="font-weight:600;">#${p.kp_id} ${esc(p.kp_name)}</div>
            <div style="font-size:12px;color:#2e7d32;">提升 ${Math.round(p.delta * 100)}% · 当前 ${Math.round(p.current * 100)}% ${p.current >= 0.7 ? '达到本轮练习阈值' : ''}</div>
        </div>
    `).join('') || '<p style="color:#888;padding:10px;">暂无有足够改善证据的知识点</p>';
    document.getElementById('learning-progress-resolved').innerHTML = resolvedHtml;

    // 仍未改善的前置薄弱候选（掌握度变化 < 5% 且 < 60%）
    const unresolved = progress.filter(p => p.delta < 0.05 && p.current < 0.6);
    const rootCauses = d.root_causes || [];
    const unresolvedHtml = unresolved.map(p => {
        const root = rootCauses.find(r => r.kp_id == p.kp_id);
        return `
            <div class="card" style="margin-bottom:8px;border-left:3px solid #e53935;">
                <div style="font-weight:600;">#${p.kp_id} ${esc(p.kp_name)}</div>
                <div style="font-size:13px;color:#666;">当前 ${Math.round(p.current * 100)}% · 变化 ${Math.round(p.delta * 100)}%</div>
                ${root ? `<div style="font-size:12px;color:#c62828;">前置薄弱候选：${esc(root.reason || '')}</div>` : ''}
            </div>
        `;
    }).join('') || '<p style="color:#888;padding:10px;">暂无仍需核查的前置薄弱点</p>';
    document.getElementById('learning-progress-unresolved').innerHTML = unresolvedHtml;

    // 下一阶段任务（基于未解决的薄弱点生成）
    const nextStages = d.stages?.filter(s => {
        const target = s.stages?.find(st => st.type === 'target');
        return target && !target.completed;
    }).slice(0, 3) || [];
    const nextHtml = nextStages.map(s => `
        <div class="card" style="margin-bottom:10px;">
            <div style="font-weight:600;margin-bottom:8px;">#${s.kp_id} ${esc(s.kp_name)}</div>
            ${s.stages.map(st => `
                <div style="padding:8px;background:#f8f9fb;border-radius:6px;margin-bottom:4px;">
                    <span class="tag" style="background:${st.type === 'material' ? '#e8eaf6' : (st.type === 'practice' ? '#e8f5e9' : '#fff8e1')};color:${st.type === 'material' ? '#3949ab' : (st.type === 'practice' ? '#2e7d32' : '#ef6c00')};">
                        ${st.name} ${st.completed ? '✅' : '⏳'}
                    </span>
                    ${st.type === 'practice' ? ` · ${st.questions?.length || 0}道题` : ''}
                    ${st.type === 'target' ? ` · 目标 ${Math.round((st.mastery_threshold || 0.7) * 100)}%` : ''}
                </div>
            `).join('')}
        </div>
    `).join('') || '<p style="color:#888;padding:20px;">暂无下一阶段任务</p>';
    document.getElementById('learning-progress-next').innerHTML = nextHtml;

    // 重新评估按钮
    const practiceTotal = d.practice_total || 0;
    const reassessHtml = `
        <div class="card" style="margin-top:20px;background:#f5f6fa;border:1px solid #d7dced;">
            <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:12px;">
                <div>
                    <div style="font-weight:600;">🔄 重新评估（二次诊断）</div>
                    <div style="font-size:13px;color:#666;margin-top:4px;">
                        累计练习 <b>${practiceTotal}</b> 题。达到阈值后可点击下方按钮生成新的掌握度快照，与考试初始状态对比。
                    </div>
                </div>
                <button class="btn-primary" onclick="triggerReassess(this)" style="padding:8px 16px;font-size:14px;">
                    生成新掌握度快照并对比
                </button>
            </div>
            <div id="reassess-result" style="margin-top:12px;"></div>
        </div>
    `;
    document.getElementById('learning-progress-next').innerHTML += reassessHtml;
}

async function triggerReassess(button) {
    const sessionId = await StudentExamFlow.ensure();
    const studentId = currentStudentId();
    if (!sessionId || !studentId) {
        alert('请先选择考试会话');
        return;
    }
    const btn = button || document.querySelector('[onclick="triggerReassess(this)"]');
    if (!btn) return;
    btn.disabled = true;
    btn.textContent = '生成中...';
    const resultBox = document.getElementById('reassess-result');
    resultBox.innerHTML = loadingHTML();
    try {
        const res = await fetch(`${API_BASE}/api/exam-sessions/${encodeURIComponent(sessionId)}/students/${encodeURIComponent(studentId)}/reassess`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ student_id: studentId, min_practice_count: 3 })
        });
        if (!res.ok) {
            const err = await res.json();
            throw new Error(err.detail || 'HTTP ' + res.status);
        }
        const data = await res.json();
        resultBox.innerHTML = `
            <div class="card" style="background:#e8f5e9;border:1px solid #a5d6a7;">
                <div style="font-weight:600;color:#2e7d32;">✅ 二次诊断完成</div>
                <div style="font-size:13px;color:#666;margin-top:4px;">${esc(data.message)}</div>
                <div style="margin-top:8px;">
                    <button class="btn-primary" onclick="loadLearningProgress()">刷新查看最新对比</button>
                </div>
            </div>
        `;
        // 刷新诊断数据
        if (localStorage.getItem('c_edu_role') !== 'student') await flowRenderSessionDiagnosis(sessionId);
        await loadMyDiagnosis();
    } catch (e) {
        resultBox.innerHTML = `<div class="card" style="background:#ffebee;border:1px solid #ef9a9a;">
            <div style="color:#c62828;">❌ ${esc(e.message)}</div>
        </div>`;
    } finally {
        btn.disabled = false;
        btn.textContent = '生成新掌握度快照并对比';
    }
}

// ==================== 统一报告抬头组件 ====================
function renderExamHeader(session, status, containerId, extraInfo = '') {
    const box = document.getElementById(containerId);
    const statusConfig = {
        'grading': { label: '批改中', color: '#1a237e', bg: '#e8eaf6' },
        'review_pending': { label: '待复核', color: '#e65100', bg: '#fff3e0' },
        'diagnosed': { label: '诊断完成', color: '#2e7d32', bg: '#e8f5e9' },
        'rechecked': { label: '复核完成', color: '#2e7d32', bg: '#e8f5e9' },
    };
    const cfg = statusConfig[status] || { label: status || '待处理', color: '#666', bg: '#f5f5f5' };
    const time = session?.created_at ? session.created_at.replace('T', ' ') : '';
    const updated = session?.updated_at ? session.updated_at.replace('T', ' ') : '';
    box.innerHTML = `
        <div class="card" style="background:${cfg.bg};border:1px solid ${cfg.color}33;">
            <div style="display:flex;justify-content:space-between;align-items:flex-start;flex-wrap:wrap;gap:12px;">
                <div>
                    <div style="font-weight:700;font-size:16px;">${esc(session?.name || '未命名考试')}</div>
                    <div style="font-size:12px;color:#666;margin-top:4px;">
                        创建时间：${esc(time)}${updated && updated !== time ? ` · 更新：${esc(updated)}` : ''}
                        ${extraInfo ? ` · ${esc(extraInfo)}` : ''}
                    </div>
                </div>
                <span class="tag" style="font-size:14px;background:${cfg.bg};color:${cfg.color};border:1px solid ${cfg.color};">
                    ${esc(cfg.label)}
                </span>
            </div>
        </div>
    `;
}
