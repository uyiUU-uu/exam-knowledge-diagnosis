/* Extracted classic script; see FRONTEND_FLOW_GUIDE.md for load order. */
        // API 地址：默认与后端同一配置源（8001），支持 ?api=http://ip:8001 覆盖（现场换机演示用）
        // 优先级：URL 参数 > 同源推导（经静态服务打开时替换端口）> file:// 双击打开时的默认值
        const urlParams = new URLSearchParams(window.location.search);
        const DEFAULT_API_PORT = '8001';
        const API_BASE = urlParams.get('api')
            || (location.protocol === 'file:'
                ? `http://127.0.0.1:${DEFAULT_API_PORT}`
                : location.origin.replace(/:\d+$/, `:${DEFAULT_API_PORT}`));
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
        function authOpen(mode='login') { if(document.getElementById('auth-modal').style.display!=='flex')authPreviousFocus=document.activeElement; authMode=mode; const isReg=mode==='register'; document.getElementById('auth-title').textContent=isReg?'注册账号':'登录'; document.getElementById('auth-submit').textContent=isReg?'注册并登录':'登录'; document.getElementById('auth-switch').textContent=isReg?'已有账号？去登录':'没有账号？注册'; document.getElementById('auth-role-wrap').style.display=isReg?'block':'none'; document.getElementById('auth-message').textContent=''; document.getElementById('auth-form').reset(); authRoleChange(); document.getElementById('auth-modal').style.display='flex'; document.getElementById('auth-user-id').focus(); }
        function authRoleChange() { const isStudent = authMode === 'register' && document.getElementById('auth-role').value === 'student'; document.getElementById('auth-invite-wrap').style.display = authMode === 'register' ? 'block' : 'none'; document.getElementById('auth-student-hint').style.display = isStudent ? 'block' : 'none'; document.getElementById('auth-invite-code').placeholder = isStudent ? '请输入教师提供的班级邀请码' : '如系统要求教师邀请码，请输入'; }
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
            if (mode === 'register' && role === 'student' && !invite_code) { message.textContent = '学生注册需要输入教师提供的班级邀请码。'; return; }
            let request = ++authRequest, owner = currentAuthContext();
            const current = () => request === authRequest && owner === currentAuthContext();
            button.disabled = true; message.textContent = '';
            try {
                let justRegistered = false;
                if (mode === 'register') {
                    const reg = await _nativeFetch(`${API_BASE}/api/auth/register`, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({user_id,password,role,invite_code})});
                    if (!current()) return;
                    if (!reg.ok) { const x = await reg.json().catch(() => ({})); throw new Error(x.detail || '注册失败'); }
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
                if (d.role === 'teacher') { loadClassrooms(); gotoTab('overview'); }
                else if (d.approval_status === 'approved') { await StudentExamFlow.ensure(); if (current()) gotoTab('my-diagnosis'); }
                else { alert('已提交入班申请，等待教师审核后即可查看诊断和开始练习。'); }
                if (current() && urlParams.get('view') === 'paper-check') gotoTab('paper-check');
            } catch (error) { if (current()) message.textContent = error.message || '操作失败，请稍后重试。'; }
            finally { if (current()) button.disabled = false; }
        }
        async function authLogin() { authOpen('login'); }
        function authLogout(){resetAccountState();localStorage.removeItem('c_edu_token');localStorage.removeItem('c_edu_role');localStorage.removeItem('c_edu_user_id');window.StudentExamFlow?.render();refreshAuthBar();}
        async function loadClassrooms() {
            const box=document.getElementById('class-management-list');
            if (!box || localStorage.getItem('c_edu_role') !== 'teacher') return;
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
            overview: '<svg viewBox="0 0 24 24" width="15" height="15" fill="currentColor"><path d="M3 13h8V3H3v10zm0 8h8v-6H3v6zm10 0h8V11h-8v10zm0-18v6h8V3h-8z"/></svg>',
            student: '<svg viewBox="0 0 24 24" width="15" height="15" fill="currentColor"><path d="M12 12c2.21 0 4-1.79 4-4s-1.79-4-4-4-4 1.79-4 4 1.79 4 4 4zm0 2c-2.67 0-8 1.34-8 4v2h16v-2c0-2.66-5.33-4-8-4z"/></svg>',
            class: '<svg viewBox="0 0 24 24" width="15" height="15" fill="currentColor"><path d="M3 5v14h18V5H3zm16 12H5V7h14v10zM7 9h4v4H7V9zm6 0h4v2h-4V9zm0 4h4v2h-4v-2z"/></svg>',
            recommend: '<svg viewBox="0 0 24 24" width="15" height="15" fill="currentColor"><path d="M12 2l2.4 4.86 5.35.78-3.87 3.78.91 5.32L12 14.27 7.2 16.74l.91-5.32L4.24 7.64l5.35-.78L12 2z"/></svg>',
            trace: '<svg viewBox="0 0 24 24" width="15" height="15" fill="currentColor"><path d="M12 2a10 10 0 100 20 10 10 0 000-20zm-1 17.93A8 8 0 014 12a7.9 7.9 0 01.54-2.84L12 16.6v3.33zm2 0v-5.1l-6.9-6.9A8 8 0 0113 19.93zM19.6 8.6L12 16.2V4.06A8 8 0 0119.6 8.6z"/></svg>',
            upload: '<svg viewBox="0 0 24 24" width="15" height="15" fill="currentColor"><path d="M19.35 10.04A7.49 7.49 0 0012 4C9.11 4 6.6 5.64 5.35 8.04A5.994 5.994 0 000 14c0 3.31 2.69 6 6 6h13c2.76 0 5-2.24 5-5 0-2.64-2.05-4.78-4.65-4.96zM14 13v4h-4v-4H7l5-5 5 5h-3z"/></svg>',
            empty: '<svg viewBox="0 0 24 24" width="48" height="48" fill="#c5cae9"><path d="M19 3H5c-1.1 0-2 .9-2 2v14c0 1.1.9 2 2 2h14c1.1 0 2-.9 2-2V5c0-1.1-.9-2-2-2zm0 16H5V5h14v14zM7 9h10V7H7v2zm0 4h10v-2H7v2zm0 4h7v-2H7v2z"/></svg>',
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
