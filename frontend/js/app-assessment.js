/* Extracted classic script; see FRONTEND_FLOW_GUIDE.md for load order. */
        // ====== 教师端：作业布置 ======
        // ====== 智能组卷（T1 图谱联动） ======
        async function loadAutoPaper() {
            // 确保知识点名称表可用
            if (!kgState || !kgState.nodes) {
                try {
                    const r = await fetch(`${API_BASE}/api/kg`);
                    kgState = await r.json();
                } catch (e) { }
            }
            document.getElementById('ap-msg').textContent = '';
            document.getElementById('ap-paper-card').style.display = 'none';
        }

        function apKgName(kpId) {
            if (kgState && kgState.nodes) {
                const n = kgState.nodes.find(x => x.id === kpId);
                if (n) return n.name;
            }
            return 'kp' + kpId;
        }

        async function previewAutoPaper() {
            const sid = document.getElementById('ap-student').value.trim();
            const count = parseInt(document.getElementById('ap-count').value || '10', 10);
            const diff = document.getElementById('ap-diff').value;
            const publish = document.getElementById('ap-publish').checked;
            const title = document.getElementById('ap-title').value.trim();
            const msg = document.getElementById('ap-msg');
            const weakEl = document.getElementById('ap-weak');
            const card = document.getElementById('ap-paper-card');
            msg.textContent = '';
            if (publish && !title) { msg.style.color = '#d32f2f'; msg.textContent = '发布作业需先填写标题'; return; }
            const payload = {
                student_id: sid ? parseInt(sid.replace(/[^0-9]/g, ''), 10) : null,
                count: isNaN(count) ? 10 : count,
                difficulty_pref: diff || null,
                publish,
                title
            };
            try {
                msg.style.color = '#5c6bc0'; msg.textContent = '组卷中...';
                const r = await fetch(`${API_BASE}/api/auto-paper`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify(payload)
                });
                const d = await r.json();
                if (!r.ok) { msg.style.color = '#d32f2f'; msg.textContent = '组卷失败：' + (d.detail || r.status); return; }

                const wk = d.weak_kp || [];
                weakEl.innerHTML = wk.length
                    ? `<b style="color:#1a237e;">命中薄弱点（${wk.length}）：</b>` + wk.map(k =>
                        `${esc(k.kp_name || ('kp' + k.kp_id))} <span style="color:#999;">${k.mastery != null ? Math.round(k.mastery * 100) + '%' : ''}</span>`).join('、')
                    : `<span style="color:#999;">未指定学生或该生无显著薄弱点，已按全库难度阶梯补足。</span>`;

                const list = document.getElementById('ap-paper-list');
                document.getElementById('ap-paper-count').textContent = d.questions.length;
                document.getElementById('ap-strategy').textContent = d.strategy || '';
                card.style.display = 'block';
                if (!d.questions.length) {
                    list.innerHTML = emptyHTML('题库无可抽题目');
                } else {
                    const diffMap = { '入门': 'easy', '进阶': 'mid', '挑战': 'hard' };
                    list.innerHTML = d.questions.map((q, i) => {
                        const opts = q.options || {};
                        const optHtml = Object.keys(opts).map(k =>
                            `<div class="q-opt" style="cursor:default;"><span class="q-opt-letter">${esc(k)}</span><span>${esc(opts[k])}</span></div>`).join('');
                        const ep = (q.error_patterns || []).filter(Boolean);
                        const dcls = diffMap[q.difficulty] || 'easy';
                        return `
                        <div class="q-card" style="margin-bottom:14px;">
                            <div class="q-meta">
                                <span class="q-badge">第 ${i + 1} 题</span>
                                <span class="q-badge">${esc(apKgName(q.kp_id))}</span>
                                <span class="q-badge diff-${dcls}">${esc(q.difficulty)}</span>
                            </div>
                            <div class="q-stem">${esc(q.stem)}</div>
                            <div style="display:flex;flex-direction:column;gap:8px;margin-top:12px;">${optHtml}</div>
                            ${ep.length ? `<div style="margin-top:10px;font-size:12px;color:#c62828;">易错点：${ep.map(esc).join('、')}</div>` : ''}
                        </div>`;
                    }).join('');
                }

                if (publish && d.homework_id) {
                    msg.style.color = '#2e7d32';
                    msg.textContent = `✓ 已发布作业 ${d.homework_id}（${d.homework_title}，${d.questions.length} 题）`;
                } else {
                    msg.style.color = '#2e7d32';
                    msg.textContent = `✓ 预览成功，共 ${d.questions.length} 题`;
                }
            } catch (e) {
                msg.style.color = '#d32f2f'; msg.textContent = '请求失败：' + e.message;
            }
        }

        async function loadHomeworkTeacher() {
            const qList = document.getElementById('hw-question-list');
            if (!qList.dataset.loaded) {
                qList.innerHTML = loadingHTML();
                try {
                    const res = await fetch(`${API_BASE}/api/questions/all`);
                    if (!res.ok) throw new Error('HTTP ' + res.status);
                    const data = await res.json();
                    document.getElementById('hw-q-count').textContent = data.total;
                    qList.innerHTML = data.questions.map(q => `
                        <label class="kp-item" style="cursor:pointer;">
                            <span><input type="checkbox" value="${q.id}" style="margin-right:8px;accent-color:#1a237e;">${q.id} · ${q.stem.slice(0, 32)}${q.stem.length > 32 ? '…' : ''}</span>
                            <span class="kp-chapter">kp${q.kp_id} · ${q.difficulty}</span>
                        </label>`).join('');
                    qList.dataset.loaded = '1';
                } catch (e) {
                    // 不能停在 loadingHTML()，否则页面会一直显示「加载中...」
                    qList.innerHTML = '<div style="color:#c62828;font-size:13px;">题库加载失败，请确认后端已启动（默认 http://127.0.0.1:8001）</div>';
                    document.getElementById('hw-q-count').textContent = '0';
                    throw e;
                }
            }
            const res2 = await fetch(`${API_BASE}/api/homework/list`);
            const data2 = await res2.json();
            document.getElementById('hw-list').innerHTML = data2.homeworks.length === 0
                ? emptyHTML('还没有布置过作业')
                : data2.homeworks.map(h => `
                    <div class="kp-item">
                        <span><b>${h.title}</b> <span class="kp-chapter">${h.id} · ${h.question_count} 题 · 截止 ${h.deadline || '无'}</span></span>
                        <span>已交 ${h.submitted}/${h.total_students} 人${h.avg_score !== null ? ` · 平均 ${h.avg_score} 分` : ''}</span>
                    </div>`).join('');
        }

        async function createHomework() {
            const title = document.getElementById('hw-title').value.trim();
            const deadline = document.getElementById('hw-deadline').value;
            const ids = [...document.querySelectorAll('#hw-question-list input:checked')].map(c => c.value);
            const msg = document.getElementById('hw-create-msg');
            if (!title) { msg.style.color = '#d32f2f'; msg.textContent = '先填作业标题'; return; }
            if (!ids.length) { msg.style.color = '#d32f2f'; msg.textContent = '至少勾一道题'; return; }
            const res = await fetch(`${API_BASE}/api/homework`, {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ title, question_ids: ids, deadline })
            });
            const data = await res.json();
            msg.style.color = '#2e7d32';
            msg.textContent = `✓ 已发布 ${data.id}（${data.question_count} 题）`;
            document.getElementById('hw-title').value = '';
            document.querySelectorAll('#hw-question-list input:checked').forEach(c => c.checked = false);
            const loaded = document.getElementById('hw-question-list').dataset.loaded;
            await loadHomeworkTeacher();
            document.getElementById('hw-question-list').dataset.loaded = loaded;
        }

        // ====== 学生端：我的作业 ======
        async function loadHomeworkStudent() {
            await fillStudentSelect('myhw-student');
            const sid = document.getElementById('myhw-student').value;
            if (!sid) return;
            const list = document.getElementById('myhw-list');
            list.innerHTML = loadingHTML();
            const res = await fetch(`${API_BASE}/api/homework/pending/${sid}`);
            const data = await res.json();
            let html = '';
            if (data.pending.length) {
                html += '<div class="card-title" style="margin-top:6px;">待完成</div>' + data.pending.map(h => `
                    <div class="wb-item" style="border-color:#e3e8f5;">
                        <div class="wb-head">
                            <b>${h.title}</b>
                            <span class="q-badge">${h.question_count} 题</span>
                            <span class="wb-time">截止 ${h.deadline || '无'}</span>
                            <button onclick="startHomework('${h.id}')">去做</button>
                        </div>
                    </div>`).join('');
            }
            if (data.done.length) {
                html += '<div class="card-title" style="margin-top:16px;">已完成</div>' + data.done.map(h => `
                    <div class="kp-item">
                        <span>${h.title}</span>
                        <span style="color:#2e7d32;font-weight:600;">${h.score}/${h.total} 分 · ${h.submitted_at.slice(0, 16)}</span>
                    </div>`).join('');
            }
            if (!html) html = emptyHTML('暂无作业，等老师布置');
            list.innerHTML = html;
            document.getElementById('myhw-do').innerHTML = '';
        }

        let hwCurrent = null;
        let hwStartTime = 0;
        async function startHomework(hwId) {
            const sid = document.getElementById('myhw-student').value;
            const res = await fetch(`${API_BASE}/api/homework/${hwId}?student_id=${encodeURIComponent(sid)}`);
            if (!res.ok) { alert('作业加载失败：请确认该作业已分配给你。'); return; }
            hwCurrent = await res.json();
            hwStartTime = Date.now();
            const area = document.getElementById('myhw-do');
            area.innerHTML = `
                <div class="card" style="margin-top:16px;">
                    <div class="card-title">${hwCurrent.title}（${hwCurrent.question_ids.length} 题）</div>
                    ${hwCurrent.questions.map((q, i) => `
                        <div style="margin-bottom:18px;">
                            <div class="q-stem">${i + 1}. ${q.stem}</div>
                            ${Object.entries(q.options).map(([k, v]) => `
                                <div class="q-opt" data-q="${q.id}" data-key="${k}" onclick="hwSelect(this)">
                                    <span class="q-opt-letter">${k}</span><span>${v}</span>
                                </div>`).join('')}
                        </div>`).join('')}
                    <button onclick="submitHomework()">提交作业</button>
                    <div id="hw-result"></div>
                </div>`;
            area.scrollIntoView({ behavior: 'smooth' });
        }

        function hwSelect(el) {
            document.querySelectorAll(`.q-opt[data-q="${el.dataset.q}"]`).forEach(o => o.classList.remove('selected'));
            el.classList.add('selected');
        }

        async function submitHomework() {
            const answers = {};
            document.querySelectorAll('#myhw-do .q-opt.selected').forEach(o => { answers[o.dataset.q] = o.dataset.key; });
            const unanswered = hwCurrent.question_ids.length - Object.keys(answers).length;
            if (unanswered > 0) { alert(`还有 ${unanswered} 题没作答`); return; }
            const sid = document.getElementById('myhw-student').value;
            const res = await fetch(`${API_BASE}/api/homework/${hwCurrent.id}/submit`, {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    student_id: sid, answers,
                    duration_sec: Math.max(1, Math.round((Date.now() - hwStartTime) / 1000))
                })
            });
            const data = await res.json();
            data.results.forEach(r => {
                document.querySelectorAll(`.q-opt[data-q="${r.question_id}"]`).forEach(o => {
                    if (o.dataset.key === r.correct_answer) o.classList.add('correct');
                    else if (o.classList.contains('selected') && !r.correct) o.classList.add('wrong');
                });
            });
            document.getElementById('hw-result').innerHTML = `
                <div class="q-result ${data.score === data.total ? 'ok' : 'no'}" style="margin-top:14px;">
                    <b>得分：${data.score}/${data.total}</b>
                    <div style="margin-top:6px;">做错的题已自动进入错题本，可去「错题本」重做。</div>
                    <div style="margin-top:9px;font-size:13px;">${data.total && data.score / data.total >= 0.7 ? '本轮已达到复测条件：可用新题确认是否真正掌握。' : '建议先查看错题解析，再完成一轮新题复测。'}</div>
                    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:9px;"><button type="button" onclick="startHomeworkRecheck()">开始复测（新题）</button><button type="button" onclick="gotoTab('progress')">查看学习进步</button></div>
                </div>`;
            setTimeout(loadHomeworkStudent, 2200);
        }

        function startHomeworkRecheck() {
            const first = hwCurrent && hwCurrent.questions && hwCurrent.questions[0];
            if (!first || !first.kp_id) { alert('该作业没有可用于复测的知识点。'); return; }
            goPractice(first.kp_id);
        }

        // ==================== 期末考试（学生端）：逐题作答 → 交卷批改 → 考点处方 ====================
        // 与「答卷批改」的区别：那条链路面向系统内题库的答题卡 CSV；
        // 这里使用独立试卷（含单选、多空填空、编程），逐题作答后一键交卷。
        let fePaper = null;          // 当前试卷题面（后端已剔除答案与参考代码）
        const feAnswers = {};        // {题号: 作答}；单选=字母，填空=按空顺序数组，编程=源码文本
        let feOwner = null, feRevision = 0, feListRequest = 0, feSubmissionPending = false, fePrescriptionRequest = 0;
        function resetExamState() {
            feRevision++; fePrescriptionRequest++;
            fePaper = null; feOwner = null; feSubmissionPending = false;
            Object.keys(feAnswers).forEach(k => delete feAnswers[k]);
            const area = document.getElementById('fe-area'); if (area) area.innerHTML = '';
        }
        function resetAssessmentState() {
            resetExamState(); feListRequest++;
            hwCurrent = null; hwStartTime = 0;
            for (const id of ['fe-area', 'myhw-do', 'myhw-list']) {
                const area = document.getElementById(id); if (area) area.innerHTML = '';
            }
            const papers = document.getElementById('fe-paper');
            if (papers) { papers.removeAttribute('data-filled'); papers.innerHTML = '<option value="">请选择试卷</option>'; }
        }
        function examOwnerMatches(owner = feOwner) {
            const sid = document.getElementById('fe-student')?.value;
            return Boolean(owner && owner.account === currentAuthContext() && owner.student === sid &&
                (localStorage.getItem('c_edu_role') !== 'student' || sid === localStorage.getItem('c_edu_user_id')));
        }
        function examStillCurrent(owner, revision) {
            return revision === feRevision && owner === feOwner && examOwnerMatches(owner);
        }

        async function initFinexam() {
            const sel = document.getElementById('fe-paper');
            const account = currentAuthContext(), request = ++feListRequest;
            // 学生名单取不到时试卷同样取不到，先把占位文案改掉，
            // 否则下拉框会永久停在静态的「加载中...」，用户会以为还在加载
            const paperFail = () => { if (sel) sel.innerHTML = '<option value="">试卷列表加载失败</option>'; };
            try {
                await fillStudentSelect('fe-student');
            } catch (e) {
                if (account !== currentAuthContext() || request !== feListRequest) return;
                paperFail();
                throw e;   // 交给 guard 渲染区块级错误态
            }
            if (account !== currentAuthContext() || request !== feListRequest) return;
            if (!sel || sel.dataset.filled === '1') return;
            try {
                const res = await fetch(`${API_BASE}/api/papers`);
                if (!res.ok) throw new Error('HTTP ' + res.status);
                const data = await res.json();
                if (account !== currentAuthContext() || request !== feListRequest) return;
                const list = data.papers || [];
                sel.innerHTML = list.length
                    ? list.map(p => `<option value="${esc(p.paper_id)}">${esc(p.title)}（${p.complete_count}/${p.question_count} 题可批）</option>`).join('')
                    : '<option value="">暂无试卷</option>';
            } catch (e) {
                if (account !== currentAuthContext() || request !== feListRequest) return;
                paperFail();
                document.getElementById('fe-area').innerHTML = errorHTML('试卷列表加载失败：' + e.message);
                return;
            }
            sel.dataset.filled = '1';
        }

        async function startExam() {
            const area = document.getElementById('fe-area');
            const pid = document.getElementById('fe-paper').value;
            if (!pid) { area.innerHTML = emptyHTML('暂无可用试卷'); return; }
            const owner = {account:currentAuthContext(), student:document.getElementById('fe-student').value};
            if (!examOwnerMatches(owner) || !localStorage.getItem('c_edu_token') || !owner.student) {
                area.innerHTML = errorHTML('请先登录并选择作答学生。'); return;
            }
            const revision = ++feRevision;
            fePaper = null; feOwner = owner; feSubmissionPending = false; fePrescriptionRequest++;
            Object.keys(feAnswers).forEach(k => delete feAnswers[k]);
            area.innerHTML = loadingHTML();
            try {
                const res = await fetch(`${API_BASE}/api/paper/${encodeURIComponent(pid)}`);
                if (!res.ok) throw new Error('HTTP ' + res.status);
                const paper = await res.json();
                if (!examStillCurrent(owner, revision)) return;
                fePaper = paper;
            } catch (e) {
                if (!examStillCurrent(owner, revision)) return;
                area.innerHTML = errorHTML('试卷加载失败：' + e.message);
                return;
            }
            Object.keys(feAnswers).forEach(k => delete feAnswers[k]);
            area.innerHTML = renderExamSheet(fePaper);
            feProgress();
            area.scrollIntoView({ behavior: 'smooth', block: 'start' });
        }

        function renderExamSheet(paper) {
            let html = `<div class="card">
                <div class="card-title">${esc(paper.title)}</div>
                <div class="fe-meta">共 ${paper.question_count} 题，可批改 <b>${paper.complete_count}</b> 题。
                ${paper.incomplete_nos?.length ? '题面不全的题目暂停批改，不计入总分。' : ''}</div>
            </div>`;
            (paper.sections || []).forEach(sec => {
                html += `<div class="fe-sec">${esc(sec.title)}</div>`;
                (sec.question_nos || []).forEach(no => {
                    const q = (paper.questions || []).find(x => x.no === no);
                    if (q) html += renderExamQuestion(q);
                });
            });
            html += `<div class="fe-actions">
                <button class="btn-primary" id="fe-submit" onclick="submitExam()">交卷批改</button>
                <span class="fe-meta" id="fe-progress"></span>
            </div><div id="fe-result"></div>`;
            return html;
        }

        function renderExamQuestion(q) {
            const badges = `<span class="q-badge">${esc(q.type_label)}</span>` +
                (q.score != null ? `<span class="q-badge">${q.score} 分</span>` : '') +
                (q.kp_name ? `<span class="q-badge">${esc(q.kp_name)}</span>` : '');
            if (!q.complete) {
                return `<div class="fe-q blank" id="feq-${q.no}">
                    <div class="fe-q-head"><span class="fe-no">第 ${q.no} 题</span>${badges}
                        <span class="q-badge" style="background:#fff3e0;color:#ef6c00;">题面不全 · 暂停批改</span></div>
                    <div class="fe-stem" style="color:#999;">${esc(q.stem || '')}</div>
                    <div class="fe-verdict hold">题面信息不完整，本题不计入总分。</div>
                </div>`;
            }
            let body = '';
            if (q.type === 'choice') {
                body = Object.entries(q.options || {}).map(([k, v]) =>
                    `<div class="q-opt" data-no="${q.no}" data-key="${k}" onclick="fePick(this)">
                        <span class="q-opt-letter">${k}</span><span>${esc(v)}</span></div>`).join('');
            } else if (q.type === 'fill') {
                body = Array.from({ length: q.blank_count || 1 }, (_, i) =>
                    `<div class="fe-fill-row"><span style="min-width:56px;">第 ${i + 1} 空</span>
                        <input type="text" data-no="${q.no}" data-blank="${i}" oninput="feFill(this)" placeholder="填写答案" /></div>`).join('');
            } else {
                body = `<textarea class="fe-code" data-no="${q.no}" oninput="feCode(this)" placeholder="在此粘贴你的 C 语言代码"></textarea>`;
            }
            return `<div class="fe-q" id="feq-${q.no}">
                <div class="fe-q-head"><span class="fe-no">第 ${q.no} 题</span>${badges}</div>
                <div class="fe-stem">${esc(q.stem)}</div>
                <div style="margin-top:10px;">${body}</div>
            </div>`;
        }

        function fePick(el) {
            if (!fePaper || !examOwnerMatches()) return;
            const no = el.dataset.no;
            document.querySelectorAll(`.q-opt[data-no="${no}"]`).forEach(o => o.classList.remove('selected'));
            el.classList.add('selected');
            feAnswers[no] = el.dataset.key;
            feProgress();
        }

        function feFill(el) {
            if (!fePaper || !examOwnerMatches()) return;
            const no = el.dataset.no;
            const arr = Array.isArray(feAnswers[no]) ? feAnswers[no] : [];
            arr[parseInt(el.dataset.blank, 10)] = el.value;
            feAnswers[no] = arr;
            feProgress();
        }

        function feCode(el) {
            if (!fePaper || !examOwnerMatches()) return;
            feAnswers[el.dataset.no] = el.value;
            feProgress();
        }

        function feProgress() {
            const el = document.getElementById('fe-progress');
            if (!el || !fePaper) return;
            const gradable = (fePaper.questions || []).filter(q => q.complete);
            const done = gradable.filter(q => {
                const a = feAnswers[String(q.no)];
                if (a == null) return false;
                return Array.isArray(a) ? a.some(x => String(x || '').trim()) : String(a).trim() !== '';
            }).length;
            el.textContent = `已作答 ${done}/${gradable.length} 题`;
        }

        async function submitExam() {
            if (!fePaper || feSubmissionPending) return;
            if (!examOwnerMatches()) {
                resetExamState();
                document.getElementById('fe-area').innerHTML = errorHTML('账号或作答学生已变更，请重新开始答题。'); return;
            }
            const owner = feOwner, revision = feRevision, paperId = fePaper.paper_id;
            const btn = document.getElementById('fe-submit');
            const resEl = document.getElementById('fe-result');
            if (btn) { btn.disabled = true; btn.textContent = '批改中…'; }
            feSubmissionPending = true;
            resEl.innerHTML = loadingHTML();
            const sid = document.getElementById('fe-student').value;
            let data;
            try {
                const r = await fetch(`${API_BASE}/api/paper/${encodeURIComponent(paperId)}/submit`, {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ student_id: sid, answers: feAnswers })
                });
                if (!r.ok) throw new Error('HTTP ' + r.status);
                data = await r.json();
                if (!examStillCurrent(owner, revision)) return;
            } catch (e) {
                if (!examStillCurrent(owner, revision)) return;
                resEl.innerHTML = errorHTML('交卷失败：' + e.message);
                if (btn) { btn.disabled = false; btn.textContent = '交卷批改'; }
                return;
            } finally {
                if (revision === feRevision) feSubmissionPending = false;
                if (examStillCurrent(owner, revision) && btn) btn.disabled = false;
            }
            if (btn) btn.textContent = '重新交卷';
            renderExamResult(data);
        }

        function renderExamResult(r) {
            const p = v => (v == null ? '待复核' : (v * 100).toFixed(0) + '%');
            const amount = v => v == null ? '待复核' : Math.round(v * 100) / 100;
            // 1) 逐题回填结论
            (r.items || []).forEach(it => {
                const box = document.getElementById('feq-' + it.no);
                if (!box || !it.complete) return;
                box.classList.remove('right', 'wrong');
                box.querySelectorAll('.fe-verdict').forEach(verdict => verdict.remove());
                if (!it.pending) box.classList.add(it.correct ? 'right' : 'wrong');
                let verdict;
                if (it.pending) {
                    verdict = `<div class="fe-verdict hold">⏳ ${esc(it.note || '待人工复核')}</div>`;
                } else if (it.correct) {
                    verdict = `<div class="fe-verdict ok">✓ 正确　得分 ${it.score}/${it.max}</div>`;
                } else {
                    const exp = it.type === 'fill'
                        ? (it.blanks || []).map(b => `第${b.blank}空：${b.accepted.join(' 或 ')}`).join('；')
                        : (it.expected || '');
                    verdict = `<div class="fe-verdict no">✗ ${esc(it.note || '错误')}　得分 ${it.score}/${it.max}` +
                        (exp ? `<br>参考答案：<b>${esc(exp)}</b>` : '') + `</div>`;
                }
                box.insertAdjacentHTML('beforeend', verdict);
            });
            // 2) 汇总卡片
            const secRows = (r.by_section || []).map(b =>
                `<tr><td>${esc(b.title)}</td><td>${b.question_count} 题</td>
                 <td>${amount(b.got)}/${b.full}</td>
                 <td>${p(b.accuracy)}</td></tr>`).join('');
            const kpRows = (r.kp_summary || []).map(k => {
                const pc = k.mastery == null ? null : Math.round(k.mastery * 100);
                const color = k.weak ? '#c62828' : '#2e7d32';
                return `<tr>
                    <td>${esc(k.kp_name || '')}</td>
                    <td style="color:#888;font-size:12px;">${esc(k.chapter || '')}</td>
                    <td>${amount(k.got)}/${k.full}</td>
                    <td>${pc == null ? '待复核' : `<span class="fe-bar"><span class="fe-bar-fill" style="width:${pc}%;background:${color};"></span></span> ${pc}%`}</td>
                    <td>${pc == null ? '待复核' : k.weak ? '<b style="color:#c62828;">薄弱</b>' : '达标'}</td>
                    <td style="font-size:12px;color:#666;">第 ${(k.question_nos || []).join('、')} 题</td>
                </tr>`;
            }).join('');
            const skipped = (r.skipped || []);
            const resEl = document.getElementById('fe-result');
            resEl.innerHTML = `<div class="card" style="margin-top:16px;">
                <div class="card-title">交卷结果</div>
                <div class="stats-row">
                    <div class="stat-card"><div class="stat-value">${amount(r.score.got)}</div><div class="stat-label">得分 / ${r.score.full}</div></div>
                    <div class="stat-card"><div class="stat-value">${p(r.score.accuracy)}</div><div class="stat-label">卷面正确率</div></div>
                    <div class="stat-card"><div class="stat-value">${(r.weak_kps || []).length}</div><div class="stat-label">薄弱知识点</div></div>
                    <div class="stat-card"><div class="stat-value">${skipped.length}</div><div class="stat-label">题面缺失未判</div></div>
                </div>
                <table class="fe-kp-table"><tr><th>大题</th><th>题量</th><th>得分</th><th>正确率</th></tr>${secRows}</table>
                <div class="card-title" style="margin-top:16px;font-size:14px;">已判题知识点表现</div>
                ${(r.pending_nos || []).length ? '<p style="font-size:13px;color:#8d6e00;">待复核题暂不计入知识点判定；请按题号核对原答卷，已判分值只覆盖确认项目。</p>' : ''}
                <table class="fe-kp-table"><tr><th>知识点</th><th>章节</th><th>得分</th><th>掌握度</th><th>判定</th><th>涉及题号</th></tr>${kpRows}</table>
                <div class="fe-actions"><button class="btn-primary" onclick="loadExamPrescription()">查看本次考试处方</button></div>
                ${skipped.length ? `<div class="fe-verdict hold" style="margin-top:12px;">题面不全未判分：第 ${skipped.map(s => s.no).join('、')} 题（未计入总分）</div>` : ''}
                ${(r.pending_nos || []).length ? `<div class="fe-verdict hold">待人工复核：第 ${r.pending_nos.join('、')} 题</div>` : ''}
            </div><div id="fe-rx"></div>`;
            resEl.scrollIntoView({ behavior: 'smooth', block: 'start' });
        }

        async function loadExamPrescription() {
            if (!fePaper || !examOwnerMatches()) return;
            const owner = feOwner, revision = feRevision, request = ++fePrescriptionRequest, paperId = fePaper.paper_id;
            const el = document.getElementById('fe-rx');
            const sid = document.getElementById('fe-student').value;
            el.innerHTML = loadingHTML();
            let rx;
            try {
                const res = await fetch(`${API_BASE}/api/paper/${encodeURIComponent(paperId)}/prescription/${encodeURIComponent(sid)}`);
                if (!res.ok) throw new Error('HTTP ' + res.status);
                rx = await res.json();
                if (!examStillCurrent(owner, revision) || request !== fePrescriptionRequest) return;
            } catch (e) {
                if (!examStillCurrent(owner, revision) || request !== fePrescriptionRequest) return;
                el.innerHTML = errorHTML('处方生成失败：' + e.message);
                return;
            }
            // 判定口径与后端一致：本卷该知识点得分率 < 60%（utils/paper_bank.py WEAK_THRESHOLD）
            const TH = 0.60;
            const sm = rx.summary || {};
            // 已达标数可直接由既有字段推出：可判知识点数 − 薄弱数（不新增接口字段）
            const metCount = (sm.scored_kp_count != null && sm.total_weak != null)
                ? Math.max(0, sm.scored_kp_count - sm.total_weak) : null;
            const dxHTML = rxDiagnosisHTML(rx.diagnosis, {
                threshold: TH,
                rootIds: rxRootIds(rx.stages),
                showQuestionNos: true,   // 该接口带"本次涉及题号"，直接挂在章节行上
                rubric: `本卷该知识点得分率 < ${rxPct(TH)} 记为薄弱，分重度 / 中度 / 轻度三档`,
                source: rx.source || '本次考试批改结果',
                metCount,
            });
            const skipped = rx.skipped || [];
            el.innerHTML = `
                <div class="rx-sheet rx-pad">
                    <div class="rx-sheet-head">
                        <div style="display:flex;align-items:center;gap:12px;">
                            <div class="rx-stamp">Rx</div>
                            <div>
                                <div class="rx-title">本次考试处方</div>
                                <div class="rx-sub">${esc(rx.title || '')} · 学生 ${esc(rx.student_id)} · ${esc(rx.generated_at || '')}</div>
                            </div>
                        </div>
                    </div>
                    <div class="rx-body">
                        <div class="rx-section">
                            <div class="rx-label">诊断 Dx · 按严重度排序</div>
                            ${dxHTML || emptyHTML('本次考试未发现薄弱知识点')}
                        </div>
                        <div class="rx-section">
                            <div class="rx-label">处方 R · 按前置关系分阶段</div>
                            ${rxStagesHTML(rx.stages) || emptyHTML('本次考试未生成分阶段路径')}
                        </div>
                    </div>
                    <div class="rx-foot">
                        ${(rx.notes || []).map(n => `<div>${esc(n)}</div>`).join('')}
                        ${skipped.length ? `<div style="margin-top:6px;">题面不全未判分：第 ${skipped.map(x => x.no).join('、')} 题（未计入总分）</div>` : ''}
                    </div>
                </div>`;
        }

        // ====== 教师端：教学报告 ======
        async function loadClassReport() {
            const body = document.getElementById('creport-body');
            body.innerHTML = loadingHTML();
            const res = await fetch(`${API_BASE}/api/class-report`);
            const data = await res.json();
            document.getElementById('creport-time').textContent = `生成于 ${data.generated_at}`;
            const pct = v => (v * 100).toFixed(0) + '%';

            body.innerHTML = `
                <div class="stats-row">
                    <div class="stat-card"><div class="stat-value">${data.total_students}</div><div class="stat-label">学生总数</div></div>
                    <div class="stat-card"><div class="stat-value">${pct(data.class_avg_mastery)}</div><div class="stat-label">班级平均掌握度</div></div>
                    <div class="stat-card"><div class="stat-value">${data.total_practice}</div><div class="stat-label">累计做题数</div></div>
                    <div class="stat-card strong"><div class="stat-value">${data.active_students}</div><div class="stat-label">练习活跃学生</div></div>
                </div>

                <div class="card">
                    <div class="card-title">共性薄弱知识点 TOP5（班级平均最低）</div>
                    ${data.weak_kps.map(w => `
                        <div class="kp-item">
                            <span>${w.kp_name} <span class="kp-chapter">${w.chapter}</span></span>
                            <span style="color:${masteryColor(w.avg_mastery)};font-weight:600;">${pct(w.avg_mastery)}</span>
                        </div>`).join('')}
                </div>

                <div class="card">
                    <div class="card-title">共性错题 TOP5（练习 + 批改记录）</div>
                    ${data.common_wrong.length === 0 ? '<p style="color:#888;font-size:13px;">学生还没有练习记录，做题后会自动统计。</p>' :
                    data.common_wrong.map(w => `
                        <div class="wb-item">
                            <div class="wb-head">
                                <span class="q-badge">${w.question_id}</span>
                                <span class="wb-err">${w.error_pattern || '高频错题'}</span>
                                <span class="wb-time" style="color:#c62828;">${w.wrong_count} 人次做错</span>
                            </div>
                            <div style="font-size:13px;color:#555;margin-top:8px;">${w.stem.slice(0, 60)}${w.stem.length > 60 ? '…' : ''}</div>
                            <div style="font-size:12px;color:#999;margin-top:4px;">知识点：${w.kp_name} · ${w.difficulty}</div>
                        </div>`).join('')}
                </div>

                <div class="card">
                    <div class="card-title">教学重点建议</div>
                    ${data.suggestions.map(s => `
                        <div style="padding:12px 16px;background:#fff8e1;border-left:4px solid #f9a825;border-radius:8px;margin-bottom:10px;">
                            <b>${s.kp_name}</b>（班级平均 ${pct(s.avg_mastery)}）
                            <div style="font-size:13px;color:#666;margin-top:4px;">${s.text}</div>
                        </div>`).join('')}
                </div>`;
        }

        // ====== 薄弱溯源 ======
        async function loadTraceSelect() {
            // 复用通用填充；选中/切换学生即出前置薄弱候选溯源，不必再点「薄弱溯源」
            await fillStudentSelect('trace-select', loadTrace);
        }

        function masteryColor(m) {
            if (m > 0.6) return '#43a047';
            if (m >= 0.4) return '#ffb300';
            // 薄弱区间红色渐变：掌握度越低颜色越深
            const t = Math.max(0, Math.min(1, (0.4 - m) / 0.4));
            const r = 229 + Math.round(t * (183 - 229));
            const g = 57 + Math.round(t * (28 - 57));
            const b = 53 + Math.round(t * (28 - 53));
            return `rgb(${r},${g},${b})`;
        }

        async function loadTrace() {
            const select = document.getElementById('trace-select');
            const sid = select.value, owner = currentAuthContext();
            const current = () => owner === currentAuthContext() && sid === select.value;
            document.getElementById('root-cause-list').innerHTML = loadingHTML();
            document.getElementById('learning-path-list').textContent = '';
            echarts.getInstanceByDom(document.getElementById('chart-trace-dag'))?.clear();
            if (!sid) {
                document.getElementById('root-cause-list').innerHTML =
                    emptyHTML('暂无学生数据，请先到"导入导出"页上传成绩单');
                return;
            }
            try {
                const [rcRes, lpRes] = await Promise.all([
                    fetch(`${API_BASE}/api/root-cause/${sid}`),
                    fetch(`${API_BASE}/api/learning-path/${sid}`)
                ]);
                const rc = await rcRes.json();
                const lp = await lpRes.json();
                if (!current()) return;
                if (!rcRes.ok || !lpRes.ok) throw new Error(rc.detail || lp.detail || '溯源请求失败');
                renderRootCauses(rc);
                renderTraceDAG(lp);
                renderLearningPath(lp);
            } catch (e) {
                if (current()) document.getElementById('root-cause-list').innerHTML = errorHTML(e.message);
            }
        }

        function renderRootCauses(data) {
            const list = document.getElementById('root-cause-list');
            if (data.total_weak === 0) {
                list.innerHTML = '<div class="path-empty">当前没有低于薄弱阈值的知识点。</div>';
                return;
            }
            if (data.roots.length === 0) {
                list.innerHTML = `<div class="path-empty">共 ${data.total_weak} 个薄弱点，但未检测到孤立前置薄弱候选（薄弱点之间相互依赖）。</div>`;
                return;
            }
            list.innerHTML = `<p style="font-size:13px;color:#888;margin-bottom:12px;">
                共定位到 <b style="color:#c62828;">${data.root_count}</b> 个前置薄弱候选，涉及 ${data.total_weak} 个薄弱知识点。点击"前置关联链"查看关联路径。</p>` +
                data.roots.map((r, i) => `
                <div class="root-card">
                    <div class="root-header">
                        <div class="root-icon">${i + 1}</div>
                        <div>
                            <div class="root-name">${r.kp_name}</div>
                            <div style="display:flex;gap:6px;margin-top:4px;">
                                <span class="root-chapter">${r.chapter}</span>
                                <span class="root-impact">关联 ${r.impact} 个薄弱点</span>
                            </div>
                        </div>
                        <div class="root-mastery">
                            <span style="font-size:12px;color:#888;">掌握度</span>
                            <div class="mastery-bar"><div class="mastery-fill" style="width:${(r.mastery*100).toFixed(0)}%;background:#e53935"></div></div>
                            <div class="mastery-text" style="color:#e53935">${(r.mastery*100).toFixed(0)}%</div>
                        </div>
                        <button class="root-toggle" onclick="toggleChain(${i})">前置关联链 ▾</button>
                    </div>
                    <div class="chain-box" id="chain-${i}">
                        <div class="chain-title">与此前置候选关联的薄弱知识点：</div>
                        ${r.impacted_weak_kps.map(w => `
                            <div class="chain-row">
                                <span class="chain-node">${r.kp_name}</span>
                                ${w.chain_names ? w.chain_names.slice(1).map(n => `<span class="chain-arrow">→</span><span class="chain-node ${n === w.kp_name ? 'leaf' : ''}">${n}</span>`).join('') : ''}
                                <span style="font-size:12px;color:#888;margin-left:8px;">掌握度 ${(w.mastery*100).toFixed(0)}%</span>
                            </div>`).join('')}
                    </div>
                </div>`).join('');
        }

        function toggleChain(idx) {
            document.getElementById('chain-' + idx).classList.toggle('open');
        }

        function renderTraceDAG(lp) {
            const chart = chartOf('chart-trace-dag');
            if (!lp.graph || lp.graph.nodes.length === 0) {
                chart.clear();
                chart.setOption({ title: { text: '无薄弱知识点，无前置关联链', left: 'center', top: 'center' } });
                return;
            }
            const nodes = lp.graph.nodes;
            const edges = lp.graph.edges;
            // 每节点影响数（沿诱导子图可达的后继数）→ 符号大小
            const impact = {};
            nodes.forEach(n => impact[n.id] = 0);
            const adj = {};
            nodes.forEach(n => adj[n.id] = []);
            edges.forEach(e => adj[e.source].push(e.target));
            function countReach(u, seen) {
                seen.add(u);
                let c = 0;
                adj[u].forEach(v => {
                    if (!seen.has(v)) { c += 1 + countReach(v, seen); }
                });
                return c;
            }
            nodes.forEach(n => { impact[n.id] = countReach(n.id, new Set()); });
            // 拓扑层 → x 坐标；同层按序号 → y 坐标
            const byLayer = {};
            nodes.forEach(n => { (byLayer[n.layer] = byLayer[n.layer] || []).push(n); });
            const layers = Object.keys(byLayer).map(Number).sort((a, b) => a - b);
            const gapX = 210, gapY = 64;
            const graphNodes = [];
            layers.forEach((ly, li) => {
                const layerNodes = byLayer[ly].sort((a, b) => a.id - b.id);
                const startY = -((layerNodes.length - 1) * gapY) / 2;
                layerNodes.forEach((n, ni) => {
                    graphNodes.push({
                        id: String(n.id),
                        name: n.name,
                        x: li * gapX,
                        y: startY + ni * gapY,
                        symbolSize: 16 + Math.min(14, impact[n.id] * 4),
                        itemStyle: {
                            color: masteryColor(n.mastery),
                            borderColor: n.is_root ? '#c62828' : '#fff',
                            borderWidth: n.is_root ? 3 : 1.5
                        },
                        label: { show: true, fontSize: 10 },
                        tooltip: {
                            formatter: `<b>${n.name}</b><br/>掌握度：${(n.mastery*100).toFixed(1)}%<br/>` +
                                       `关联薄弱点：${impact[n.id]}<br/>${n.is_root ? '⚠ 前置薄弱候选' : ''}`
                        }
                    });
                });
            });
            chart.setOption({
                tooltip: {},
                animationDurationUpdate: 500,
                series: [{
                    type: 'graph',
                    layout: 'none',
                    data: graphNodes,
                    links: edges.map(e => ({
                        source: String(e.source), target: String(e.target),
                        lineStyle: { color: '#bdbdbd', width: 1.5, curveness: 0.15 }
                    })),
                    roam: true,
                    draggable: true,
                    label: { show: true, fontSize: 10, color: '#333' },
                    edgeSymbol: ['none', 'arrow'],
                    edgeSymbolSize: 8,
                    lineStyle: { opacity: 0.8 },
                    emphasis: { focus: 'adjacency', lineStyle: { width: 3 } }
                }]
            });
        }

        function renderLearningPath(lp) {
            const list = document.getElementById('learning-path-list');
            if (lp.total_steps === 0) {
                list.innerHTML = '<div class="path-empty">🎉 该学生没有薄弱知识点，无需学习路径。</div>';
                return;
            }
            list.innerHTML = `<p style="font-size:13px;color:#888;margin-bottom:12px;">
                <b style="color:#c62828;">${lp.root_count}</b> 个前置薄弱候选需优先巩固，共 <b>${lp.total_steps}</b> 步复习路径（严格按前置依赖排序）。</p>` +
                `<div class="path-steps">` + lp.path.map(p => `
                <div class="path-step">
                    <div class="step-node">
                        <div class="step-circle ${rxIsPrerequisiteCandidate(p.role) ? 'root' : ''}">${p.step}</div>
                        <div class="step-name">${p.kp_name}</div>
                        <div class="step-meta">${p.chapter} · 掌握度 ${(p.mastery*100).toFixed(0)}%</div>
                        <div class="step-role ${rxIsPrerequisiteCandidate(p.role) ? 'root' : 'normal'}">${p.role}</div>
                    </div>
                </div>`).join(`<div class="step-arrow">➜</div>`) + `</div>`;
        }

        // ====== 成绩导入草稿（教师导入 → 管理员审核发布） ======
        let uploadPollTimer = null;
        let publishingDraftId = null;

        async function uploadFile(input) {
            const file = input.files[0];
            if (!file) return;
            input.value = '';
            const formData = new FormData();
            formData.append('file', file);
            const resDiv = document.getElementById('upload-result');
            document.getElementById('upload-progress').style.display = 'none';
            resDiv.innerHTML = '<div style="font-size:13px;color:#5c6bc0;">正在解析并校验数据...</div>';
            try {
                const res = await fetch(`${API_BASE}/api/upload`, { method: 'POST', body: formData });
                const data = await res.json().catch(() => ({}));
                if (!res.ok) {
                    showUploadError(resDiv, data.detail || data.message || '上传失败');
                    return;
                }
                const warnings = data.warnings || [];
                const tip = warnings.length
                    ? `<div style="margin-top:6px;font-size:12px;color:#8a5a00;">校验提醒 ${warnings.length} 条：${esc(warnings.slice(0, 3).join('；'))}</div>`
                    : '';
                resDiv.innerHTML = `<div style="padding:16px;background:#e8f5e9;border-radius:8px;color:#2e7d32;">
                    <strong>✅ 已保存导入草稿</strong><br/>
                    <span style="font-size:13px;">${esc(data.message || '')}</span>${tip}</div>`;
                await loadUploadDrafts();
            } catch (e) {
                showUploadError(resDiv, e.message);
            }
        }

        function uploadStatusText(status) {
            if (status === 'published') return { text: '已发布（诊断版本已切换）', color: '#2e7d32' };
            if (status === 'publishing') return { text: '发布中（后台训练）', color: '#ef8f00' };
            if (status === 'failed') return { text: '发布失败（当前诊断版本未变）', color: '#c62828' };
            return { text: '待审核（不影响当前版本）', color: '#5c6bc0' };
        }

        async function loadUploadDrafts() {
            const box = document.getElementById('upload-draft-list');
            if (!box) return;
            const hint = document.getElementById('upload-draft-hint');
            let data;
            try {
                const res = await fetch(`${API_BASE}/api/uploads`);
                data = await res.json().catch(() => ({}));
                if (!res.ok) throw new Error(data.detail || ('HTTP ' + res.status));
            } catch (e) {
                box.innerHTML = `<div style="color:#c62828;">草稿列表加载失败：${esc(e.message)}，请确认后端已启动</div>`;
                if (hint) hint.textContent = '';
                return;
            }
            if (hint) {
                hint.textContent = data.can_publish
                    ? '管理员视角：审核草稿后点“审核并发布”，系统会训练模型、校验图谱并切换诊断版本。'
                    : '教师视角：只显示本人导入的草稿及其校验结果；发布诊断版本需要管理员权限，请联系管理员审核。';
            }
            const rows = data.uploads || [];
            if (!rows.length) {
                box.innerHTML = '<p style="color:#888;">暂无导入草稿。上传成绩单后在此查看审核状态。</p>';
                return;
            }
            box.innerHTML = rows.map(row => {
                const status = uploadStatusText(row.status);
                const warnings = (row.warnings || []).length
                    ? `<div style="font-size:12px;color:#8a5a00;margin-top:4px;">校验提醒：${esc((row.warnings || []).slice(0, 3).join('；'))}</div>` : '';
                const job = row.job_id ? `　<span style="font-size:12px;color:#888;">任务 ${esc(row.job_id)}</span>` : '';
                const version = row.model_version
                    ? `<div style="font-size:12px;color:#2e7d32;margin-top:4px;">已发布版本：${esc(row.model_version)}</div>` : '';
                const error = row.error
                    ? `<div style="font-size:12px;color:#c62828;margin-top:4px;">失败原因：${esc(row.error)}</div>` : '';
                const action = data.can_publish && row.status === 'draft'
                    ? `<button type="button" data-draft-id="${esc(row.draft_id)}" onclick="publishDraft(this)" style="padding:6px 14px;white-space:nowrap;">审核并发布</button>` : '';
                return `<div style="padding:10px 0;border-top:1px solid #eef0f7;display:flex;align-items:flex-start;justify-content:space-between;gap:10px;">
                    <div>
                        <b>${esc(row.filename || '未命名文件')}</b>${job}
                        <div style="font-size:12px;color:#888;margin-top:2px;">${esc(row.created_at || '')}　导入人 ${esc(row.owner || '-')}　${esc(row.total_records || 0)} 条记录 / ${esc(row.total_students || 0)} 名学生</div>
                        <div style="margin-top:4px;">状态：<b style="color:${status.color};">${status.text}</b></div>
                        ${warnings}${version}${error}
                    </div>${action}
                </div>`;
            }).join('');
        }

        async function publishDraft(button) {
            const draftId = button.dataset.draftId;
            if (!draftId) return;
            if (!confirm('发布会用这份成绩训练诊断模型并立即切换诊断版本，学生诊断结果将随之更新。确定发布？')) return;
            const resDiv = document.getElementById('upload-result');
            button.disabled = true;
            try {
                const res = await fetch(`${API_BASE}/api/uploads/${encodeURIComponent(draftId)}/publish`, { method: 'POST' });
                const data = await res.json().catch(() => ({}));
                if (!res.ok) {
                    showUploadError(resDiv, data.detail || data.message || '发布失败');
                    button.disabled = false;
                    return;
                }
                publishingDraftId = draftId;
                document.getElementById('upload-progress').style.display = 'block';
                document.getElementById('progress-label').textContent = '审核通过，正在训练并发布诊断版本...';
                document.getElementById('progress-bar').style.width = '0%';
                document.getElementById('progress-pct').textContent = '0%';
                document.getElementById('progress-metrics').textContent = '';
                resDiv.innerHTML = `<div style="padding:16px;background:#e8eaf6;border-radius:8px;color:#1a237e;font-size:13px;">${esc(data.message || '已开始训练并发布')}</div>`;
                document.getElementById('upload-area').style.pointerEvents = 'none';
                document.getElementById('upload-area').style.opacity = '0.5';
                clearInterval(uploadPollTimer);
                uploadPollTimer = setInterval(() => pollTraining(data.job_id), 2000);
                pollTraining(data.job_id);
            } catch (e) {
                showUploadError(resDiv, e.message);
                button.disabled = false;
            }
        }

        async function pollTraining(jobId) {
            const resDiv = document.getElementById('upload-result');
            try {
                const res = await fetch(`${API_BASE}/api/training-status/${jobId}`);
                const st = await res.json();
                const pct = Math.round(st.progress_pct || 0);
                document.getElementById('progress-bar').style.width = pct + '%';
                document.getElementById('progress-pct').textContent = pct + '%';
                document.getElementById('progress-metrics').innerHTML =
                    `Epoch ${st.epoch || 0} / ${st.epochs || 100}　` +
                    `Loss ${st.train_loss != null ? st.train_loss.toFixed(4) : '--'}　` +
                    `Val AUC ${st.val_auc_defined === false ? '未定义（单类验证集）' : st.val_auc != null ? st.val_auc.toFixed(4) : '--'}　` +
                    `Val Acc ${st.val_acc != null ? st.val_acc.toFixed(4) : '--'}`;
                if (st.status === 'finished') {
                    clearInterval(uploadPollTimer);
                    document.getElementById('upload-area').style.pointerEvents = '';
                    document.getElementById('upload-area').style.opacity = '';
                    document.getElementById('progress-bar').style.width = '100%';
                    document.getElementById('progress-label').textContent = '诊断模型已发布';
                    const ev = st.evaluation || {};
                    resDiv.innerHTML = `<div style="padding:16px;background:#e8f5e9;border-radius:8px;color:#2e7d32;">
                        <strong>✅ 训练完成，诊断版本已切换</strong><br/>
                        <span style="font-size:13px;">AUC: ${ev.auc_defined === false ? '未定义（单类测试集）' : ev.auc != null ? (ev.auc*100).toFixed(1)+'%' : '--'}　Accuracy: ${(ev.accuracy*100).toFixed(1)}%　RMSE: ${ev.rmse != null ? ev.rmse.toFixed(4) : '--'}</span>
                    </div>`;
                    // 刷新各学生下拉框（下次打开时重新拉取）
                    ['student-select', 'recommend-select', 'trace-select',
                     'progress-student', 'wb-student', 'myhw-student'].forEach(id => {
                        const sel = document.getElementById(id);
                        if (sel) {
                            sel.innerHTML = '<option>加载中...</option>';
                            // 必须清缓存标记，否则这批下拉框会一直返回训练前的旧名单
                            sel.removeAttribute('data-filled');
                        }
                    });
                    if (publishingDraftId) {
                        publishingDraftId = null;
                        loadUploadDrafts();
                    }
                } else if (st.status === 'failed') {
                    clearInterval(uploadPollTimer);
                    document.getElementById('upload-area').style.pointerEvents = '';
                    document.getElementById('upload-area').style.opacity = '';
                    document.getElementById('progress-label').textContent = '诊断模型发布失败';
                    showUploadError(resDiv, st.error || '训练失败');
                    if (publishingDraftId) {
                        publishingDraftId = null;
                        loadUploadDrafts();
                    }
                }
            } catch (e) {
                // 网络抖动不中断轮询，下一轮重试
            }
        }

        function showUploadError(resDiv, msg) {
            clearInterval(uploadPollTimer);
            document.getElementById('upload-area').style.pointerEvents = '';
            document.getElementById('upload-area').style.opacity = '';
            resDiv.innerHTML = `<div style="padding:16px;background:#ffebee;border-radius:8px;color:#d32f2f;">
                <strong>❌ ${msg}</strong>
            </div>`;
        }

        // 辅助函数
        function getColorByChapter(chapter) {
            const colors = ['#1a237e','#283593','#3949ab','#5c6bc0','#7986cb','#9fa8da','#c5cae9','#e8eaf6'];
            let hash = 0;
            for (let i = 0; i < chapter.length; i++) hash = chapter.charCodeAt(i) + ((hash << 5) - hash);
            return colors[Math.abs(hash) % colors.length];
        }
