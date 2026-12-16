/* Extracted classic script; see FRONTEND_FLOW_GUIDE.md for load order. */
        // ====== 总览 ======
        async function loadOverview() {
            const statsDiv = document.getElementById('overview-stats');
            statsDiv.innerHTML = loadingHTML();
            // 知识图谱
            const kgRes = await fetch(`${API_BASE}/api/kg`);
            const kgData = await kgRes.json();
            if (!kgData.nodes || kgData.nodes.length === 0) {
                statsDiv.innerHTML = emptyHTML('知识图谱为空，请先初始化知识点数据');
                return;
            }
            renderKGChart(kgData);
            refreshGraphEditOptions();

            // 章节
            const chRes = await fetch(`${API_BASE}/api/chapters`);
            const chData = await chRes.json();
            renderChapterChart(chData);

            // 统计
            statsDiv.innerHTML = `
                <div class="stat-card"><div class="stat-value">${kgData.nodes.length}</div><div class="stat-label">知识点总数</div></div>
                <div class="stat-card"><div class="stat-value">${chData.length}</div><div class="stat-label">章节数</div></div>
                <div class="stat-card"><div class="stat-value">${kgData.edges.length}</div><div class="stat-label">知识点关联数</div></div>
                <div class="stat-card"><div class="stat-value">${kgData.nodes.filter(n => !n.prerequisites?.length).length}</div><div class="stat-label">无前置要求的知识点</div></div>
            `;
        }

        function renderKGChart(data) {
            kgState = data; // 缓存，供编辑面板/刷新使用
            const el = document.getElementById('chart-kg');
            if (kgChart) { kgChart.dispose(); }
            kgChart = echarts.init(el);

            const chapters = [...new Set(data.nodes.map(n => n.chapter))];
            const nodes = data.nodes.map(n => ({
                id: String(n.id),
                name: n.name,
                category: n.chapter,
                symbolSize: 18 + (n.prerequisites.length || 0) * 4,
                itemStyle: { color: getColorByChapter(n.chapter) },
                value: n.id
            }));
            const links = data.edges.map(e => ({
                source: String(e.source), target: String(e.target)
            }));

            kgChart.setOption({
                tooltip: {
                    formatter: p => {
                        if (p.dataType === 'edge') return `${p.data.source} → ${p.data.target}（前置）`;
                        const n = p.data;
                        return `<b>${n.name}</b><br/>ID：${n.value}　章节：${n.category}<br/>` +
                               `<span style="font-size:12px;color:#1a237e;">点击查看前后置依赖详情</span>`;
                    }
                },
                legend: {
                    data: chapters, type: 'scroll', top: 0, left: 0,
                    textStyle: { fontSize: 10 }, itemWidth: 12, itemHeight: 8
                },
                series: [{
                    type: 'graph',
                    layout: 'force',
                    roam: true,          // 可缩放 / 平移
                    draggable: true,     // 节点可拖拽
                    data: nodes,
                    links: links,
                    categories: chapters.map(c => ({ name: c })),
                    force: { repulsion: 130, edgeLength: 45, gravity: 0.08, layoutAnimation: true },
                    label: { show: true, fontSize: 10, color: '#333', position: 'bottom' },
                    edgeSymbol: ['none', 'arrow'],   // 箭头指示依赖方向
                    edgeSymbolSize: [0, 7],
                    lineStyle: { color: 'source', width: 1.2, curveness: 0.12, opacity: 0.5 },
                    emphasis: {
                        focus: 'adjacency',          // 悬停/选中时高亮前后置邻居
                        lineStyle: { width: 2.5, opacity: 0.95 }
                    },
                    // 节点逐个弹入的入场动画
                    animationDuration: 500,
                    animationDelay: idx => idx * 25,
                    animationEasing: 'elasticOut'
                }]
            });

            kgChart.on('click', params => {
                if (params.dataType === 'node' && params.data) {
                    showKPDetail(Number(params.data.value));
                }
            });
            kgChart.on('mouseout', () => {});
        }

        // ====== 图谱详情联动 ======
        async function showKPDetail(kpId) {
            const card = document.getElementById('graph-detail-card');
            card.style.display = 'block';
            const content = document.getElementById('graph-detail-content');
            content.innerHTML = loadingHTML();
            try {
                const res = await fetch(`${API_BASE}/api/kp/${kpId}`);
                const d = await res.json();
                if (!res.ok) throw new Error(d.detail || '加载失败');
                const chips = arr => arr.length
                    ? arr.map(x => `<span class="chip">${x.kp_id} ${x.kp_name}</span>`).join('')
                    : '<span style="color:#aaa;">无</span>';
                content.innerHTML = `
                    <div style="display:flex;align-items:center;gap:14px;flex-wrap:wrap;margin-bottom:12px;">
                        <div style="width:46px;height:46px;border-radius:12px;background:${getColorByChapter(d.chapter)};color:#fff;display:flex;align-items:center;justify-content:center;font-weight:700;font-size:18px;">${d.kp_id}</div>
                        <div>
                            <div style="font-weight:700;font-size:16px;">${d.kp_name}</div>
                            <div style="font-size:12px;color:#666;">章节：${d.chapter}　·　难度：${(d.difficulty||0).toFixed(2)}</div>
                        </div>
                    </div>
                    <div style="font-size:13px;margin-bottom:6px;"><strong>前置知识点</strong>（学习它之前需先掌握）：</div>
                    <div style="margin-bottom:12px;">${chips(d.prerequisites || [])}</div>
                    <div style="font-size:13px;margin-bottom:6px;"><strong>后继知识点</strong>（学习它们之前需先掌握本知识点）：</div>
                    <div>${chips(d.descendants || [])}</div>`;
            } catch (e) {
                content.innerHTML = emptyHTML('加载知识点详情失败：' + e.message);
            }
        }

        // ====== 图谱动态编辑 ======
        function refreshGraphEditOptions() {
            if (!kgState || !kgState.nodes) return;
            const nodes = kgState.nodes;
            const opts = nodes.map(n => `<option value="${n.id}">${n.id} ${n.name}</option>`).join('');
            ['edit-new-chapter'].forEach(id => {});
            // 章节下拉（现有章节 + 可选新建）
            const chapters = [...new Set(nodes.map(n => n.chapter))];
            document.getElementById('edit-new-chapter').innerHTML =
                chapters.map(c => `<option value="${c}">${c}</option>`).join('') +
                '<option value="__new__">＋ 新建章节（下方输入）</option>';
            document.getElementById('edit-new-prereq').innerHTML = opts;
            document.getElementById('edit-del-node').innerHTML = opts;
            document.getElementById('edit-add-edge-pre').innerHTML =
                '<option value="">选择前置</option>' + opts;
            document.getElementById('edit-add-edge-post').innerHTML =
                '<option value="">选择后继</option>' + opts;
            document.getElementById('edit-del-edge-pre').innerHTML =
                '<option value="">选择前置</option>' + opts;
            document.getElementById('edit-del-edge-post').innerHTML =
                '<option value="">选择后继</option>' + opts;
        }

        function setEditStatus(html, isError) {
            document.getElementById('graph-edit-status').innerHTML = html;
        }

        async function addKGNode() {
            const name = document.getElementById('edit-new-name').value.trim();
            if (!name) { setEditStatus(emptyHTML('请填写知识点名称'), true); return; }
            let chapter = document.getElementById('edit-new-chapter').value;
            if (chapter === '__new__') {
                chapter = prompt('请输入新章节名称：');
                if (!chapter || !chapter.trim()) { setEditStatus(emptyHTML('已取消或章节名为空'), true); return; }
                chapter = chapter.trim();
            }
            const difficulty = parseFloat(document.getElementById('edit-new-diff').value);
            const prerequisites = [...document.getElementById('edit-new-prereq').selectedOptions]
                .map(o => parseInt(o.value));
            setEditStatus(loadingHTML());
            try {
                const res = await fetch(`${API_BASE}/api/kg/nodes`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ name, chapter, difficulty, prerequisites })
                });
                const data = await res.json();
                if (!res.ok) throw new Error(data.detail || '添加失败');
                setEditStatus(`<div class="progress-wrap" style="color:#2e7d32;"><strong>✅ ${data.message}</strong></div>`);
                document.getElementById('edit-new-name').value = '';
                await refreshKG();
                pollRebuildJob(data.job_id);
            } catch (e) {
                setEditStatus(emptyHTML('❌ ' + e.message));
            }
        }

        async function deleteKGNode() {
            const sel = document.getElementById('edit-del-node');
            const kpId = parseInt(sel.value);
            if (!kpId) { setEditStatus(emptyHTML('请先选择要删除的知识点'), true); return; }
            const name = sel.selectedOptions[0].text;
            if (!confirm(`确定删除知识点「${name}」吗？\n将同步移除其所有依赖，并自动重建诊断模型。`)) return;
            setEditStatus(loadingHTML());
            try {
                const res = await fetch(`${API_BASE}/api/kg/nodes/${kpId}`, { method: 'DELETE' });
                const data = await res.json();
                if (!res.ok) throw new Error(data.detail || '删除失败');
                setEditStatus(`<div class="progress-wrap" style="color:#2e7d32;"><strong>✅ ${data.message}</strong></div>`);
                await refreshKG();
                pollRebuildJob(data.job_id);
            } catch (e) {
                setEditStatus(emptyHTML('❌ ' + e.message));
            }
        }

        async function addKGEdge() {
            const pre = parseInt(document.getElementById('edit-add-edge-pre').value);
            const post = parseInt(document.getElementById('edit-add-edge-post').value);
            if (!pre || !post) { setEditStatus(emptyHTML('请选择前置与后继知识点'), true); return; }
            try {
                const res = await fetch(`${API_BASE}/api/kg/edges`, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ pre_id: pre, post_id: post })
                });
                const data = await res.json();
                if (!res.ok) throw new Error(data.detail || '添加失败');
                setEditStatus(`<div class="progress-wrap" style="color:#2e7d32;"><strong>✅ ${data.message}</strong></div>`);
                await refreshKG();
            } catch (e) {
                setEditStatus(emptyHTML('❌ ' + e.message));
            }
        }

        async function deleteKGEdge() {
            const pre = parseInt(document.getElementById('edit-del-edge-pre').value);
            const post = parseInt(document.getElementById('edit-del-edge-post').value);
            if (!pre || !post) { setEditStatus(emptyHTML('请选择前置与后继知识点'), true); return; }
            try {
                const res = await fetch(`${API_BASE}/api/kg/edges`, {
                    method: 'DELETE',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ pre_id: pre, post_id: post })
                });
                const data = await res.json();
                if (!res.ok) throw new Error(data.detail || '删除失败');
                setEditStatus(`<div class="progress-wrap" style="color:#2e7d32;"><strong>✅ ${data.message}</strong></div>`);
                await refreshKG();
            } catch (e) {
                setEditStatus(emptyHTML('❌ ' + e.message));
            }
        }

        // 节点变更后：后台重建模型，前端轮询进度
        function pollRebuildJob(jobId) {
            if (!jobId) return;
            setEditStatus(`<div class="progress-wrap">🔄 诊断模型重建中…</div>`);
            const timer = setInterval(async () => {
                try {
                    const res = await fetch(`${API_BASE}/api/training-status/${jobId}`);
                    const st = await res.json();
                    const pct = Math.round(st.progress_pct || 0);
                    setEditStatus(`
                        <div class="progress-wrap">
                            🔄 ${st.reason || '模型重建'}　${pct}%
                            <div class="progress-bar-bg"><div class="progress-bar-fill" style="width:${pct}%;"></div></div>
                            <span style="font-size:12px;color:#666;">
                                Epoch ${st.epoch || 0}/${st.epochs || 100}
                                Loss ${st.train_loss != null ? st.train_loss.toFixed(4) : '--'}
                                Val AUC ${st.val_auc_defined === false ? '未定义（单类验证集）' : st.val_auc != null ? st.val_auc.toFixed(4) : '--'}
                            </span>
                        </div>`);
                    if (st.status === 'finished') {
                        clearInterval(timer);
                        const ev = st.evaluation || {};
                        setEditStatus(`
                            <div class="progress-wrap" style="color:#2e7d32;">
                                <strong>✅ 模型重建完成</strong>
                                AUC ${ev.auc_defined === false ? '未定义（单类测试集）' : ev.auc != null ? (ev.auc*100).toFixed(1)+'%' : '--'}　Accuracy ${(ev.accuracy*100).toFixed(1)}%　RMSE ${ev.rmse != null ? ev.rmse.toFixed(4) : '--'}
                            </div>`);
                        // 数据已变化，刷新各页下拉（必须同时清 data-filled，否则下次进入会跳过重取、永久停在「加载中...」）
                        ['student-select', 'recommend-select', 'trace-select'].forEach(id => {
                            const selEl = document.getElementById(id);
                            if (selEl) { selEl.innerHTML = '<option>加载中...</option>'; selEl.removeAttribute('data-filled'); }
                        });
                    } else if (st.status === 'failed') {
                        clearInterval(timer);
                        setEditStatus(emptyHTML('❌ 模型重建失败：' + (st.error || '未知错误')));
                    }
                } catch (e) { /* 网络抖动，下一轮重试 */ }
            }, 2000);
        }

        // 图谱/章节变更后统一刷新
        async function refreshKG() {
            const kgRes = await fetch(`${API_BASE}/api/kg`);
            const kgData = await kgRes.json();
            const chRes = await fetch(`${API_BASE}/api/chapters`);
            const chData = await chRes.json();
            renderKGChart(kgData);
            renderChapterChart(chData);
            refreshGraphEditOptions();
            document.getElementById('overview-stats').innerHTML = `
                <div class="stat-card"><div class="stat-value">${kgData.nodes.length}</div><div class="stat-label">知识点总数</div></div>
                <div class="stat-card"><div class="stat-value">${chData.length}</div><div class="stat-label">章节数</div></div>
                <div class="stat-card"><div class="stat-value">${kgData.edges.length}</div><div class="stat-label">知识点关联数</div></div>
                <div class="stat-card"><div class="stat-value">${kgData.nodes.filter(n => !n.prerequisites?.length).length}</div><div class="stat-label">无前置要求的知识点</div></div>`;
        }

        function renderChapterChart(chapters) {
            const chart = chartOf('chart-chapters');
            chart.setOption({
                tooltip: { trigger: 'axis' },
                xAxis: { type: 'category', data: chapters.map(c => c.name), axisLabel: { rotate: 30, fontSize: 10 } },
                yAxis: { type: 'value', name: '知识点数量' },
                series: [{
                    type: 'bar', data: chapters.map(c => c.kp_count),
                    itemStyle: { color: '#1a237e' },
                    label: { show: true, position: 'top' }
                }]
            });
        }

        // ====== 学生诊断 ======
        async function loadStudentSelect() {
            const sel = document.getElementById('student-select');
            if (sel.dataset.filled === '1') { loadStudentMastery(); return; }
            let list = [];
            try {
                const res = await fetch(`${API_BASE}/api/students`);
                if (!res.ok) throw new Error('HTTP ' + res.status);
                const data = await res.json();
                list = Array.isArray(data.students) ? data.students : [];
            } catch (e) {
                sel.innerHTML = '<option value="">名单加载失败</option>';
                sel.removeAttribute('data-filled');
                throw e;   // 交给 guard 渲染区块级错误态
            }
            const optionText = s => `${esc(s.student_name)}${s.registered ? '' : '（未注册）'}${s.approval_status === 'pending' ? '（待审核）' : ''} (正确率 ${(s.accuracy * 100).toFixed(1)}%)`;
            sel.innerHTML = list.length > 0
                ? list.map(s => `<option value="${esc(s.student_id)}">${optionText(s)}</option>`).join('')
                : '<option value="">请先导入数据</option>';
            sel.dataset.filled = '1';
            // 统一交互：进入/切换学生即出诊断，不必再点「查看诊断」
            loadStudentMastery();
        }

        async function loadStudentMastery() {
            const select = document.getElementById('student-select');
            const sid = select.value, owner = currentAuthContext();
            const current = () => owner === currentAuthContext() && sid === select.value;
            for (const id of ['chart-radar','chart-distribution','chart-heatmap']) {
                echarts.getInstanceByDom(document.getElementById(id))?.clear();
            }
            for (const id of ['kp-explain-box','kp-detail-list']) document.getElementById(id).textContent = '';
            if (!sid) {
                document.getElementById('student-stats').innerHTML =
                    emptyHTML('暂无学生数据，请先到"导入导出"页上传成绩单');
                return;
            }
            document.getElementById('student-stats').innerHTML = loadingHTML();

            // 并发拉掌握度 + 置信区间（profile），profile 失败不影响主诊断
            const [mRes, pRes] = await Promise.allSettled([
                fetch(`${API_BASE}/api/mastery/${sid}`),
                fetch(`${API_BASE}/api/profile/${sid}?mc_samples=15`)
            ]);

            let data = null;
            if (mRes.status === 'fulfilled' && mRes.value.ok) data = await mRes.value.json();
            if (!data) {
                const detail = mRes.status === 'fulfilled'
                    ? (await mRes.value.json()).detail : '后端接口异常，请稍后重试';
                if (current()) document.getElementById('student-stats').innerHTML = errorHTML(detail || '加载失败，请稍后重试');
                return;
            }

            // kp_id -> 置信区间映射
            let confMap = {};
            if (pRes.status === 'fulfilled' && pRes.value.ok) {
                const prof = await pRes.value.json();
                (prof.mastery_uncertainty || []).forEach(u => { confMap[u.kp_id] = u; });
            }

            if (!current()) return;
            // 统计卡片
            document.getElementById('student-stats').innerHTML = `
                <div class="stat-card"><div class="stat-value">${data.total_kp}</div><div class="stat-label">知识点总数</div></div>
                <div class="stat-card strong"><div class="stat-value">${data.strong_count}</div><div class="stat-label">已掌握</div></div>
                <div class="stat-card"><div class="stat-value">${data.medium_count}</div><div class="stat-label">一般</div></div>
                <div class="stat-card weak"><div class="stat-value">${data.weak_count}</div><div class="stat-label">薄弱</div></div>
            `;

            document.getElementById('student-stats').insertAdjacentHTML('beforeend', diagnosisEvidenceHTML(data, 'model'));
            // 雷达图
            renderRadar(data.radar_data);
            // 掌握度分布环形图
            renderDistribution(data.details);
            // 热力图
            renderHeatmap(data.heatmap_data, data.details);
            // 列表（带置信区间 + 为什么下钻）
            renderKPList(data.details, parseInt(sid), confMap);
        }

        // ====== 导出诊断报告 ======
        async function exportReport() {
            const sid = document.getElementById('student-select').value;
            const box = document.getElementById('student-stats');
            if (!sid) {
                box.innerHTML = emptyHTML('暂无学生数据，请先到"导入导出"页上传成绩单');
                return;
            }
            box.innerHTML = loadingHTML();
            try {
                const res = await fetch(`${API_BASE}/api/report/${sid}`);
                const data = await res.json();
                if (!res.ok) throw new Error(data.detail || '生成失败');
                if (data.download_url) await authenticatedDownload(new URL(data.download_url, API_BASE).href, '知识点诊断报告.html');
                box.innerHTML = `<div style="grid-column:span 4;padding:14px 18px;background:#e8f5e9;border-radius:10px;color:#2e7d32;font-size:14px;">
                    <strong>✅ ${esc(data.message || '报告已生成')}</strong><br/>
                    <span style="font-size:12px;color:#666;">${data.download_url ? '文件已下载，可在浏览器下载记录中查看。' : '报告已生成，当前服务未提供浏览器下载地址。'}</span>
                </div>`;
            } catch (e) {
                box.innerHTML = `<div style="grid-column:span 4;padding:14px 18px;background:#ffebee;border-radius:10px;color:#d32f2f;font-size:14px;">
                    <strong>❌ 报告生成失败：${esc(e.message)}</strong>
                </div>`;
            }
        }

        function renderRadar(radarData) {
            const chart = chartOf('chart-radar');
            chart.setOption({
                tooltip: {},
                radar: {
                    indicator: radarData.labels.map(l => ({ name: l, max: 1 })),
                    radius: '65%'
                },
                series: [{
                    type: 'radar', areaStyle: { opacity: 0.3 },
                    data: [{ value: radarData.values, name: '掌握度' }],
                    itemStyle: { color: '#1a237e' }
                }]
            });
        }

        function renderHeatmap(heatmapData, details) {
            const chart = chartOf('chart-heatmap');

            // 按章节分组（保持图谱章节顺序），章节内按知识点ID升序恢复图谱顺序
            const chapters = [];
            const byChapter = {};
            details.forEach(d => {
                if (!(d.chapter in byChapter)) { byChapter[d.chapter] = []; chapters.push(d.chapter); }
                byChapter[d.chapter].push(d);
            });
            chapters.forEach(ch => byChapter[ch].sort((a, b) => a.kp_id - b.kp_id));
            const maxCols = Math.max(...chapters.map(ch => byChapter[ch].length));

            // 数据：[x序号, y章节索引, 掌握度, 知识点名, 状态]
            const data = [];
            chapters.forEach((ch, chIdx) => {
                byChapter[ch].forEach((d, itemIdx) => {
                    data.push([itemIdx, chIdx, d.mastery, d.kp_name, d.status]);
                });
            });

            chart.setOption({
                tooltip: {
                    position: 'top',
                    formatter: p => {
                        const [col, row, val, name, status] = p.data;
                        return `<b>${name}</b><br/>章节：${chapters[row]}<br/>` +
                               `掌握度：${(val*100).toFixed(1)}%　状态：${status}`;
                    }
                },
                grid: { left: 110, bottom: 30, top: 20, right: 60 },
                xAxis: {
                    type: 'category',
                    data: Array.from({length: maxCols}, (_, i) => `#${i+1}`),
                    axisLabel: { fontSize: 10 },
                    splitArea: { show: true },
                    name: '章节内知识点序号'
                },
                yAxis: {
                    type: 'category',
                    data: chapters,
                    axisLabel: { fontSize: 12, fontWeight: 600, margin: 8 },
                    splitArea: { show: true }
                },
                visualMap: {
                    min: 0, max: 1, calculable: true,
                    orient: 'vertical', right: 0, top: 'center', height: 220,
                    text: ['掌握', '薄弱'],
                    inRange: { color: ['#43a047', '#ffb300', '#e53935'] },
                    formatter: v => (v*100).toFixed(0) + '%'
                },
                series: [{
                    type: 'heatmap',
                    data: data,
                    label: {
                        show: true,
                        formatter: p => (p.data[2]*100).toFixed(0) + '%',
                        fontSize: 12,
                        fontWeight: 600,
                        color: '#333'
                    },
                    itemStyle: { borderColor: '#ffffff', borderWidth: 4, borderRadius: 5 },
                    emphasis: {
                        itemStyle: { shadowBlur: 8, shadowColor: 'rgba(0,0,0,0.3)' }
                    }
                }]
            });
        }

        // 掌握度分布统计（环形图）
        function renderDistribution(details) {
            const chart = chartOf('chart-distribution');
            const strong = details.filter(d => d.mastery > 0.6).length;
            const weak = details.filter(d => d.mastery < 0.4).length;
            const medium = details.length - strong - weak;
            chart.setOption({
                tooltip: { trigger: 'item', formatter: '{b}: {c}个 ({d}%)' },
                legend: { bottom: 0, itemWidth: 12, itemHeight: 12 },
                series: [{
                    type: 'pie',
                    radius: ['45%', '70%'],
                    center: ['50%', '42%'],
                    avoidLabelOverlap: false,
                    itemStyle: { borderRadius: 6, borderColor: '#fff', borderWidth: 2 },
                    label: { formatter: '{b}\n{d}%', fontSize: 12 },
                    data: [
                        { value: strong, name: '已掌握', itemStyle: { color: '#43a047' } },
                        { value: medium, name: '一般', itemStyle: { color: '#ffb300' } },
                        { value: weak, name: '薄弱', itemStyle: { color: '#e53935' } }
                    ]
                }]
            });
        }

        function renderKPList(details, sid, confMap) {
            const list = document.getElementById('kp-detail-list');
            const map = confMap || {};
            list.innerHTML = details.map(d => {
                const color = d.mastery > 0.6 ? '#2e7d32' : d.mastery < 0.4 ? '#d32f2f' : '#ffc107';
                const statusText = d.status === '掌握' ? '✅ 掌握' : d.status === '薄弱' ? '❌ 薄弱' : '⚠️ 一般';
                // 置信区间小字：conf 有数据则显示 95% 区间，区间宽则警示
                const conf = map[d.kp_id];
                let ciHtml = '';
                if (conf) {
                    const half = conf.ci95_upper - conf.ci95_lower;
                    const warn = half > 0.25;
                    ciHtml = `<div class="mastery-ci${warn ? ' warn' : ''}">` +
                        `${warn ? '⚠️ 数据少 ' : ''}95%区间 ${(conf.ci95_lower*100).toFixed(0)}–${(conf.ci95_upper*100).toFixed(0)}%</div>`;
                }
                // 非"已掌握"的行提供"为什么"下钻
                const whyBtn = d.mastery > 0.6 ? '' :
                    `<button class="why-btn" data-name="${esc(d.kp_name)}" onclick="showKPExplain(${sid}, ${d.kp_id}, this.dataset.name)">❓ 为什么</button>`;
                return `
                <div class="kp-item">
                    <div>
                        <div class="kp-name">${statusText} ${esc(d.kp_name)}</div>
                        <div class="kp-chapter">${esc(d.chapter)}</div>
                    </div>
                    <div style="display:flex;align-items:center;gap:12px;">
                        ${ciHtml}
                        <div class="mastery-bar"><div class="mastery-fill" style="width:${d.mastery*100}%;background:${color}"></div></div>
                        <div class="mastery-text" style="color:${color}">${(d.mastery*100).toFixed(0)}%</div>
                        ${whyBtn}
                    </div>
                </div>`;
            }).join('');
        }

        // ====== 为什么：薄弱点可解释性下钻 ======
        async function showKPExplain(sid, kpId, kpName) {
            const box = document.getElementById('kp-explain-box');
            const owner = currentAuthContext();
            box.requestId = (box.requestId || 0) + 1;
            const request = box.requestId;
            const current = () => owner === currentAuthContext() && request === box.requestId &&
                document.getElementById('student-select').value === String(sid);
            box.innerHTML = '<div class="explain-box">正在生成解释…</div>';
            try {
                const res = await fetch(`${API_BASE}/api/explain/${sid}/${kpId}`);
                if (!res.ok) throw new Error((await res.json()).detail || '生成失败');
                const data = await res.json();
                if (!current()) return;
                // explanation 是逗号分隔的陈述，拆成要点呈现
                const parts = (data.explanation || '').split(/；|;/).filter(s => s.trim());
                box.innerHTML = `<div class="explain-box">
                    <span class="close-x" onclick="this.parentElement.remove()" title="关闭">✕</span>
                    <div class="explain-title">为什么「${esc(kpName)}」掌握度为 ${(data.mastery*100).toFixed(0)}%？</div>
                    ${parts.map(p => `<div style="margin-top:4px;">· ${esc(p)}</div>`).join('')}
                    ${data.note ? `<div class="explain-note">${esc(data.note)}</div>` : ''}
                </div>`;
                box.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
            } catch (e) {
                if (!current()) return;
                box.innerHTML = `<div class="explain-box" style="border-color:#d32f2f;background:#ffebee;color:#d32f2f;">
                    <strong>解释生成失败：${esc(e.message)}</strong></div>`;
            }
        }

        // ====== 班级统计 ======
        async function loadClassStats() {
            const statsDiv = document.getElementById('class-stats');
            statsDiv.innerHTML = loadingHTML();
            const res = await fetch(`${API_BASE}/api/class-stats`);
            const data = await res.json();
            if (!res.ok || data.message || !data.total_students) {
                for (const id of ['chart-class-chapter', 'chart-class-weakest']) {
                    echarts.getInstanceByDom(document.getElementById(id))?.clear();
                }
                if (!res.ok) {
                    statsDiv.innerHTML = errorHTML(data.detail || '统计暂不可用');
                    return;
                }
                statsDiv.innerHTML = emptyHTML(data.message || '暂无成绩数据，请先导入成绩单');
                return;
            }

            const registered = Number.isFinite(data.registered_count) ? data.registered_count : '-';
            const pending = Number.isFinite(data.pending_count) ? data.pending_count : 0;
            document.getElementById('class-stats').innerHTML = `
                <div class="stat-card"><div class="stat-value">${data.total_students}</div><div class="stat-label">名单人数</div></div>
                <div class="stat-card"><div class="stat-value">${data.total_kp}</div><div class="stat-label">知识点总数</div></div>
                <div class="stat-card strong"><div class="stat-value">${(data.class_avg_mastery*100).toFixed(0)}%</div><div class="stat-label">班级平均掌握度</div></div>
                <div class="stat-card weak"><div class="stat-value">${Object.values(data.chapter_stats).flat().filter(item => item.mastery_level === '薄弱').length}</div><div class="stat-label">班级均值低于 40% 的知识点</div></div>
                <div style="grid-column:1/-1;color:#555;font-size:13px;padding-top:8px;">名单来自数据集：已注册 ${registered} 人 · 待审核 ${pending} 人；未注册学生有成绩但没有账号，暂不能登录。</div>
            `;
            renderClassChapterChart(data.chapter_stats);
            renderWeakestChart(data.weakest_kps);
        }

        function renderClassChapterChart(chapterStats) {
            const chart = chartOf('chart-class-chapter');
            const chapters = Object.keys(chapterStats);
            chart.setOption({
                tooltip: { trigger: 'axis' },
                xAxis: { type: 'category', data: chapters, axisLabel: { rotate: 30, fontSize: 10 } },
                yAxis: { type: 'value', max: 1, name: '平均掌握度' },
                series: [{
                    type: 'bar',
                    data: chapters.map(ch => {
                        const kps = chapterStats[ch];
                        return kps.reduce((s, k) => s + k.avg_mastery, 0) / kps.length;
                    }),
                    itemStyle: { color: '#1a237e' },
                    label: { show: true, position: 'top', formatter: p => (p.value*100).toFixed(0)+'%' }
                }]
            });
        }

        function renderWeakestChart(weakest) {
            const chart = chartOf('chart-class-weakest');
            chart.setOption({
                tooltip: { trigger: 'axis' },
                xAxis: { type: 'value', max: 1 },
                grid: { left: 12, right: 52, bottom: 24, top: 22, containLabel: true },
                yAxis: { type: 'category', data: weakest.map(w => w.kp_name), axisLabel: { fontSize: 10 } },
                series: [{
                    type: 'bar',
                    data: weakest.map(w => w.avg_mastery),
                    itemStyle: { color: '#d32f2f' },
                    label: { show: true, position: 'right', formatter: p => (p.value*100).toFixed(1)+'%' }
                }]
            });
        }
