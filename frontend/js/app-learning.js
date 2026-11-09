/* Extracted classic script; see FRONTEND_FLOW_GUIDE.md for load order. */
        // ====== 双端：角色切换 ======
        // localStorage 在 file:// 直开（不透明源）或浏览器隐私模式下会抛 SecurityError。
        // 原实现直接裸调，一旦抛错会中断整条初始化链（下拉框不填充、首屏不加载）。
        // 这里探测一次并降级为内存存储，保证双击打开也能正常用。
        const roleStore = (() => {
            try {
                const probe = '__role_probe__';
                localStorage.setItem(probe, '1');
                localStorage.removeItem(probe);
                return localStorage;
            } catch (e) {
                const mem = {};
                return {
                    getItem: k => (Object.prototype.hasOwnProperty.call(mem, k) ? mem[k] : null),
                    setItem: (k, v) => { mem[k] = String(v); },
                    removeItem: k => { delete mem[k]; },
                };
            }
        })();

        function setRole(role) {
            roleStore.setItem('role', role);
            applyRole();
        }

        let showMoreTools = false;
        function toggleMoreTools() { showMoreTools = !showMoreTools; applyRole(); }
        function applyRole() {
            window.WorkspaceUI?.refresh();
            const authenticated = Boolean(localStorage.getItem('c_edu_role'));
            let role = localStorage.getItem('c_edu_role');
            if (!role) { try { role = roleStore.getItem('role') || 'teacher'; } catch (e) { role = 'teacher'; } }
            if (!authenticated) {
                document.querySelectorAll('[data-role="admin"], #role-switch, #class-management-card').forEach(el => { el.style.display = 'none'; });
                document.querySelectorAll('.nav-tab').forEach(t => { t.style.display = 'none'; t.classList.remove('active'); t.setAttribute('aria-selected', 'false'); });
                document.querySelectorAll('.section').forEach(s => s.classList.remove('active'));
                document.getElementById('section-overview').classList.add('active');
                const card = document.getElementById('onboarding-card');
                if (card) card.innerHTML = '<b>欢迎使用 C 语言个性化学习系统</b><div style="margin-top:7px;color:#475569;">请先登录。教师可注册并创建班级，再将邀请码发给学生；学生使用学号和邀请码注册，审核通过后即可查看自己的诊断与练习任务。</div><button class="btn-primary" style="margin-top:12px;width:auto;padding:7px 14px;" onclick="authOpen(\'login\')">登录</button><button style="margin:12px 0 0 8px;" onclick="authOpen(\'register\')">注册</button>';
                return;
            }
            const primary = role === 'student'
                ? new Set(['paper-check', 'my-diagnosis', 'learning-tasks', 'practice', 'learning-progress', 'tutor'])
                : new Set(['overview', 'paper-check', 'exam-process', 'class-analysis', 'student-intervention', 'tutor', 'creport']);
            const classCard = document.getElementById('class-management-card');
            if (classCard) classCard.style.display = role === 'teacher' || role === 'admin' ? '' : 'none';
            document.querySelectorAll('#role-switch .role-btn').forEach(s => {
                s.classList.toggle('active', s.dataset.role === role);
            });
            const roleSwitch = document.getElementById('role-switch');
            if (roleSwitch) roleSwitch.style.display = localStorage.getItem('c_edu_role') ? 'none' : '';
            document.querySelectorAll('[data-role]').forEach(el => {
                if (el.classList.contains('nav-tab')) return;
                const required = el.dataset.role || 'both';
                el.style.display = (role === 'admin' || required === 'both' || required === role) ? '' : 'none';
            });
            document.querySelectorAll('.nav-tab').forEach(t => {
                const r = t.dataset.role || 'both';
                const tab = (t.getAttribute('onclick') || '').match(/'([^']+)'/)?.[1];
                const roleAllowed = role === 'admin' || r === 'both' || r === role;
                const show = roleAllowed && (t.id === 'tab-more-tools' || showMoreTools || primary.has(tab));
                t.style.display = show ? '' : 'none';
                if (!show) { t.classList.remove('active'); t.setAttribute('aria-selected', 'false'); }
            });
            const more = document.getElementById('tab-more-tools');
            if (more) more.textContent = showMoreTools ? '收起工具' : '更多工具';
            const card = document.getElementById('onboarding-card');
            if (card) card.innerHTML = role === 'student'
                ? '<b>今日学习主线</b><div style="margin-top:6px;color:#475569;">选择考试后，依次查看“我的诊断”、完成“学习任务”和练习，再到“学习进步”生成复测快照。遇到不懂的题可进入“AI讲解”。</div>'
                : '<b>教师首次使用主线</b><div style="margin-top:6px;color:#475569;">① 考试处理：创建考试并批改　② 班级分析：定位共性薄弱点　③ 学生干预：下发针对性任务。</div>';
            // 当前激活 tab 若被角色隐藏，切到该角色第一个可见 tab；否则保持不动但同步焦点态
            let active = document.querySelector('.nav-tab[aria-selected="true"]');
            if (!active || active.style.display === 'none') {
                const first = navTabs()[0];
                if (first) { syncTabIndex(first); first.click(); return; }
            }
            syncTabIndex(active);
        }

        // 学生选择器通用填充：afterFill 用于"选中/切换即自动加载"，统一各 Tab 交互（不必再点按钮）
        // 失败时必须把占位文案改掉：否则下拉框会永久停在静态的「加载中...」，用户会以为还在加载
        async function fillStudentSelect(selId, afterFill) {
            const sel = document.getElementById(selId);
            if (!sel) return;
            const account = currentAuthContext(), request = (sel.studentRequest || 0) + 1;
            sel.studentRequest = request;
            const current = () => account === currentAuthContext() && request === sel.studentRequest;
            if (localStorage.getItem('c_edu_role') === 'student') {
                const studentId = currentStudentId();
                sel.innerHTML = studentId ? `<option value="${esc(studentId)}">${esc(studentId)}（本人）</option>` : '<option value="">请先登录</option>';
                sel.value = studentId || ''; sel.disabled = true;
                if (afterFill) await afterFill();
                return;
            }
            sel.disabled = false;
            if (sel.dataset.filled === '1') { if (afterFill) await afterFill(); return; }
            let list = [];
            try {
                const res = await fetch(`${API_BASE}/api/students`);
                if (!res.ok) throw new Error('HTTP ' + res.status);
                const data = await res.json();
                if (!current()) return;
                list = Array.isArray(data.students) ? data.students : [];
            } catch (e) {
                if (!current()) return;
                sel.innerHTML = '<option value="">名单加载失败</option>';
                sel.removeAttribute('data-filled');
                throw e;   // 交给 guard 渲染区块级错误态
            }
            sel.innerHTML = list.length > 0
                ? list.map(s => `<option value="${s.student_id}">${esc(s.student_name)}</option>`).join('')
                : '<option value="">请先导入数据</option>';
            // 学生端只能默认定位到与账号一致的学号，避免进入练习后误写入他人记录。
            const loggedStudent = localStorage.getItem('c_edu_role') === 'student'
                ? localStorage.getItem('c_edu_user_id') : null;
            if (loggedStudent && [...sel.options].some(o => String(o.value) === String(loggedStudent))) {
                sel.value = loggedStudent;
            }
            sel.dataset.filled = '1';
            if (afterFill) await afterFill();
        }

        let remediationRequest = 0;
        function remediationContext(sid) {
            return {flow:flowContextTicket(), student:sid, selection:document.getElementById('recommend-select')?.value};
        }
        function remediationContextCurrent(owner) {
            return Boolean(owner && flowContextCurrent(owner.flow) && owner.selection === document.getElementById('recommend-select')?.value &&
                (!owner.selection || owner.selection === owner.student) &&
                (localStorage.getItem('c_edu_role') !== 'student' || owner.student === currentStudentId()));
        }
        async function startCodeRemediationFromButton(button) {
            if (!button || button.disabled) return;
            const ticket = remediationContext(button.dataset.studentId);
            button.disabled = true;
            try { await startCodeRemediation(button.dataset.studentId); }
            catch (error) { if (remediationContextCurrent(ticket)) alert('专项训练创建失败：' + error.message); }
            finally { button.disabled = false; }
        }
        async function startCodeRemediation(sid) {
            const ticket = remediationContext(sid), request = ++remediationRequest;
            if (!localStorage.getItem('c_edu_token') || !remediationContextCurrent(ticket)) return;
            const r = await fetch(`${API_BASE}/api/code-remediation/${encodeURIComponent(sid)}/start`, {method:'POST'});
            const task = await r.json().catch(() => ({}));
            if (!remediationContextCurrent(ticket) || request !== remediationRequest) return;
            if (!r.ok) throw new Error(task.detail || 'HTTP ' + r.status);
            await loadCodeRemediation(sid, task.id);
        }
        async function loadCodeRemediation(sid, taskId) {
            const ticket = remediationContext(sid), request = ++remediationRequest;
            if (!localStorage.getItem('c_edu_token') || !remediationContextCurrent(ticket)) return;
            const r = await fetch(`${API_BASE}/api/code-remediation/${encodeURIComponent(sid)}/${encodeURIComponent(taskId)}`);
            const d = await r.json().catch(() => ({})), area = document.getElementById('code-remediation-area');
            if (!remediationContextCurrent(ticket) || request !== remediationRequest) return;
            if (!r.ok) throw new Error(d.detail || '专项训练加载失败：HTTP ' + r.status);
            if (d.task.completed) { area.innerHTML = `<div class="card">专项训练完成：前测 ${Math.round(d.task.baseline_accuracy*100)}% → 后测 ${Math.round(d.task.posttest_accuracy*100)}% · ${d.task.passed ? '已达标 ✓' : '建议继续练习'}</div>`; return; }
            const q=d.questions[0]; if (!q) { area.innerHTML='<div class="card">该阶段暂无可用题目</div>'; return; }
            area.innerHTML=`<div class="card"><b>专项训练 · ${esc(d.task.stage)}</b><p>${esc(q.stem)}</p><input id="rem-answer" aria-label="专项训练答案" placeholder="输入答案"><button id="rem-submit-btn" type="button" data-student-id="${esc(sid)}" data-task-id="${esc(taskId)}" data-question-id="${esc(q.id)}" data-stage="${esc(d.task.stage)}" onclick="submitCodeRemediationFromButton(this)">提交</button><div id="rem-feedback" role="status" aria-live="polite" style="margin-top:8px;"></div></div>`;
            document.getElementById('rem-submit-btn').remediationOwner = ticket;
        }
        async function submitCodeRemediationFromButton(button) {
            if (!button || button.disabled || button.dataset.pending === '1') return;
            const {studentId, taskId, questionId, stage} = button.dataset;
            const ticket = button.remediationOwner, request = remediationRequest;
            const current = () => remediationContextCurrent(ticket) && request === remediationRequest;
            if (!current() || !localStorage.getItem('c_edu_token') || ticket.student !== studentId) return;
            const answerInput = document.getElementById('rem-answer');
            const feedback = document.getElementById('rem-feedback');
            if (!studentId || !taskId || !questionId || !stage || !answerInput) {
                if (feedback) feedback.textContent = '任务信息不完整，请重新打开专项训练。';
                return;
            }
            const answer = answerInput.value;
            button.dataset.pending = '1'; button.disabled = true; answerInput.disabled = true;
            if (feedback) feedback.textContent = '正在提交…';
            try {
                const r = await fetch(`${API_BASE}/api/code-remediation/${encodeURIComponent(studentId)}/${encodeURIComponent(taskId)}/submit`, {
                    method:'POST', headers:{'Content-Type':'application/json'},
                    body:JSON.stringify({question_id:questionId, answer, stage})
                });
                const result = await r.json().catch(() => ({}));
                if (!current()) return;
                if (!r.ok) throw new Error(result.detail || 'HTTP ' + r.status);
                if (document.getElementById('rem-submit-btn') === button) await loadCodeRemediation(studentId, taskId);
            } catch (error) {
                if (current() && document.getElementById('rem-submit-btn') === button && feedback) {
                    feedback.textContent = '提交暂未完成：' + error.message + '。答案已保留，可再次点击提交。';
                }
            } finally {
                delete button.dataset.pending; button.disabled = false; answerInput.disabled = false;
            }
        }

        function flowApplyActiveSessionStudents() {
            const sel = document.getElementById('practice-student');
            if (!sel || !activeFlowSessionStudents.length) return;
            if (localStorage.getItem('c_edu_role') === 'student') {
                sel.value = currentStudentId();
                return;
            }
            const existing = new Set([...sel.options].map(o => String(o.value)));
            activeFlowSessionStudents.forEach(sid => {
                if (existing.has(sid)) return;
                const opt = document.createElement('option');
                opt.value = sid;
                opt.textContent = `本次考试 · ${sid}`;
                sel.appendChild(opt);
            });
            if (activeFlowSessionStudents[0]) sel.value = activeFlowSessionStudents[0];
        }

        // ====== 自主练习 ======
        // 处方 → 练习联动：跳到练习页并自动选知识点、直接开始
        function goPractice(kpId) {
            const ticket = flowContextTicket();
            gotoTab('practice');
            Promise.resolve(initPractice()).then(() => {
                if (!flowContextCurrent(ticket)) return;
                document.getElementById('practice-kp').value = kpId;
                startPractice();
            }).catch(e => console.error('[练习] 初始化失败', e));
        }

        // 处方 → 直接作答指定题（用统一键精确命中，不再只按知识点模糊挑题）
        function startKeyPractice(kpId, itemKey) {
            const ticket = flowContextTicket(), request = ++practiceReadRequest;
            gotoTab('practice');
            const area = document.getElementById('practice-area');
            Promise.resolve(initPractice()).then(async () => {
                if (!flowContextCurrent(ticket) || request !== practiceReadRequest) return;
                const owner = practiceContext();
                const kpSel = document.getElementById('practice-kp');
                if (kpSel) kpSel.value = kpId;
                if (area) area.innerHTML = loadingHTML();
                const res = await fetch(`${API_BASE}/api/questions?kp_id=${kpId}&limit=100`);
                if (!res.ok) throw new Error('HTTP ' + res.status);
                const data = await res.json();
                if (!practiceContextCurrent(owner) || request !== practiceReadRequest) return;
                const hit = (data.questions || []).find(q => q.item_key === itemKey || q.id === itemKey);
                if (!hit) {
                    if (area) area.innerHTML = emptyHTML('未在题库中找到题 ' + itemKey + '，可改用「智能推荐」或「按条件挑题」。');
                    return;
                }
                practiceQuestions = [hit];
                practiceIndex = 0;
                selectedOpt = null;
                renderQuestion();
                const sid = document.getElementById('practice-student').value;
                if (sid) {
                    fetch(`${API_BASE}/api/exposure`, {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json' },
                        body: JSON.stringify({ student_id: sid, scene: 'prescription_click', items: [itemKey] })
                    }).catch(() => { /* 曝光失败不阻断练习 */ });
                }
            }).catch(e => {
                if (!flowContextCurrent(ticket) || request !== practiceReadRequest) return;
                console.error('[练习] 处方跳转失败', e);
                if (area) area.innerHTML = emptyHTML('练习加载失败：' + e.message);
            });
        }

        let practiceQuestions = [];
        let practiceIndex = 0;
        let selectedOpt = null;
        let practiceSubmissionId = null;
        let practiceSubmissionPending = null;
        let practiceRevision = 0, practiceReadRequest = 0, recommendationRequest = 0;
        let practiceOwner = null;
        function practiceContext() {
            return {flow:flowContextTicket(), revision:practiceRevision, student:document.getElementById('practice-student')?.value};
        }
        function practiceContextCurrent(owner) {
            const sid = document.getElementById('practice-student')?.value;
            return Boolean(owner && owner.revision === practiceRevision && flowContextCurrent(owner.flow) && owner.student === sid &&
                (localStorage.getItem('c_edu_role') !== 'student' || sid === currentStudentId()));
        }
        function resetPracticeState() {
            practiceRevision++; practiceReadRequest++; recommendationRequest++; remediationRequest++;
            practiceQuestions = []; practiceIndex = 0; selectedOpt = null; practiceOwner = null;
            practiceSubmissionId = null; practiceSubmissionPending = null; questionStartTime = 0;
            recState.items = []; recState.policy = null; recState.owner = null;
            for (const id of ['practice-area', 'rec-area', 'code-remediation-area']) {
                const area = document.getElementById(id); if (area) area.innerHTML = '';
            }
            const button = document.getElementById('rec-btn'); if (button) button.disabled = false;
        }
        let questionStartTime = 0;   // 练习每题开始时刻（真实计时）
        let wbStartTime = 0;         // 错题本进入时刻

        // ====== 智能推荐（P2-7：推荐理由 + 难度阶梯可视化） ======
        const DIFF_LADDER = ['入门', '进阶', '挑战'];
        const REC_SCORE_LABELS = {
            weak: '薄弱命中', access: '可达性', ready: '前置就绪',
            retry: '重练加成', novel: '新颖性'
        };
        const recState = { items: [], policy: null, ladder: {}, owner: null };
        let ladderCache = null;      // /api/ladder 供给表，按 KP 索引，仅拉一次

        async function initPractice() {
            const account = currentAuthContext();
            await StudentExamFlow.ensure();
            if (account !== currentAuthContext()) return;
            await fillStudentSelect('practice-student');   // 必须 await：否则失败时抛出的拒绝无人接管
            if (account !== currentAuthContext()) return;
            flowApplyActiveSessionStudents();
            const kpSel = document.getElementById('practice-kp');
            if (kpSel.children.length <= 1) {
                const res = await fetch(`${API_BASE}/api/kg`);
                const kgData = await res.json();
                if (account !== currentAuthContext()) return;
                kpSel.innerHTML = '<option value="">全部知识点</option>' +
                    kgData.nodes.map(n => `<option value="${n.id}">${n.name}</option>`).join('');
            }
        }

        async function startPractice() {
            const area = document.getElementById('practice-area');
            const owner = practiceContext(), request = ++practiceReadRequest;
            if (!practiceContextCurrent(owner) || !owner.student || !localStorage.getItem('c_edu_token')) {
                area.innerHTML = emptyHTML('请先登录并选择作答学生。'); return;
            }
            practiceQuestions = []; practiceOwner = null; selectedOpt = null;
            practiceSubmissionId = null; practiceSubmissionPending = null;
            const kp = document.getElementById('practice-kp').value;
            const diff = document.getElementById('practice-diff').value;
            let url = `${API_BASE}/api/questions?limit=10`;
            if (kp) url += `&kp_id=${kp}`;
            if (diff) url += `&difficulty=${encodeURIComponent(diff)}`;
            area.innerHTML = loadingHTML();
            try {
                const res = await fetch(url);
                const data = await res.json();
                if (!practiceContextCurrent(owner) || request !== practiceReadRequest) return;
                if (!res.ok) throw new Error(data.detail || 'HTTP ' + res.status);
                if (!Array.isArray(data.questions) || !data.questions.length) {
                    area.innerHTML = emptyHTML('该条件下暂无题目，换个知识点或难度试试'); return;
                }
                practiceQuestions = data.questions; practiceIndex = 0; selectedOpt = null;
                renderQuestion();
            } catch (error) {
                if (!practiceContextCurrent(owner) || request !== practiceReadRequest) return;
                area.innerHTML = emptyHTML('练习加载失败：' + esc(error.message) + '，可再次点击开始。');
            }
        }

        // 拉取难度阶梯供给表（一次缓存，避免每题一次请求）
        async function fetchLadderMap() {
            if (ladderCache) return ladderCache;
            try {
                const res = await fetch(`${API_BASE}/api/ladder`);
                if (!res.ok) throw new Error('HTTP ' + res.status);
                const data = await res.json();
                const map = {};
                (data.detail || []).forEach(x => { map[x.kp_id] = x; });
                ladderCache = map;
            } catch (e) {
                console.warn('[推荐] 阶梯供给加载失败，降级为不显示题量', e);
                ladderCache = {};
            }
            return ladderCache;
        }

        // 学习处方用：只表达"该知识点三档题量供给"，不涉及个体起步档
        function ladderSupply(counts, complete) {
            const steps = DIFF_LADDER.map(lv => {
                const c = (counts || {})[lv] || 0;
                return `<div class="ladder-step${c === 0 ? ' gap' : ''}"><span class="lv">${lv}</span><span class="ct">${c} 题</span></div>`;
            }).join('');
            const total = DIFF_LADDER.reduce((a, lv) => a + ((counts || {})[lv] || 0), 0);
            return `<div class="ladder">${steps}</div>
                <div class="ladder-hint">可作答题目供给共 <b>${total}</b> 道${complete ? '（三档齐全）' : '（阶梯未补齐，缺题档标红）'}</div>`;
        }

        // 难度阶梯条：三档题量 + 高亮"从这一档起步"；缺题档标红
        function ladderStrip(kpId, startLevel, entry) {
            const counts = (entry && entry.counts) || {};
            const steps = DIFF_LADDER.map(lv => {
                const c = counts[lv] || 0;
                const cls = ['ladder-step'];
                if (lv === startLevel) cls.push('start');
                else if (c === 0) cls.push('gap');
                return `<div class="${cls.join(' ')}"><span class="lv">${lv}</span><span class="ct">${c} 题</span></div>`;
            }).join('');
            const hint = `起步档：<b>${esc(startLevel || '未定')}</b>` +
                ((entry && entry.complete) ? '' : ' · 该知识点阶梯题量未补齐');
            return `<div class="ladder">${steps}</div><div class="ladder-hint">${hint}</div>`;
        }

        async function loadRecommend() {
            const area = document.getElementById('rec-area');
            const sid = document.getElementById('practice-student').value;
            if (!sid) { area.innerHTML = emptyHTML('请先导入成绩数据或选择学生。'); return; }
            const btn = document.getElementById('rec-btn');
            const owner = practiceContext(), request = ++recommendationRequest;
            if (!practiceContextCurrent(owner)) return;
            recState.items = []; recState.owner = null;
            if (btn) btn.disabled = true;
            area.innerHTML = loadingHTML();
            try {
                const [res, ladder] = await Promise.all([
                    fetch(`${API_BASE}/api/recommend/practice/${encodeURIComponent(sid)}?limit=8${owner.flow.session ? '&session_id=' + encodeURIComponent(owner.flow.session) : ''}`),
                    fetchLadderMap(),
                ]);
                if (!res.ok) throw new Error('HTTP ' + res.status);
                const rec = await res.json();
                if (!practiceContextCurrent(owner) || request !== recommendationRequest) return;
                recState.items = rec.items || [];
                recState.policy = rec.policy;
                recState.ladder = ladder;
                recState.owner = owner;
                area.innerHTML = renderRecommend(rec, ladder);
            } catch (e) {
                if (!practiceContextCurrent(owner) || request !== recommendationRequest) return;
                console.error('[推荐] 生成失败', e);
                area.innerHTML = emptyHTML('推荐生成失败：' + e.message + '（可改用「按条件挑题」）');
            } finally {
                if (request === recommendationRequest && btn) btn.disabled = false;
            }
        }

        function renderRecommend(rec, ladderMap) {
            const items = rec.items || [];
            if (!items.length) {
                return emptyHTML('暂无推荐：可能薄弱知识点已全部掌握，或题库中缺少可作答的内容题。');
            }
            const w = rec.weights || {};
            const wTxt = Object.keys(w).length
                ? Object.entries(w).map(([k, v]) =>
                    `${REC_SCORE_LABELS[k] || k} ${(v * 100).toFixed(0)}%`).join(' · ')
                : '';
            const starts = rec.ladder_start || {};

            const sum = `
                <div class="rec-sum">
                    <span class="rec-policy">${esc(rec.policy_label || rec.policy || '默认策略')}</span>
                    <span>候选知识点 <b>${rec.candidate_kp_count}</b> 个 · 候选题 <b>${rec.candidate_item_count}</b> 道 → 推荐 <b>${items.length}</b> 道</span>
                    <span>覆盖知识点 <b>${rec.distinct_kp}</b> 个${rec.diversity_ok ? ' ✓' : '（多样性不足）'}</span>
                    ${rec.mastery_source_label ? `<span class="rec-w">推荐依据：${esc(rec.mastery_source_label)}</span>` : (rec.cold_start ? '<span class="rec-w">暂无个人评分证据：按通用题库先验推荐</span>' : '')}
                    ${rec.exposure_logged ? '<span class="rec-w">曝光已入日志</span>' : ''}
                    ${wTxt ? `<span class="rec-w">权重 ${wTxt}</span>` : ''}
                </div>`;

            const rows = items.map((it, i) => {
                const diffCls = { '入门': 'easy', '进阶': 'mid', '挑战': 'hard' }[it.difficulty] || 'easy';
                const sd = it.score_detail || {};
                const bars = Object.keys(REC_SCORE_LABELS).filter(k => k in sd).map(k => {
                    const v = Number(sd[k]) || 0;
                    return `<span class="rec-score">${REC_SCORE_LABELS[k]}
                        <span class="sbar"><i style="width:${Math.round(v * 100)}%"></i></span>
                        <b>${v.toFixed(2)}</b></span>`;
                }).join('');
                const reasons = (it.reasons && it.reasons.length ? it.reasons : [it.reason]).filter(Boolean);
                const p = (it.p_hat == null) ? null : Math.round(it.p_hat * 100);
                return `
                <div class="rx-dx-item">
                    <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
                        <span class="rec-rank${i < 3 ? ' top' : ''}">${i + 1}</span>
                        <span class="rec-key">${esc(it.item_key)}</span>
                        <span class="q-badge diff-${diffCls}">${esc(it.difficulty)}</span>
                        <span class="rx-kp-name">${esc(it.kp_name)}</span>
                        <span class="rx-dx-chapter">${esc(it.chapter)}</span>
                        <span style="margin-left:auto;font-size:12px;color:#888;">总分
                            <b style="color:#1a237e;font-size:14px;">${(Number(it.score) || 0).toFixed(3)}</b></span>
                    </div>
                    <div style="margin-top:8px;font-size:13.5px;color:#333;line-height:1.6;">${it.stem}</div>
                    <div class="rec-reasons">
                        <div class="rec-r-title">推荐理由</div>
                        <ul>${reasons.map(r => `<li>${esc(r)}</li>`).join('')}</ul>
                    </div>
                    <div class="rec-scores">${bars}</div>
                    ${ladderStrip(it.kp_id, starts[it.kp_id], ladderMap[it.kp_id])}
                    <div class="rec-tools">
                        <button onclick="quickPractice(${i})">一键练习</button>
                        <span style="font-size:11.5px;color:#888;">
                            ${p == null ? '' : `预估答对率 ${p}% · `}${it.seen_before ? '已练过' : '未练过'}</span>
                    </div>
                </div>`;
            }).join('');

            return `
                <div class="rx-sheet">
                    <div class="rx-sheet-head">
                        <div style="display:flex;align-items:center;gap:12px;">
                            <div class="rx-stamp">荐</div>
                            <div>
                                <div class="rx-title">智能推荐练习</div>
                                <div class="rx-sub">学生 ${esc(rec.student_id)} · ${esc(rec.generated_at || '')}</div>
                            </div>
                        </div>
                    </div>
                    <div class="rx-body">
                        <div class="rx-section">
                            <div class="rx-label">推荐清单 R</div>
                            ${sum}
                            ${rows}
                        </div>
                    </div>
                    <div class="rx-foot">排序逻辑：单层可解释加权（薄弱命中 / 可达性 / 前置就绪 / 重练 / 新颖），并经三道硬约束重排 —— 前置先修必须先于后继、同一知识点连排不超过 2 题、推荐内知识点多样性达标。</div>
                </div>`;
        }

        // 一键练习：用推荐项直接进入作答（题号用统一键，杜绝串号）
        function quickPractice(idx) {
            if (!practiceContextCurrent(recState.owner)) return;
            const it = recState.items[idx];
            if (!it) return;
            practiceQuestions = recState.items.slice();
            practiceIndex = idx;
            selectedOpt = null;
            renderQuestion();
            const area = document.getElementById('practice-area');
            if (area && area.scrollIntoView) area.scrollIntoView({ behavior: 'smooth', block: 'start' });
            // 点击行为单独入曝光日志（scene 区分"曝光"与"点击"，供后续分析转化）
            const sid = document.getElementById('practice-student').value;
            if (sid) {
                fetch(`${API_BASE}/api/exposure`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({
                        student_id: sid, scene: 'practice_click',
                        policy: recState.policy, items: [it.item_key]
                    })
                }).catch(() => { /* 曝光失败不阻断练习 */ });
            }
        }

        function renderQuestion() {
            const q = practiceQuestions[practiceIndex];
            if (!q) return;
            practiceOwner = practiceContext();
            practiceSubmissionPending = null;
            questionStartTime = Date.now();
            practiceSubmissionId = window.crypto?.randomUUID?.() || `practice-${Date.now()}-${Math.random().toString(36).slice(2)}`;
            const diffCls = { '入门': 'easy', '进阶': 'mid', '挑战': 'hard' }[q.difficulty] || 'easy';
            const kpBadge = q.kp_name ? `<span class="q-badge">${esc(q.kp_name)}</span>` : '';
            const keyBadge = q.item_key ? `<span class="rec-key">${esc(q.item_key)}</span>` : '';
            const reasonBox = (q.reasons && q.reasons.length)
                ? `<div class="rec-reasons" style="margin-bottom:14px;">
                       <div class="rec-r-title">为什么推荐这道题</div>
                       <ul>${q.reasons.map(r => `<li>${esc(r)}</li>`).join('')}</ul>
                   </div>`
                : '';
            document.getElementById('practice-area').innerHTML = `
            <div class="q-card">
                <div class="q-meta">
                    <span class="q-badge">第 ${practiceIndex + 1}/${practiceQuestions.length} 题</span>
                    <span class="q-badge diff-${diffCls}">${q.difficulty}</span>
                    ${kpBadge}${keyBadge}
                </div>
                ${reasonBox}
                <div class="q-stem">${q.stem}</div>
                <div id="q-options">
                    ${Object.entries(q.options).map(([k, v]) => `
                        <div class="q-opt" data-key="${k}" onclick="selectOption(this)">
                            <span class="q-opt-letter">${k}</span><span>${v}</span>
                        </div>`).join('')}
                </div>
                <div style="display:flex;gap:12px;margin-top:16px;">
                    <button id="q-submit-btn" onclick="submitAnswer()">提交答案</button>
                </div>
                <div id="q-result"></div>
            </div>`;
        }

        function selectOption(el) {
            document.querySelectorAll('.q-opt').forEach(o => o.classList.remove('selected'));
            el.classList.add('selected');
            selectedOpt = el.dataset.key;
        }

        async function submitAnswer() {
            if (!practiceQuestions[practiceIndex] || !practiceContextCurrent(practiceOwner) || !localStorage.getItem('c_edu_token')) {
                resetPracticeState();
                document.getElementById('practice-area').innerHTML = emptyHTML('账号、学生或考试已变更，请重新开始练习。'); return;
            }
            if (!selectedOpt) { alert('先选一个选项'); return; }
            if (practiceSubmissionPending) return;
            const attemptId = practiceSubmissionId || `practice-${Date.now()}-${Math.random().toString(36).slice(2)}`;
            practiceSubmissionId = attemptId;
            practiceSubmissionPending = attemptId;
            const submitButton = document.getElementById('q-submit-btn');
            if (submitButton) submitButton.disabled = true;
            const submissionSession = activeFlowSessionId;
            const owner = practiceOwner;
            const current = () => practiceContextCurrent(owner) && attemptId === practiceSubmissionId;
            try {
                const q = practiceQuestions[practiceIndex];
                const sid = document.getElementById('practice-student').value;
                // 统一键优先：后端据此校验来源必须是练习库，防止跨库串号
                const key = q.item_key || q.id;
                const res = await fetch(`${API_BASE}/api/practice/submit`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ student_id: sid, question_id: key, answer: selectedOpt, duration_sec: Math.max(1, Math.round((Date.now() - questionStartTime) / 1000)), session_id: submissionSession, submission_id: attemptId })
                });
                if (!res.ok) {
                    let detail = 'HTTP ' + res.status;
                    try { const e = await res.json(); if (e && e.detail) detail = e.detail; } catch (e2) { /* 保留状态码 */ }
                    if (!current()) return;
                    document.getElementById('q-result').innerHTML =
                        `<div class="q-result no"><b>提交失败：${esc(detail)}</b><div>答案已保留，可再次点击提交；同一作答不会重复计入。</div></div>`;
                    return;
                }
                const data = await res.json();
                if (!current()) return;
                const upd = data.evidence_update || data.mastery_update;
                const cycleKey = `c_edu_practice_count_${sid || 'anonymous'}_${activeFlowSessionId || 'no_exam'}`;
                const seenKey = `${cycleKey}:attempt:${attemptId}`;
                const practiceCount = Number(sessionStorage.getItem(cycleKey) || '0') + (sessionStorage.getItem(seenKey) ? 0 : 1);
                sessionStorage.setItem(cycleKey, String(practiceCount));
                sessionStorage.setItem(seenKey, '1');
                document.querySelectorAll('.q-opt').forEach(o => {
                    if (o.dataset.key === data.correct_answer) o.classList.add('correct');
                    else if (o.dataset.key === selectedOpt && !data.correct) o.classList.add('wrong');
                });
                document.getElementById('q-result').innerHTML = `
                    <div class="q-result ${data.correct ? 'ok' : 'no'}">
                        <b>${data.correct ? '✓ 回答正确' : '✗ 回答错误，正确答案：' + data.correct_answer}</b>
                        ${data.error_pattern ? `<div style="margin-top:6px;">常见错因：<b class="tag">${data.error_pattern}</b></div>` : ''}
                        ${upd ? `<div style="margin-top:6px;">已更新本次考试练习证据：${Math.round(upd.old_score * 100)}% → ${Math.round(upd.new_score * 100)}%（${upd.delta >= 0 ? '+' : ''}${Math.round(upd.delta * 100)}%）</div>` : ''}
                        <div style="margin-top:6px;">解析：${data.analysis}</div>
                        <div style="margin-top:12px;padding-top:10px;border-top:1px solid #d9e0f5;font-size:13px;color:#475569;">
                            本轮已完成 ${practiceCount} 题，结果已记录。${practiceCount >= 3 ? '现在可重新查看诊断，确认薄弱点是否改善。' : '建议再完成 ' + (3 - practiceCount) + ' 题后查看变化。'}
                            <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:9px;">
                                <button type="button" onclick="gotoTab('learning-progress')" style="padding:5px 10px;">查看学习进步</button>
                                <button type="button" onclick="gotoTab('my-diagnosis')" style="padding:5px 10px;">重新查看诊断</button>
                            </div>
                        </div>
                    </div>`;
                if (activeFlowSessionId && localStorage.getItem('c_edu_role') !== 'student') flowRenderSessionDiagnosis(activeFlowSessionId).catch(() => {});
                window.LiveLesson?.questionControls(document.getElementById('q-result'), q.id, sid, null, selectedOpt);
                const btn = document.getElementById('q-submit-btn');
                if (practiceIndex < practiceQuestions.length - 1) {
                    btn.textContent = '下一题';
                    btn.onclick = () => { practiceIndex++; selectedOpt = null; renderQuestion(); };
                } else {
                    btn.textContent = '完成，重新开始';
                    btn.onclick = () => { document.getElementById('practice-area').innerHTML = ''; };
                }
            } catch (error) {
                if (current()) document.getElementById('q-result').innerHTML =
                    `<div class="q-result no"><b>提交失败：${esc(error.message)}</b><div>可再次点击提交；同一作答不会重复计入。</div></div>`;
            } finally {
                if (practiceSubmissionPending === attemptId) practiceSubmissionPending = null;
                if (current() && submitButton) submitButton.disabled = false;
            }
        }

        // ====== 学习进度（学生/教师共用渲染） ======
        async function loadProgress() {
            const sid = document.getElementById('progress-student').value;
            const chartsWrap = document.getElementById('progress-charts');
            const emptyDiv = document.getElementById('progress-empty');
            const wbDiv = document.getElementById('progress-wb');
            if (!sid) { if (emptyDiv) emptyDiv.innerHTML = emptyHTML('请先导入成绩数据。'); return; }
            emptyDiv.innerHTML = loadingHTML();
            const res = await fetch(`${API_BASE}/api/progress/${sid}`);
            if (!res.ok) throw new Error('HTTP ' + res.status);
            const data = await res.json();
            const dt = data.daily_time || [], ac = data.accuracy_trend || [], ms = data.mastery_snapshots || [];
            if (!dt.length && !ms.length) {
                chartsWrap.style.display = 'none';
                emptyDiv.innerHTML = emptyHTML('暂无学习数据。先去“自主练习”做几道题，或到“学习处方”生成一次处方。');
                if (wbDiv) wbDiv.textContent = '';
                return;
            }
            chartsWrap.style.display = '';
            emptyDiv.innerHTML = '';
            drawProgressCharts(dt, ac, ms);
            try {
                const wbRes = await fetch(`${API_BASE}/api/wrongbook/${sid}`);
                const wb = await wbRes.json();
                if (wbDiv) wbDiv.textContent = `当前错题 ${(wb && wb.wrong_count) || 0} 题`;
            } catch (e) { if (wbDiv) wbDiv.textContent = ''; }
        }

        function drawProgressCharts(dt, ac, ms) {
            chartOf('chart-time').setOption({
                tooltip: { trigger: 'axis' },
                xAxis: { type: 'category', data: dt.map(d => d.date.slice(5)) },
                yAxis: { type: 'value', name: '分钟' },
                series: [{ type: 'bar', data: dt.map(d => d.minutes), itemStyle: { color: '#5c6bc0' } }]
            });
            chartOf('chart-acc').setOption({
                tooltip: { trigger: 'axis', valueFormatter: v => (v * 100).toFixed(0) + '%' },
                xAxis: { type: 'category', data: ac.map(d => d.date.slice(5)) },
                yAxis: { type: 'value', max: 1, axisLabel: { formatter: v => (v * 100).toFixed(0) + '%' } },
                series: [{ type: 'line', smooth: true, data: ac.map(d => d.accuracy), itemStyle: { color: '#43a047' } }]
            });
            chartOf('chart-mastery').setOption({
                tooltip: { trigger: 'axis', valueFormatter: v => (v * 100).toFixed(0) + '%' },
                xAxis: { type: 'category', data: ms.map(d => d.timestamp.slice(5, 16)) },
                yAxis: { type: 'value', max: 1, axisLabel: { formatter: v => (v * 100).toFixed(0) + '%' } },
                series: [{ type: 'line', smooth: true, data: ms.map(d => d.avg_mastery), itemStyle: { color: '#ef6c00' }, areaStyle: { opacity: 0.15 } }]
            });
        }

        // ====== 错题本 ======
        async function loadWrongbook() {
            const sid = document.getElementById('wb-student').value;
            const list = document.getElementById('wb-list');
            if (!sid) return;
            list.innerHTML = loadingHTML();
            const res = await fetch(`${API_BASE}/api/wrongbook/${sid}`);
            const data = await res.json();
            if (!(data.items || []).length) {
                list.innerHTML = emptyHTML('错题本是空的，继续保持！');
                return;
            }
            wbStartTime = Date.now();
            window.currentWrongbookItems = data.items;
            list.innerHTML = data.items.map((it, i) => `
                <div class="wb-item">
                    <div class="wb-head">
                        <span class="q-badge">${it.question_id}</span>
                        <span class="wb-err">${it.error_pattern || '错题'}</span>
                        <span class="wb-goto" onclick="gotoTab('recommend')">去看处方 →</span>
                        <span class="wb-time">做错于 ${it.last_wrong_at.slice(0, 16)}</span>
                    </div>
                    <div class="q-stem" style="margin-top:10px;">${it.stem}</div>
                    <div id="wb-opts-${i}">
                        ${Object.entries(it.options).map(([k, v]) => `
                            <div class="q-opt" data-key="${k}" onclick="wbSelect(this)">
                                <span class="q-opt-letter">${k}</span><span>${v}</span>
                            </div>`).join('')}
                    </div>
                    <button onclick="wbSubmit(${i}, '${it.question_id}')">重做此题</button>
                    <button type="button" onclick="lessonFromWrongbook(${i}, false)" style="margin-left:7px;">详见解析</button>
                    <button type="button" onclick="lessonFromWrongbook(${i}, true)" style="margin-left:7px;">互动讲解</button>
                    <div id="wb-result-${i}"></div>
                </div>`).join('');
        }

        function wbSelect(el) {
            el.parentElement.querySelectorAll('.q-opt').forEach(o => o.classList.remove('selected'));
            el.classList.add('selected');
        }

        async function wbSubmit(i, qid) {
            const opts = document.querySelectorAll(`#wb-opts-${i} .q-opt`);
            const selected = [...opts].find(o => o.classList.contains('selected'));
            if (!selected) { alert('先选一个选项'); return; }
            const sid = document.getElementById('wb-student').value;
            const res = await fetch(`${API_BASE}/api/practice/submit`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ student_id: sid, session_id: activeFlowSessionId, question_id: qid, answer: selected.dataset.key, duration_sec: Math.max(1, Math.round((Date.now() - wbStartTime) / 1000)) })
            });
            const data = await res.json();
            opts.forEach(o => {
                if (o.dataset.key === data.correct_answer) o.classList.add('correct');
                else if (o === selected && !data.correct) o.classList.add('wrong');
            });
            document.getElementById(`wb-result-${i}`).innerHTML = `
                <div class="q-result ${data.correct ? 'ok' : 'no'}" style="margin-top:10px;">
                    <b>${data.correct ? '✓ 已攻克！此题将移出错题本' : '✗ 还是错了，正确答案：' + data.correct_answer}</b>
                    <div style="margin-top:6px;">解析：${data.analysis}</div>
                </div>`;
            if (data.correct) setTimeout(loadWrongbook, 1600);
        }
