/* Extracted classic script; see FRONTEND_FLOW_GUIDE.md for load order. */
        // ==================== 答卷批改（流程化入口） ====================
        let activeFlowSessionId = null;
        let activeFlowSessionStudents = [];
        let flowSessionsLoaded = false;
        let flowContextRevision = 0, flowDiagnosisRequest = 0, flowReviewRequest = 0, flowSessionsRequest = 0, flowSuggestRequest = 0, flowUploadRequest = 0;
        function flowContextTicket() { return {revision:flowContextRevision, session:activeFlowSessionId, account:currentAuthContext()}; }
        function flowContextCurrent(ticket) {
            return ticket.revision === flowContextRevision && ticket.session === activeFlowSessionId && ticket.account === currentAuthContext();
        }
        function selectFlowSession(sessionId) {
            flowContextRevision++; flowDiagnosisRequest++; flowReviewRequest++; flowSuggestRequest++;
            activeFlowSessionId = sessionId; activeFlowSessionStudents = [];
        }
        function resetFlowState() {
            selectFlowSession(null); flowSessionsRequest++; flowUploadRequest++; flowSessionsLoaded = false;
            for (const id of ['flow-grade', 'flow-review', 'flow-analysis-header', 'flow-analysis', 'flow-suggest', 'flow-error']) {
                const box = document.getElementById(id); if (box) { box.innerHTML = ''; box.textContent = ''; }
            }
            const select = document.getElementById('flow-session-select');
            if (select) select.innerHTML = '<option value="">请选择考试</option>';
            const button = document.getElementById('flow-btn');
            if (button) { button.disabled = false; button.textContent = '上传并自动批改'; }
        }

        function loadFlow() {
            const t = document.getElementById('flow-tip'); if (t) t.style.display = '';
            if (window.ScanUI) window.ScanUI.load();
            flowLoadSessions();
        }

        async function flowLoadSessions() {
            const sel = document.getElementById('flow-session-select');
            if (!sel || flowSessionsLoaded) return;
            const account = currentAuthContext(), request = ++flowSessionsRequest;
            try {
                const res = await fetch(`${API_BASE}/api/exam-sessions?limit=20`);
                if (!res.ok) throw new Error('HTTP ' + res.status);
                const data = await res.json();
                if (account !== currentAuthContext() || request !== flowSessionsRequest) return;
                const sessions = data.sessions || [];
                sel.innerHTML = sessions.length
                    ? '<option value="">选择最近考试...</option>' + sessions.map(s => {
                        const label = `${s.name || '未命名考试'} · ${s.status || 'grading'} · ${(s.updated_at || s.created_at || '').replace('T', ' ')}`;
                        return `<option value="${esc(s.id)}">${esc(label)}</option>`;
                    }).join('')
                    : '<option value="">暂无考试会话</option>';
                flowSessionsLoaded = true;
            } catch (e) {
                if (account !== currentAuthContext() || request !== flowSessionsRequest) return;
                sel.innerHTML = '<option value="">会话加载失败</option>';
            }
        }

        async function flowResumeSelected() {
            const sel = document.getElementById('flow-session-select');
            const sid = sel && sel.value;
            if (!sid) return;
            await flowResumeSession(sid);
        }

        async function flowResumeSession(sessionId) {
            const followup = document.getElementById('flow-followup');
            if (followup) { followup.open = true; followup.scrollIntoView({block: 'start'}); }
            selectFlowSession(sessionId);
            const ticket = flowContextTicket();
            document.getElementById('flow-error').textContent = '';
            document.getElementById('flow-grade').innerHTML = '';
            document.getElementById('flow-review').innerHTML = loadingHTML();
            document.getElementById('flow-analysis').innerHTML = loadingHTML();
            document.getElementById('flow-suggest').innerHTML = '';
            await flowRenderReview(sessionId);
            if (!flowContextCurrent(ticket)) return;
            const diagnosis = await flowRenderSessionDiagnosis(sessionId);
            if (!flowContextCurrent(ticket)) return;
            await flowBuildSuggestFromDiagnosis(diagnosis);
        }
        function flowReadFile() {
            return new Promise((res, rej) => {
                const f = document.getElementById('flow-file').files[0];
                if (!f) return rej(new Error('请先选择答题文件'));
                const rd = new FileReader();
                rd.onload = () => res(rd.result);
                rd.onerror = () => rej(new Error('文件读取失败'));
                rd.readAsText(f, 'utf-8');
            });
        }
        function flowParseCSV(text) {
            const lines = text.split(/\r?\n/).map(l => l.trim()).filter(l => l);
            if (!lines.length) return { header: [], rows: [] };
            const header = lines[0].split(',').map(s => s.trim().replace(/^﻿/, ''));
            const rows = lines.slice(1).map(l => l.split(',').map(s => s.trim()));
            return { header, rows };
        }
        function flowSetStep(n) {
            document.querySelectorAll('.flow-step').forEach((el, i) => {
                el.classList.toggle('active', i === n - 1);
                el.classList.toggle('done', i < n - 1);
            });
        }
        async function flowUpload() {
            const mode = document.querySelector('input[name="flow-mode"]:checked').value;
            document.getElementById('flow-error').textContent = '';
            const btn = document.getElementById('flow-btn');
            const request = ++flowUploadRequest;
            let ticket = flowContextTicket();
            const current = () => request === flowUploadRequest && flowContextCurrent(ticket);
            btn.disabled = true; const old = btn.textContent; btn.textContent = '批改中…';
            try {
                const text = await flowReadFile();
                if (!current()) return;
                const followup = document.getElementById('flow-followup');
                if (followup) followup.open = true;
                const sessionName = document.getElementById('flow-session-name').value.trim() || `答卷批改 ${new Date().toLocaleString()}`;
                const sessionRes = await fetch(`${API_BASE}/api/exam-sessions`, {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ name: sessionName })
                });
                if (!sessionRes.ok) throw new Error('创建考试会话失败：' + (await sessionRes.text()));
                const session = await sessionRes.json();
                if (!current()) return;
                selectFlowSession(session.id);
                ticket = flowContextTicket();
                flowSessionsLoaded = false;
                flowLoadSessions();
                flowSetStep(2);
                if (mode === 'single') {
                    const singleResult = await runBatchJob(text, false, null, session.id, true);
                    if (!current()) return;
                    const sid = singleResult.per_student?.[0]?.student_id;
                    if (!sid) throw new Error('CSV 中没有有效的学生作答');
                    const rr = await fetch(`${API_BASE}/api/grade/report/${encodeURIComponent(sid)}?session_id=${encodeURIComponent(session.id)}`);
                    const rep = rr.ok ? await rr.json() : { weak_kps: [] };
                    if (!current()) return;
                    flowRenderGradeSingle(sid, rep);
                    flowSetStep(3);
                    await flowRenderReview(session.id);
                    if (!current()) return;
                    await flowRenderAnalysisSuggest([rep.weak_kps || []]);
                    if (!current()) return;
                    await flowRenderSessionDiagnosis(session.id);
                } else {
                    // 与「自动批改」页共用后台任务：大班级不会再卡住整页进度条
                    const data = await runBatchJob(text, false, job => {
                        if (!current()) return;
                        const p = job.total ? Math.round((job.done || 0) / job.total * 100) : 0;
                        document.getElementById('flow-grade').innerHTML = `
                            <div class="card"><div class="card-title">⏳ 正在批改（${job.done || 0} / ${job.total || '?'}）</div>
                                <div style="height:10px;background:#e8eaf6;border-radius:5px;overflow:hidden;">
                                    <div style="width:${p}%;height:100%;background:#1a237e;transition:width .3s;"></div></div>
                                <div style="font-size:13px;color:#666;margin-top:8px;">${esc(job.message || '批改中…')}</div>
                            </div>`;
                    }, session.id);
                    if (!current()) return;
                    flowRenderGradeBatch(data);
                    flowSetStep(3);
                    await flowRenderReview(session.id);
                    if (!current()) return;
                    await flowRenderAnalysisSuggestBatch(data);
                    if (!current()) return;
                    await flowRenderSessionDiagnosis(session.id);
                }
                if (!current()) return;
                document.getElementById('flow-tip').style.display = 'none';
            } catch (e) {
                if (!current()) return;
                document.getElementById('flow-error').textContent = '⚠ ' + e.message;
                flowSetStep(1);
            } finally { if (request === flowUploadRequest) { btn.disabled = false; btn.textContent = old; } }
        }
        async function flowRenderReview(sessionId) {
            const box = document.getElementById('flow-review');
            if (!box || sessionId !== activeFlowSessionId) return;
            const ticket = flowContextTicket(), request = ++flowReviewRequest;
            const res = await fetch(`${API_BASE}/api/review/queue?status=pending&session_id=${encodeURIComponent(sessionId)}`);
            if (!res.ok) return;
            const d = await res.json();
            if (!flowContextCurrent(ticket) || request !== flowReviewRequest) return;
            const items = d.items || [];
            if (!items.length) {
                box.innerHTML = `<div class="card"><div class="card-title">③ 待复核项确认</div>
                    <p style="font-size:13px;color:#2e7d32;margin:0;">本次考试暂无待复核项，诊断结果可直接进入处方和练习。</p>
                </div>`;
                return;
            }
            const rows = items.map(it => {
                const ans = esc(it.answer || '（空白）');
                const ansShow = ans.length > 220 ? ans.slice(0, 220) + ' …' : ans;
                return `<div class="wb-item" style="border-color:#ffe0b2;margin-top:10px;">
                    <div class="wb-head">
                        <b style="color:#1a237e;">${esc(it.student_id)}</b>
                        <span style="color:#5c6bc0;">${esc(it.question_id)}</span>
                        <span class="wb-err" style="background:#fff3e0;color:#e65100;">${esc(it.qtype || '未知题型')}</span>
                    </div>
                    <div style="font-size:13px;color:#c62828;margin:6px 0;">原因：${esc(it.reason || '')}</div>
                    <pre style="background:#fafafa;border:1px solid #eee;border-radius:8px;padding:10px;font-size:12px;white-space:pre-wrap;word-break:break-all;max-height:120px;overflow:auto;margin:6px 0;">${ansShow}</pre>
                    <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
                        <button onclick="flowDecideReview('${it.id}','correct')">判对</button>
                        <button onclick="flowDecideReview('${it.id}','wrong')" style="background:#ef5350;">判错</button>
                        <button onclick="flowDecideReview('${it.id}','partial')" style="background:transparent;color:#ef6c00;border:1px solid #ffcc80;">部分正确</button>
                    </div>
                </div>`;
            }).join('');
            box.innerHTML = `<div class="card"><div class="card-title">③ 待复核项确认 · ${items.length} 项</div>
                <p style="font-size:13px;color:#8d6e00;margin:0 0 8px;">先确认这些题，再生成正式掌握度和处方；裁决会自动回写本次成绩单。</p>${rows}</div>`;
        }

        async function flowDecideReview(itemId, verdict) {
            if (!activeFlowSessionId) return;
            const ticket = flowContextTicket(), sessionId = activeFlowSessionId;
            let score = null;
            if (verdict === 'partial') {
                const v = prompt('请输入部分得分（0~1 之间的小数，例如 0.5）：', '0.5');
                if (v === null) return;
                score = parseFloat(v);
                if (isNaN(score) || score < 0 || score > 1) { alert('得分需为 0~1 之间的小数'); return; }
            }
            const r = await fetch(`${API_BASE}/api/review/decide`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ item_id: itemId, verdict, score, reviewer: 'teacher',
                                       merge_to_diagnosis: false, session_id: sessionId })
            });
            if (!flowContextCurrent(ticket)) return;
            if (!r.ok) { alert('裁决失败：HTTP ' + r.status); return; }
            await flowRenderReview(sessionId);
            if (!flowContextCurrent(ticket)) return;
            await flowRenderSessionDiagnosis(sessionId);
            if (!flowContextCurrent(ticket)) return;
            flowSetStep(4);
        }

