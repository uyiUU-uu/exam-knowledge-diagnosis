/* Extracted classic script; see FRONTEND_FLOW_GUIDE.md for load order. */
        // ==================== TUTOR: AI 讲解 === START ====================
        let tutorState = {
            steps: [], currentStep: 0, voiceOn: false, voiceReady: false,
            exercises: [], scriptSource: 'preset',
            videoJobId: null, videoPolling: false, kpIds: [],
        };

        function initTutorTab() {
            const sidInput = document.getElementById('tutor-student-id');
            if (sidInput && !sidInput.value && currentStudentId()) sidInput.value = currentStudentId();
            // 检测中文语音
            if (window.speechSynthesis) {
                const checkVoices = () => {
                    const voices = window.speechSynthesis.getVoices();
                    tutorState.voiceReady = voices.some(v => /zh|cmn/i.test(v.lang));
                    const btn = document.getElementById('tutor-voice-btn');
                    if (btn) btn.disabled = !tutorState.voiceReady;
                };
                checkVoices();
                window.speechSynthesis.onvoiceschanged = checkVoices;
            }
        }

        function tutorUploadPhoto(input) {
            const file = input.files[0];
            if (!file) return;
            const status = document.getElementById('tutor-photo-status');
            status.textContent = '识别中...';
            const fd = new FormData();
            fd.append('file', file);
            fetch(`${API_BASE}/api/tutor/photo`, { method: 'POST', body: fd })
                .then(r => r.json())
                .then(data => {
                    if (data.ok) {
                        document.getElementById('tutor-question-text').value = data.ocr_text || '';
                        document.getElementById('tutor-manual-area').style.display = 'block';
                        tutorRenderValidation(data.validation);
                        status.textContent = `识别完成（${data.validation.question_type}）`;
                    } else {
                        status.textContent = data.reason || '识别失败';
                        document.getElementById('tutor-manual-area').style.display = 'block';
                    }
                })
                .catch(e => { status.textContent = '网络错误：' + e.message; });
        }

        function tutorRenderValidation(v) {
            const box = document.getElementById('tutor-validation');
            if (!v) { box.innerHTML = ''; return; }
            const color = v.level === 'good' ? '#43a047' : v.level === 'warning' ? '#fb8c00' : '#e53935';
            const label = v.level === 'good' ? '✓ 题目完整' : v.level === 'warning' ? '⚠ 需注意' : '✗ 有问题';
            const issues = (v.issues || []).map(i => `<div style="font-size:13px;">• ${i}</div>`).join('');
            box.innerHTML = `<div style="color:${color};font-weight:bold;">${label}（${v.question_type}）</div>${issues}`;
        }

        async function tutorExplain(context = {}) {
            const text = document.getElementById('tutor-question-text').value.trim();
            if (!text) { alert('请先输入或识别题目'); return; }
            document.getElementById('tutor-step-classroom').style.display = 'none';
            document.getElementById('tutor-step-practice').style.display = 'none';
            document.getElementById('tutor-subtitle').textContent = '生成讲解中...';
            try {
                const r = await fetch(`${API_BASE}/api/tutor/explain`, {
                    method: 'POST', headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ question_text: text, student_id: (document.getElementById('tutor-student-id') || {}).value || currentStudentId() || null, ...context }),
                });
                if (!r.ok) { const err = await r.json().catch(() => ({})); throw new Error(err.detail || ('HTTP ' + r.status)); }
                const data = await r.json();
                tutorState.steps = data.script?.steps || [];
                tutorState.scriptSource = data.script?.source || 'preset';
                tutorState.exercises = data.exercises || [];
                tutorState.currentStep = 0;
                tutorState.kpIds = data.kp_ids || [];
                const evidence = document.getElementById('tutor-evidence');
                if (data.evidence && (data.evidence.source_question_id || data.evidence.kp_ids?.length)) {
                    evidence.style.display = 'block';
                    evidence.textContent = `讲解依据：${data.evidence.source_question_id ? '错题 ' + data.evidence.source_question_id + ' · ' : ''}${data.evidence.error_pattern || '当前题目'} · 知识点 ${(data.evidence.kp_ids || []).join('、') || '系统匹配中'}。`;
                }
                // 重置视频区
                tutorState.videoJobId = null;
                document.getElementById('tutor-video-status').textContent = '';
                document.getElementById('tutor-video-progress-wrap').style.display = 'none';
                document.getElementById('tutor-video-player').style.display = 'none';
                document.getElementById('tutor-video-btn').disabled = false;

                // 批改结果
                const gbox = document.getElementById('tutor-grading-result');
                if (data.grading && data.grading.correct !== null && data.grading.correct !== undefined) {
                    const c = data.grading.correct === 1 ? '#43a047' : '#e53935';
                    gbox.innerHTML = `<div style="color:${c};font-weight:bold;">${data.grading.correct === 1 ? '✓ 作答正确' : '✗ 作答有误'}（得分 ${data.grading.score}）</div><div style="font-size:13px;color:#666;">${data.grading.reason || ''}</div>`;
                } else { gbox.innerHTML = ''; }

                document.getElementById('tutor-step-classroom').style.display = 'block';
                tutorRenderStepsNav();
                tutorShowStep(0);
                tutorRenderPractice();
            } catch (e) {
                document.getElementById('tutor-subtitle').textContent = '生成失败：' + e.message;
            }
        }

        function tutorRenderStepsNav() {
            const nav = document.getElementById('tutor-steps-nav');
            nav.innerHTML = tutorState.steps.map((s, i) =>
                `<button onclick="tutorShowStep(${i})" style="padding:4px 10px;font-size:12px;border:1px solid #c5cae9;background:#fff;border-radius:4px;cursor:pointer;">${i + 1}.${stepTypeLabel(s.type)}</button>`
            ).join('');
        }

        function stepTypeLabel(t) {
            return { intro: '引入', concept: '概念', key_point: '要点', common_mistake: '易错', example: '例题', summary: '总结', analysis: '解题思路', solution: '逐步计算' }[t] || '讲解';
        }

        function tutorShowStep(i) {
            if (i < 0 || i >= tutorState.steps.length) return;
            tutorState.currentStep = i;
            const s = tutorState.steps[i];
            document.getElementById('tutor-subtitle').textContent = s.script || '';
            document.getElementById('tutor-step-indicator').textContent = `第 ${i + 1} / ${tutorState.steps.length} 步`;
            if (tutorState.voiceOn && tutorState.voiceReady && window.speechSynthesis) {
                window.speechSynthesis.cancel();
                const u = new SpeechSynthesisUtterance(window.TutorSpeech?.prepare(s.script)?.text ?? s.script);
                u.lang = 'zh-CN';
                window.speechSynthesis.speak(u);
            }
        }

        function tutorNextStep() { tutorShowStep(tutorState.currentStep + 1); }
        function tutorPrevStep() { tutorShowStep(tutorState.currentStep - 1); }

        function tutorToggleVoice() {
            tutorState.voiceOn = !tutorState.voiceOn;
            const btn = document.getElementById('tutor-voice-btn');
            btn.textContent = tutorState.voiceOn ? '🔇 静音' : '🔊 语音';
            if (!tutorState.voiceOn && window.speechSynthesis) window.speechSynthesis.cancel();
        }

        function tutorRenderPractice() {
            const list = document.getElementById('tutor-practice-list');
            if (!tutorState.exercises.length) {
                list.innerHTML = '<div style="color:#999;font-size:13px;">暂无配套练习</div>';
                return;
            }
            list.innerHTML = tutorState.exercises.map((ex, idx) => `
                <div style="margin-bottom:14px;padding:12px;border:1px solid #e0e0e0;border-radius:6px;">
                    <div style="font-weight:bold;margin-bottom:6px;">练习 ${idx + 1}（${ex.type}）：${ex.stem}</div>
                    ${ex.options ? ex.options.map((o, oi) => `<label style="display:block;margin:4px 0;"><input type="radio" name="tutor-ex-${idx}" value="${o}"> ${o}</label>`).join('') : `<input type="text" id="tutor-ex-in-${idx}" style="padding:6px;border:1px solid #ccc;border-radius:4px;width:60%;">`}
                    <button onclick="tutorCheckPractice(${idx}, '${ex.id}')" style="margin-top:6px;">提交</button>
                    <div id="tutor-ex-fb-${idx}" style="margin-top:8px;"></div>
                </div>
            `).join('');
            document.getElementById('tutor-step-practice').style.display = 'block';
        }

        function tutorCheckPractice(idx, eid) {
            const radios = document.getElementsByName(`tutor-ex-${idx}`);
            let input = '';
            if (radios.length) {
                const sel = [...radios].find(r => r.checked);
                input = sel ? sel.value : '';
            } else {
                input = document.getElementById(`tutor-ex-in-${idx}`).value;
            }
            fetch(`${API_BASE}/api/tutor/practice/check`, {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    exercise_id: eid,
                    student_input: input,
                    student_id: (document.getElementById('tutor-student-id') || {}).value || null,
                }),
            })
                .then(r => r.json())
                .then(data => {
                    const fb = document.getElementById(`tutor-ex-fb-${idx}`);
                    const color = data.correct === 1 ? '#43a047' : data.correct === 0 ? '#e53935' : '#fb8c00';
                    const steps = (data.feedback_steps || []).map(s => `<div style="font-size:13px;margin:2px 0;">• ${s}</div>`).join('');
                    fb.innerHTML = `<div style="color:${color};font-weight:bold;">${data.correct === 1 ? '✓ 正确' : data.correct === 0 ? '✗ 错误' : '待判定'}</div>${steps}`;
                })
                .catch(e => { document.getElementById(`tutor-ex-fb-${idx}`).textContent = '提交失败：' + e.message; });
        }

        // ---------- 数字人视频生成 ----------
        function tutorGenerateVideo() {
            if (!tutorState.steps.length) { alert('请先生成讲解脚本'); return; }
            if (tutorState.videoPolling) return;
            const btn = document.getElementById('tutor-video-btn');
            btn.disabled = true;
            document.getElementById('tutor-video-status').textContent = '提交任务中...';
            document.getElementById('tutor-video-progress-wrap').style.display = 'block';
            document.getElementById('tutor-video-progress-bar').style.width = '0%';
            document.getElementById('tutor-video-player').style.display = 'none';

            fetch(`${API_BASE}/api/tutor/video`, {
                method: 'POST', headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({
                    script_steps: tutorState.steps,
                    kp_ids: tutorState.kpIds,
                    style: 'default',
                }),
            })
                .then(r => r.json())
                .then(data => {
                    if (!data.job_id) {
                        document.getElementById('tutor-video-status').textContent = '提交失败';
                        btn.disabled = false;
                        return;
                    }
                    tutorState.videoJobId = data.job_id;
                    document.getElementById('tutor-video-status').textContent = `生成中（${data.provider || 'mock'}）...`;
                    tutorPollVideo(data.job_id);
                })
                .catch(e => {
                    document.getElementById('tutor-video-status').textContent = '网络错误：' + e.message;
                    btn.disabled = false;
                });
        }

        function tutorPollVideo(jobId) {
            tutorState.videoPolling = true;
            const poll = () => {
                fetch(`${API_BASE}/api/tutor/video/${jobId}`)
                    .then(r => r.json())
                    .then(data => {
                        const pct = Math.round((data.progress || 0) * 100);
                        document.getElementById('tutor-video-progress-bar').style.width = pct + '%';
                        document.getElementById('tutor-video-progress-text').textContent = `进度 ${pct}%`;
                        if (data.status === 'done') {
                            tutorState.videoPolling = false;
                            document.getElementById('tutor-video-status').textContent = '生成完成 ✓';
                            tutorRenderVideoPlayer(data.video_url);
                            document.getElementById('tutor-video-btn').disabled = false;
                        } else if (data.status === 'failed') {
                            tutorState.videoPolling = false;
                            document.getElementById('tutor-video-status').textContent = '生成失败：' + (data.error || '');
                            document.getElementById('tutor-video-btn').disabled = false;
                        } else {
                            setTimeout(poll, 800);
                        }
                    })
                    .catch(() => {
                        tutorState.videoPolling = false;
                        document.getElementById('tutor-video-btn').disabled = false;
                    });
            };
            poll();
        }

        function tutorRenderVideoPlayer(url) {
            if (!url) return;
            const box = document.getElementById('tutor-video-player');
            box.style.display = 'block';
            const fullUrl = url.startsWith('http') ? url : `${API_BASE}${url}`;
            if (/\.html$/i.test(url)) {
                // 占位字幕页用 iframe 播放
                box.innerHTML = `<iframe src="${fullUrl}" style="width:100%;height:360px;border:1px solid #ddd;border-radius:6px;" allowfullscreen></iframe>`;
            } else {
                box.innerHTML = `<video src="${fullUrl}" controls style="width:100%;max-height:420px;border-radius:6px;"></video>`;
            }
        }

        // ---------- 讲解统计（薄弱溯源联动） ----------
        function loadTutorStats() {
            const box = document.getElementById('tutor-stats-box');
            if (!box) return;
            box.innerHTML = '加载中...';
            fetch(`${API_BASE}/api/tutor/stats`)
                .then(r => r.json())
                .then(s => {
                    const acc = (s.exercise_accuracy * 100).toFixed(1);
                    const topKp = (s.top_kp || []).map(k =>
                        `<span style="display:inline-block;background:#e8eaf6;padding:2px 8px;border-radius:10px;margin:2px;font-size:12px;">KP${k.kp_id}：${k.count}次</span>`
                    ).join('') || '<span style="color:#999;">暂无</span>';
                    box.innerHTML = `
                        <div style="display:flex;gap:24px;flex-wrap:wrap;margin-bottom:8px;">
                            <div>📖 讲解次数：<b>${s.explanation_count}</b></div>
                            <div>✏️ 练习提交：<b>${s.exercise_attempted}</b>（正确 ${s.exercise_correct}，正确率 ${acc}%）</div>
                            <div>🎬 视频生成：请求 ${s.video_requested} / 完成 ${s.video_done}</div>
                        </div>
                        <div style="font-size:13px;color:#666;">高频讲解知识点：${topKp}</div>
                    `;
                })
                .catch(e => { box.innerHTML = '加载失败：' + e.message; });
        }
        // ==================== TUTOR: AI 讲解 === END ====================
