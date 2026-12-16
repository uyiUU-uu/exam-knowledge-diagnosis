        // 登录和带令牌的请求只发往本应用所在的服务。
        const urlParams = new URLSearchParams(window.location.search);
        const API_BASE = location.protocol === 'file:' ? 'http://127.0.0.1:8001' : location.origin;
        const _nativeFetch = window.fetch.bind(window);
        window.fetch = (input, init = {}) => {
            const token = localStorage.getItem('c_edu_token');
            const headers = new Headers(init.headers || (typeof input === 'object' ? input.headers : undefined));
            const target = new URL(typeof input === 'string' ? input : (input.url || String(input)), location.href);
            const authenticatedAPI = target.origin === new URL(API_BASE).origin && target.pathname.startsWith('/api/');
            if (authenticatedAPI && token && !headers.has('Authorization')) headers.set('Authorization', `Bearer ${token}`);
            return _nativeFetch(input, {...init, headers}).then(response => {
                if (authenticatedAPI && response.status === 401 && token && localStorage.getItem('c_edu_token') === token) {
                    authLogout(); alert('登录已失效，请重新登录');
                }
                return response;
            });
        };
        let authMode = 'login';
        let authPreviousFocus = null;
        let accountRevision = 0, authRequest = 0;
        function currentAuthContext() {
            return JSON.stringify([accountRevision, localStorage.getItem('c_edu_user_id'),
                localStorage.getItem('c_edu_role'), localStorage.getItem('c_edu_token')]);
        }
        function resetAccountState() {
            accountRevision++; authRequest++;
            const loginButton = document.getElementById('auth-submit'); if (loginButton) loginButton.disabled = false;
            window.StudentExamFlow?.reset();
            if (typeof resetAssessmentState === 'function') resetAssessmentState();
            if (typeof resetFlowState === 'function') resetFlowState();
            window.ScanUI?.reset();
            window.PersonalPaperUI?.reset();
        }
        function refreshAuthBar() { window.WorkspaceUI?.refresh(); applyRole(); }
        function authOpen(mode='login') { if(document.getElementById('auth-modal').style.display!=='flex')authPreviousFocus=document.activeElement; authMode=mode; const isReg=mode==='register'; document.getElementById('auth-title').textContent=isReg?'注册账号':'登录'; document.getElementById('auth-submit').textContent=isReg?'注册':'登录'; document.getElementById('auth-switch').textContent=isReg?'已有账号？去登录':'没有账号？注册'; document.getElementById('auth-role-wrap').style.display=isReg?'block':'none'; document.getElementById('auth-message').textContent=''; document.getElementById('auth-form').reset(); authRoleChange(); document.getElementById('auth-modal').style.display='flex'; document.getElementById('auth-user-id').focus(); }
        function authRoleChange() { const isStudent = authMode === 'register' && document.getElementById('auth-role').value === 'student'; document.getElementById('auth-submit').textContent = isStudent ? '提交入班申请' : authMode === 'register' ? '注册并登录' : '登录'; document.getElementById('auth-invite-wrap').style.display = authMode === 'register' ? 'block' : 'none'; document.getElementById('auth-student-hint').style.display = isStudent ? 'block' : 'none'; document.getElementById('auth-invite-code').placeholder = isStudent ? '请输入教师提供的班级邀请码' : '请输入管理员设置的教师邀请码'; }
        function authClose() { document.getElementById('auth-modal').style.display='none'; if(authPreviousFocus?.getClientRects().length)authPreviousFocus.focus();else document.getElementById('workspace-content')?.focus();authPreviousFocus=null; }
        function authToggleMode() { authOpen(authMode==='login'?'register':'login'); }
        async function authSubmit(event) {
            event.preventDefault();
            const user_id = document.getElementById('auth-user-id').value.trim();
            const password = document.getElementById('auth-password').value;
            const role = document.getElementById('auth-role').value;
            const invite_code = document.getElementById('auth-invite-code').value.trim();
            const message = document.getElementById('auth-message'), button = document.getElementById('auth-submit');
            const mode = authMode;
            if (!user_id || password.length < 8) { message.textContent = '账号不能为空，密码至少 8 位。'; return; }
            if (mode === 'register' && !invite_code) {
                message.textContent = role === 'student' ? '请输入教师提供的班级邀请码。' : '请输入教师邀请码。';
                return;
            }
            let request = ++authRequest, owner = currentAuthContext();
            const current = () => request === authRequest && owner === currentAuthContext();
            button.disabled = true; message.textContent = '';
            try {
                let justRegistered = false;
                if (mode === 'register') {
                    const reg = await _nativeFetch(`${API_BASE}/api/auth/register`, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({user_id,password,role,invite_code})});
                    if (!current()) return;
                    if (!reg.ok) { const x = await reg.json().catch(() => ({})); throw new Error(x.detail || '注册失败'); }
                    const result = await reg.json();
                    if (!current()) return;
                    if (result.approval_status === 'pending') {
                        authOpen('login');
                        document.getElementById('auth-user-id').value = user_id;
                        message.textContent = '入班申请已提交，教师审核通过后即可登录。';
                        return;
                    }
                    justRegistered = true;
                }
                if (!current()) return;
                const login = await _nativeFetch(`${API_BASE}/api/auth/login`, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({user_id,password})});
                if (!current()) return;
                if (!login.ok) { const x = await login.json().catch(() => ({})); throw new Error((justRegistered ? '账号已创建，但自动登录失败：' : '') + (x.detail || '登录失败，请稍后重试。')); }
                const d = await login.json();
                if (!current()) return;
                resetAccountState();
                localStorage.setItem('c_edu_token',d.access_token); localStorage.setItem('c_edu_role',d.role); localStorage.setItem('c_edu_user_id',user_id);
                request = authRequest; owner = currentAuthContext();
                refreshAuthBar(); authClose();
                if (d.role === 'teacher' || d.role === 'admin') { loadClassrooms(); gotoTab('overview'); }
                else if (d.approval_status === 'approved') { await StudentExamFlow.ensure(); if (current()) gotoTab('my-diagnosis'); }
                else { alert('已提交入班申请，等待教师审核后即可查看诊断和开始练习。'); }
                if (current() && urlParams.get('view') === 'paper-check') gotoTab('paper-check');
            } catch (error) { if (current()) message.textContent = error.message || '操作失败，请稍后重试。'; }
            finally { if (current()) button.disabled = false; }
        }
        async function authLogin() { authOpen('login'); }
        function authLogout(){resetAccountState();localStorage.removeItem('c_edu_token');localStorage.removeItem('c_edu_role');localStorage.removeItem('c_edu_user_id');window.StudentExamFlow?.render();refreshAuthBar();
            // 卸载账号专属的图表、名单、上传草稿与在途回调。
            location.reload();
        }
        window.addEventListener('storage', event => {
            if (event.key === 'c_edu_token' || event.key === null) location.reload();
        });
        async function loadClassrooms() {
            const box=document.getElementById('class-management-list');
            if (!box || !['teacher', 'admin'].includes(localStorage.getItem('c_edu_role'))) return;
            try {
                const [classRes, statsRes] = await Promise.all([
                    fetch(`${API_BASE}/api/auth/classes`),
                    fetch(`${API_BASE}/api/class-stats`).catch(() => null)
                ]);
                if (!classRes.ok) throw new Error('HTTP '+classRes.status);
                const d = await classRes.json();
                const stats = statsRes && statsRes.ok ? await statsRes.json().catch(() => ({})) : {};
                const rosterSummary = Number.isFinite(stats.total_students)
                    ? `<div style="padding:8px 0 4px;font-size:14px;color:#1a237e;">名单 ${stats.total_students} 人 · 已注册 ${stats.registered_count || 0} 人 · 待审核 ${stats.pending_count || 0} 人</div>
                       <div style="padding-bottom:8px;font-size:12px;color:#888;">名单以教师导入并发布的数据集为准；未注册学生有成绩但没有账号，学生用学号注册并审核通过后才能登录。下面班级卡的「已审核账号」只统计账号数，不等于班级人数。</div>`
                    : '';
                const cards = (d.classes||[]).map(c => {
                    const pending=(c.pending_students||[]).map(s=>`<button type="button" data-class-id="${esc(c.id)}" data-student-id="${esc(s.user_id)}" onclick="approveStudentFromButton(this)" style="margin:4px 6px 0 0;padding:4px 8px;">审核 ${esc(s.user_id)}</button>`).join('');
                    return `<div style="padding:9px 0;border-top:1px solid #eef0f7;"><b>${esc(c.name)}</b> · 已审核账号 ${c.student_count} 个　邀请码：<code style="font-size:14px;color:#1a237e;">${esc(c.invite_code)}</code>${pending ? `<div style="margin-top:6px;color:#8a5a00;">待审核：${pending}</div>` : ''}</div>`;
                }).join('') || '尚未创建班级。创建后将邀请码发给学生；学生需用学号注册。';
                box.innerHTML = rosterSummary + cards;
            } catch(e) { box.textContent='班级信息加载失败：'+e.message; }
        }
        async function approveStudentFromButton(button) { const classId=button.dataset.classId, studentId=button.dataset.studentId; button.disabled=true; try { const r=await fetch(`${API_BASE}/api/auth/classes/${encodeURIComponent(classId)}/students/${encodeURIComponent(studentId)}/approve`,{method:'POST'}); const d=await r.json(); if (!r.ok) throw new Error(d.detail||'审核失败'); await loadClassrooms(); } catch(e) { button.disabled=false; alert('审核失败：'+e.message); } }
        async function createClassroom() { const input=document.getElementById('new-class-name'); const name=input.value.trim(); if (!name) { input.focus(); return; } try { const r=await fetch(`${API_BASE}/api/auth/classes`,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name})}); const d=await r.json(); if (!r.ok) throw new Error(d.detail||'创建失败'); input.value=''; await loadClassrooms(); } catch(e) { alert('创建班级失败：'+e.message); } }
        document.addEventListener('DOMContentLoaded',refreshAuthBar);
        document.addEventListener('DOMContentLoaded',()=>{ document.getElementById('auth-role').addEventListener('change',authRoleChange); loadClassrooms(); });

        // 图谱全局状态：kgState=最近一次 /api/kg 数据，kgChart=ECharts 实例
        let kgState = null;
        let kgChart = null;

        // 内联 SVG 图标（零网络依赖）
        const ICONS = {
            empty: '<svg viewBox="0 0 48 48" width="48" height="48" fill="none" stroke="#9eacd2" stroke-width="2.5"><rect x="7" y="9" width="34" height="30" rx="6"/><path d="M8 27h9l3 4h8l3-4h9M17 17h14M17 22h8"/></svg>',
            loading: '<svg viewBox="0 0 24 24" width="28" height="28" fill="none" stroke="#5c6bc0" stroke-width="2.5" stroke-linecap="round"><path d="M12 3a9 9 0 109 9" opacity="0.3"/><path d="M12 3a9 9 0 019 9"><animateTransform attributeName="transform" type="rotate" from="0 12 12" to="360 12 12" dur="0.9s" repeatCount="indefinite"/></path></svg>'
        };

        // 加载中 / 空态渲染（产品化：友好提示替代白屏/alert）
        function loadingHTML() {
            return `<div style="display:flex;justify-content:center;align-items:center;padding:36px;color:#5c6bc0;font-size:14px;">${ICONS.loading}<span style="margin-left:10px;">加载中...</span></div>`;
        }
        function emptyHTML(msg) {
            return `<div style="display:flex;flex-direction:column;align-items:center;padding:44px;color:#888;">
                ${ICONS.empty}<p style="margin-top:14px;font-size:14px;">${msg}</p>
            </div>`;
        }
