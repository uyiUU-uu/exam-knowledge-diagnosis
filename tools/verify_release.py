"""发布前一键自检：不修改业务数据，不连接外部服务。"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECKS = [
    ("Python 编译", [sys.executable, "-m", "compileall", "-q", "api", "grading", "tutor", "utils", "model", "knowledge_graph", "data"]),
    ("核心回归测试", [sys.executable, "-m", "pytest", "tests/test_storage_config.py", "tests/test_grading.py", "tests/test_exam_sessions.py", "-q"]),
    ("数据库迁移 dry-run", [sys.executable, "tools/migrate_json_to_postgres.py"]),
]


def main() -> int:
    failed = []
    for label, command in CHECKS:
        print(f"\n[检查] {label}")
        result = subprocess.run(command, cwd=ROOT)
        if result.returncode:
            failed.append(label)
    # 防止把真实密钥放进示例配置；真实环境变量本身不会被读取或输出。
    sample = (ROOT / ".env.example").read_text(encoding="utf-8")
    if "sk-" in sample.lower() or "change_me" not in sample.lower():
        failed.append("示例配置密钥检查")
    if failed:
        print("\n发布检查失败：" + "、".join(failed))
        return 1
    print("\n发布检查通过：可进入人工验收或部署流程。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