async function flowRenderSessionDiagnosis(sessionId) {
            if (sessionId !== activeFlowSessionId) return null;
            const ticket = flowContextTicket(), request = ++flowDiagnosisRequest;
            const res = await fetch(`${API_BASE}/api/exam-sessions/${encodeURIComponent(sessionId)}/diagnosis`);
            if (!res.ok) return null;
            const d = await res.json();
            if (!flowContextCurrent(ticket) || request !== flowDiagnosisRequest) return null;
            activeFlowSessionStudents = (d.students || []).map(s => String(s.student_id));
            flowApplyActiveSessionStudents();
            const weak = (d.class_weak_kps || []).slice(0, 5).map(x =>
                `<li>${esc(x.kp_name)}：本次知识点平均表现 ${Math.round(x.avg_mastery * 100)}%</li>`).join('') || '<li>暂未形成可诊断的知识点数据</li>';
            const roots = (d.students || []).flatMap(s => (s.root_causes || []).slice(0, 1)
                .map(r => `${esc(s.student_id)}：${esc(r.kp_name || '待定位')}`)).slice(0, 8);
            const progress = (d.students || []).flatMap(s => (s.progress_compare || []).map(p => ({
                student_id: s.student_id, ...p
            }))).sort((a, b) => b.delta - a.delta).slice(0, 8);
            const progressHtml = progress.length
                ? `<div class="flow-sub">二次诊断与进步对比</div><div class="flow-tags">${progress.map(p => {
                    const sign = p.delta >= 0 ? '+' : '';
                    return `<span class="tag">${esc(p.student_id)} · ${esc(p.kp_name)} ${sign}${Math.round(p.delta * 100)}%（${p.practice_correct}/${p.practice_count}）</span>`;
                }).join('')}</div>`
                : '';
            flowSetStep(d.practice_total ? 5 : (d.provisional ? 3 : 4));
            // 使用统一抬头组件
            renderExamHeader(d.session, d.status, 'flow-analysis-header', `${d.student_count}人 · ${d.pending_review_total}待复核`);
            document.getElementById('flow-analysis').innerHTML = `<div class="card"><div class="card-title">④ 本次考试诊断</div>
                <p style="font-size:13px;color:${d.provisional ? '#e65100' : '#2e7d32'};">${d.provisional ? `含 ${d.pending_review_total} 项待复核，诊断为暂定结果。` : '批改结果已生成掌握度快照，可进入学习处方。'}</p>
                <div class="flow-sub">班级共性薄弱点</div><ul style="line-height:1.8;margin:6px 0;">${weak}</ul>
                ${roots.length ? `<div class="flow-sub">个人优先前置薄弱候选</div><div class="flow-tags">${roots.map(x => `<span class="tag">${x}</span>`).join('')}</div>` : ''}
                ${progressHtml}
                <div style="font-size:12px;color:#777;margin-top:10px;">考试会话：${esc(sessionId)}。复核完成后会自动刷新为正式诊断。</div></div>`;
            return d;
        }
        function flowRenderGradeSingle(sid, rep) {
            const acc = rep.accuracy != null ? Math.round(rep.accuracy * 100) : '—';
            const obj = rep.objective || {};
            const html = `<div class="card"><div class="card-title">① 自动批改结果 · 学生 ${sid}</div>
                <div class="flow-metrics">
                    <div class="flow-metric"><div class="v">${acc}%</div><div class="l">总正确率</div></div>
                    <div class="flow-metric"><div class="v">${rep.total_score != null ? rep.total_score : '—'}/${rep.max_score != null ? rep.max_score : '—'}</div><div class="l">总分</div></div>
                    <div class="flow-metric"><div class="v">${obj.correct != null ? obj.correct : 0}/${obj.count != null ? obj.count : 0}</div><div class="l">客观题对/总</div></div>
                    <div class="flow-metric"><div class="v">${(rep.needs_review || []).length}</div><div class="l">待人工复核</div></div>
                </div></div>`;
            document.getElementById('flow-grade').innerHTML = html;
        }
        function flowRenderGradeBatch(data) {
            const cs = data.class_summary || {};
            const acc = cs.avg_accuracy != null ? Math.round(cs.avg_accuracy * 100) : '—';
            const rows = (data.per_student || []).map(p => {
                const a = p.accuracy != null ? Math.round(p.accuracy * 100) + '%' : '—';
                const pq = (p.pending_qids || []).join('、');
                return `<tr><td>${p.student_id}</td><td>${p.objective_correct}/${p.objective_total}</td><td>${a}</td><td>${p.needs_review}${pq ? '（' + pq + '）' : ''}</td></tr>`;
            }).join('');
            const cw = (data.common_wrong || []).map(c => `<span class="tag">${c.question_id} · 错${c.wrong_count}人</span>`).join('');
            const cp = (data.common_pending || []).map(c => `<span class="tag">${c.question_id} · 待判${c.pending_count}人</span>`).join('');
            const prov = cs.provisional
                ? `<div style="background:#fff8e1;border:1px solid #ffe0b2;border-radius:8px;padding:9px 12px;font-size:13px;color:#8d6e00;margin:6px 0;">
                       ⚠ ${cs.needs_review_total || 0} 项未自动判分（涉及 ${cs.students_with_pending || 0} 名学生），平均正确率为<b>暂定值</b>，待复核后作准。
                   </div>` : '';
            const html = `<div class="card"><div class="card-title">① 批量自动批改 · 班级汇总</div>
                ${prov}
                <div class="flow-metrics">
                    <div class="flow-metric"><div class="v">${cs.total_students || 0}</div><div class="l">批改人数</div></div>
                    <div class="flow-metric"><div class="v">${acc}%</div><div class="l">班级平均正确率${cs.provisional ? '（暂定）' : ''}</div></div>
                    <div class="flow-metric"><div class="v">${cs.needs_review_total || 0}</div><div class="l">待人工复核</div></div>
                </div>
                <div class="flow-sub">共性错题 TOP</div><div class="flow-tags">${cw || '无'}</div>
                ${cp ? `<div class="flow-sub">待人工集中的题目（未判分，不计入正确率）</div><div class="flow-tags">${cp}</div>` : ''}
                <div class="flow-sub">逐生明细</div>
                <table class="flow-table"><thead><tr><th>学号</th><th>客观对/已判</th><th>正确率</th><th>待复核（题号）</th></tr></thead><tbody>${rows}</tbody></table>
                ${data.excel_file ? `<button class="btn-primary" data-filename="${esc(data.excel_file)}" onclick="downloadClassExcel(this.dataset.filename)">📥 导出 Excel 班级成绩单</button>` : ''}
            </div>`;
            document.getElementById('flow-grade').innerHTML = html;
        }
        async function flowRenderAnalysisSuggest(weakGroups) {
            const map = {};
            weakGroups.forEach(g => (g || []).forEach(w => {
                if (!map[w.kp_id]) map[w.kp_id] = { kp_id: w.kp_id, kp_name: w.kp_name, score: w.score, count: 0 };
                map[w.kp_id].count++;
            }));
            const list = Object.values(map).sort((a, b) => a.score - b.score).slice(0, 6);
            flowRenderAnalysis(list, false);
            await flowBuildSuggest(list);
        }
        async function flowRenderAnalysisSuggestBatch(data) {
            const ticket = flowContextTicket();
            const map = {};
            for (const p of (data.per_student || [])) {
                if (!flowContextCurrent(ticket)) return;
                try {
                    const scope = ticket.session ? `?session_id=${encodeURIComponent(ticket.session)}` : '';
                    const rr = await fetch(`${API_BASE}/api/grade/report/${encodeURIComponent(p.student_id)}${scope}`);
                    if (!flowContextCurrent(ticket)) return;
                    if (!rr.ok) continue;
                    const rep = await rr.json();
                    if (!flowContextCurrent(ticket)) return;
                    (rep.weak_kps || []).forEach(w => {
                        if (!map[w.kp_id]) map[w.kp_id] = { kp_id: w.kp_id, kp_name: w.kp_name, score: w.score, count: 0 };
                        map[w.kp_id].count++;
                    });
                } catch (e) {}
                if (!flowContextCurrent(ticket)) return;
            }
            if (!flowContextCurrent(ticket)) return;
            const list = Object.values(map).sort((a, b) => b.count - a.count).slice(0, 6);
            flowRenderAnalysis(list, true);
            await flowBuildSuggest(list);
        }

