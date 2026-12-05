"""Probe the configured inference endpoint with a small synthetic input."""
import asyncio
import base64
import json
import re
from io import BytesIO
from time import monotonic

import httpx
from PIL import Image

from app.services.model_providers import inference_options

STATUS_MESSAGES = {
    401: "模型服务认证失败，请检查 API Key",
    403: "模型服务拒绝访问，请检查 API Key 和模型权限",
    404: "模型服务未找到接口或模型，请检查服务 URL 和模型名称",
    429: "模型服务请求受限，请检查额度或稍后重试",
}
MAX_RESPONSE_BYTES = 64 * 1024


async def probe_model_connection(config: dict, api_key: str | None, *, vision: bool) -> dict:
    start = monotonic()

    def result(ok: bool, message: str) -> dict:
        return {"ok": ok, "message": message, "elapsed_ms": round((monotonic() - start) * 1000)}

    content = "Reply with the single word OK."
    if vision:
        buffer = BytesIO()
        Image.new("RGB", (128, 128), "blue").save(buffer, "PNG")
        image_url = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode("ascii")
        content = [
            {"type": "text", "text": "What color fills the image? Reply with one English word."},
            {"type": "image_url", "image_url": {"url": image_url}},
        ]
    payload = {
        "model": config["model"], "messages": [{"role": "user", "content": content}],
        "max_tokens": min(512, config["max_tokens"]), "stream": False,
        **inference_options(config),
    }
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        async with asyncio.timeout(30), httpx.AsyncClient(
            timeout=httpx.Timeout(30, connect=5), follow_redirects=False,
        ) as client, client.stream(
            "POST", config["base_url"] + "/chat/completions", json=payload, headers=headers,
        ) as response:
            status = response.status_code
            if status in STATUS_MESSAGES:
                return result(False, STATUS_MESSAGES[status])
            if status in {400, 415, 422} and vision:
                return result(False, f"模型服务拒绝图片测试请求（HTTP {status}），请检查模型是否支持图片输入")
            if not response.is_success:
                return result(False, f"模型服务返回 HTTP {status}，请检查服务 URL 和模型配置")
            body = bytearray()
            async for chunk in response.aiter_bytes():
                if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                    return result(False, "模型服务返回的数据超出测试响应上限")
                body.extend(chunk)
        text = json.loads(body)["choices"][0]["message"]["content"]
    except (TimeoutError, httpx.TimeoutException):
        return result(False, "模型请求超时，请检查模型是否已加载或稍后重试")
    except (httpx.HTTPError, httpx.InvalidURL, UnicodeEncodeError):
        return result(False, "无法连接模型服务，请检查服务 URL、网络和 API Key")
    except (ValueError, KeyError, IndexError, TypeError):
        return result(False, "模型服务未返回有效的 OpenAI 兼容响应")

    if not isinstance(text, str) or not text.strip():
        return result(False, "模型服务已响应，但测试请求未返回正文")
    if vision and not (re.search(r"\bblue\b", text, re.IGNORECASE) or "蓝" in text):
        return result(False, "模型服务已响应，但未正确识别测试图片")
    return result(True, "连接成功，模型正确识别了测试图片" if vision else "连接成功，模型已返回文本响应")
