"""DeepSeek transport through ViLao. The assessment boundary authorizes requests."""
import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener


MODEL = "deepseek-v4.1-flash"
VILAO_URL = "https://api.vilao.ai/v1/chat/completions"


class DeepSeekUnavailable(RuntimeError):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def call_deepseek(messages: list[dict]) -> dict:
    key = os.environ.get("VILAO_API_KEY", "").strip()
    if not key:
        raise DeepSeekUnavailable("DeepSeek chưa được cấu hình trên laptop.")
    payload = {
        "model": MODEL,
        "messages": messages,
        "stream": False,
        "thinking": {"type": "disabled"},
        "response_format": {"type": "json_object"},
        "max_tokens": 2048,
    }
    request = Request(
        VILAO_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
    )
    try:
        with build_opener(NoRedirect()).open(request, timeout=90) as response:
            result = json.loads(response.read(262144))
        if isinstance(result, dict) and result.get("error"):
            error = result["error"]
            message = error.get("message", "") if isinstance(error, dict) else error
            if isinstance(message, str) and "upstream provider" in message.lower():
                raise DeepSeekUnavailable("ViLao báo nhà cung cấp DeepSeek đang quá tải hoặc gặp lỗi. Bác có thể gửi lại.")
            raise DeepSeekUnavailable("ViLao chưa xử lý được yêu cầu DeepSeek.")
        choice = result["choices"][0]
        if choice.get("finish_reason") not in {None, "stop"}:
            raise DeepSeekUnavailable("DeepSeek chưa trả đủ kết quả. Bác có thể gửi lại.")
        content = choice["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise ValueError("missing response text")
        return {"raw": content, "inference_backend": f"vilao:{MODEL}"}
    except HTTPError as exc:
        raise DeepSeekUnavailable(f"ViLao trả lỗi HTTP {exc.code}.") from None
    except URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise TimeoutError from None
        raise DeepSeekUnavailable("Laptop chưa kết nối được tới ViLao.") from None
    except (ValueError, AttributeError, KeyError, IndexError, TypeError):
        raise DeepSeekUnavailable("ViLao trả phản hồi DeepSeek không hợp lệ.") from None
