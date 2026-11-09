/* Extracted classic script; see FRONTEND_FLOW_GUIDE.md for load order. */
        // ====== 自动批改（新增） ======
        function esc(s) {
            return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
                return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
            });
        }
        function fmt(v) {
            return (v === null || v === undefined) ? '—' : (Math.round(v * 100) / 100).toString();
        }
        let gradeKpMap = {};

        async function loadGradeTab() {
            const res = document.getElementById('grade-result');
            if (res) res.innerHTML = '';
            loadGradeStatus();
            loadGradeBank();
            try {
                const r = await fetch(`${API_BASE}/api/kg`);
                const d = await r.json();
                gradeKpMap = {};
                (d.nodes || []).forEach(n => gradeKpMap[n.id] = n.name);
            } catch (e) { }
        }

        async function loadGradeStatus() {
            const el = document.getElementById('grade-status');
            if (!el) return;
            try {
                const r = await fetch(`${API_BASE}/api/grade/status`);
                const s = await r.json();
                const llm = s.llm_available
                    ? '<span style="color:#2e7d32;font-weight:600;font-size:14px;">● LLM 已就绪</span>'
                    : '<span style="color:#c62828;font-weight:600;font-size:14px;">● LLM 未配置（简答题/开放维度转人工）</span>';
                const pend = (s.review || {}).pending || 0;
                const srcTag = s.rubric_source === 'json'
                    ? '<span style="color:#2e7d32;font-size:12px;">（JSON 可配置）</span>'
                    : '<span style="color:#ef8f00;font-size:12px;">（内置兜底）</span>';
                el.innerHTML = `
                    <div class="stat-card"><div class="stat-value">${s.rubric.total}</div><div class="stat-label">评分维度 ${srcTag}</div></div>
                    <div class="stat-card"><div class="stat-value">${s.exam_bank.total}</div><div class="stat-label">批改题库</div></div>
                    <div class="stat-card" style="cursor:pointer;" onclick="switchTab('review')"><div class="stat-value">${pend}</div><div class="stat-label">待复核</div></div>
                    <div class="stat-card"><div class="stat-value">${llm}</div></div>`;
            } catch (e) {
                el.innerHTML = '<div style="color:#c62828;font-size:13px;">无法连接批改服务，请确认后端已启动</div>';
            }
        }

        async function loadGradeBank() {
            const el = document.getElementById('grade-bank');
            if (!el) return;
            try {
                const r = await fetch(`${API_BASE}/api/grade/bank`);
                const d = await r.json();
                const cnt = document.getElementById('grade-bank-count');
                if (cnt) cnt.textContent = `共 ${d.stats.total} 题`;
                const rows = (d.questions || []).map(q => `
                    <div style="padding:7px 10px;border-bottom:1px solid #f0f0f0;font-size:13px;">
                        <span style="font-weight:600;color:#1a237e;margin-right:8px;">${esc(q.id)}</span>
                        <span style="color:#5c6bc0;margin-right:8px;">${esc(q.type)}</span>
                        <span style="color:#999;margin-right:8px;">${esc(q.difficulty)}</span>
                        <span>${esc(q.stem)}</span>
                    </div>`).join('');
                el.innerHTML = rows || '<div style="color:#888;padding:12px;font-size:13px;">题库为空</div>';
            } catch (e) {
                el.innerHTML = '<div style="color:#c62828;padding:12px;font-size:13px;">题库加载失败</div>';
            }
        }

        function fillGradeExample() {
            document.getElementById('grade-student').value = 'S001';
            document.getElementById('grade-answers').value = [
                '{',
                '  "J002": "对",',
                '  "J001": "对",',
                '  "F002": "2",',
                '  "P001": "#include<stdio.h>\\n#define swap(x,y) {int t=x;x=y;y=t;}\\nint main(){int i,a[10],b[10];\\nfor(i=0;i<10;i++) scanf(\\"%d\\",&a[i]);\\nfor(i=0;i<10;i++) printf(\\"%d \\",a[i]);\\nreturn 0;}"',
                '}'
            ].join('\n');
        }

        async function submitGrade() {
            const sid = document.getElementById('grade-student').value.trim();
            const raw = document.getElementById('grade-answers').value.trim();
            if (!sid || !raw) { alert('请填写学生编号与作答 JSON'); return; }
            let answers;
            try { answers = JSON.parse(raw); }
            catch (e) { alert('作答 JSON 格式有误'); return; }
            const merge = document.getElementById('grade-merge').checked;
            const resEl = document.getElementById('grade-result');
            resEl.innerHTML = loadingHTML();
            try {
                const r = await fetch(`${API_BASE}/api/grade/exam`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ student_id: sid, answers: answers, submit_to_diagnosis: merge })
                });
                if (!r.ok) { resEl.innerHTML = `<div style="color:#c62828;padding:12px;">批改失败：HTTP ${r.status}</div>`; return; }
                const rep = await r.json();
                renderGradeResult(rep);
                // 闭环：批改完成后自动生成报告（增值展示，失败不阻塞批改结果）
                try {
                    const rr = await fetch(`${API_BASE}/api/grade/report/${encodeURIComponent(sid)}`);
                    if (rr.ok) renderGradeReport(await rr.json(), sid);
                } catch (e) { /* 报告生成失败仅跳过，不阻塞批改展示 */ }
            } catch (e) {
                resEl.innerHTML = `<div style="color:#c62828;padding:12px;">批改请求失败：${esc(e.message)}</div>`;
            }
        }

        function renderGradeResult(report) {
            const parts = [];
            const s = report.summary || {};
            const os = (report.objective || {}).summary || {};
            // 未判分项计数：分别统计编程/简答，供摘要区显式标出「待人工 N 题」
            const progPending = (report.programming || []).filter(p => p.pending || p.overall == null).length;
            const saPending = (report.short_answer || []).filter(x => x.pending || x.overall == null).length;

            const scr = report.screening || {};
            const sec = report.security || {};
            const scrColor = scr.verdict === 'pass' ? '#2e7d32' : (scr.verdict === 'review' ? '#ef8f00' : '#c62828');
            const scrText = { pass: '正常', review: '需复核', reject: '拒绝判分' }[scr.verdict] || '—';
            const secColor = sec.risk_level === 'safe' ? '#2e7d32' : (sec.risk_level === 'high' ? '#c62828' : '#ef8f00');
            const secText = { safe: '安全', low: '低风险', medium: '中风险', high: '高风险' }[sec.risk_level] || '—';

            parts.push(`<div class="card">
                <div class="card-title">批改结果 — ${esc(report.student_id)}</div>
                <div style="display:flex;gap:18px;flex-wrap:wrap;font-size:14px;color:#333;">
                    <div>客观题 <b>${os.correct || 0}/${os.total || 0}</b> 对${os.needs_review ? ` <span style="color:#e65100;">（待人工 ${os.needs_review}）</span>` : ''}</div>
                    <div>编程题平均 <b>${fmt(s.programming_avg)}</b>${progPending ? ` <span style="color:#e65100;">（待人工 ${progPending} 题）</span>` : ''}</div>
                    <div>简答题 <b>${s.short_answer_count || 0}</b> 题${saPending ? ` <span style="color:#e65100;">（待人工 ${saPending} 题）</span>` : ''}${report.llm_available ? '' : '·未配LLM'}</div>
                    <div>追加诊断训练证据 <b>${report.merged_to_diagnosis || 0}</b> 条</div>
                    <div>待复核 <b style="color:#e65100;cursor:pointer;" onclick="switchTab('review')">${(report.needs_review || []).length}</b> 项（已入队 ${report.enqueued_reviews || 0}）</div>
                </div>
                ${report.merged_to_diagnosis ? '<div style="font-size:13px;color:#475569;margin-top:8px;">证据已追加；模型估计须等待重建完成。本次考试的评分证据可立即查看。</div>' : ''}
                ${(os.needs_review || progPending || saPending) ? `<div style="background:#fff8e1;border:1px solid #ffe0b2;border-radius:8px;padding:8px 12px;font-size:13px;color:#8d6e00;margin-top:8px;">
                    未判分项不计入上面的正确率/均分（分母只含已判题），因此这些数字是<b>已判部分的成绩</b>；未判项已全部转入复核队列。
                </div>` : ''}
                <div style="display:flex;gap:18px;flex-wrap:wrap;font-size:13px;margin-top:8px;padding-top:8px;border-top:1px dashed #eee;">
                    <div>卷面体检：<b style="color:${scrColor};">${scrText}</b>（空白 ${scr.blank_count || 0}/${scr.total || 0}，无意义 ${scr.nonanswer_count || 0}，空白率 ${Math.round((scr.blank_ratio || 0) * 100)}%）</div>
                    <div>内容安全：<b style="color:${secColor};">${secText}</b>（命中 ${sec.flagged_count || 0} 项）</div>
                </div>
            </div>`);

            // 安全命中明细（高风险项已不参与自动判分/入库）
            if ((sec.flagged || []).length) {
                const rows = sec.flagged.map(f => {
                    const flags = (f.flags || []).map(x =>
                        `<span class="wb-err" style="background:#ffebee;color:#c62828;margin-right:6px;">${esc(x.desc)}</span>`).join('');
                    return `<div style="padding:7px 0;border-bottom:1px solid #f4f4f4;font-size:13px;">
                        <b style="color:#1a237e;">${esc(f.question_id)}</b>　${flags}
                        ${(f.flags || [])[0] && (f.flags || [])[0].snippet ? `<div style="color:#888;font-size:12px;margin-top:3px;">片段：${esc((f.flags || [])[0].snippet)}</div>` : ''}
                    </div>`;
                }).join('');
                parts.push(`<div class="card"><div class="card-title" style="color:#c62828;">内容安全命中（${sec.flagged.length}）</div>${rows}</div>`);
            }

            const objRows = ((report.objective || {}).results || []).map(r => {
                const mark = r.needs_review ? '<span style="color:#ef8f00;">待人工</span>'
                    : (r.correct === 1 ? '<span style="color:#2e7d32;">✓ 对</span>' : '<span style="color:#c62828;">✗ 错</span>');
                return `<div style="display:flex;gap:10px;padding:6px 0;border-bottom:1px solid #f4f4f4;font-size:13px;">
                    <span style="width:64px;font-weight:600;color:#1a237e;">${esc(r.question_id)}</span>
                    <span style="width:110px;color:#5c6bc0;">${esc(r.qtype)}</span>
                    <span style="flex:1;">${esc(r.given)}</span>
                    <span style="flex:1;color:#666;">${esc(r.expected)}</span>
                    <span style="width:64px;">${mark}</span>
                    <span style="width:80px;">${r.score} / ${r.max_score}</span>
                </div>`;
            }).join('');
            parts.push(`<div class="card"><div class="card-title">客观题判分</div>
                <div style="display:flex;gap:10px;padding:6px 0;border-bottom:2px solid #ddd;font-size:12px;color:#999;font-weight:600;">
                    <span style="width:64px;">题号</span><span style="width:110px;">题型</span>
                    <span style="flex:1;">作答</span><span style="flex:1;">标准</span>
                    <span style="width:64px;">判定</span><span style="width:80px;">得分</span>
                </div>
                ${objRows || '<div style="color:#888;padding:10px;font-size:13px;">无客观题作答</div>'}</div>`);

            if ((report.programming || []).length) {
                const ph = report.programming.map(p => {
                    const weak = ((p.summary && p.summary.weak_dimensions) || []).map(w =>
                        `<div style="font-size:12px;color:#c62828;margin-top:2px;">${esc(w.name)} ${fmt(w.score)}：${esc((w.issues || []).join('；'))}</div>`).join('');
                    const sb = p.sandbox || {};
                    const sandboxText = sb.executed || sb.enabled ? `隔离测试：${sb.passed_cases}/${sb.total_cases} 通过` : `隔离测试未执行：${esc(sb.reason || '代码沙箱未启用')}`;
                    const dimEvidence = Object.values(p.dimensions || {}).map(d => `<tr><td>${esc(d.name || d.dim_id)}</td><td>${fmt(d.score)}</td><td>${esc(d.method || '—')}${d.approximated ? '（近似）' : ''}</td><td>${esc(d.note || (d.issues || []).join('；') || '—')}</td></tr>`).join('');
                    const caseEvidence = (sb.case_results || []).map(c => `<tr><td>隐藏用例 ${c.number}</td><td style="color:${c.passed ? '#2e7d32' : '#c62828'};">${c.passed ? '通过' : '失败'}</td><td>${esc(c.failure_type || '—')}</td></tr>`).join('');
                    const evidence = (dimEvidence || caseEvidence || sb.compile_stderr) ? `<details style="margin-top:8px;"><summary style="cursor:pointer;color:#3949ab;font-size:12px;">查看得分依据与执行证据</summary>${dimEvidence ? `<table style="width:100%;margin-top:7px;border-collapse:collapse;font-size:12px;"><thead><tr><th>评分维度</th><th>得分</th><th>依据</th><th>说明</th></tr></thead><tbody>${dimEvidence}</tbody></table>` : ''}${caseEvidence ? `<table style="width:100%;margin-top:7px;border-collapse:collapse;font-size:12px;"><thead><tr><th>测试</th><th>结果</th><th>失败类型</th></tr></thead><tbody>${caseEvidence}</tbody></table><div style="font-size:12px;color:#667085;margin-top:4px;">为保证题目有效性，隐藏用例的输入与输出不展示。</div>` : ''}${sb.compile_stderr ? `<div style="margin-top:7px;font-size:12px;color:#c62828;"><b>编译器输出：</b><pre style="white-space:pre-wrap;max-height:180px;overflow:auto;">${esc(sb.compile_stderr)}</pre></div>` : ''}</details>` : '';
                    return `<div style="padding:9px 0;border-bottom:1px solid #f0f0f0;">
                        <div style="display:flex;justify-content:space-between;">
                            <span style="font-weight:600;color:#1a237e;">${esc(p.question_id)}</span>
                            ${(p.pending || p.overall == null)
                                ? `<span style="color:#e65100;">待人工（${esc(p.note || '未获得有效维度评分')}）</span>`
                                : `<span>综合 <b>${fmt(p.overall)}</b>（${p.summary ? p.summary.scored_dims : 0} 维度）</span>`}
                        </div>
                        <div style="font-size:12px;color:${sb.enabled ? (sb.passed ? '#2e7d32' : '#c62828') : '#888'};margin-top:3px;">${sandboxText}</div>
                        ${p.provisional_overall != null ? `<div style="font-size:12px;color:#e65100;">已评分维度参考：${fmt(p.provisional_overall)}（待复核，不计正式成绩）</div>` : ''}
                        ${(p.pending || p.overall == null) ? weak : (weak || '<div style="font-size:12px;color:#888;margin-top:2px;">未发现明显薄弱维度</div>')}
                        ${evidence}
                    </div>`;
                }).join('');
                parts.push(`<div class="card"><div class="card-title">编程题（维度级判分）</div>${ph}</div>`);
            }

            if ((report.short_answer || []).length) {
                const sa = report.short_answer.map(x =>
                    `<div style="padding:8px 0;border-bottom:1px solid #f0f0f0;font-size:13px;">
                        <b>${esc(x.question_id)}</b>
                        ${(x.pending || x.overall == null) ? `<span style="color:#c62828;">待人工（${esc(x.note || '')}）</span>` : `正式得分 <b>${fmt(x.overall)}</b>`}
                        ${x.provisional_overall != null ? `<div style="color:#e65100;">已评分维度参考：${fmt(x.provisional_overall)}（待复核）</div>` : ''}
                        ${Object.values(x.dimensions || {}).map(dim => `<div>${esc(dim.name || dim.dim_id)}：${fmt(dim.score)} · ${esc(dim.note || (dim.issues || []).join('；'))}</div>`).join('')}
                    </div>`).join('');
                parts.push(`<div class="card"><div class="card-title">简答题</div>${sa}</div>`);
            }

            const km = Object.entries(report.kp_mastery || {});
            if (km.length) {
                const kpRows = km.map(([kp, v]) => {
                    const pct = Math.round((v.score || 0) * 100);
                    const color = pct >= 70 ? '#2e7d32' : (pct >= 50 ? '#ef8f00' : '#c62828');
                    return `<div style="margin:8px 0;">
                        <div style="display:flex;justify-content:space-between;font-size:13px;">
                            <span>${gradeKpMap[kp] || '知识点 ' + kp}</span>
                            <span style="color:${color};font-weight:600;">${pct}%</span>
                        </div>
                        <div style="height:8px;background:#eee;border-radius:4px;margin-top:3px;">
                            <div style="height:100%;width:${pct}%;background:${color};border-radius:4px;"></div>
                        </div>
                    </div>`;
                }).join('');
                parts.push(`<div class="card"><div class="card-title">本次已评分知识点表现（薄弱点线索）</div>${kpRows}</div>`);
            }

            if ((report.needs_review || []).length) {
                const nr = report.needs_review.map(n =>
                    `<div style="font-size:13px;padding:4px 0;">${esc(n.question_id)}（${esc(n.qtype || '')}） — ${esc(n.reason || '')}</div>`).join('');
                parts.push(`<div class="card">
                    <div class="card-title" style="color:#c62828;display:flex;justify-content:space-between;align-items:center;">
                        <span>待人工复核（${report.needs_review.length}）</span>
                        <button onclick="switchTab('review')" style="background:transparent;color:#5c6bc0;border:1px solid #c5cae9;font-weight:normal;">去复核队列处理</button>
                    </div>${nr}</div>`);
            }

            document.getElementById('grade-result').innerHTML = parts.join('');
            if (window.LiveLesson) window.LiveLesson.resultControls(report, document.getElementById('grade-result'));
        }

        let __openGradeSid = null;   // 记录当前打开的个人报告学号，供复核回写后原地刷新

        function renderGradeReport(report, sid) {
            __openGradeSid = sid;
            const total = report.total_score, max = report.max_score, acc = report.accuracy;
            const weak = (report.weak_kps || []).map(w => {
                const pct = Math.round((w.score || 0) * 100);
                const color = pct >= 70 ? '#2e7d32' : (pct >= 50 ? '#ef8f00' : '#c62828');
                return `<div style="margin:6px 0;">
                    <div style="display:flex;justify-content:space-between;font-size:13px;">
                        <span>${esc(w.kp_name)}</span><span style="color:${color};font-weight:600;">${pct}%</span></div>
                    <div style="height:7px;background:#eee;border-radius:4px;margin-top:3px;">
                        <div style="height:100%;width:${pct}%;background:${color};border-radius:4px;"></div></div>
                </div>`;
            }).join('') || '<div style="color:#888;font-size:13px;">本次作答未定位到薄弱知识点</div>';
            const nr = (report.needs_review || []).length;
            const prov = report.provisional;
            const prog = report.programming || {}, sa = report.short_answer || {};
            const pendingHint = prov
                ? `<div style="background:#fff8e1;border:1px solid #ffe0b2;border-radius:8px;padding:9px 12px;font-size:13px;color:#8d6e00;margin:6px 0;">
                       ⚠ 本卷有 ${report.pending_total || nr} 项未自动判分，总分与正确率为<b>暂定值</b>（未判分项已计入满分基数，不会被"漏掉"而抬高比例）。
                       复核后才是最终成绩。
                   </div>`
                : '';
            const sandboxEvidence = (prog.items || []).map(x => { const s = x.sandbox || {}; const failures = (s.failure_types || []).join('、'); return `<div style="font-size:12px;margin-top:3px;"><b>${esc(x.question_id || '')}</b>：${s.enabled ? `隐藏测试 ${s.passed_cases || 0}/${s.total_cases || 0} 通过${failures ? `；失败类型：${esc(failures)}` : ''}` : esc(s.reason || '未启用动态测试')}</div>`; }).join('');
            const card = `<div class="card" style="border:2px solid #1a237e;background:#fbfcff;">
                <div class="card-title" style="display:flex;justify-content:space-between;align-items:center;">
                    <span>📋 批改报告（自动生成）</span>
                    <span style="font-size:12px;color:#888;">${esc(report.generated_at || '')}</span>
                </div>
                ${pendingHint}
                <div style="display:flex;gap:18px;flex-wrap:wrap;font-size:14px;margin:6px 0;">
                    <div>总分${prov ? '<span style="color:#e65100;">（暂定）</span>' : ''} <b>${fmt(total)} / ${fmt(max)}</b></div>
                    <div>综合正确率${prov ? '<span style="color:#e65100;">（暂定）</span>' : ''} <b>${acc != null ? Math.round(acc * 100) + '%' : '—'}</b></div>
                    <div>客观题 <b>${report.objective.correct}/${report.objective.count}</b></div>
                    <div>编程题均分 <b>${fmt(prog.score)}</b>（已判 ${prog.scored || 0}/${prog.count || 0} 题）</div>
                    <div>简答题 <b>${fmt(sa.score)}</b>（已判 ${sa.scored || 0}/${sa.count || 0} 题）</div>
                    <div style="cursor:pointer;" onclick="switchTab('review')">待人工复核 <b style="color:#e65100;">${nr}</b> 项 →</div>
                </div>
                <div style="font-weight:600;font-size:13px;margin-top:8px;">失分知识点定位</div>
                ${weak}
                ${sandboxEvidence ? `<div style="font-weight:600;font-size:13px;margin-top:10px;">动态测试证据</div>${sandboxEvidence}` : ''}
                <button onclick="exportGradeReport('${esc(sid)}')" style="margin-top:10px;background:#1a237e;color:#fff;border:none;padding:8px 14px;border-radius:6px;cursor:pointer;">导出报告(HTML)</button>
            </div>`;
            document.getElementById('grade-result').insertAdjacentHTML('beforeend', card);
        }

        async function exportGradeReportFromButton(button) {
            if (button.disabled) return;
            button.disabled = true;
            const text = button.textContent;
            button.textContent = '正在生成报告…';
            try { await exportGradeReport(button.dataset.studentId); }
            finally { button.disabled = false; button.textContent = text; }
        }

        async function exportGradeReport(sid) {
            const sessionId = activeFlowSessionId;
            try {
                const query = new URLSearchParams({fmt: 'html'});
                if (sessionId) query.set('session_id', sessionId);
                const r = await fetch(`${API_BASE}/api/grade/report/${encodeURIComponent(sid)}?${query}`);
                const d = await r.json();
                if (!r.ok) throw new Error(d.detail || '报告生成失败');
                const filename = (d.html_path || '').split(/[\\/]/).pop();
                if (!filename && !d.download_url) throw new Error('报告未提供下载地址');
                const downloadQuery = new URLSearchParams({file: filename || ''});
                if (sessionId) downloadQuery.set('session_id', sessionId);
                const downloadURL = d.download_url ? new URL(d.download_url, API_BASE).href : `${API_BASE}/api/grade/download?${downloadQuery}`;
                await authenticatedDownload(downloadURL, filename || '个人批改报告.html');
            } catch (e) { alert('导出失败：' + e.message); }
        }

        // ====== 批量导入全班答题卡（CSV -> 后台逐题批改 -> 班级汇总） ======
        // 必须走后台任务：简答题要串行等 LLM（单份超时 60s），40 人班最坏可挂数十分钟，
        // 任何同步请求都会先超时、而服务端仍在跑并陆续落库 —— 前端看到失败、数据却已变。
        const BATCH_POLL_MS = 900;
        const BATCH_POLL_MAX = 2000;   // 2000 × 0.9s ≈ 30 分钟上限，超时停止轮询（任务不中断）

        // 提交后台批改任务并轮询到结束。返回最终 result；失败抛 Error。
        // onProgress(job) 可选，用于渲染进度（提交后与每次进度更新各调用一次）。
        async function runBatchJob(csvText, merge, onProgress, sessionId = null, firstOnly = false) {
            const form = new FormData();
            form.append('file', new Blob([csvText], {type:'text/csv;charset=utf-8'}), 'answers.csv');
            form.append('submit_to_diagnosis', String(!!merge));
            form.append('first_only', String(!!firstOnly));
            if (sessionId) form.append('session_id', sessionId);
            const r = await fetch(`${API_BASE}/api/grade/batch`, {
                method: 'POST',
                body: form
            });
            if (!r.ok) {
                let msg = 'HTTP ' + r.status;
                try { msg = (await r.json()).detail || msg; } catch (e) { }
                throw new Error(msg);
            }
            const job = await r.json();
            if (onProgress) onProgress(job);
            let lastDone = -1;
            for (let i = 0; i < BATCH_POLL_MAX; i++) {
                await new Promise(res => setTimeout(res, BATCH_POLL_MS));
                let st;
                try {
                    const sr = await fetch(`${API_BASE}/api/grade/batch/status/${encodeURIComponent(job.job_id)}`);
                    if (!sr.ok) throw new Error(`任务查询失败（HTTP ${sr.status}），任务可能已过期，请重新提交`);
                    st = await sr.json();
                } catch (e) {
                    if (e && e.message && e.message.indexOf('任务查询失败') === 0) throw e;
                    continue;   // 轮询期间偶发网络抖动不中断，下一次继续
                }
                if ((st.done || 0) !== lastDone) {
                    lastDone = st.done || 0;
                    if (onProgress) onProgress(st);
                }
                if (st.finished) {
                    if (st.status === 'failed') throw new Error(st.error || st.message || '批改失败');
                    return st.result || {};
                }
            }
            throw new Error('任务仍在服务端后台运行，本页已停止轮询；稍后可到「复核队列」查看结果');
        }

        async function submitBatch() {
            const fileInput = document.getElementById('batch-file');
            if (!fileInput.files.length) { alert('请先选择答题卡 CSV 文件'); return; }
            const text = await fileInput.files[0].text();
            const merge = document.getElementById('batch-merge').checked;
            const el = document.getElementById('batch-result');
            el.innerHTML = loadingHTML();
            try {
                const result = await runBatchJob(text, merge, renderBatchProgress);
                renderBatchResult(result);
                loadGradeStatus();   // 待复核计数已变化，同步刷新顶部统计
            } catch (e) {
                el.innerHTML = `<div style="color:#c62828;padding:12px;">批量批改失败：${esc(e.message)}</div>`;
            }
        }

        function renderBatchProgress(job) {
            const el = document.getElementById('batch-result');
            if (!el) return;
            const total = job.total || 0, done = job.done || 0;
            const pct = total ? Math.round(done / total * 100) : 0;
            el.innerHTML = `
                <div class="card" style="border:2px solid #1a237e;background:#fbfcff;">
                    <div class="card-title">⏳ 正在批改（${done} / ${total || '?'}）</div>
                    <div style="height:10px;background:#e8eaf6;border-radius:5px;overflow:hidden;">
                        <div style="width:${pct}%;height:100%;background:#1a237e;transition:width .3s;"></div>
                    </div>
                    <div style="font-size:13px;color:#666;margin-top:8px;">${esc(job.message || '批改中…')}</div>
                    <div style="font-size:12px;color:#999;margin-top:4px;">批改在服务端后台进行，可以切到其他标签页继续操作，回来即可看到结果。</div>
                </div>`;
        }

        function renderBatchResult(d) {
            const cs = d.class_summary || {};
            const pendingTotal = cs.needs_review_total || 0;
            const rows = (d.per_student || []).map(s => {
                const pq = s.pending_qids || [];
                const pendingTxt = s.needs_review
                    ? `待人工 ${s.needs_review}${pq.length ? '：' + esc(pq.join('、')) : ''}`
                    : '—';
                return `
                <div style="display:flex;gap:10px;padding:6px 0;border-bottom:1px solid #f4f4f4;font-size:13px;align-items:center;">
                    <span style="width:90px;font-weight:600;color:#1a237e;">${esc(s.student_id)}</span>
                    <span style="width:70px;">${s.objective_correct}/${s.objective_total}${s.objective_unscored ? '<span style="color:#e65100;">+' + s.objective_unscored + '</span>' : ''}</span>
                    <span style="width:80px;">${s.accuracy != null ? Math.round(s.accuracy * 100) + '%' : '—'}</span>
                    <span style="width:230px;color:#e65100;">${pendingTxt}</span>
                    <span style="flex:1;"><button onclick="switchTab('grade');openStudentGradeReport('${esc(s.student_id)}')" style="background:transparent;color:#5c6bc0;border:1px solid #c5cae9;font-size:12px;padding:2px 8px;cursor:pointer;">查看个人报告</button></span>
                </div>`;
            }).join('');
            const cw = (d.common_wrong || []).map(c =>
                `<span class="q-diff" style="margin-right:6px;display:inline-block;">${esc(c.question_id)} 错${c.wrong_count}（${Math.round(c.rate * 100)}%）</span>`).join('') || '无';
            const cp = (d.common_pending || []).map(c =>
                `<span class="q-diff" style="margin-right:6px;display:inline-block;background:#fff3e0;color:#e65100;">${esc(c.question_id)} 待判${c.pending_count}（${Math.round(c.rate * 100)}%）</span>`).join('');
            const provisional = cs.provisional
                ? `<div style="background:#fff8e1;border:1px solid #ffe0b2;border-radius:8px;padding:10px 12px;font-size:13px;color:#8d6e00;margin:8px 0;">
                       ⚠ 本次有 ${pendingTotal} 项未自动判分，涉及 ${cs.students_with_pending || 0} 名学生，平均正确率与个人总分均为<b>暂定值</b>。
                       待人工裁决后才是最终成绩，请到复核队列处理。
                   </div>`
                : '';
            const excelWarn = (!d.excel_file && d.excel_error)
                ? `<div style="font-size:12px;color:#c62828;margin-top:4px;">Excel 成绩单生成失败：${esc(d.excel_error)}</div>`
                : '';
            const html = `
            <div class="card" style="border:2px solid #1a237e;background:#fbfcff;">
                <div class="card-title">📊 班级批改汇总（${cs.total_students} 人${cs.skipped_rows ? '，跳过 ' + cs.skipped_rows + ' 行' : ''}）</div>
                ${provisional}
                <div style="display:flex;gap:18px;flex-wrap:wrap;font-size:14px;margin:6px 0;align-items:center;">
                    <div>平均正确率${cs.provisional ? '<span style="color:#e65100;">（暂定）</span>' : ''} <b>${cs.avg_accuracy != null ? Math.round(cs.avg_accuracy * 100) + '%' : '—'}</b></div>
                    <div style="cursor:pointer;" onclick="switchTab('review')">待人工复核 <b style="color:#e65100;">${pendingTotal}</b> 项 →</div>
                    <button onclick="switchTab('creport')" style="background:#1a237e;color:#fff;border:none;padding:6px 12px;border-radius:6px;cursor:pointer;">查看完整班级教学报告</button>
                    ${d.excel_file ? `<button onclick="downloadClassExcel('${esc(d.excel_file)}')" style="background:#2e7d32;color:#fff;border:none;padding:6px 12px;border-radius:6px;cursor:pointer;">📥 导出 Excel 班级成绩单</button>` : ''}
                </div>
                ${excelWarn}
                <div style="font-weight:600;font-size:13px;margin-top:8px;">共性错题 TOP（本次批改）</div>
                <div style="margin:6px 0;">${cw}</div>
                ${cp ? `<div style="font-weight:600;font-size:13px;margin-top:8px;">待人工集中的题目（未判分，不计入正确率）</div>
                <div style="margin:6px 0;">${cp}</div>` : ''}
            </div>
            <div class="card">
                <div class="card-title">逐生批改明细（${d.per_student ? d.per_student.length : 0}）</div>
                <div style="display:flex;gap:10px;padding:6px 0;border-bottom:2px solid #ddd;font-size:12px;color:#999;font-weight:600;">
                    <span style="width:90px;">学号</span><span style="width:70px;">对/已判</span><span style="width:80px;">正确率</span><span style="width:230px;">待人工（题号）</span><span style="flex:1;">操作</span>
                </div>
                ${rows || '<div style="color:#888;padding:10px;">无批改记录</div>'}
            </div>`;
            document.getElementById('batch-result').innerHTML = html;
        }

        async function downloadClassExcel(fname) {
            try { await authenticatedDownload(`${API_BASE}/api/grade/download?file=${encodeURIComponent(fname)}`, fname.split(/[\\/]/).pop()); }
            catch (error) { alert(error.message); }
        }

        async function openStudentGradeReport(sid) {
            try {
                const r = await fetch(`${API_BASE}/api/grade/report/${encodeURIComponent(sid)}`);
                if (!r.ok) { alert('该学生暂无批改报告'); return; }
                renderGradeReport(await r.json(), sid);
                const el = document.getElementById('grade-result');
                if (el) el.scrollIntoView({ behavior: 'smooth' });
            } catch (e) { alert('查看个人报告失败：' + e.message); }
        }

        function downloadGradeTemplate() {
            const header = 'student_id,Q001,Q002,Q003,Q004,Q005';
            const sample = 'S001,A,B,C,D,A\nS002,A,A,C,D,B\nS003,B,B,C,A,A';
            const blob = new Blob([header + '\n' + sample], { type: 'text/csv;charset=utf-8' });
            const a = document.createElement('a');
            a.href = URL.createObjectURL(blob);
            a.download = '答题卡模板.csv';
            a.click();
            URL.revokeObjectURL(a.href);
        }

        // ====== 复核队列（人机协同最小闭环） ======
        async function loadReviewTab() {
            const statEl = document.getElementById('review-status');
            const listEl = document.getElementById('review-list');
            if (statEl) statEl.innerHTML = loadingHTML();
            if (listEl) listEl.innerHTML = '';
            try {
                const r = await fetch(`${API_BASE}/api/review/queue?status=pending`);
                const d = await r.json();
                const s = d.stats || {};
                if (statEl) {
                    statEl.innerHTML = `
                        <div class="stat-card"><div class="stat-value">${s.pending || 0}</div><div class="stat-label">待复核</div></div>
                        <div class="stat-card"><div class="stat-value">${s.resolved || 0}</div><div class="stat-label">已裁决</div></div>
                        <div class="stat-card"><div class="stat-value">${(s.total || 0)}</div><div class="stat-label">队列总数</div></div>`;
                }
                renderReviewQueue(d.items || []);
            } catch (e) {
                if (statEl) statEl.innerHTML = `<div style="color:#c62828;font-size:13px;">无法连接服务，请确认后端已启动</div>`;
            }
        }

        function renderReviewQueue(items) {
            const el = document.getElementById('review-list');
            if (!el) return;
            if (!items.length) {
                el.innerHTML = `<div style="padding:20px;color:#888;font-size:13px;">队列为空 —— 没有需要人工复核的题项。</div>`;
                return;
            }
            el.innerHTML = items.map(it => {
                const ans = esc(it.answer || '（空白）');
                const ansShow = ans.length > 400 ? ans.slice(0, 400) + ' …' : ans;
                return `<div class="wb-item" style="border-color:#ffe0b2;">
                    <div class="wb-head">
                        <b style="color:#1a237e;">${esc(it.student_id)}</b>
                        <span style="color:#5c6bc0;">${esc(it.question_id)}</span>
                        <span class="wb-err" style="background:#fff3e0;color:#e65100;">${esc(it.qtype || '未知题型')}</span>
                        <span class="wb-time">${esc(it.created_at || '')}</span>
                    </div>
                    <div style="font-size:13px;color:#c62828;margin:6px 0;">原因：${esc(it.reason || '')}</div>
                    <pre style="background:#fafafa;border:1px solid #eee;border-radius:8px;padding:10px;font-size:12px;white-space:pre-wrap;word-break:break-all;max-height:180px;overflow:auto;margin:6px 0;">${ansShow}</pre>
                    <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
                        <button onclick="decideReview('${it.id}','correct')">判对</button>
                        <button onclick="decideReview('${it.id}','wrong')" style="background:#ef5350;">判错</button>
                        <button onclick="decideReview('${it.id}','partial')" style="background:transparent;color:#ef6c00;border:1px solid #ffcc80;">部分正确</button>
                        <span style="font-size:12px;color:#999;">裁决后自动刷新队列</span>
                    </div>
                </div>`;
            }).join('');
        }

        async function decideReview(itemId, verdict) {
            let score = null;
            if (verdict === 'partial') {
                const v = prompt('请输入部分得分（0~1 之间的小数，例如 0.5）：', '0.5');
                if (v === null) return;
                score = parseFloat(v);
                if (isNaN(score) || score < 0 || score > 1) { alert('得分需为 0~1 之间的小数'); return; }
            }
            const mergeEl = document.getElementById('review-merge');
            const merge = !!(mergeEl && mergeEl.checked);
            try {
                const r = await fetch(`${API_BASE}/api/review/decide`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ item_id: itemId, verdict: verdict, score: score,
                                           reviewer: 'teacher', merge_to_diagnosis: merge })
                });
                if (!r.ok) { alert('裁决失败：HTTP ' + r.status); return; }
                const d = await r.json();
                // 裁决已回写成绩单：同步刷新顶部统计；若该学生个人报告正打开，原地刷新，
                // 否则报告仍显示旧总分与「暂定」标记，教师会以为裁决没生效（闭环断点）。
                if (d.grade_updated) {
                    if (typeof loadGradeStatus === 'function') loadGradeStatus();
                    const sid = d.item && d.item.student_id;
                    if (__openGradeSid != null && sid != null && String(__openGradeSid) === String(sid)) {
                        try {
                            const rr = await fetch(`${API_BASE}/api/grade/report/${encodeURIComponent(sid)}`);
                            if (rr.ok) {
                                 const gEl = document.getElementById('grade-result');
                                 if (gEl) gEl.innerHTML = '';
                                 renderGradeReport(await rr.json(), sid);
                            }
                        } catch (e) { /* 个人报告刷新失败不影响裁决结果 */ }
                    }
                }
                loadReviewTab();
            } catch (e) {
                alert('裁决请求失败：' + e.message);
            }
        }
