/* Extracted classic script; see FRONTEND_FLOW_GUIDE.md for load order. */
        // ====== 教务对接导出 ======
        async function loadIntegrationStatus() {
            const el = document.getElementById('integration-status');
            if (!el) return;
            try {
                const r = await fetch(`${API_BASE}/api/integration/status`);
                const d = await r.json();
                el.innerHTML = `导入：<b style="color:#2e7d32;">已就绪</b>（${esc((d.import.columns || []).join(' / '))}）
                    导出：<b style="color:#2e7d32;">已就绪</b>
                    SSO：<b style="color:#ef8f00;">待学校提供</b>
                    数据：${d.data.students} 生 / ${d.data.records} 条`;
            } catch (e) {
                el.innerHTML = '<span style="color:#c62828;">无法连接服务，请确认后端已启动</span>';
            }
        }

        async function downloadIntegration(endpoint, params) {
            const query = new URLSearchParams();
            Object.entries(params || {}).forEach(([key, value]) => {
                if (value !== undefined && value !== null && value !== '') query.set(key, value);
            });
            const url = `${API_BASE}/api/integration/${endpoint}` + (query.size ? `?${query}` : '');
            try { await authenticatedDownload(url, endpoint.includes('template') ? '成绩导入模板.csv' : '教务导出.csv'); }
            catch (error) { alert(error.message); }
        }
