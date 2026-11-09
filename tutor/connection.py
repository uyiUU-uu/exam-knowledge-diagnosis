"""Small admin-triggered provider probe; never forwards user records or upstream errors."""
import base64
import io
import os
from urllib.parse import urlparse

import requests
from tutor import runtime


def check_connection(kind="llm", values=None):
    if kind not in {"llm", "vision"}:
        raise ValueError("请选择讲解或识题服务")
    values = values or {}
    saved = runtime.settings()
    config = runtime.validated_settings(values)
    prefix = "TUTOR_LLM" if kind == "llm" else "TUTOR_VISION"
    key, url, model = [config[prefix + suffix] for suffix in ("_API_KEY", "_BASE_URL", "_MODEL")]
    if kind == "llm":
        key = key or os.getenv("GRADING_LLM_API_KEY", "")
        url = url or os.getenv("GRADING_LLM_BASE_URL", "https://api.deepseek.com/v1")
        model = model or os.getenv("GRADING_LLM_MODEL", "deepseek-chat")
    if not key or not url or not model:
        return {"ok": False, "code": "missing_config", "message": "请在本地输入完整密钥，并填写接口地址和模型名称"}
    if not runtime.usable_key(key):
        return {"ok": False, "code": "masked_key", "message": "当前密钥仍含打码标记，未发送请求；请在本地录入完整 Key"}
    # Validate environment-sourced addresses too, before attaching credentials.
    normalized = runtime.validated_settings({prefix + "_BASE_URL": url})
    url = normalized[prefix + "_BASE_URL"]
    previous_url = saved[prefix + "_BASE_URL"] or (os.getenv("GRADING_LLM_BASE_URL", "https://api.deepseek.com/v1") if kind == "llm" else "")
    if previous_url and urlparse(url).netloc.lower() != urlparse(previous_url).netloc.lower() and not values.get(prefix + "_API_KEY", "").strip():
        return {"ok": False, "code": "key_required_for_host", "message": "更换服务主机时必须重新输入该服务的完整密钥；未向新主机发送已保存密钥"}
    content = "连接检测：请只回复 OK。"
    if kind == "vision":
        from PIL import Image, ImageDraw
        sample = Image.new("RGB", (256, 128), "white")
        ImageDraw.Draw(sample).text((30, 48), "2 + 3 = ?", fill="black")
        output = io.BytesIO(); sample.save(output, format="PNG")
        content = [{"type": "text", "text": "读取这张测试图中的算式并回答结果。"},
                   {"type": "image_url", "image_url": {"url": "data:image/png;base64," + base64.b64encode(output.getvalue()).decode("ascii")}}]
    payload = {"model": model, "messages": [{"role": "user", "content": content}],
               "max_tokens": 64, "temperature": 0}
    from grading.model_payload import provider_options
    payload.update(provider_options(url, purpose="tutor"))
    try:
        # Never follow redirects with a credential. Probe sends synthetic content only.
        with requests.post(url.rstrip("/") + "/chat/completions", headers={"Authorization": "Bearer " + key},
                           json=payload, timeout=(8, 25), allow_redirects=False) as response:
            code = response.status_code
            if code != 200:
                messages = {400: "请求或模型参数不支持，请核对模型名称与服务文档",
                    401: "API 密钥认证失败，请确认是完整有效的 Key，且属于当前服务",
                    402: "服务账户余额不足，请在服务商控制台检查额度",
                    403: "服务拒绝访问，请检查账号权限，并联系服务商确认访问限制",
                    404: "模型或接口不存在，请检查模型名称和接口基址",
                    429: "请求限流，请稍后重试或检查服务配额"}
                return {"ok": False, "code": "http_" + str(code), "http_status": code,
                        "message": messages.get(code, "服务返回异常状态，请在服务商控制台检查；未保存上游响应内容")}
            if "json" not in response.headers.get("Content-Type", "").lower():
                return {"ok": False, "code": "non_api_response", "message": "返回的是网页而非 API JSON，请检查地址或网关；网页 governor 报错不能用于判断 Key 是否有效"}
            if len(response.content) > 200_000:
                return {"ok": False, "code": "invalid_response", "message": "服务返回过大，连接检测未通过"}
            data = response.json()
            text = data["choices"][0]["message"]["content"]
            if not isinstance(text, str) or not text.strip():
                raise ValueError("empty response")
            return {"ok": True, "code": "connected", "message": "服务已返回有效回答；这仅验证接口连通，识题和教学质量仍需用样本验收"}
    except requests.Timeout:
        return {"ok": False, "code": "timeout", "message": "连接超时，请检查网络或稍后重试；不要因此直接判定密钥错误"}
    except requests.RequestException:
        return {"ok": False, "code": "network_error", "message": "无法连接服务，请检查 DNS、网络与 HTTPS 证书；未暴露上游错误详情"}
    except (ValueError, KeyError, IndexError, TypeError):
        return {"ok": False, "code": "invalid_response", "message": "服务返回格式不兼容，请核对接口和模型名称"}
