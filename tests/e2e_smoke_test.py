# -*- coding: utf-8 -*-
"""端到端冒烟测试：覆盖前端页面实际调用的核心 API 链路

用法：先启动隔离测试后端，再执行 python tests/e2e_smoke_test.py
认证 token 从 SMOKE_AUTH_TOKEN 环境变量读取；默认不生成报告或记录推荐曝光。
导入模块不会发送请求或退出 Python 进程。
退出码 0 = 全部通过；1 = 存在失败项。
"""
import argparse
import json
import os
import sys
import time
import urllib.request
import urllib.error

BASE = "http://127.0.0.1:8001"
results = []
TOKEN = None


def call(method, path, body=None, timeout=15):
    url = BASE + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"}
    if TOKEN:
        headers["Authorization"] = "Bearer " + TOKEN
    req = urllib.request.Request(url, data=data, method=method, headers=headers)
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            ms = int((time.time() - t0) * 1000)
            return r.status, ms, r.read()
    except urllib.error.HTTPError as e:
        ms = int((time.time() - t0) * 1000)
        return e.code, ms, e.read()[:300]
    except Exception as e:
        ms = int((time.time() - t0) * 1000)
        return -1, ms, f"{type(e).__name__}: {e}".encode()


def check(name, method, path, expect=200, body=None, validator=None, timeout=15):
    status, ms, content = call(method, path, body, timeout)
    ok = status == expect
    detail = ""
    if ok and validator and isinstance(content, (bytes, bytearray)):
        try:
            payload = json.loads(content.decode("utf-8"))
            detail = validator(payload) or ""
        except Exception as e:
            ok = False
            detail = f"validator error: {e}"
    results.append((ok, name, method, path, status, ms, detail))
    mark = "PASS" if ok else "FAIL"
    print(f"[{mark}] {name:<28} {method:<4} {path:<58} -> {status} ({ms}ms) {detail}")
    return ok, content


def main(argv=None):
    """Explicit live-service check; never executed by importing the module."""
    global BASE, TOKEN
    parser = argparse.ArgumentParser(description="显式检查已启动的服务；默认跳过会生成报告或写曝光记录的接口")
    parser.add_argument('--base-url', default='http://127.0.0.1:8001')
    parser.add_argument('--student-id', default='1', help='账号有权访问的测试学号')
    parser.add_argument('--token-env', default='SMOKE_AUTH_TOKEN', help='从指定环境变量读取认证 token，不在命令行或输出中展示 token')
    parser.add_argument('--include-artifacts', action='store_true', help='显式允许生成学生报告文件和写入推荐曝光记录；仅用于隔离验收环境')
    args = parser.parse_args(argv)
    BASE = args.base_url.rstrip('/')
    TOKEN = os.environ.get(args.token_env)
    results.clear()
    # ---------- 1. 首页/知识图谱链路 ----------
    check("知识图谱", "GET", "/api/kg",
          validator=lambda p: f"nodes={len(p.get('nodes', []))} edges={len(p.get('edges', []))}")
    check("学生列表", "GET", "/api/students",
          validator=lambda p: f"students={len(p) if isinstance(p, list) else len(p.get('students', p))}")
    check("班级统计", "GET", "/api/class-stats")
    check("章节列表", "GET", "/api/chapters")
    check("知识点详情", "GET", "/api/kp/1")

    # ---------- 2. 学生诊断链路 ----------
    SID = args.student_id
    check("学生掌握度", "GET", f"/api/mastery/{SID}")
    check("个性化推荐", "GET", f"/api/recommend/{SID}")
    check("薄弱根因溯源", "GET", f"/api/root-cause/{SID}")
    check("学习路径", "GET", f"/api/learning-path/{SID}")
    check("学生画像", "GET", f"/api/profile/{SID}")
    if args.include_artifacts:
        check("学生报告（生成导出文件）", "GET", f"/api/report/{SID}")
    check("错题本", "GET", f"/api/wrongbook/{SID}")
    check("学号兼容(S001)", "GET", "/api/mastery/S001")
    check("进度追踪", "GET", f"/api/progress/{SID}")
    if args.include_artifacts:
        check("练习推荐（记录曝光）", "GET", f"/api/recommend/practice/{SID}")

    # ---------- 3. 题库/组卷/考试链路 ----------
    check("题库统计", "GET", "/api/questions",
          validator=lambda p: f"questions={len(p) if isinstance(p, list) else len(p.get('questions', []))}")
    check("试题库状态", "GET", "/api/grade/bank")
    check("批改服务状态", "GET", "/api/grade/status")
    check("考试场次", "GET", "/api/exam-sessions?limit=5")
    check("评分细则统计", "GET", "/api/grade/rubric/stats")
    check("条目主数据", "GET", "/api/items")
    check("条目统计", "GET", "/api/item-stats")

    # ---------- 4. AI 讲解链路（无 LLM Key 时降级到预设脚本） ----------
    check("讲解知识点", "GET", "/api/tutor/kp/1")
    check("讲解统计", "GET", "/api/tutor/stats")
    check("视频服务商", "GET", "/api/tutor/video/providers")

    # ---------- 5. 前端静态资源 ----------
    status, ms, content = call("GET", "/frontend/index.html")
    ok = status == 200 and len(content) > 10000
    results.append((ok, "前端页面", "GET", "/frontend/index.html", status, ms,
                    f"size={len(content)}B"))
    print(f"[{'PASS' if ok else 'FAIL'}] {'前端页面':<28} GET  /frontend/index.html -> {status} ({ms}ms) size={len(content)}B")

    check("ECharts本地化", "GET", "/frontend/vendor/echarts.min.js")
    check("API文档", "GET", "/docs")

    # ---------- 汇总 ----------
    passed = sum(1 for r in results if r[0])
    total = len(results)
    print()
    print("=" * 70)
    print(f"E2E RESULT: {passed}/{total} passed")
    fails = [r for r in results if not r[0]]
    if fails:
        print("FAILURES:")
        for r in fails:
            print(f"  - {r[1]} {r[2]} {r[3]} -> {r[4]} {str(r[6])[:120]}")
    return 0 if passed == total else 1


if __name__ == "__main__":
    raise SystemExit(main())
