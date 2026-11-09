/* Presentation only: preserves the existing account, permissions and teaching workflows. */
(() => {
    'use strict';
    const pages = {
        overview: ['教学工作台', '把批改、诊断与针对性辅导，连成一条清晰的教学主线。'],
        'exam-process': ['考试与批改', '导入试卷与学生作答，核对识别结果，再查看批改依据。'],
        'paper-check': ['答卷纠错', '上传已作答的试卷，检查对错，再对着原卷里的题目一对一讨论。'],
        'class-analysis': ['班级诊断', '先找到共性薄弱点，再选择需要针对性帮助的学生。'],
        'student-intervention': ['学生干预', '将诊断变成可以执行的任务，并跟进练习与改善。'],
        'my-diagnosis': ['我的诊断', '了解这次作答暴露的问题，找到最值得先补的知识点。'],
        'learning-tasks': ['练习任务', '按建议完成练习，逐步补齐薄弱点。'],
        'learning-progress': ['学习进步', '回看已完成的任务和复测结果，了解自己的变化。'],
        student: ['学生诊断', '从作答证据、薄弱点与前置知识，理解学生为什么出错。'],
        class: ['班级统计', '查看班级整体表现，并与个体诊断结合分析。'],
        recommend: ['学习处方', '将优先补习的知识点，转化为有顺序的练习计划。'],
        trace: ['薄弱点溯源', '查看题目证据与知识依赖，不只看一个掌握度数字。'],
        upload: ['数据导入与导出', '核对班级、学号和数据格式，保留可追溯的导入记录。'],
        practice: ['自主练习', '从一题开始：作答、查看反馈，再问清不理解的地方。'],
        progress: ['学习进步', '把练习记录和诊断结果放在一起，观察真实的学习变化。'],
        wrongbook: ['我的错题本', '回到原始作答，查看解析，和老师一起弄懂每一道错题。'],
        homework: ['布置作业', '围绕学生的薄弱点安排任务，跟进完成情况。'],
        autopaper: ['智能组卷', '选择知识点与题目要求，生成后核对试卷内容。'],
        myhw: ['我的作业', '查看老师安排的任务，完成后核对结果与反馈。'],
        finexam: ['期末机考', '检查考试说明与运行环境，再开始作答。'],
        creport: ['教学报告', '汇总班级表现与干预结果，为下一轮教学提供依据。'],
        grade: ['自动批改', '查看每题答案、测试结果与复核状态，理解评分依据。'],
        review: ['人工复核', '优先处理系统不能确定的题目，保留明确的裁决依据。'],
        tutor: ['AI 讲解课堂', '核对题目与作答 → 分步讲解 → 随时追问 → 再练一题。']
    };
    const roleLabels = {teacher:'教师工作台', student:'学生学习空间', admin:'系统管理空间'};
    for (const [name, [title, description]] of Object.entries(pages)) {
        const panel = document.getElementById(`section-${name}`);
        if (!panel || panel.querySelector('.workspace-intro')) continue;
        const intro = document.createElement('header');intro.className='workspace-intro';
        const kicker=document.createElement('p');kicker.className='workspace-kicker';kicker.textContent='C LANGUAGE · LEARNING WORKSPACE';
        const heading=document.createElement('h2');heading.className='workspace-title';heading.textContent=title;
        const summary=document.createElement('p');summary.className='workspace-description';summary.textContent=description;
        intro.append(kicker,heading,summary);panel.prepend(intro);
    }
    function refresh() {
        let role='';try {role=localStorage.getItem('c_edu_role') || '';} catch (_) { /* Read-only visitor view. */ }
        document.body.dataset.workspaceRole=roleLabels[role] ? role : 'visitor';
        const context=document.getElementById('workspace-context');
        if(context)context.textContent=roleLabels[role] || '欢迎来到你的学习工作台';
        const label=document.getElementById('auth-label');if(label)label.textContent=roleLabels[role] || '未登录';
        const signedIn=Boolean(roleLabels[role]);
        const welcome=document.getElementById('section-overview')?.querySelector('.workspace-intro');
        if(welcome){
            welcome.children[1].textContent=signedIn ? pages.overview[0] : '让每一次作答，都有清晰的下一步';
            welcome.children[2].textContent=signedIn ? pages.overview[1] : '从试卷批改、薄弱点定位，到讲解与练习，把教与学真正连起来。';
        }
        for(const [id,visible] of [['auth-login',!signedIn],['auth-register',!signedIn],['auth-logout',signedIn]]) {
            const control=document.getElementById(id);if(control)control.style.display=visible ? '' : 'none';
        }
        resizeCharts();
    }
    const nav=document.getElementById('main-nav');
    const breakpoint=window.matchMedia?.('(min-width:1001px)');
    function orientation() {if(nav)nav.setAttribute('aria-orientation',breakpoint?.matches ? 'vertical' : 'horizontal');}
    breakpoint?.addEventListener?.('change',orientation);
    // The side rail changes the available width. Keep existing ECharts instances fitted.
    let resizeFrame=null;
    function resizeCharts() {
        if(resizeFrame!==null)return;
        const schedule=window.requestAnimationFrame?.bind(window) || (callback=>{callback();return null;});
        resizeFrame=schedule(()=>{resizeFrame=null;
            for(const node of document.querySelectorAll('.chart-container'))
                if(node.clientWidth>0 && node.clientHeight>0)window.echarts?.getInstanceByDom(node)?.resize();
        });
    }
    window.addEventListener('resize',resizeCharts);
    const workspace=document.getElementById('workspace-content');
    if(window.ResizeObserver && workspace)new window.ResizeObserver(resizeCharts).observe(workspace);
    document.addEventListener('keydown',event=>{
        const modal=document.getElementById('auth-modal'),form=document.getElementById('auth-form');
        if(!modal || modal.style.display!=='flex' || !form)return;
        if(event.key==='Escape'){event.preventDefault();window.authClose?.();return;}
        if(event.key!=='Tab')return;
        const controls=Array.from(form.querySelectorAll('button, input:not([type="hidden"]), select, a[href], [tabindex="0"]'))
            .filter(node=>!node.disabled && node.getClientRects().length);
        if(!controls.length)return;
        const first=controls[0],last=controls.at(-1),current=document.activeElement;
        if(!controls.includes(current) || (!event.shiftKey && current===last) || (event.shiftKey && current===first)){
            event.preventDefault();(event.shiftKey ? last : first).focus();
        }
    });
    window.WorkspaceUI={refresh};refresh();orientation();
})();
