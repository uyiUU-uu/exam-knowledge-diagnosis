# 基于知识图谱的 C 语言考后薄弱知识点定位系统

此仓库供项目审阅。`data/c_exam_data.csv` 是合成演示数据。纸质试卷需在本机另行导入，内置考试卷列表在未配置时为空。数字人是可选功能，所需模型和个人素材由使用者在本机配置。

系统从考试作答、评分维度及后续练习中整理知识点证据，提供班级分析、个人学习任务和复测对比。内置知识图谱默认包含 65 个知识点、12 个章节及 121 条前置关系，支持管理员编辑和模型重建。

**内置 `data/c_exam_data.csv` 是合成演示数据。** 它用于复现流程与开发测试，不能证明真实学生的薄弱点定位准确率。考试评分证据和模型估计分别显示；图谱给出的“前置薄弱候选”表示需要优先核查的关联知识点，不能当作已经证实的因果根源。

本次工程改进及验证边界见 [优化报告](OPTIMIZATION_REPORT.md)。学生页面和脚本加载顺序见 [前端流程说明](FRONTEND_FLOW_GUIDE.md)。

## 当前能力

- 考试会话、客观题批改、主观题维度评分、人工复核及成绩导出。主观评分维度不完整、分数格式非法或缺少逻辑证据时，保留已评分维度并转人工复核，不生成正式高分。
- 学生登录后自动获取本人已批改考试，支持恢复上次考试；完成“诊断 → 学习任务 → 练习 → 学习进步 → 复测”，原考试基线保留，复测另存快照。
- 学生访问本人数据，教师访问本人班级的已审核学生；没有班级的教师默认没有学生数据访问权限。公共内容与私有学习记录采用不同权限检查。
- 题目难度、多个知识点联合预测及维度级证据监督；训练、验证、测试数据独立划分，同一学生/题目的重复记录放在同一分区。
- 图谱、数据和模型按完整版本发布，失败时保留旧活动版本；新增成绩与练习会更新对应证据，模型尚未重训时标记为待更新，不声称模型已经学习新作答。
- 携带认证的浏览器文件下载，覆盖个人报告、班级成绩、教务模板和数据回传。导出结果按账号和班级范围过滤。
- 真实教师知识点标签与主观评分样本的独立评估入口；缺少独立样本时明确报告“未验证”。

## 本地启动

### 安装依赖

使用具有兼容 Python 和 PyTorch 的隔离环境，在项目根目录运行：

```powershell
python -m pip install -r requirements.txt
```

`requirements.txt` 已包含 `pytest` 和用于 CSS 语法检查的 `tinycss2` 测试依赖。只补齐既有环境的测试工具时，可运行 `python -m pip install "pytest>=7.0,<10.0.0" "tinycss2>=1.5.1,<2.0.0"`；缺少 `tinycss2` 时，三项 CSS 语法检查会跳过。

`requirements-lock.txt` 保存既有环境的精确版本；复现前应核对 Python 与操作系统兼容性。PostgreSQL 部署另安装 `requirements-postgres.txt`。当前 JSON 存储适合单进程试点；本次已使用隔离 PostgreSQL 16 数据库验证业务仓储的并发、事务恢复和迁移，目标部署仍需验证实际配置和账号存储。

### 配置认证和数据存储

将 `.env.example` 复制为 `.env`，填写实际配置。本地 JSON 试点设置 `DATA_BACKEND=json`，启用认证设置 `AUTH_REQUIRED=true`，为 `AUTH_TOKEN_SECRET` 填写至少 32 字符的随机值。教师自助注册必须配置 `TEACHER_INVITE_CODE`；留空时教师注册关闭。启动入口会读取项目 `.env`，已有环境变量优先。

管理员没有公开注册接口。在**服务尚未启动时**，部署者显式运行：

```powershell
python tools/create_admin.py --user-id admin
```

工具通过 `getpass` 隐藏输入并确认密码，遵循现有密码规则（8~200 字符），使用现有认证账号存储创建新管理员；不覆盖已有账号、角色、密码或班级资料，不输出密码、哈希或令牌。当前认证资料仍使用 `data/users.json`，即使业务仓储选择 PostgreSQL，也不会自动把账号切换到数据库。工具导入时没有开户行为；本次开发没有创建实际管理员账号。

管理员导入学生名单和维护全局图谱；教师使用部署邀请码注册，创建班级并发放班级邀请码；学生使用名单中的学号注册，教师审核后可访问本人学习记录。支持 `S001` 与 `1` 等已有学号写法的兼容处理。

### 启动与打开页面

```powershell
$env:KMP_DUPLICATE_LIB_OK = 'TRUE'
python -m uvicorn api.server:app --host 127.0.0.1 --port 8001
```

