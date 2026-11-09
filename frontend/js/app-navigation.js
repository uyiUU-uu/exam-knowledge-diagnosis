/* Extracted classic script; see FRONTEND_FLOW_GUIDE.md for load order. */
        // 图表容器复用：先销毁旧实例再 init，避免重复进入同一 Tab 导致内存泄漏与 ECharts 警告
        function chartOf(id) {
            const el = document.getElementById(id);
            const prev = el && echarts.getInstanceByDom(el);
            if (prev) prev.dispose();
            return echarts.init(el);
        }

        // ====== Tab切换 ======
        function switchTab(tab) { gotoTab(tab); }

        // 当前角色可见的 Tab（applyRole 通过 style.display 控制可见性）
        function navTabs() {
            return [...document.querySelectorAll('.nav-tab')].filter(t => t.style.display !== 'none');
        }

        // WAI-ARIA tablist 约定：只有激活项能被 Tab 键聚焦，其余用方向键切换
        function syncTabIndex(activeEl) {
            document.querySelectorAll('.nav-tab').forEach(t => { t.tabIndex = (t === activeEl) ? 0 : -1; });
        }

        function errorHTML(msg) {
            return `<div style="display:flex;flex-direction:column;align-items:center;padding:40px;color:#c62828;">
                <svg viewBox="0 0 24 24" width="44" height="44" fill="currentColor"><path d="M12 2a10 10 0 100 20 10 10 0 000-20zm1 15h-2v-2h2v2zm0-4h-2V7h2v6z"/></svg>
                <p style="margin-top:12px;font-size:14px;">${esc(msg)}</p>
            </div>`;
        }

        // 统一加载守卫：任一 loader 抛错都必须留下可读错误态，不能卡在"加载中..."
        async function guard(containerId, fn, msg) {
            const el = document.getElementById(containerId);
            try {
                await fn();
            } catch (e) {
                console.error('[加载失败]', containerId, e);
                if (el) el.innerHTML = errorHTML(msg || '数据加载失败，请确认后端已启动（默认 http://127.0.0.1:8001）');
            }
        }

        // 各 Tab 入口加载器：container 决定错误态落点，避免出现"点了没反应"的黑洞
        const TAB_LOADERS = {
            overview:  () => guard('overview-stats', loadOverview),
            'exam-process':      loadFlow,
            'paper-check':       () => window.PersonalPaperUI?.load(),
            'class-analysis':    () => guard('class-analysis-weak', loadClassAnalysis),
            'student-intervention': () => guard('intervention-detail', loadInterventionSelect),
            'my-diagnosis':      () => guard('my-diagnosis-weak', loadMyDiagnosis),
            'learning-tasks':    () => guard('learning-tasks-stages', loadLearningTasks),
            'learning-progress': () => guard('learning-progress-compare', loadLearningProgress),
            tutor:     () => guard('tutor-step-input', initTutorTab),
            // 恢复导航的旧版页面（全局视角：跨考试、学生任选），加载函数均为既有实现
            upload:    () => guard('integration-status', loadIntegrationStatus),
            student:   () => guard('student-stats', loadStudentSelect),
            'class':   () => guard('class-stats', loadClassStats),
            recommend: () => guard('recommend-list', loadRecommendSelect),
            trace:     () => guard('root-cause-list', loadTraceSelect),
            grade:     () => guard('grade-status', loadGradeTab),
            review:    () => guard('review-status', loadReviewTab),
            homework:  () => guard('hw-list', loadHomeworkTeacher),
            practice:  () => guard('practice-area', initPractice),
            wrongbook: () => guard('wb-list', () => fillStudentSelect('wb-student', loadWrongbook)),
            myhw:      () => guard('myhw-list', loadHomeworkStudent),
            progress:  () => guard('progress-empty', () => fillStudentSelect('progress-student', loadProgress)),
            finexam:   () => guard('fe-area', initFinexam),
            // autopaper / creport 无独立初始化函数：切换显示即可，操作由页内按钮触发
        };

        // 可程序化调用的跳转（不依赖内联事件 event，供处方/错题本等联动使用）
        function gotoTab(tab) {
            const el = document.getElementById('tab-' + tab)
                || navTabs().find(t => (t.getAttribute('onclick') || '').includes(`'${tab}'`));
            const panel = document.getElementById('section-' + tab);
            if (!el || !panel) return;
            const currentRole = localStorage.getItem('c_edu_role');
            const requiredRole = el.dataset.role || 'both';
            if (tab !== 'overview' && (!localStorage.getItem('c_edu_token') ||
                !['teacher', 'student', 'admin'].includes(currentRole) ||
                (currentRole !== 'admin' && requiredRole !== 'both' && requiredRole !== currentRole))) return;

            document.querySelectorAll('.nav-tab').forEach(t => {
                const on = (t === el);
                t.classList.toggle('active', on);
                t.setAttribute('aria-selected', on ? 'true' : 'false');
            });
            syncTabIndex(el);
            document.querySelectorAll('.section').forEach(s => s.classList.remove('active'));
            panel.classList.add('active');

            const loader = TAB_LOADERS[tab];
            if (loader) loader();
        }

        // 键盘导航：← → 逐个切换，Home/End 跳首尾（点击后同时切换并显示对应面板）
        document.addEventListener('keydown', (e) => {
            if (!e.target.closest || !e.target.closest('.nav-tabs')) return;
            const tabs = navTabs();
            const i = tabs.indexOf(document.activeElement);
            if (i < 0) return;
            let k = null;
            if (e.key === 'ArrowRight' || e.key === 'ArrowDown') k = (i + 1) % tabs.length;
            else if (e.key === 'ArrowLeft' || e.key === 'ArrowUp') k = (i - 1 + tabs.length) % tabs.length;
            else if (e.key === 'Home') k = 0;
            else if (e.key === 'End') k = tabs.length - 1;
            if (k === null) return;
            e.preventDefault();
            tabs[k].focus();
            tabs[k].click();
        });