async function flowBuildSuggestFromDiagnosis(diagnosis) {
            if (!diagnosis) return;
            // 待复核阻断：有待复核题时不生成处方，提示教师先复核
            if (diagnosis.provisional || (diagnosis.pending_review_total || 0) > 0) {
                const box = document.getElementById('flow-suggest');
                box.innerHTML = `<div class="card" style="background:#fff3e0;border:1px solid #ffe0b2;">
                    <div class="card-title">⑤ 学习处方与针对性练习</div>
                    <p style="color:#e65100;padding:20px;">
                        ⚠️ 本次考试有 <b>${diagnosis.pending_review_total || 0}</b> 道题待人工复核。
                        <br>诊断结果为<b>暂定</b>，请先在「待复核项确认」中完成裁决，再生成正式处方。
                    </p>
                </div>`;
                return;
            }
            // 使用后端返回的完整 stages 结构（含 4 阶段：材料/基础/巩固/达标）
            const stages = diagnosis.stages || [];
            if (stages.length) {
                renderLearningStages(stages, 'flow-suggest', true);
            } else {
                // 兼容旧格式
                const weak = (diagnosis.class_weak_kps || []).slice(0, 6).map(w => ({
                    kp_id: w.kp_id,
                    kp_name: w.kp_name,
                    score: w.avg_mastery,
                    count: w.student_count || 0,
                }));
                await flowBuildSuggest(weak);
            }
        }

        function renderLearningStages(stages, containerId, isFlow = false) {
            const box = document.getElementById(containerId);
            if (!stages.length) {
                box.innerHTML = '<div class="card"><div class="card-title">' + (isFlow ? '⑤ 学习处方与针对性练习' : '学习任务') + '</div><p style="color:#888">暂无薄弱知识点，无需生成处方 🎉</p></div>';
                return;
            }
            const html = stages.map(s => {
                const kp = s.kp_id;
                const kpName = s.kp_name;
                const isRoot = s.is_root || rxIsPrerequisiteCandidate(s.role);
                const stgs = s.stages || [];
                const stageHtml = stgs.map((st, idx) => {
                    const isMaterial = st.type === 'material';
                    const isPracticeBasic = st.type === 'practice_basic';
                    const isPracticeAdvanced = st.type === 'practice_advanced';
                    const isPractice = isPracticeBasic || isPracticeAdvanced;
                    const isTarget = st.type === 'target';
                    const completed = st.completed ? '✅ ' : '';
                    const badge = isRoot ? '<span class="tag" style="background:#fff3e0;color:#e65100;">前置候选</span>' : '';
                    let content = '';
                    if (isMaterial) {
                        const c = st.content || {};
                        content = `<div style="font-size:13px;line-height:1.8;">
                            ${c.say ? `<p><b>💡 核心点：</b>${esc(c.say)}</p>` : ''}
                            ${c.trap ? `<p><b>⚠️ 易错陷阱：</b>${esc(c.trap)}</p>` : ''}
                            ${c.mnemonic ? `<p><b>🧠 记忆口诀：</b>${esc(c.mnemonic)}</p>` : ''}
                            ${c.demo && (c.demo.bad || c.demo.good) ? `<p><b>📝 正反例对照：</b><br>❌ ${esc(c.demo.bad || '')}<br>✅ ${esc(c.demo.good || '')}</p>` : ''}
                        </div>`;
                    } else if (isPractice) {
                        const qs = st.questions || [];
                        if (qs.length) {
                            content = qs.map(q => `
                                <div style="margin-bottom:8px;padding:8px;background:#f8f9fb;border-radius:6px;border:1px solid #e8eaf6;">
                                    <div style="display:flex;justify-content:space-between;font-size:12px;color:#666;margin-bottom:4px;">
                                        <span>【${esc(q.difficulty)}】</span>
                                        <span>${q.has_question ? '🔗 可作答' : '📝 文字题'}</span>
                                    </div>
                                    <div style="font-weight:600;font-size:13px;">${esc(q.title || q.stem || '练习题')}</div>
                                    <div style="font-size:12px;color:#555;margin-top:2px;">${esc(q.desc || '')}</div>
                                    ${q.has_question ? `<button class="btn-primary" onclick="startKeyPractice(${kp}, '${esc(q.question_id)}')" style="margin-top:6px;padding:4px 10px;font-size:12px;">开始练习</button>` : ''}
                                </div>
                            `).join('');
                        } else {
                            content = '<p style="font-size:12px;color:#888;">暂无可作答题目</p>';
                        }
                    } else if (isTarget) {
                        const pct = Math.round((st.current_mastery || 0) * 100);
                        const targetPct = Math.round((st.mastery_threshold || 0.7) * 100);
                        content = `<div style="font-size:13px;">
                            <p>本轮目标表现：<b>${targetPct}%</b>（当前 <b>${pct}%</b>）</p>
                            <div style="height:10px;background:#eee;border-radius:5px;overflow:hidden;margin-top:6px;">
                                <div style="height:100%;width:${Math.min(100, Math.round((st.current_mastery || 0) / (st.mastery_threshold || 0.7) * 100))}%;background:${st.completed ? '#43a047' : 'linear-gradient(90deg,#ef5350,#ffa726)'};transition:width .3s;"></div>
                            </div>
                            <p style="font-size:12px;color:${st.completed ? '#2e7d32' : '#e65100'};margin-top:4px;">
                                ${st.completed ? '达到本轮练习阈值' : '🔄 继续练习以达标'}
                            </p>
                        </div>`;
                    }
                    return `
                        <div class="flow-sug-card" style="margin-bottom:12px;border-left:3px solid ${idx === 0 ? '#3949ab' : (idx === 1 ? '#43a047' : (idx === 2 ? '#ffb300' : '#e53935'))};">
                            <div style="display:flex;align-items:center;gap:8px;margin-bottom:8px;">
                                <span style="background:${idx === 0 ? '#e8eaf6' : (idx === 1 ? '#e8f5e9' : (idx === 2 ? '#fff8e1' : '#ffebee'))};color:${idx === 0 ? '#3949ab' : (idx === 1 ? '#2e7d32' : (idx === 2 ? '#ef6c00' : '#c62828'))};padding:2px 8px;border-radius:10px;font-size:12px;font-weight:600;">${completed}阶段 ${idx + 1}：${esc(st.name)}</span>
                                ${badge}
                            </div>
                            ${content}
                        </div>
                    `;
                }).join('');
                return `
                    <div style="margin-bottom:16px;padding-bottom:16px;border-bottom:1px solid #eee;">
                        <div style="font-weight:700;color:#3949ab;font-size:14px;margin-bottom:8px;">#${kp} ${esc(kpName)} ${isRoot ? '<span class="tag" style="background:#fff3e0;color:#e65100;">前置薄弱候选</span>' : ''}</div>
                        ${stageHtml}
                    </div>
                `;
            }).join('');
            box.innerHTML = `<div class="card"><div class="card-title">${isFlow ? '⑤ 学习处方与针对性练习' : '学习任务'}</div>${html}</div>`;
        }

        function flowRenderAnalysis(list, byCount) {
            if (!list.length) { document.getElementById('flow-analysis').innerHTML = '<div class="card"><div class="card-title">② 学情分析</div><p style="color:#888">本次作答暂无显著薄弱知识点 🎉</p></div>'; return; }
            const items = list.map(w => {
                const pct = Math.round((w.score || 0) * 100);
                return `<div class="flow-weak">
                    <div class="flow-weak-name">#${w.kp_id} ${w.kp_name} ${byCount ? `<span class="tag">${w.count}人薄弱</span>` : `<span class="tag">掌握度 ${pct}%</span>`}</div>
                    <div class="flow-bar"><div class="flow-bar-fill" style="width:${pct}%"></div></div>
                </div>`;
            }).join('');
            document.getElementById('flow-analysis').innerHTML = `<div class="card"><div class="card-title">② 学情分析 · 薄弱知识点</div>${items}</div>`;
        }
        async function flowBuildSuggest(list) {
            const box = document.getElementById('flow-suggest');
            const ticket = flowContextTicket(), request = ++flowSuggestRequest;
            if (!list.length) { box.innerHTML = '<div class="card"><div class="card-title">③ 改进建议</div><p style="color:#888">保持当前练习节奏即可。</p></div>'; return; }
            const ids = list.map(w => w.kp_id);
            let pats = {};
            try { const r = await fetch(`${API_BASE}/api/error-patterns?kp_ids=${ids.join(',')}`); if (r.ok) pats = (await r.json()).patterns || {}; } catch (e) {}
            if (!flowContextCurrent(ticket) || request !== flowSuggestRequest) return;
            const nameMap = {}; list.forEach(w => nameMap[w.kp_id] = w.kp_name);
            const cards = ids.map(id => {
                const p = pats[id] || { errors: [{ name: '基础概念不清', desc: '回到该知识点定义与基本用法重新巩固' }], practices: [{ title: '基础概念题', difficulty: '入门', desc: '从定义与基本用法练起' }] };
                const errs = (p.errors || []).map(e => `<li><b>${e.name}</b>：${e.desc}</li>`).join('');
                const realQuestions = (p.practice_questions || []).filter(x => x.question_id);
                const pracs = realQuestions.length
                    ? realQuestions.map(x => `<li><button class="link-btn" onclick="startKeyPractice(${id}, '${esc(x.question_id)}')">处方练习 ${esc(x.question_id)}</button> ${esc(x.title || x.stem || '')}</li>`).join('')
                    : (p.practices || []).map(x => `<li>【${x.difficulty}】${x.title} — ${x.desc}</li>`).join('');
                return `<div class="flow-sug-card">
                    <div class="flow-sug-kp">#${id} ${nameMap[id] || ''}</div>
                    <div class="flow-sug-sub">常见错误模式</div><ul class="flow-sug-err">${errs}</ul>
                    <div class="flow-sug-sub">推荐练习</div><ul class="flow-sug-prac">${pracs}</ul>
                </div>`;
            }).join('');
            box.innerHTML = `<div class="card"><div class="card-title">⑤ 学习处方与针对性练习</div><div class="flow-sug-list">${cards}</div></div>`;
        }
