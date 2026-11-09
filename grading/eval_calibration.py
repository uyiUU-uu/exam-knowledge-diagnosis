"""
主观题评分验收：MAE、容差内一致率、正式评分覆盖率必须同时通过。

内置样例仅用于调试；正式验收需要教师独立测试集及其来源声明。
支持 JSON/CSV 输入，以及已保存 model_score 的离线评估，无需网络调用。
例如：python -m grading.eval_calibration --samples teacher_test.json --independent
JSON 格式：{"dataset_role":"test", "samples":[{"question_id":"S001",
"answer":"学生原始作答", "human_score":0.8, "model_score":0.75}]}
所有分数均为 0~1；不提供 model_score 时使用批改器，待复核结果不算正式评分。
"""

from typing import List, Dict, Tuple, Optional
from dataclasses import dataclass, asdict
import argparse
import csv
import json
import math
from pathlib import Path

from .grader import Grader, default_lookup
from .llm_client import LLMClient
from .dimension_mapper import valid_score

# 一致性达标阈值
TARGET_AGREE = 0.88
# 判定"一致"的允许误差
AGREE_TOL = 0.15


@dataclass(frozen=True)
class CalibrationCriteria:
    """可配置的工程验收条件；这些默认值本身不构成真实效果证明。"""
    max_mae: float = 0.10
    min_agree_rate: float = TARGET_AGREE
    min_coverage: float = 0.95
    tolerance: float = AGREE_TOL
    min_samples: int = 20

    def __post_init__(self):
        for key in ("max_mae", "min_agree_rate", "min_coverage", "tolerance"):
            if not valid_score(getattr(self, key)):
                raise ValueError(f"{key} 必须为 0~1 的有限数值")
        if isinstance(self.min_samples, bool) or not isinstance(self.min_samples, int) or self.min_samples < 2:
            raise ValueError("min_samples 必须是至少 2 的整数")


# ==================== 校准样例集（作答, 人工分, 说明） ====================
# 人工分 = 依据参考答案要点给出的 ground truth（0~1）

