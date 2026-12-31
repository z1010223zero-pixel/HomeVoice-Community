"""OpenAI-compatible multi-brain adapter (Doubao Ark, DeepSeek, Qwen, OpenAI, Ollama)."""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlparse

from .base import BrainMode, BrainTurnResult, ToolCall

TransportFn = Callable[[str, dict[str, Any], dict[str, str], float], dict[str, Any]]


@dataclass(frozen=True)
class ProviderPreset:
    name: str
    base_url: str
    default_model: str
    api_key_env: str | None
    base_url_env: str | None = None
    model_env: str | None = None


PROVIDER_PRESETS: dict[str, ProviderPreset] = {
    "doubao": ProviderPreset(
        name="doubao",
        base_url="https://ark.cn-beijing.volces.com/api/v3",
        default_model="doubao-1-5-pro-32k-250115",
        api_key_env="VOLC_ARK_API_KEY",
        base_url_env="VOLC_ARK_BASE_URL",
        model_env="VOLC_ARK_MODEL",
    ),
    "deepseek": ProviderPreset(
        name="deepseek",
        base_url="https://api.deepseek.com/v1",
        default_model="deepseek-chat",
        api_key_env="DEEPSEEK_API_KEY",
    ),
    "qwen": ProviderPreset(
        name="qwen",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        default_model="qwen-plus",
        api_key_env="QWEN_API_KEY",
    ),
    "openai": ProviderPreset(
        name="openai",
        base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        api_key_env="OPENAI_API_KEY",
    ),
    "ollama": ProviderPreset(
        name="ollama",
        base_url="http://127.0.0.1:11434/v1",
        default_model="qwen2.5:7b",
        api_key_env=None,
        base_url_env="OLLAMA_BASE_URL",
    ),
}

DEFAULT_SYSTEM_PROMPT = (
    "你是 HomeVoice 家庭语音中枢（贾维斯）。回答简洁自然、适合语音播报（通常不超过两句话）。"
    "所有家居设备读取与控制都必须通过工具调用完成；绝对不要声称自己绕过网关执行了未确认或被拦截的操作。"
)


MAX_LLM_RESPONSE_BYTES = 1_048_576


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _default_http_post(url: str, payload: dict[str, Any], headers: dict[str, str], timeout: float) -> dict[str, Any]:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.build_opener(_NoRedirect()).open(req, timeout=timeout) as resp:
            raw_bytes = resp.read(MAX_LLM_RESPONSE_BYTES + 1)
            if len(raw_bytes) > MAX_LLM_RESPONSE_BYTES:
                raise RuntimeError("LLM response too large")
            return json.loads(raw_bytes.decode("utf-8"))
    except urllib.error.HTTPError as exc:
        with exc:
            code = exc.code
        raise RuntimeError(f"LLM HTTP {code}") from None
    except urllib.error.URLError as exc:
        raise RuntimeError(f"LLM request failed: {exc.reason}") from None


class OpenAICompatibleBrain:
    """Stdlib OpenAI Chat Completions + Function Calling loop with injectable transport."""

    mode = BrainMode.CASCADE_LLM

    def __init__(
        self,
        provider: str,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        system_prompt: str = DEFAULT_SYSTEM_PROMPT,
        timeout_sec: float = 20.0,
        max_tool_rounds: int = 4,
        transport: TransportFn | None = None,
    ) -> None:
        if provider not in PROVIDER_PRESETS:
            raise ValueError(f"unsupported OpenAI-compatible provider: {provider}")
        preset = PROVIDER_PRESETS[provider]
        self.name = preset.name
        self.preset = preset
        self.base_url = (
            base_url
            or (os.getenv(preset.base_url_env) if preset.base_url_env else None)
            or preset.base_url
        ).strip().rstrip("/")
        parsed = urlparse(self.base_url)
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            raise ValueError("LLM base_url must be an http:// or https:// URL with a valid host")
        self.model = (
            model
            or (os.getenv(preset.model_env) if preset.model_env else None)
            or preset.default_model
        )
        self._api_key = api_key if api_key is not None else (
            os.getenv(preset.api_key_env, "") if preset.api_key_env else ""
        )
        self.system_prompt = system_prompt
        self.timeout_sec = timeout_sec
        self.max_tool_rounds = max_tool_rounds
        self._transport = transport or _default_http_post

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        tool_runner: Callable[[ToolCall], dict[str, Any]],
    ) -> BrainTurnResult:
        if self.preset.api_key_env and not self._api_key:
            raise RuntimeError(
                f"缺少 {self.preset.api_key_env} 环境变量。请在 .env 中配置后重试，"
                f"或暂时使用 HOMEVOICE_BRAIN=mock 体验离线演示。"
            )

        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        convo: list[dict[str, Any]] = []
        if not any(m.get("role") == "system" for m in messages):
            convo.append({"role": "system", "content": self.system_prompt})
        convo.extend(dict(m) for m in messages)

        executed_calls: list[ToolCall] = []
        executed_results: list[dict[str, Any]] = []
        usage: dict[str, Any] | None = None
        url = f"{self.base_url}/chat/completions"

        for _ in range(self.max_tool_rounds + 1):
            payload: dict[str, Any] = {
                "model": self.model,
                "messages": convo,
            }
            if tools:
                payload["tools"] = tools
                payload["tool_choice"] = "auto"

            response = self._transport(url, payload, headers, self.timeout_sec)
            if isinstance(response.get("usage"), dict):
                usage = response["usage"]
            choices = response.get("choices") or []
            if not choices:
                raise RuntimeError(f"{self.name} returned empty choices")
            message = choices[0].get("message") or {}
            raw_calls = message.get("tool_calls") or []

            if not raw_calls:
                reply = str(message.get("content") or "").strip() or "已处理。"
                return BrainTurnResult(
                    reply=reply,
                    provider=self.name,
                    model=self.model,
                    tool_calls=executed_calls,
                    tool_results=executed_results,
                    raw_usage=usage,
                )

            convo.append({
                "role": "assistant",
                "content": message.get("content") or "",
                "tool_calls": raw_calls,
            })

            for item in raw_calls:
                call_id = str(item.get("id") or f"call-{len(executed_calls) + 1}")
                fn = item.get("function") or {}
                fn_name = str(fn.get("name") or "")
                raw_args = fn.get("arguments", "{}")
                if isinstance(raw_args, str):
                    try:
                        parsed_args = json.loads(raw_args) if raw_args.strip() else {}
                    except ValueError:
                        parsed_args = {}
                elif isinstance(raw_args, dict):
                    parsed_args = raw_args
                else:
                    parsed_args = {}
                if not isinstance(parsed_args, dict):
                    parsed_args = {}

                tc = ToolCall(call_id=call_id, name=fn_name, arguments=parsed_args)
                executed_calls.append(tc)
                result = tool_runner(tc)
                executed_results.append(result)
                convo.append({
                    "role": "tool",
                    "tool_call_id": call_id,
                    "content": json.dumps(result, ensure_ascii=False),
                })

        return BrainTurnResult(
            reply="工具调用轮数达到上限，请换个更直接的说法再试一次。",
            provider=self.name,
            model=self.model,
            tool_calls=executed_calls,
            tool_results=executed_results,
            raw_usage=usage,
        )
