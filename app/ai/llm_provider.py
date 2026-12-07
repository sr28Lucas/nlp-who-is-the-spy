"""統一 LLM 後端抽象層（Google Gemini Interactions API + Ollama 本地推論）。"""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from typing import Literal, TypeVar

import httpx
from google import genai
from pydantic import BaseModel

from app.config import Settings, get_settings

T = TypeVar("T", bound=BaseModel)

# 供主控台下拉選單使用的建議模型清單（兼顧免費額度與本地推論）
AVAILABLE_MODELS: dict[str, list[dict[str, str]]] = {
    "ollama": [
        {"id": "qwen3.5:9b", "label": "Ollama · Qwen 3.5 9B（本地預設）"},
        {"id": "gemma3:4b", "label": "Ollama · Gemma 3 4B（輕量備援）"},
        {"id": "qwen2.5:7b", "label": "Ollama · Qwen 2.5 7B"},
    ],
    "gemini": [
        {"id": "gemini-4-hydrogen", "label": "Gemini 4 Hydrogen（雲端均衡主力）"},
        {"id": "gemini-3.5-flash-lite", "label": "Gemini 3.5 Flash-Lite（最省額度／高速）"},
        {"id": "gemini-3.1-flash-lite", "label": "Gemini 3.1 Flash-Lite（超輕量）"},
    ],
}

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", flags=re.DOTALL)
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", flags=re.DOTALL)


def extract_json_payload(raw_text: str) -> str:
    """從可能夾帶 <think> 標籤或 Markdown 圍欄的模型輸出中擷取純 JSON 字串。"""
    cleaned = _THINK_BLOCK_RE.sub("", raw_text).strip()
    fence_match = _CODE_FENCE_RE.search(cleaned)
    if fence_match:
        cleaned = fence_match.group(1).strip()

    # 若前後仍有非 JSON 雜訊，定位最外層 {...}
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start != -1 and end != -1 and end >= start:
        return cleaned[start : end + 1]
    return cleaned


class LLMProviderError(RuntimeError):
    """LLM 推論呼叫失敗或輸出解析失敗時拋出。"""


class BaseLLMProvider(ABC):
    """所有 LLM 後端（Gemini / Ollama / Mock）必須遵守的統一介面。"""

    provider_name: str = "base"

    @abstractmethod
    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
        *,
        temperature: float = 0.7,
        model_override: str | None = None,
    ) -> T:
        """產生嚴格符合 Pydantic Schema 的結構化物件。"""

    @abstractmethod
    async def generate_text(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.7,
        model_override: str | None = None,
    ) -> str:
        """產生純文字回應（用於降級保底或簡短文本生成）。"""


class GeminiProvider(BaseLLMProvider):
    """透過最新 google-genai SDK 的 Interactions API 呼叫 Gemini 模型。"""

    provider_name = "gemini"

    def __init__(self, api_key: str, default_model: str = "gemini-4-hydrogen") -> None:
        if not api_key or api_key == "your_gemini_api_key_here":
            raise LLMProviderError("未設定有效的 GEMINI_API_KEY，請先於 .env 填入或切換為 Ollama")
        self.default_model = default_model
        self.client = genai.Client(api_key=api_key)

    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
        *,
        temperature: float = 0.7,
        model_override: str | None = None,
    ) -> T:
        model = model_override or self.default_model
        try:
            interaction = await self.client.aio.interactions.create(
                model=model,
                system_instruction=system_prompt,
                input=user_prompt,
                generation_config={"temperature": temperature},
                response_format={
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": schema.model_json_schema(),
                },
                store=False,
            )
            raw_text = interaction.output_text or ""
            json_str = extract_json_payload(raw_text)
            return schema.model_validate_json(json_str)
        except Exception as exc:
            raise LLMProviderError(f"Gemini ({model}) 結構化輸出失敗：{exc}") from exc

    async def generate_text(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.7,
        model_override: str | None = None,
    ) -> str:
        model = model_override or self.default_model
        try:
            interaction = await self.client.aio.interactions.create(
                model=model,
                system_instruction=system_prompt,
                input=user_prompt,
                generation_config={"temperature": temperature},
                store=False,
            )
            return _THINK_BLOCK_RE.sub("", interaction.output_text or "").strip()
        except Exception as exc:
            raise LLMProviderError(f"Gemini ({model}) 文字生成失敗：{exc}") from exc


