/* Initialize after all classic feature scripts and DOM markup are available. */
document.addEventListener('DOMContentLoaded', async () => {
    try {
        applyRole();
        syncTabIndex(document.querySelector('.nav-tab[aria-selected="true"]'));
        if (localStorage.getItem('c_edu_role') === 'student') {
            await StudentExamFlow.ensure();
            gotoTab('my-diagnosis');
        }
        if (urlParams.get('view') === 'paper-check') gotoTab('paper-check');
    } catch (error) { console.error('[初始化] 学习空间加载失败', error); }
});