def sample_set() -> Dict[str, List[Tuple[str, float, str]]]:
    return {
        # 简答 S001：指针与数组的区别
        "S001": [
            ("数组名是指向首元素的指针常量，指针是变量可以改指向；数组占连续存储存放所有元素，指针只存地址；"
             "sizeof 数组得到总字节数，sizeof 指针得到地址长度；访问元素时数组可用下标或指针偏移。",
             0.92, "高质量：联系+区别+sizeof 细节完整"),
            ("数组名可以看作指针，指针可以指向数组，二者可以互相转换使用。",
             0.60, "中质量：仅答出联系，区别不完整"),
            ("数组就是指针。", 0.25, "低质量：概念混淆（数组≠指针）"),
            ("我不太清楚，没复习到。", 0.08, "未掌握/答非所问"),
        ],
        # 简答 S002：值传递 vs 地址传递
        "S002": [
            ("值传递把实参的值复制给形参，形参改变不影响实参，适合只读数据；地址传递把实参地址传给形参，"
             "形参可通过地址修改实参，适合需要回写结果的场景或传递大数组避免拷贝。",
             0.90, "高质量：两条区别+适用场景完整"),
            ("值传递就是传值，地址传递就是传地址，地址传递可以改原来的值。",
             0.62, "中质量：要点有但不完整"),
            ("两种都能改实参。", 0.30, "低质量：概念错误（值传递不能改实参）"),
        ],
        # 简答 S003：gets 安全隐患与替代
        "S003": [
            ("gets 不限制输入长度，超出缓冲区会溢出破坏内存甚至被利用执行恶意代码；"
             "更安全用 fgets(buf,sizeof,stdin) 或带宽度限制的 scanf，并处理末尾换行。",
             0.93, "高质量：隐患+原理+替代完整"),
            ("gets 有漏洞，可以用 fgets 代替。", 0.58, "中质量：结论对、缺解释"),
            ("gets 会一直读到回车，挺好用的。", 0.30, "低质量：仅描述行为，未指出安全隐患"),
        ],
        # 编程 P001：宏 swap 交换数组
        "P001": [
            ("#include<stdio.h>\n#define swap(x,y){int t=x;x=y;y=t;}\n"
             "int main(){int i,a[10],b[10];for(i=0;i<10;i++)scanf(\"%d\",&a[i]);"
             "for(i=0;i<10;i++)scanf(\"%d\",&b[i]);for(i=0;i<10;i++)swap(a[i],b[i]);"
             "for(i=0;i<10;i++)printf(\"%d \",a[i]);printf(\"\\n\");"
             "for(i=0;i<10;i++)printf(\"%d \",b[i]);return 0;}",
             0.92, "高质量：宏定义+交换+输出完整"),
            ("#include<stdio.h>\n#define swap(x,y){int t=x;x=y;y=t;}\n"
             "int main(){int i,a[10],b[10];for(i=0;i<10;i++)scanf(\"%d\",&a[i]);"
             "for(i=0;i<10;i++)swap(a[i],b[i]);printf(\"%d\",a[0]);return 0;}",
             0.55, "中质量：交换有但未完整输出"),
            ("#include<stdio.h>\nint main(){int a[10],b[10];return 0;}", 0.28,
             "低质量：只有框架，未实现交换"),
            ("", 0.05, "空白未作答"),
        ],
        # 编程 P002：字符串最大字符后插入 ab
        "P002": [
            ("#include<stdio.h>\n#include<string.h>\nint main(){char a[80],max;int i=1,j=0;"
             "gets(a);max=a[0];while(a[i]!='\\0'){if(a[i]>max){max=a[i];j=i;}i++;}"
             "for(i=strlen(a)+2;i>j;i--)a[i]=a[i-2];a[j+1]='a';a[j+2]='b';puts(a);return 0;}",
             0.90, "高质量：定位最大+后移+插入完整"),
            ("#include<stdio.h>\n#include<string.h>\nint main(){char a[80],max;int i=1,j;"
             "gets(a);max=a[0];while(a[i]!='\\0'){if(a[i]>max){max=a[i];j=i;}i++;}puts(a);return 0;}",
             0.52, "中质量：找到最大字符但未插入"),
            ("#include<stdio.h>\nint main(){char a[80];gets(a);return 0;}", 0.30,
             "低质量：仅有输入，无核心逻辑"),
        ],
    }


# ==================== 评估 ====================

def _extract_overall(report: Dict, qid: str) -> Optional[float]:
    """从判分报告中取某题 overall"""
    for p in report.get("programming", []):
        if p["question_id"] == qid:
            return p.get("overall") if not p.get("pending") else None
    for s in report.get("short_answer", []):
        if s["question_id"] == qid:
            return s.get("overall") if not s.get("pending") else None
    return None


def _pearson(x: List[float], y: List[float]) -> Optional[float]:
    n = len(x)
    if n < 2:
        return None
    mx, my = sum(x) / n, sum(y) / n
    num = sum((xi - mx) * (yi - my) for xi, yi in zip(x, y))
    dx = math.sqrt(sum((xi - mx) ** 2 for xi in x))
    dy = math.sqrt(sum((yi - my) ** 2 for yi in y))
    if dx == 0 or dy == 0:
        return None
    return num / (dx * dy)


