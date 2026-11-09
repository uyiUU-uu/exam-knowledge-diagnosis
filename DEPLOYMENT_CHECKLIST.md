# 班级试点部署清单

1. 复制 `.env.deploy.example` 为 `.env`，替换全部密码和密钥；运行 `python tools/preflight_deployment.py`。
2. 执行 `docker compose up -d --build`，等待 `docker compose ps` 中三项健康。
3. 如需迁移历史 JSON，先停止源文件写入并备份 `data/`，在 API 容器外执行 `python tools/migrate_json_to_postgres.py --dry-run --data-dir <备份目录>` 校验；随后显式执行 `--apply --data-dir <备份目录> --database-url <目标连接>`。工具不读取 `DATABASE_URL`，整次迁移失败会回滚，重复运行不会用旧快照覆盖已有业务状态。
4. 访问 `http://服务器:8001/api/system/storage-status`，确认 `mode=postgres`、`ready=true`。
5. 在服务启动前通过 `tools/create_admin.py` 显式创建管理员；配置教师邀请码、导入学生名单并审核学生入班，然后验证教师/学生权限。认证资料当前仍存储于 JSON，业务 PostgreSQL 就绪不代表账号已经切库。
6. 首轮仅使用脱敏数据；记录批改差异、接口错误与教师反馈。

不要把 Docker socket 挂入 API 容器，除非完成专门的沙箱隔离评审。代码沙箱初始保持关闭。

本次已完成隔离 PostgreSQL 16 的十组实库验收及 JSON 模式镜像构建/启动检查；完整 Compose 栈、目标部署账号存储、跨仓储原子事务和长期负载仍需在部署环境验收。专用实库验收命令及安全范围见 [README](README.md#postgresql-迁移和隔离验收)。
