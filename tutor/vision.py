"""
题目图片识别（视觉模型）
================================
对拍照/上传的题目图片进行识别，输出题目文本 + 候选知识点名。

设计要点：
- 不复用 grading/llm_client.py 的 _chat（其 content 为 str，视觉 API 需 content 数组）
- 仅复用 env 配置读取（TUTOR_VISION_*）与 requests 调用
- 未配置视觉 Key 时抛出明确降级信号，由前端切手动输入
"""
import base64
import io
import os
import re
import json
from typing import Optional, Dict, Any, List
from grading.model_payload import provider_options, usable_key

ALLOWED_FORMATS = {"image/jpeg", "image/png", "image/webp", "image/jpg"}
MAX_SIZE_BYTES = 10 * 1024 * 1024  # 10MB


class VisionConfig:
    """视觉模型配置（从环境变量读取）。"""
    def __init__(self):
        from tutor.runtime import settings
        config = settings()
        self.api_key = config["TUTOR_VISION_API_KEY"]
        self.base_url = config["TUTOR_VISION_BASE_URL"]
        self.model = config["TUTOR_VISION_MODEL"]
        self.timeout = int(os.environ.get("TUTOR_VISION_TIMEOUT", "60"))

    def is_available(self) -> bool:
        return bool(usable_key(self.api_key) and self.base_url and self.model)


def validate_image(content: bytes, content_type: str) -> Dict[str, Any]:
    """
    图片格式与大小校验。

    Returns:
        {"ok": bool, "reason": str}
    """
    if content_type not in ALLOWED_FORMATS:
        return {"ok": False, "reason": f"不支持的图片格式：{content_type}（支持 jpg/png/webp）"}
    if len(content) == 0:
        return {"ok": False, "reason": "图片内容为空"}
    if len(content) > MAX_SIZE_BYTES:
        return {"ok": False, "reason": f"图片过大（{len(content)//1024//1024}MB），上限 10MB"}
    return {"ok": True, "reason": ""}


def _to_data_url(content: bytes, content_type: str) -> str:
    """将图片二进制转为 data URL，供视觉 API 内联传递。"""
    b64 = base64.b64encode(content).decode("ascii")
    return f"data:{content_type};base64,{b64}"


def recognize_question(content: bytes, content_type: str,
                       config: Optional[VisionConfig] = None) -> Dict[str, Any]:
    """
    识别题目图片。

    Returns:
        {
            "ok": bool,
            "text": str,                    # 识别出的题目文本
            "kp_candidates": [str],         # 候选知识点名（供后端模糊匹配）
            "options": [str] | None,        # 选择题选项（如有）
            "reason": str,                  # 失败原因 / 降级提示
        }
    """
    cfg = config or VisionConfig()
    if not cfg.is_available():
        return {
            "ok": False,
            "text": "",
            "kp_candidates": [],
            "options": None,
            "reason": "未配置视觉模型（TUTOR_VISION_API_KEY/BASE_URL/MODEL），请手动输入题目。",
        }

    v = validate_image(content, content_type)
    if not v["ok"]:
        return {"ok": False, "text": "", "kp_candidates": [], "options": None, "reason": v["reason"]}

    data_url = _to_data_url(content, content_type)
    system = ("你是题目识别助手。请分开识别图片中的 C 语言题目和学生手写作答。"
              "只转录，不解题，不补写答案，不修改学生错误，保留代码换行；看不清用[?]。输出纯 JSON："
              "{\"text\": \"题目完整文本\", \"options\": [\"A选项\",...]或null, "
              "\"student_answer\": \"图片中实际写出的作答或null\", \"kp_candidates\": [\"候选知识点名1\"]}。"
              "只输出 JSON，不要多余内容。")
    user_content = [
        {"type": "text", "text": "请识别这道题目并输出 JSON。"},
        {"type": "image_url", "image_url": {"url": data_url}},
    ]
    payload = {
        "model": cfg.model,
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user_content},
        ],
        "temperature": 0.0,
    }
    payload.update(provider_options(cfg.base_url, purpose="transcription", json_mode=True))
    headers = {"Authorization": f"Bearer {cfg.api_key}",
               "Content-Type": "application/json"}
    try:
        import requests
        url = cfg.base_url.rstrip("/") + "/chat/completions"
        resp = requests.post(url, json=payload, headers=headers, timeout=cfg.timeout)
        resp.raise_for_status()
        raw = resp.json()["choices"][0]["message"]["content"]
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("provider returned no completed transcription")
    except Exception:
        return {"ok": False, "text": "", "kp_candidates": [], "options": None,
                "reason": "视觉模型调用失败，请检查服务配置或稍后重试。"}

    m = re.search(r"\{.*\}", raw, flags=re.S)
    if not m:
        return {"ok": False, "text": "", "kp_candidates": [], "options": None,
                "reason": "识别结果无法解析为 JSON"}
    try:
        data = json.loads(m.group(0))
        if not isinstance(data, dict) or not isinstance(data.get("text"), str) or not data["text"].strip():
            raise ValueError("empty text")
        options = data.get("options")
        if options is not None and (not isinstance(options, list) or not all(isinstance(x, str) for x in options)):
            raise ValueError("invalid options")
        return {
            "ok": True,
            "text": str(data.get("text", "")).strip(),
            "kp_candidates": [str(x).strip() for x in data.get("kp_candidates", []) if str(x).strip()],
            "options": options,
            "student_answer": data.get("student_answer") if isinstance(data.get("student_answer"), str) else None,
            "reason": "",
        }
    except Exception:
        return {"ok": False, "text": "", "kp_candidates": [], "options": None,
                "reason": "识别结果 JSON 结构异常"}
