# 独立诊断与评分评估

当前内置答题数据来自合成生成器，不能证明真实学生的薄弱知识点定位准确率。项目已提供离线评估入口；尚未提供真实独立标签时，结果明确显示“未验证”，指标保持为空。

## 教师知识点标签与诊断预测

复制并填写 `templates/diagnosis_teacher_labels.example.json` 或同名 CSV，以及 `templates/diagnosis_predictions.example.json`。模板里的 `null` 或空白只是待填写字段，不是零分或示例真实标签。

教师标签每行是一对学生和知识点：`student_id` 为脱敏字符串，`kp_id` 为图谱中的正整数，`mastery` 为 0～1 的有限数值。标签应来自教师独立判断或知识点专项测试；如果只有薄弱/掌握两类标签，可分别使用 0/1，但此时 MAE 是相对于二值标签的误差，不能解释为连续掌握度校准效果。

预测 JSON 的 `predictions` 使用同一套学生和知识点 ID。每个值是该知识点的预测掌握度；未生成预测的知识点可省略或使用 `null`，评估时降低覆盖率，不会被当成零掌握度。也支持列表格式：

```json
{"predictions":[{"student_id":"S001","kp_id":23,"mastery":0.3,"pending":false}]}
```

重复标签、非法分数、布尔分数、NaN 和不一致的 CSV 列数会被拒绝。

从项目根目录运行：

```powershell
python -m utils.diagnosis_evaluation_cli
python -m utils.diagnosis_evaluation_cli --reference teacher_labels.csv --predictions predictions.json --dataset-role test --independent --weak-threshold 0.4 --output diagnosis_evaluation.json
```

第一条命令显示“未验证”。第二条只在输入已经准备好时使用；`--independent` 是数据提供方声明，表示教师标签未参与提示词、权重、阈值调整、训练或选模。工具无法核实来源真实性，应保留数据版本、标注来源和采集日期。

报告包含正式预测覆盖率、薄弱点 Precision、Recall、F1、混淆计数、分类匹配率和掌握度 MAE。默认 `mastery < 0.4` 才算薄弱；恰好为 0.4 不属于薄弱。Precision/Recall/F1 只计算有预测的标签对，必须与覆盖率一起阅读：大量漏预测时，剩余少量样本上的高 F1 不能代表整体效果。没有对应正类或预测正类时，无法定义的指标使用 `null`。

工具只报告当前独立测试集的效果，不自动给出“系统已达标”。应事先确定课程和班级覆盖、样本量及验收门槛；按学生或班级隔离训练、选模、测试数据，并与“该知识点题目正确率”等简单基线使用同一测试标签比较。复习收益需要另行比较复习前后的专项测试结果和适当对照，不能从答题预测准确率直接推断。

## 主观题评分验收

`grading.eval_calibration` 接受教师评分 JSON/CSV，字段为 `question_id`、`answer`、`human_score`，可附 `model_score` 做离线评估；分数均为 0～1。JSON 可包含 `dataset_id` 和 `dataset_role`。`model_score: null` 表示未正式判分；如提供 `pending: true`，也不计入正式覆盖率。

```powershell
python -m grading.eval_calibration --samples teacher_scores.json --dataset-role test --independent --output grading_evaluation.json
```

默认验收条件同时满足：MAE ≤ 0.10、误差 ≤ 0.15 的全样本一致率 ≥ 0.88、正式评分覆盖率 ≥ 0.95，且正式评分样本至少 20 份。可通过 `--max-mae`、`--tolerance`、`--min-agree-rate`、`--min-coverage`、`--min-samples` 预先配置。Pearson 相关系数只是辅助指标，不能抵消系统性偏分。内置样例只用于调试和调参，永远不能构成正式验收。

自动批改需要全部量规维度得到有效评分，编程核心逻辑还需要沙箱、LLM 或人工评分证据。部分评分和静态近似继续保留为复核依据，不生成正式成绩或诊断记录。题目的诊断 KP 只来自明确 `kp_id`/`kp_ids`；没有显式 KP 时，才由明确的 `rubric_ids` 或 `rubric_focus` 映射，通用量规不会自动给其他知识点生成掌握证据。

## 同一分割的作答预测模型比较

`tools/evaluate_diagnosis_models.py` 比较统计基线、关闭图注意力的模型和开启图注意力的模型。输入必须由 `--data` 显式指定；所有文件只写入 `--outputdir`，不读取或替换运行中模型。已有比较产物的目录会被拒绝，避免覆盖旧实验。

CSV 使用 `student_id,question_id,kp_ids,correct` 四列，`kp_ids` 是 JSON 数组，例如 `[23,36]`；多知识点字段要按 CSV 规范加双引号，`correct` 是 0/1。学生和题目 ID 按字符串读取，保留前导零。可选 `kp_scores` 是知识点连续标签 JSON 对象，只有训练分割的标签进入训练。

```powershell
python tools/evaluate_diagnosis_models.py --data sample_exam.csv --outputdir experiments/sample_run --num-kp 65 --seed 42 --epochs 20
python tools/evaluate_diagnosis_models.py --data sample_exam.csv --outputdir experiments/baseline_run --variants baseline --num-kp 65 --seed 42
```

三种方法共享**一次** `DataProcessor.train_val_test_split`：每个学生至少保留一个学生/题目组合用于训练，同一学生重复作答同一题始终在同一个分割。因此这是已知学生对留出题目的预测协议，不能当成新学生冷启动或完全陌生题目的效果证明。

统计基线只拟合训练分割，用 Beta(1,1) 平滑的学生-KP正确率；未见学生/KP答题时使用0.5先验，多KP以几何平均预测答题。两个模型使用同一随机种子、数据顺序和超参数，只有图注意力开关不同；以验证集答题 BCE 最低的轮次选择权重，测试分割只在选模结束后评估。图默认来自内置课程图谱；自定义KP体系可以用 `--graph-json` 提供包含 padding 0 节点的 `(num_kp+1)` 邻接矩阵。

报告 `comparison.json` 中的 test AUC/Accuracy/RMSE 是**作答预测**指标。Accuracy 使用概率大于0.5判断正确；AUC计算平分贡献，单类测试数据使用 `null`。`split_manifest.json` 记录分割大小、种子和数据 SHA256，`splits.npz` 保存相同的分割；每个变体有独立指标、测试预测和学生KP预测 JSON，模型变体还保留最佳权重和验证历史。

导出的 `<variant>/student_kp_predictions.json` 可直接作为独立诊断评估的预测输入：

```powershell
python -m utils.diagnosis_evaluation_cli --reference teacher_labels.csv --predictions experiments/sample_run/graph/student_kp_predictions.json --dataset-role test --independent --output experiments/sample_run/graph/teacher_kp_evaluation.json
```

统计基线没有学生/KP训练证据时，导出掌握度为 `null`；模型对训练中完全未出现的KP也导出 `null`。这些文件只是预测，仍需未参与训练、选模或调参的真实教师标签评估。即使图注意力的作答 AUC 提高，也不能宣称真实知识点定位准确率提高或复习教学有效。项目测试只运行临时小样本，尚未完成真实业务数据上的上述比较。