def run_calibration(llm_client: Optional[LLMClient] = None, *, samples: Optional[List[Dict]] = None,
                    criteria: Optional[CalibrationCriteria] = None, lookup=None,
                    dataset_role: str = "tuning", independent: bool = False) -> Dict:
    """独立测试数据才可验收；相关性仅辅助，不能抵消系统性偏分和缺失评分。"""
    criteria = criteria or CalibrationCriteria()
    supplied = samples is not None
    if samples is None:
        samples = [{"question_id": qid, "answer": answer, "human_score": human, "note": note}
                   for qid, entries in sample_set().items() for answer, human, note in entries]
    if not isinstance(samples, list) or not samples:
        raise ValueError("样本必须为非空列表")
    for index, row in enumerate(samples, 1):
        if (not isinstance(row, dict) or not isinstance(row.get("question_id"), str)
                or not row["question_id"].strip() or not valid_score(row.get("human_score"))):
            raise ValueError(f"样本 {index} 缺少题号或合法 human_score（0~1）")
        if "model_score" in row and row["model_score"] is not None and not valid_score(row["model_score"]):
            raise ValueError(f"样本 {index} 的 model_score 必须为 0~1 或 null")
        if "model_score" not in row and not isinstance(row.get("answer"), str):
            raise ValueError(f"样本 {index} 缺少原始作答 answer")
    # 固定题目快照优先；教师可对自建试题提供完整 question 数据。
    snapshots = {}
    for row in samples:
        if not isinstance(row.get("question"), dict):
            continue
        qid, snapshot = row["question_id"], row["question"]
        if snapshot.get("id") != qid:
            raise ValueError(f"{qid} 的题目快照 id 与 question_id 不一致")
        if qid in snapshots and snapshots[qid] != snapshot:
            raise ValueError(f"{qid} 在同一测试集内出现不同题目快照")
        snapshots[qid] = snapshot
    base_lookup = lookup or default_lookup
    grader = None
    pairs, detail = [], []
    for row in samples:
        qid, human = row["question_id"], float(row["human_score"])
        if "model_score" in row:
            model = row["model_score"] if not row.get("pending", False) else None
        else:
            if grader is None:
                grader = Grader(llm_client=llm_client, lookup=lambda q: snapshots.get(q) or base_lookup(q))
            report = grader.grade_submission("CAL", {qid: row["answer"]})
            model = _extract_overall(report, qid)
        if not valid_score(model):
            detail.append({"qid": qid, "note": row.get("note", ""), "model": None,
                           "human": human, "diff": None, "agree": False,
                           "err": "未获得正式评分（缺失、待复核或格式非法）"})
            continue
        diff = abs(model - human)
        # 浮点端点的舍入误差不应改变容差判定。
        agree = diff <= criteria.tolerance + 1e-12
        pairs.append((float(model), human))
        detail.append({"qid": qid, "note": row.get("note", ""), "model": round(model, 4),
                       "human": human, "diff": round(diff, 4), "agree": agree})
    corr = _pearson([p[0] for p in pairs], [p[1] for p in pairs])
    mae = sum(abs(m - h) for m, h in pairs) / len(pairs) if pairs else None
    bias = sum(m - h for m, h in pairs) / len(pairs) if pairs else None
    coverage = len(pairs) / len(samples)
    agree_rate = sum(d["agree"] for d in detail) / len(samples)
    eligible = supplied and dataset_role == "test" and independent is True
    checks = {
        "independent_test_set": eligible,
        "sample_size": len(samples) >= criteria.min_samples and len(pairs) >= criteria.min_samples,
        "mae": mae is not None and mae <= criteria.max_mae + 1e-12,
        "agreement": agree_rate >= criteria.min_agree_rate,
        "coverage": coverage >= criteria.min_coverage,
    }
    return {
        "ok": True, "samples": len(pairs), "total_samples": len(samples),
        "unscored_samples": len(samples) - len(pairs),
        "pearson_corr": round(corr, 4) if corr is not None else None,
        "mean_abs_error": round(mae, 4) if mae is not None else None,
        "mean_bias": round(bias, 4) if bias is not None else None,
        "agree_rate": round(agree_rate, 4), "coverage": round(coverage, 4),
        # 兼容读取旧字段的调用者：consistency 现在仅表示一致率，绝不取相关性较大值。
        "consistency": round(agree_rate, 4), "target": criteria.min_agree_rate,
        "criteria": asdict(criteria), "acceptance_checks": checks,
        "dataset_role": dataset_role, "independence_declared": independent is True,
        "evaluation_eligible": eligible, "pass": all(checks.values()),
        "detail": detail,
        "note": ("独立性来自输入方声明，需保留教师标注和数据分割来源。" if eligible else
                 "当前为调试/调参样本或尚未声明独立测试来源，不能作为正式效果验收。"),
    }


