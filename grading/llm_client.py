"""
LLM 语义判分客户端（方案阶段三 · 三路证据之「语义判分」，可插拔骨架）
================================
用途：对「开放维度（detect=llm）」与简答题做语义判分，是达成主观题 ≥88% 的关键一路。

设计为「OpenAI 兼容」客户端，可对接 DeepSeek / 通义千问 / 智谱 / OpenAI 等
兼容 chat/completions 的云服务。配置优先级：显式传入 > 环境变量。

环境变量：
    GRADING_LLM_API_KEY   API Key（必需，未配置则客户端不可用）
    GRADING_LLM_BASE_URL  接口地址（默认 DeepSeek）
    GRADING_LLM_MODEL     模型名（默认 deepseek-chat）

本期状态：已实现完整调用与 JSON 解析；**未配置 API Key 时 is_available()=False**，
score_* 返回 None，由 grader 降级为「待人工/待接入」，保证系统在无 Key 时仍可运行。
"""

from dataclasses import dataclass
from typing import List, Dict, Optional
import json
import math
from numbers import Real
import os
import re

from .rubric import RubricDimension
from .model_payload import provider_options, usable_key


@dataclass
class LLMConfig:
    provider: str = "openai-compatible"
    api_key: Optional[str] = None
    model: str = "deepseek-chat"
    base_url: str = "https://api.deepseek.com/v1"
    timeout: int = 60
    temperature: float = 0.0   # 判分场景追求稳定，低温
    purpose: str = "grading"  # Tutor clients opt in; formal scoring retains its strategy.


class LLMClient:
    def __init__(self, config: Optional[LLMConfig] = None):
        self.config = config or LLMConfig()

    @classmethod
    def from_env(cls) -> "LLMClient":
        return cls(LLMConfig(
            api_key=os.environ.get("GRADING_LLM_API_KEY"),
            base_url=os.environ.get("GRADING_LLM_BASE_URL", "https://api.deepseek.com/v1"),
            model=os.environ.get("GRADING_LLM_MODEL", "deepseek-chat"),
        ))

    def is_available(self) -> bool:
        return usable_key(self.config.api_key)

    # ---------- 底层调用 ----------
    def _chat(self, system: str, user: str, *, purpose: Optional[str] = None,
              json_mode: bool = False) -> Optional[str]:
        """调用 chat/completions，返回文本；失败返回 None。延迟导入 requests。"""
        if not self.is_available():
            return None
        try:
            import requests  # noqa
        except ImportError:
            return None
        url = self.config.base_url.rstrip("/") + "/chat/completions"
        payload = {
            "model": self.config.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": self.config.temperature,
        }
        payload.update(provider_options(self.config.base_url,
                                        purpose=purpose or self.config.purpose,
                                        json_mode=json_mode))
        headers = {"Authorization": f"Bearer {self.config.api_key}",
                   "Content-Type": "application/json"}
        try:
            resp = requests.post(url, json=payload, headers=headers,
                                 timeout=self.config.timeout)
            resp.raise_for_status()
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
            # reasoning_content is not a completed answer, and must not leak as one.
            return content if isinstance(content, str) and content.strip() else None
        except Exception:
            return None

    # ---------- 维度级语义判分 ----------
    def score_dimensions(self, question: Dict, answer: str,
                         dimensions: List[RubricDimension]) -> Optional[Dict[str, Dict]]:
        """
        让 LLM 依据 rubric 逐维度打分。
        返回 {dim_id: {"score": 0~1, "reason": str}}；未配置/失败返回 None。
        """
        if not self.is_available() or not dimensions:
            return None
        system = ("你是严谨的高校 C 语言程序设计阅卷专家。请根据题目、参考答案与学生作答，"
                  "对给定的每一个评分维度独立打分（0~1 的小数）。打分分档参考：0~0.15 空白/完全未掌握；"
                  "0.15~0.35 存在明显错误但有正确要点；0.35~0.6 部分正确但不完整；"
                  "0.6~0.85 基本正确、个别不足；0.85~1.0 完整准确、无明显错误。"
                  "对每个维度给出符合分档的得分并附一句依据。只输出 JSON，不要输出多余内容。")
        dims_desc = "\n".join(
            f"- {d.id} {d.name}：{d.description}" for d in dimensions)
        user = (
            f"【题目】\n{question.get('stem', '')}\n\n"
            f"【参考答案】\n{question.get('reference_answer', '（无）')}\n\n"
            f"【学生作答】\n{answer}\n\n"
            f"【需评分的维度】\n{dims_desc}\n\n"
            "请严格按上述分档标准给分，并输出如下 JSON（不要 markdown 代码块）：\n"
            '{"<dim_id>": {"score": 0.0~1.0, "reason": "一句话依据"}, ...}'
        )
        text = self._chat(system, user, purpose="grading")
        if not text:
            return None
        return self._parse_scores(text, dimensions)

    @staticmethod
    def _parse_scores(text: str, dimensions: List[RubricDimension]) -> Dict[str, Dict]:
        """非法评分保留待复核标记，不能截断成满分或补成零分。"""
        if not isinstance(text, str):
            return {}
        payload = text.strip()
        fenced = re.fullmatch(r"```(?:json)?\s*([\s\S]*?)\s*```", payload, flags=re.I)
        if fenced:
            payload = fenced.group(1)
        try:
            def unique_object(pairs):
                result = {}
                for key, value in pairs:
                    if key in result:
                        raise ValueError("重复评分字段")
                    result[key] = value
                return result

            data = json.loads(payload, object_pairs_hook=unique_object)
        except (json.JSONDecodeError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        valid = {d.id for d in dimensions}
        out: Dict[str, Dict] = {}
        for dim_id, v in data.items():
            if dim_id not in valid:
                continue
            score = v.get("score") if isinstance(v, dict) else None
            reason = v.get("reason", "") if isinstance(v, dict) else ""
            if (not isinstance(score, Real) or isinstance(score, bool)
                    or not math.isfinite(score) or not 0.0 <= score <= 1.0
                    or not isinstance(reason, str)):
                out[dim_id] = {"score": None, "reason": "评分格式非法或分数超出 0~1，待人工复核", "invalid": True}
                continue
            out[dim_id] = {"score": float(score), "reason": reason}
        return out

    # ---------- 简答题整体语义判分 ----------
    def score_short_answer(self, question: Dict, answer: str,
                           dimensions: List[RubricDimension]) -> Optional[Dict[str, Dict]]:
        """简答题逐维度打分（复用 score_dimensions）"""
        return self.score_dimensions(question, answer, dimensions)
