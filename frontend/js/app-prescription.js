/* Extracted classic script; see FRONTEND_FLOW_GUIDE.md for load order. */
        // ==========================================================================
        // 处方笺 v2 · 共享渲染层（「学习处方」与「本次考试处方」共用同一套视觉语言）
        // --------------------------------------------------------------------------
        // 只做信息组织与视觉表达，后端接口与数据结构完全不变：
        //   · 严重度分档、排序优先级、候选标记，全部由既有字段前端派生；
        //   · 判定阈值来源（写死在界面文案里，可追溯、可核对）：
        //       学习处方     = 历史诊断掌握度 < 40%     ← utils/analysis.py  WEAK_THRESHOLD
        //       本次考试处方 = 本卷知识点得分率 < 60%   ← utils/paper_bank.py WEAK_THRESHOLD
        //     两者口径不同、刻意不混用，界面上如实标注，避免被误当成同一件事。
        //   · 分档一律"颜色 + 文字 + 符号"三重编码，颜色从不单独承担含义。
        // ==========================================================================
        const RX_TIERS = [
            { k: 'sev3', name: '重度薄弱', short: '重度', sym: '●●●', hint: '掌握度不足判定线的一半' },
            { k: 'sev2', name: '中度薄弱', short: '中度', sym: '●●', hint: '明显低于判定线' },
            { k: 'sev1', name: '轻度薄弱', short: '轻度', sym: '●', hint: '接近判定线，收尾即可' },
        ];
        const RX_COLOR = { sev3: 'var(--rx-sev3)', sev2: 'var(--rx-sev2)', sev1: 'var(--rx-sev1)' };

        // 分档：后端只返回"薄弱集合"（< 阈值）内的知识点，故三档按"离判定线多远"等分
        function rxTierOf(mastery, threshold) {
            const m = Number(mastery) || 0;
            if (m < threshold * 0.5) return 'sev3';
            if (m < threshold * 0.75) return 'sev2';
            return 'sev1';
        }

        const rxPct = v => Math.round((Number(v) || 0) * 100) + '%';
        // 定位用（保留一位小数，避免条宽抖动）；标签一律用上面的 rxPct
        const rxW = v => Math.max(0, Math.min(100, (Number(v) || 0) * 100)).toFixed(1);

        // 可练题量：优先用后端给的难度阶梯供给总数，缺失时退回挂靠题数
        function rxSupplyCount(d) {
            const c = d && d.ladder && d.ladder.counts;
            if (c) return Object.keys(c).reduce((a, k) => a + (Number(c[k]) || 0), 0);
            return ((d && d.practice_questions) || []).length;
        }

        // 刻度尺：把"判定线"与"班级均值"直接画在掌握度条上 —— 判定规则不再靠脑补
        function rxRuler(mastery, threshold, classAvg) {
            const avg = (classAvg == null) ? ''
                : `<span class="rx-ruler-avg" style="left:${rxW(classAvg)}%"
                        title="班级平均 ${rxW(classAvg)}%"></span>`;
            const aria = `掌握度 ${rxW(mastery)}%，薄弱判定线 ${rxW(threshold)}%`
                + (classAvg == null ? '' : `，班级平均 ${rxW(classAvg)}%`);
            return `
                <div class="rx-ruler" role="img" aria-label="${aria}">
                    <span class="rx-ruler-fill" style="width:${rxW(mastery)}%"></span>
                    ${avg}
                    <span class="rx-ruler-line" style="left:${rxW(threshold)}%"><i>判定线 ${rxPct(threshold)}</i></span>
                </div>`;
        }

        // 刻度尺下方的文字读数：差值写出来，不依赖"看颜色深浅"
        function rxRulerCap(mastery, threshold, o) {
            o = o || {};
            const gapPts = (threshold - (Number(mastery) || 0)) * 100;
            const gap = gapPts >= 0
                ? `低于判定线 ${gapPts.toFixed(0)} 点`
                : `高于判定线 ${Math.abs(gapPts).toFixed(0)} 点`;
            const bits = [
                `<span>你 <b>${rxPct(mastery)}</b></span>`,
                `<span class="rx-ruler-gap">${gap}</span>`,
            ];
            if (o.classAvg != null) bits.push(`<span>班级均 ${rxPct(o.classAvg)}</span>`);
            if (o.peerPct != null) bits.push(`<span>你超过 ${Math.round((Number(o.peerPct) || 0) * 100)}% 同学</span>`);
            if (o.classAvg != null && (Number(o.classAvg) || 0) < threshold) {
                bits.push('<span>（该点全班偏难，你不算差）</span>');
            }
            return `<div class="rx-ruler-cap">${bits.join('')}</div>`;
        }

        // 练习题 chip：优先真实题号（统一键，点击即作答）；无挂靠题时退回文案槽位并如实标注
        // withMin = true 时带上预计耗时，把"做题"变成可以安排进时间表的具体动作
        const RX_MINUTES = { '入门': 5, '进阶': 10, '挑战': 20 };
        function rxPracChips(d, limit, withMin) {
            const n = limit || 99;
            const pq = (d.practice_questions || []).slice(0, n);
            if (pq.length) {
                return pq.map((p, i) => {
                    const key = p.question_id || p.title || '';
                    const mins = (withMin && RX_MINUTES[p.difficulty])
                        ? ` · 约 ${RX_MINUTES[p.difficulty]} 分钟` : '';
                    // 第一道标记"先做"：从哪道开始不需要再想
                    const label = `${i === 0 ? '先做 · ' : ''}${p.title || p.question_id || ''}`
                        + `${p.difficulty ? ' · ' + p.difficulty : ''}${mins}`;
                    return `<span class="rx-prac rx-link${i === 0 ? ' rx-prac-start' : ''}"
                        title="${esc(p.desc || p.stem || '')}（点击直接作答）"
                        onclick="startKeyPractice(${d.kp_id}, '${esc(key)}')">${esc(label)}</span>`;
                }).join('');
            }
            return (d.practices || []).slice(0, n).map(p =>
                `<span class="rx-prac rx-link" title="${esc(p.desc || '')}（该知识点暂无挂靠题，去练习页自选）"
                    onclick="goPractice(${d.kp_id})">${esc(p.title)}${p.difficulty ? ' · ' + esc(p.difficulty) : ''}</span>`
            ).join('');
        }

        // 候选集合：后端只在「学习路径」里给了 role，这里回收到 Dx 上，省去"往下翻才知道谁是前置薄弱候选"
        function rxIsPrerequisiteCandidate(role) {
            return /^(?:前置薄弱候选|根源)/.test(String(role || ''));
        }

        function rxRootIds(stages) {
            const s = new Set();
            (stages || []).forEach(st => (st.items || []).forEach(it => {
                if (rxIsPrerequisiteCandidate(it.role)) s.add(it.kp_id);
            }));
            return s;
        }

        // 单张诊断卡：按严重度决定"给多少信息"
        //   重度 = 全给（全部错因 + 全部练习题 + 阶梯供给）
        //   中度 = 错因与练习各留 2 条，其余提示"见下方处方 R"
        //   轻度 = 紧凑单行，只保留"是哪个点 + 差多少"（练习入口在下方处方 R 仍有）
        function rxCardHTML(r, opt) {
            const d = r.d;
            const tier = opt.tier;
            const meta = RX_TIERS.find(t => t.k === tier);
            const qNos = opt.showQuestionNos && (d.question_nos || []).length
                ? ` · 本次第 ${d.question_nos.join('、')} 题` : '';
            const head = `
                <div class="rx-dx-head">
                    <span class="rx-sev ${tier}"><span class="sym">${meta.sym}</span>${meta.short}</span>
                    <span class="rx-kp-name">${esc(d.kp_name || '')}</span>
                    ${r.root ? '<span class="rx-root-tag">◆ 前置薄弱候选</span>' : ''}
                    <span class="rx-mastery" style="color:${RX_COLOR[tier]};margin-left:auto;">${rxPct(d.mastery)}</span>
                </div>
                <div class="rx-dx-chapter">${esc(d.chapter || '')}${qNos}</div>`;

            const ruler = rxRuler(d.mastery, opt.threshold, opt.showClassAvg ? d.class_avg : null);
            const cap = rxRulerCap(d.mastery, opt.threshold, {
                classAvg: opt.showClassAvg ? d.class_avg : null,
                peerPct: opt.showClassAvg ? d.peer_pct : null,
            });

            if (tier === 'sev1') {
                return `<article class="rx-dx-item sev1" tabindex="0">${head}${ruler}${cap}</article>`;
            }

            const limit = (tier === 'sev3') ? 99 : 2;
            const all = (d.errors || []);
            const errs = all.slice(0, limit)
                .map(e => `<span class="rx-err">${esc(e.name || e)}</span>`).join('');
            const chips = rxPracChips(d, limit);
            const ladder = (tier === 'sev3' && d.ladder)
                ? ladderSupply(d.ladder.counts, d.ladder.complete) : '';
            const more = all.length > limit
                ? `<div class="rx-dx-note">另有 ${all.length - limit} 条错因列在下方「处方 R」</div>` : '';

            return `
                <article class="rx-dx-item ${tier}" tabindex="0">
                    ${head}
                    ${ruler}
                    ${cap}
                    <div class="rx-errs">${errs || '<span class="rx-err">暂无归类错因</span>'}</div>
                    <div class="rx-pracs">${chips || '<span class="rx-prac">（题库暂无该知识点练习题）</span>'}</div>
                    ${ladder}
                    ${more}
                </article>`;
        }

        // 诊断 Dx 段：优先补 → 分布带 → 判定口径 → 三档分组 → 达标说明
        function rxDiagnosisHTML(items, opt) {
            const list = items || [];
            if (!list.length) return '';
            const threshold = opt.threshold;
            const rootIds = opt.rootIds || new Set();

            // 排序优先级：① 严重度（重→轻，决定"先补哪个"）
            //             ② 同级内「前置薄弱候选」优先（前置关联提供核查顺序，不保证后续知识点会改善）
            //             ③ 同级内掌握度更低者优先
            const rank = { sev3: 0, sev2: 1, sev1: 2 };
            const rows = list.map((d, i) => ({
                d, i,
                tier: rxTierOf(d.mastery, threshold),
                root: rootIds.has(d.kp_id),
            })).sort((a, b) =>
                (rank[a.tier] - rank[b.tier]) ||
                (Number(b.root) - Number(a.root)) ||
                ((Number(a.d.mastery) || 0) - (Number(b.d.mastery) || 0)) ||
                (a.i - b.i));

            const counts = { sev3: 0, sev2: 0, sev1: 0 };
            rows.forEach(r => counts[r.tier]++);

            // ① 最薄弱：把"第一眼该看哪条"抬到最上面
            //    （按严重度取第一，故这里叫"最薄弱"而非"先修"——先修顺序见下方「处方 R」）
            const top = rows[0];
            const topMeta = RX_TIERS.find(t => t.k === top.tier);
            const firstBox = `
                <div class="rx-first">
                    <span class="rx-sev ${top.tier}"><span class="sym">${topMeta.sym}</span>${topMeta.short}</span>
                    <div>
                        <div class="rx-first-k">最薄弱：${esc(top.d.kp_name || '')}${top.root ? ' · 前置薄弱候选' : ''}</div>
                        <div class="rx-first-t">掌握度 ${rxPct(top.d.mastery)}，${((threshold - (Number(top.d.mastery) || 0)) * 100).toFixed(0)} 点低于判定线 · 可练 ${rxSupplyCount(top.d)} 道</div>
                    </div>
                </div>`;

            // ② 分布带：段宽 ∝ 该档知识点数量，一眼看全局规模
            const gauge = `
                <div class="rx-gauge-row">
                    <div class="rx-gauge">
                        ${RX_TIERS.filter(t => counts[t.k]).map(t => `
                            <span class="rx-gauge-seg ${t.k}" style="flex:${counts[t.k]}">
                                <b>${counts[t.k]}</b><i>${t.short}</i>
                            </span>`).join('')}
                    </div>
                    <span class="rx-gauge-total">
                        共 <b>${rows.length}</b> 个薄弱知识点<br><i>按严重度分档，从重到轻</i>
                    </span>
                </div>`;

            // ③ 判定口径：把阈值、来源与排序规则写在明面上
            const rubric = `
                <div class="rx-rubric">
                    <span>判定依据：<b>${esc(opt.rubric || '')}</b></span>
                    <span class="rx-src">数据来源：${esc(opt.source || '')}</span>
                    <span class="rx-src">排序：严重度 → 同级内前置薄弱候选 → 掌握度；先修顺序见下方「处方 R」</span>
                </div>`;

            // ④ 三档分组
            const tiers = RX_TIERS.filter(t => counts[t.k]).map((t, ti) => `
                <div class="rx-tier ${t.k}" style="animation-delay:${(ti + 2) * 80}ms">
                    <div class="rx-tier-head">
                        <span class="rx-tier-name">${t.name}</span>
                        <span class="rx-tier-hint">${t.hint}</span>
                        <span class="rx-tier-count">${counts[t.k]} 个</span>
                    </div>
                    ${rows.filter(r => r.tier === t.k).map(r => rxCardHTML(r, {
                        threshold, tier: t.k,
                        showClassAvg: opt.showClassAvg, showQuestionNos: opt.showQuestionNos,
                    })).join('')}
                </div>`).join('');

            // ⑤ 达标：不占卡片，只留一条汇总
            const met = (opt.metCount != null && opt.metCount > 0)
                ? `<div class="rx-met" style="animation-delay:440ms">
                       <span>另有 <b>${opt.metCount}</b> 个知识点已达标</span>
                       <span class="rx-met-note">≥ ${rxPct(threshold)} 不进本笺</span>
                   </div>`
                : `<div class="rx-met" style="animation-delay:440ms">
                       <span>已达标的点不进本笺</span>
                       <span class="rx-met-note">判定线以上（≥ ${rxPct(threshold)}）视为达标</span>
                   </div>`;

            return firstBox + gauge + rubric + tiers + met;
        }

        // ====== 学习推荐 v3 · 学习补丁卡 ======
        // 角色标签说人话：后端 role 是机器口径（"前置薄弱候选（需优先巩固）"），
        // 学生看到的应该是"这步先干什么"。原值放 title 里，可追溯。
        function rxRoleLabel(role) {
            return rxIsPrerequisiteCandidate(role) ? '优先核查前置' : '重点练习';
        }

        // 单张补丁卡：📖 人话 → 🔑 口诀 → ⚠️ 考场坑 → ❌✅ 对照 / 🎯 真题（折叠）→ ▶ 现在就练
        // 默认只展开"记得住"的三行；长内容折起来，29 个点扫读也不累。
        function rxKitHTML(it) {
            const k = it.kit || {};
            const demo = k.demo || {};
            const ex = k.exam || null;
            const kind = rxIsPrerequisiteCandidate(it.role) ? 'root' : 'weak';
            // 图谱关联的后续知识点数量；关联数量不等同学习改善效果
            const drives = Number(it.drives) || 0;

            const demoHTML = (demo.bad || demo.good) ? `
                <details class="rx-fold">
                    <summary>❌/✅ 代码对照</summary>
                    <div class="rx-demo">
                        ${demo.bad ? `<div class="rx-demo-row bad">
                            <span class="rx-demo-tag">❌ 你会这么写</span><pre>${esc(demo.bad)}</pre></div>` : ''}
                        ${demo.good ? `<div class="rx-demo-row good">
                            <span class="rx-demo-tag">✅ 该这么写</span><pre>${esc(demo.good)}</pre></div>` : ''}
                    </div>
                    ${demo.note ? `<div class="rx-demo-note">${esc(demo.note)}</div>` : ''}
                </details>` : '';

            const opts = (ex && ex.options)
                ? Object.keys(ex.options).map(o => `<li>${esc(o)}. ${esc(ex.options[o])}</li>`).join('')
                : '';
            const examHTML = ex ? `
                <details class="rx-fold">
                    <summary>🎯 真题长这样</summary>
                    <div class="rx-exam">
                        <div class="rx-exam-tag">题库真题 ${esc(ex.question_id || '')}${ex.difficulty ? ' · ' + esc(ex.difficulty) : ''}</div>
                        <div class="rx-exam-stem">${esc(ex.stem || '')}</div>
                        ${opts ? `<ul class="rx-exam-opts">${opts}</ul>` : ''}
                        ${ex.analysis ? `<div class="rx-exam-an">${esc(ex.analysis)}</div>` : ''}
                    </div>
                </details>` : '';

            const errs = (it.errors || [])
                .map(e => `<span class="rx-err">${esc(e.name || e)}</span>`).join('');
            const chips = rxPracChips(it, 99, true);

            return `
                <article class="rx-kit" data-kind="${kind}">
                    <div class="rx-kit-head">
                        <span class="rx-role" data-kind="${kind}" title="${esc(it.role || '')}">${rxRoleLabel(it.role)}${drives > 0 ? ` · 关联后续知识点 ${drives} 个` : ''}</span>
                        <span class="rx-kit-kp">${esc(it.kp_name || '')}</span>
                        <span class="rx-kit-m">掌握度 ${rxPct(it.mastery)}</span>
                    </div>
                    ${k.say ? `<p class="rx-say">${esc(k.say)}</p>` : ''}
                    ${k.mnemonic ? `<p class="rx-mnem">${esc(k.mnemonic)}</p>` : ''}
                    ${k.trap ? `<p class="rx-trap">${esc(k.trap)}</p>` : ''}
                    ${(demoHTML || examHTML) ? `<div class="rx-fold-row">${demoHTML}${examHTML}</div>` : ''}
                    ${errs ? `<div class="rx-kiterr">常见错法<div class="rx-errs">${errs}</div></div>` : ''}
                    <div class="rx-pracs">
                        <span class="rx-do-t">▶ 现在就练</span>
                        ${chips || '<span class="rx-prac">（题库暂无该知识点的题）</span>'}
                    </div>
                </article>`;
        }

        // 速记条：从处方 R 里按先修顺序取前 3 个点，只留口诀。
        // 一次要背的东西超过 3 条就等于没背——这里刻意限量。
        function rxCheatHTML(stages) {
            const seen = new Set();
            const picks = [];
            (stages || []).forEach(st => (st.items || []).forEach(it => {
                const mn = (it.kit || {}).mnemonic;
                if (!mn || seen.has(it.kp_id)) return;
                seen.add(it.kp_id);
                if (picks.length < 3) picks.push({ kp: it.kp_name, mn });
            }));
            if (!picks.length) return '';
            return `
                <div class="rx-cheat">
                    <div class="rx-cheat-h">优先复习要点
                        <i>按先修顺序最多列出 3 个知识点，复习后用练习检验</i></div>
                    <ol>
                        ${picks.map((p, i) => `<li>
                            <span class="rx-cheat-no">${i + 1}</span>
                            <span class="rx-cheat-kp">${esc(p.kp)}</span>
                            <span class="rx-cheat-mn">口诀：<b>${esc(p.mn)}</b></span>
                        </li>`).join('')}
                    </ol>
                    <div class="rx-cheat-f">背完这三句，再到下面按阶段动手 —— 每个点都带「现在就练」，点一下直接作答。</div>
                </div>`;
        }

        // 处方 R 段：用人话标题 + 分步说明 + 补丁卡重写整体呈现。
        // 后端结构未变（stages / items / role / mastery / practice_questions 全部沿用），
        // 仅新增 why / goal / kit 三个可选字段的渲染；旧字段缺失时自动降级不报错。
        function rxStagesHTML(stages) {
            const list = stages || [];
            if (!list.length) return '';

            const howto = `
                <div class="rx-howto">
                    <span class="rx-howto-t">怎么用这张单子</span>
                    <ol>
                        <li>先背口诀（🔑 那一行，一句话）</li>
                        <li>再看 ❌/✅ 对照，认出自己平时的写法</li>
                        <li>最后点「现在就练」，当场做掉第一道</li>
                    </ol>
                </div>`;

            const body = list.map(st => {
                const items = (st.items || []).map(it => rxKitHTML(it)).join('');
                const n = (st.items || []).length;
                return `
                    <div class="rx-stage">
                        <div class="rx-stage-head">
                            <span class="rx-stage-num">${st.stage}</span>
                            <span class="rx-stage-title">${esc(st.title || '')}</span>
                            <span class="rx-stage-days">${esc(st.days || '')} · ${n} 个点</span>
                        </div>
                        ${st.why ? `<p class="rx-stage-why">${esc(st.why)}</p>` : ''}
                        ${st.goal ? `<p class="rx-stage-goal">${esc(st.goal)}</p>` : ''}
                        ${items}
                    </div>`;
            }).join('');

            return howto + rxCheatHTML(list) + body;
        }

        // ====== 学习处方 ======
        async function loadRecommendSelect() {
            // 复用通用填充；选中/切换学生即生成处方，不必再点「生成处方」
            await fillStudentSelect('recommend-select', loadRecommendation);
        }

        async function loadRecommendation() {
            const sid = document.getElementById('recommend-select').value;
            const list = document.getElementById('recommend-list');
            if (!sid) {
                list.innerHTML = emptyHTML('暂无学生数据，请先到"导入导出"页上传成绩单');
                return;
            }
            list.innerHTML = loadingHTML();
            const owner = currentAuthContext();
            const current = () => owner === currentAuthContext() && sid === document.getElementById('recommend-select').value;
            try {
                const res = await fetch(`${API_BASE}/api/prescription/${sid}`);
                const data = await res.json();
                if (!current()) return;
                if (!res.ok || !Array.isArray(data.diagnosis)) throw new Error(data.detail || '处方暂不可用');
                list.innerHTML = data.diagnosis.length ? renderPrescription(data)
                    : emptyHTML('当前没有低于薄弱阈值的知识点。');
            } catch (error) {
                if (current()) list.innerHTML = errorHTML(error.message);
            }
        }

        // 学习处方渲染：优先补 → 薄弱分布 → 诊断 Dx（按严重度分档）→ 处方 R → 复诊
        // 判定口径与后端保持一致：掌握度 < 40%（utils/analysis.py WEAK_THRESHOLD）
        function renderPrescription(data) {
            const s = data.summary || {};
            const codeAdviceHTML = (data.code_advice || []).map(x => `<div style="padding:8px 0;border-bottom:1px solid #eef0f6;"><b>${esc(x.title)}</b>：${esc(x.advice)} <button type="button" data-student-id="${esc(data.student_id)}" style="margin-left:8px;font-size:12px;" onclick="startCodeRemediationFromButton(this)">开始专项训练</button></div>`).join('');
            const remediation = data.code_remediation || {};
            const remediationHTML = remediation.baseline && remediation.baseline.length ? `<div style="font-size:12px;color:#666;margin-top:8px;">训练流程：前测 ${remediation.baseline.length} 题 → 变式训练 ${(remediation.training || []).length} 题 → 后测 ${(remediation.posttest || []).length} 题。${esc(remediation.completion_rule || '')}</div>` : '';
            const TH = 0.40;
            const dxHTML = rxDiagnosisHTML(data.diagnosis, {
                threshold: TH,
                // 候选角色后端只放在 stages 里，这里回收上来，省去"往下翻才知道谁是前置薄弱候选"
                rootIds: rxRootIds(data.stages),
                showClassAvg: true,     // 该接口提供班级均值与同伴百分位
                rubric: `历史诊断掌握度 < ${rxPct(TH)} 记为薄弱，分重度 / 中度 / 轻度三档`,
                source: data.model_metadata?.version
                    ? `诊断版本 ${data.model_metadata.version}${data.model_metadata.stale ? '（有新记录待更新）' : ''}`
                    : '当前认知诊断模型',
            });
            return `
                <div class="rx-sheet rx-pad">
                    <div class="rx-sheet-head">
                        <div style="display:flex;align-items:center;gap:12px;">
                            <div class="rx-stamp">Rx</div>
                            <div>
                                <div class="rx-title">学习处方笺</div>
                                <div class="rx-sub">学生 ${esc(data.student_id)} · 薄弱 ${s.total_weak} 个 · 前置候选 ${s.root_count} 个 · ${esc(data.generated_at || '')}</div>
                            </div>
                        </div>
                    </div>
                    <div class="rx-body">
                        <div class="rx-section">
                            <div class="rx-label">诊断 Dx · 按严重度排序</div>
                            ${dxHTML}
                        </div>
                        <div class="rx-section">
                            <div class="rx-label">处方 R · 按前置关系分阶段</div>
                            ${rxStagesHTML(data.stages)}
                        </div>
                        ${codeAdviceHTML ? `<div class="rx-section"><div class="rx-label">代码行为专项训练</div>${codeAdviceHTML}${remediationHTML}</div>` : ''}
                        <div id="code-remediation-area"></div>
                    </div>
                    <div class="rx-foot">复诊：${esc((data.recheck || {}).text || '')}</div>
                </div>`;
        }