def load_teacher_samples(path) -> Tuple[List[Dict], Dict]:
    """读取教师 JSON/CSV；CSV 数字显式转换，其余标签错误由评估入口拒绝。"""
    path = Path(path)
    if path.suffix.lower() == ".csv":
        with path.open(encoding="utf-8-sig", newline="") as stream:
            reader = csv.DictReader(stream)
            headers = reader.fieldnames or []
            if (len(headers) != len(set(headers))
                    or not {"question_id", "human_score"}.issubset(headers)):
                raise ValueError("教师 CSV 必须包含唯一的 question_id、human_score 列")
            rows = list(reader)
        for index, row in enumerate(rows, 1):
            if None in row or any(value is None for value in row.values()):
                raise ValueError(f"CSV 样本 {index} 的列数与表头不一致")
            try:
                row["human_score"] = float(row.get("human_score", ""))
                if "model_score" in row:
                    row["model_score"] = float(row["model_score"]) if row["model_score"].strip() else None
                if "pending" in row:
                    if row["pending"].lower() not in ("", "true", "false"):
                        raise ValueError("pending 必须为 true/false")
                    row["pending"] = row["pending"].lower() == "true"
            except (TypeError, ValueError) as error:
                raise ValueError(f"CSV 样本 {index} 的分数字段非法") from error
        return rows, {}
    with path.open(encoding="utf-8-sig") as stream:
        data = json.load(stream)
    if isinstance(data, dict):
        if not isinstance(data.get("samples"), list) or not data["samples"]:
            raise ValueError("教师 JSON 必须包含非空 samples 列表")
        return data.get("samples"), {key: data.get(key) for key in ("dataset_id", "dataset_role")}
    if not isinstance(data, list) or not data:
        raise ValueError("教师 JSON 必须为非空样本列表或含 samples 的对象")
    return data, {}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="使用教师独立测试集验收自动评分，相关系数仅辅助")
    parser.add_argument("--samples", help="教师样本 JSON/CSV（分数为 0~1），省略时仅运行内置调参演示")
    parser.add_argument("--independent", action="store_true", help="声明测试样本未参与提示词、权重或阈值调参")
    parser.add_argument("--dataset-role", choices=("tuning", "validation", "test"), default=None)
    parser.add_argument("--max-mae", type=float, default=0.10)
    parser.add_argument("--min-agree-rate", type=float, default=TARGET_AGREE)
    parser.add_argument("--min-coverage", type=float, default=0.95)
    parser.add_argument("--tolerance", type=float, default=AGREE_TOL)
    parser.add_argument("--min-samples", type=int, default=20)
    parser.add_argument("--output", help="保存完整评估 JSON")
    args = parser.parse_args(argv)
    try:
        samples, metadata = load_teacher_samples(args.samples) if args.samples else (None, {})
        criteria = CalibrationCriteria(args.max_mae, args.min_agree_rate, args.min_coverage,
                                       args.tolerance, args.min_samples)
        role = args.dataset_role or metadata.get("dataset_role") or "tuning"
        result = run_calibration(samples=samples, criteria=criteria, dataset_role=role,
                                 independent=args.independent)
        result["dataset_id"] = metadata.get("dataset_id")
    except (ValueError, OSError) as error:
        parser.error(str(error))
    output = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False)
    if args.output:
        Path(args.output).write_text(output + "\n", encoding="utf-8")
    print(output)
    return 0 if result["pass"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