打开 [本地学习工作台](http://127.0.0.1:8001/frontend/index.html)。通过后端提供静态页面可避免直接打开文件时浏览器存储和来源限制。跨机器演示可使用页面的 `?api=http://服务器地址:8001` 参数，部署时还需配置对应 CORS 来源。

首次没有兼容模型权重时，系统会安排后台训练；评分和考试记录流程仍可使用。模型诊断未就绪时返回可读状态。生成演示数据和训练模型都是显式操作，会写入对应数据或权重文件：

```powershell
python data/generate_realistic_data.py
python -m model.trainer
```

## 输入与结果含义

CSV 基础列为 `student_id,question_id,kp_ids,correct`，知识点可使用 JSON 数组等支持的格式；Excel 支持对应中文列。训练证据也可保存知识点维度分数；同一作答的重复并入不重复追加。格式错误、缺少知识点或不合法分数应在导入时得到明确提示。

| 结果 | 来源 | 使用方式 |
|---|---|---|
| 本次知识点表现 | 当前考试正式评分和后续练习证据 | 观察本轮失分、安排补弱及复测；待复核项显式标注 |
| 模型估计掌握度 | 指定版本的数据、图谱与权重 | 同时查看版本、训练时间、证据数量、是否待更新 |
| 前置薄弱候选 | 图谱前置关系与已有薄弱证据 | 优先核查；已掌握或没有证据的中间节点会阻断归因传播 |
| 进步对比 | 原考试基线与后续证据/独立复测快照 | 展示证据变化；不自动证明长期掌握或教学因果效果 |

## 真实效果评估

答题预测 AUC、Accuracy、RMSE 与知识点定位效果分别报告。训练样本划分和简单基线可用于检查预测性能；要验证定位效果，还需要脱敏真实答卷、独立教师知识点标签及难度相近的新题复测。

知识点标签格式、离线评估命令及适用边界见 [诊断评估指南](DIAGNOSIS_EVALUATION_GUIDE.md)。主观评分支持教师 JSON/CSV 样本或已保存的模型分数：

```powershell
python -m grading.eval_calibration --samples teacher_test.json --dataset-role test --independent --output grading_evaluation.json
```

样本分数范围为 0~1。只有正式评分覆盖率、平均绝对误差、容差内一致率及样本量同时满足配置要求，才可能通过验收；相关系数作为辅助指标。内置校准例仅用于调试，不再作为学校真实评分已达标的依据。若样本不含 `model_score`，工具将调用批改器，是否请求外部服务由模型配置决定。

## 验证与可选工具

正式离线回归：

```powershell
python -m pytest tests/ -q
node --test tests/js/*.test.cjs
```

pytest 只收集 `test_*.py`。`tests/e2e_smoke_test.py` 必须显式指向已经启动的隔离测试服务；导入该脚本不会请求服务或退出进程。认证令牌从 `SMOKE_AUTH_TOKEN` 环境变量读取，不放进命令行参数或打印输出：

```powershell
python tests/e2e_smoke_test.py --base-url http://127.0.0.1:8001 --student-id S001
```

默认跳过会生成报告的 `GET /api/report` 和会记录曝光的 `GET /api/recommend/practice`；隔离验收环境中需要这些行为时，可显式添加 `--include-artifacts`。它不是普通 pytest 的替代品，也不应未经核对直接针对真实学生数据执行。

离线 DOM/fetch 测试不等同真实浏览器视觉、音视频、真实数据库事务或学校效果验收。最终本次回归数量及待验证项见优化报告。

### PostgreSQL 迁移和隔离验收

先停止源 JSON 写入并备份数据，使用备份目录校验；默认仅检查输入，不连接数据库。损坏 JSON 或无效字段会中止，缺失文件单独列出：

```powershell
python tools/migrate_json_to_postgres.py --dry-run --data-dir D:/backup/c-exam/data
python tools/migrate_json_to_postgres.py --apply --data-dir D:/backup/c-exam/data --database-url $env:MIGRATION_DATABASE_URL
```

写入必须显式指定 `--database-url`，工具不会读取 `DATABASE_URL`。整次迁移使用一个事务，仅插入缺失记录；已有考试归属、作业提交、人工复核和成绩不会被旧快照覆盖。迁移账本支持重复运行，并保留同秒的独立作答和快照。先在测试库验证备份和恢复，再切换部署数据源。

需要重复实库验收时，显式提供专用本机测试数据库：

```powershell
python tools/verify_postgres.py --test-database-url $env:POSTGRES_ACCEPTANCE_URL --report test_path/postgres-live-report.json
```

该工具只接受回环地址、显式端口及 `c_exam_test_<随机后缀>` 数据库名，生成合成数据并创建独立随机 schema；结束时核对标记和所有者后仅清理自身 schema。它不会读取项目学生/成绩 JSON，也不会回退到 `DATABASE_URL`。验证覆盖跨连接写入、人工复核串行化、失败回滚、重复迁移及作业重试；作业和练习仓储之间仍不是跨连接原子事务。

## 项目结构

```text
api/                     FastAPI 服务、认证和按功能划分的路由
knowledge_graph/         知识图谱与前置候选分析
model/                   认知诊断、题目难度、训练和独立评估
data/                    演示数据、题库和运行时数据（私有数据不进入镜像）
grading/                 解析、客观评分、维度评分、校准与代码沙箱
utils/                   证据存储、版本发布、评估和兼容工具
frontend/index.html      页面结构与本地资源入口
frontend/js/app-*.js     按功能拆分的经典脚本，共享既有全局作用域
frontend/js/             扫描、讲解、数字人及辅助组件
tests/                   正式 Python / JavaScript 回归和显式冒烟工具
tools/create_admin.py    本地显式管理员开户
```

`.gitignore` 和 `.dockerignore` 排除本地密钥、账号/学生资料、成绩、扫描、讲解会话、模型配置以及生成缓存。Docker 构建不会将这些本机记录打包进镜像；部署挂载仍应使用目标环境的数据目录。Git 已初始化并保存本地版本检查点，本次没有暂存或提交敏感文件，没有向远程推送。


## 其他说明

- [错题讲解与模型接入](TUTOR_CLASSROOM_GUIDE.md)
- [试卷扫描与教师核对](PAPER_SCANNING_GUIDE.md)
- [部署检查清单](DEPLOYMENT_CHECKLIST.md)
- [本地数字人说明](LOCAL_AVATAR_GUIDE.md)

未配置外部模型时，可继续使用确定性客观题批改和已有静态维度证据；缺少必要主观评分证据的题目进入人工复核。编程题执行仅支持配置后的 Docker 沙箱，默认关闭。讲解视频和音频服务需要单独配置及实际媒体验证。