class OllamaProvider(BaseLLMProvider):
    """透過 Ollama REST API (/api/chat) 進行本地離線推論，支援原生 JSON Schema 約束。"""

    provider_name = "ollama"

    def __init__(
        self,
        base_url: str = "http://localhost:11434",
        default_model: str = "qwen3.5:9b",
        timeout_sec: float = 90.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.default_model = default_model
        self.timeout_sec = timeout_sec

    async def _post_chat(self, payload: dict) -> str:
        url = f"{self.base_url}/api/chat"
        async with httpx.AsyncClient(timeout=self.timeout_sec) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()
        message = data.get("message") or {}
        content = str(message.get("content") or "")
        return content

    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: type[T],
        *,
        temperature: float = 0.7,
        model_override: str | None = None,
    ) -> T:
        model = model_override or self.default_model
        payload = {
            "model": model,
            "stream": False,
            # 關閉 Qwen3/3.5 隱藏思考塊，直接把推理寫進 JSON 的 thinking_summary，加速 3~5 倍
            "think": False,
            "format": schema.model_json_schema(),
            "options": {"temperature": temperature},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        try:
            raw_text = await self._post_chat(payload)
            json_str = extract_json_payload(raw_text)
            return schema.model_validate(json.loads(json_str))
        except Exception as exc:
            raise LLMProviderError(f"Ollama ({model}) 結構化輸出失敗：{exc}") from exc

    async def generate_text(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        temperature: float = 0.7,
        model_override: str | None = None,
    ) -> str:
        model = model_override or self.default_model
        payload = {
            "model": model,
            "stream": False,
            "think": False,
            "options": {"temperature": temperature},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        try:
            raw_text = await self._post_chat(payload)
            return _THINK_BLOCK_RE.sub("", raw_text).strip()
        except Exception as exc:
            raise LLMProviderError(f"Ollama ({model}) 文字生成失敗：{exc}") from exc


class LLMRouter:
    """依據設定與房間即時覆寫，動態分派 Gemini 或 Ollama 後端（方便節省免費額度）。"""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._cache: dict[tuple[str, str], BaseLLMProvider] = {}

    def get_provider(
        self,
        role: Literal["player", "analyzer"] = "player",
        *,
        provider_override: Literal["gemini", "ollama"] | None = None,
        model_override: str | None = None,
    ) -> tuple[BaseLLMProvider, str]:
        if self.settings.offline_mode:
            provider_name: Literal["gemini", "ollama"] = "ollama"
        elif provider_override is not None:
            provider_name = provider_override
        elif role == "analyzer":
            provider_name = self.settings.effective_analyzer_provider
        else:
            provider_name = self.settings.effective_llm_provider

        if model_override and model_override.strip():
            model_name = model_override.strip()
        elif provider_name == "gemini":
            model_name = (
                self.settings.gemini_analyzer_model
                if role == "analyzer"
                else self.settings.gemini_model
            )
        else:
            model_name = (
                self.settings.ollama_analyzer_model
                if role == "analyzer"
                else self.settings.ollama_model
            )

        key = (provider_name, model_name)
        if key not in self._cache:
            if provider_name == "gemini":
                self._cache[key] = GeminiProvider(
                    api_key=self.settings.gemini_api_key,
                    default_model=model_name,
                )
            else:
                self._cache[key] = OllamaProvider(
                    base_url=self.settings.ollama_base_url,
                    default_model=model_name,
                )
        return self._cache[key], model_name
