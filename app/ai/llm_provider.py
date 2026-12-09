"""統一 LLM 後端抽象層（Google Gemini Interactions API + Ollama 本地推論）。"""

from __future__ import annotations

import asyncio
import json
import re
import time
from abc import ABC, abstractmethod
from typing import Any, Literal, TypeVar

import httpx
from google import genai
from pydantic import BaseModel

from app.config import Settings, get_settings

T = TypeVar("T", bound=BaseModel)

# 供主控台下拉選單使用的建議模型清單（優先列出免費額度寬裕與本地模型）
AVAILABLE_MODELS: dict[str, list[dict[str, str]]] = {
    "ollama": [
        {"id": "qwen3.5:9b", "label": "Ollama · Qwen 3.5 9B（本地預設）"},
        {"id": "gemma3:4b", "label": "Ollama · Gemma 3 4B（輕量備援）"},
        {"id": "qwen2.5:7b", "label": "Ollama · Qwen 2.5 7B"},
    ],
    "gemini": [
        {"id": "gemini-3.5-flash-lite", "label": "Gemini 3.5 Flash-Lite（免費主力 · 快速穩定）"},
        {"id": "gemini-3.1-flash-lite", "label": "Gemini 3.1 Flash-Lite（探測與備援主力）"},
        {"id": "gemini-4-argon", "label": "Gemini 4 Argon（均衡高智商推理）"},
        {"id": "gemini-4-hydrogen", "label": "Gemini 4 Hydrogen（高階推理，遇 503 自動降級）"},
        {"id": "gemma-4-31b-it", "label": "Gemma 4 31B（全免費開源高階）"},
        {"id": "gemma-4-26b-a4b-it", "label": "Gemma 4 26B MoE（全免費 · 偶有排隊）"},
    ],
}

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", flags=re.DOTALL)
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", flags=re.DOTALL)


def _inline_json_schema_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """將 Pydantic JSON Schema 中的 $defs/$ref 展開內聯，避免 Ollama /api/chat 報 400 Bad Request。"""
    defs = schema.get("$defs") or {}
    if not defs:
        return schema

    def _resolve(node: Any) -> Any:
        if isinstance(node, list):
            return [_resolve(item) for item in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            ref = str(node["$ref"])
            prefix = "#/$defs/"
            if ref.startswith(prefix):
                target_name = ref[len(prefix) :]
                if target_name in defs:
                    merged = dict(defs[target_name])
                    for k, v in node.items():
                        if k != "$ref":
                            merged[k] = v
                    return _resolve(merged)
        return {k: _resolve(v) for k, v in node.items() if k != "$defs"}

    resolved = _resolve(schema)
    return resolved if isinstance(resolved, dict) else schema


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

    def __init__(self, api_key: str, default_model: str = "gemini-3.5-flash-lite") -> None:
        if not api_key or api_key == "your_gemini_api_key_here":
            raise LLMProviderError("未設定有效的 GEMINI_API_KEY，請先於 .env 填入或切換為 Ollama")
        self.default_model = default_model
        self.client = genai.Client(api_key=api_key)
        # 輕量併發與節流保護：避免多人同時投票瞬間衝破免費方案 15 RPM 上限
        self._semaphores: dict[str, asyncio.Semaphore] = {}
        self._rate_locks: dict[str, asyncio.Lock] = {}
        self._last_call_ts: dict[str, float] = {}
        self._min_interval_sec: float = 0.6

    async def _pace_model(self, model: str) -> None:
        lock = self._rate_locks.setdefault(model, asyncio.Lock())
        async with lock:
            now = time.monotonic()
            last = self._last_call_ts.get(model, 0.0)
            wait_sec = self._min_interval_sec - (now - last)
            if wait_sec > 0:
                await asyncio.sleep(wait_sec)
            self._last_call_ts[model] = time.monotonic()

    async def _call_interactions(
        self,
        *,
        model: str,
        system_prompt: str,
        user_prompt: str,
        json_schema: dict[str, Any] | None,
        temperature: float,
    ) -> str:
        sem = self._semaphores.setdefault(model, asyncio.Semaphore(2))
        async with sem:
            await self._pace_model(model)
            kwargs: dict[str, Any] = {
                "model": model,
                "system_instruction": system_prompt,
                "input": user_prompt,
                "generation_config": {"temperature": temperature},
                "store": False,
                "timeout": 25.0,
            }
            if json_schema is not None:
                kwargs["response_format"] = {
                    "type": "text",
                    "mime_type": "application/json",
                    "schema": json_schema,
                }
            interaction = await asyncio.wait_for(
                self.client.aio.interactions.create(**kwargs),
                timeout=25.0,
            )
            return interaction.output_text or ""

    @staticmethod
    def _choose_fallback_model(model: str) -> str:
        if model == "gemini-3.5-flash-lite":
            return "gemini-3.1-flash-lite"
        return "gemini-3.5-flash-lite"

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
        json_schema = schema.model_json_schema()
        try:
            raw_text = await self._call_interactions(
                model=model,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                json_schema=json_schema,
                temperature=temperature,
            )
            return schema.model_validate_json(extract_json_payload(raw_text))
        except Exception:  # noqa: BLE001
            # 雙向備援與短暫退避重試：避免單一主力模型短暫 503/429 直接失敗
            fallback_model = self._choose_fallback_model(model)
            await asyncio.sleep(1.2)
            try:
                raw_text = await self._call_interactions(
                    model=fallback_model,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    json_schema=json_schema,
                    temperature=temperature,
                )
                return schema.model_validate_json(extract_json_payload(raw_text))
            except Exception as fallback_exc:
                raise LLMProviderError(
                    f"Gemini ({model} 失敗且降級 {fallback_model} 亦失敗)："
                    f"{type(fallback_exc).__name__}: {fallback_exc}"
                ) from fallback_exc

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
            raw = await self._call_interactions(
                model=model,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                json_schema=None,
                temperature=temperature,
            )
            return _THINK_BLOCK_RE.sub("", raw).strip()
        except Exception:  # noqa: BLE001
            fallback_model = self._choose_fallback_model(model)
            await asyncio.sleep(1.2)
            try:
                raw = await self._call_interactions(
                    model=fallback_model,
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    json_schema=None,
                    temperature=temperature,
                )
                return _THINK_BLOCK_RE.sub("", raw).strip()
            except Exception as fallback_exc:
                raise LLMProviderError(
                    f"Gemini ({model} 降級 {fallback_model} 失敗)："
                    f"{type(fallback_exc).__name__}: {fallback_exc}"
                ) from fallback_exc


class OllamaProvider(BaseLLMProvider):
    """透過 Ollama REST API (/api/chat) 進行本地離線推論，支援原生 JSON Schema 約束。"""

    provider_name = "ollama"

    def __init__(
        self,
        base_url: str = "http://localhost:11434",
        default_model: str = "qwen3.5:9b",
        timeout_sec: float = 120.0,
        num_ctx: int = 4096,
        keep_alive: str = "30m",
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.default_model = default_model
        self.timeout_sec = timeout_sec
        self.num_ctx = num_ctx
        self.keep_alive = keep_alive
        self._client: httpx.AsyncClient | None = None
        self._health_cache: dict[str, Any] | None = None
        self._health_cache_ts: float = 0.0
        self._health_cache_ttl: float = 10.0

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=self.timeout_sec)
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    async def _post_chat(self, payload: dict[str, Any]) -> str:
        url = f"{self.base_url}/api/chat"
        client = self._get_client()
        resp = await client.post(url, json=payload)
        resp.raise_for_status()
        data = resp.json()
        message = data.get("message") or {}
        return str(message.get("content") or "")

    async def warmup(self, model_override: str | None = None) -> dict[str, Any]:
        """預熱模型載入 VRAM 並鎖定 keep_alive 與 num_ctx，避免首輪發言冷啟動超時。"""
        model = model_override or self.default_model
        started = time.monotonic()
        payload = {
            "model": model,
            "stream": False,
            "think": False,
            "keep_alive": self.keep_alive,
            "options": {"num_ctx": self.num_ctx, "num_predict": 1, "temperature": 0.0},
            "messages": [{"role": "user", "content": "hi"}],
        }
        try:
            await self._post_chat(payload)
            elapsed = round(time.monotonic() - started, 2)
            return {
                "ok": True,
                "provider": "ollama",
                "model": model,
                "num_ctx": self.num_ctx,
                "keep_alive": self.keep_alive,
                "elapsed_sec": elapsed,
            }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "provider": "ollama",
                "model": model,
                "error": str(exc),
                "elapsed_sec": round(time.monotonic() - started, 2),
            }

    async def check_health(self) -> dict[str, Any]:
        now = time.monotonic()
        if (
            self._health_cache is not None
            and (now - self._health_cache_ts) < self._health_cache_ttl
        ):
            return dict(self._health_cache)
        try:
            client = self._get_client()
            resp = await client.get(f"{self.base_url}/api/tags", timeout=5.0)
            resp.raise_for_status()
            models = [m.get("name", "") for m in resp.json().get("models", [])]
            result: dict[str, Any] = {"reachable": True, "models": models}
        except Exception as exc:  # noqa: BLE001
            result = {"reachable": False, "models": [], "error": str(exc)}
        self._health_cache = result
        self._health_cache_ts = time.monotonic()
        return dict(result)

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
        inlined_schema = _inline_json_schema_refs(schema.model_json_schema())
        total_chars = len(system_prompt) + len(user_prompt)
        # 長篇賽後復盤等輸入若超過 3500 字元，自動將 num_ctx 提升至 8192 避免 400 context length 超限
        effective_ctx = max(self.num_ctx, 8192) if total_chars > 3500 else self.num_ctx
        payload = {
            "model": model,
            "stream": False,
            # 關閉 Qwen3/3.5 隱藏思考塊，直接把推理寫進 JSON 的 thinking_summary，加速 3~5 倍
            "think": False,
            "keep_alive": self.keep_alive,
            "format": inlined_schema,
            "options": {"temperature": temperature, "num_ctx": effective_ctx},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        try:
            try:
                raw_text = await self._post_chat(payload)
            except httpx.HTTPStatusError as http_exc:
                if http_exc.response is not None and http_exc.response.status_code == 400:
                    err_body = http_exc.response.text or ""
                    fallback_payload = dict(payload)
                    fallback_opts = dict(payload["options"])
                    if "context length" in err_body.lower():
                        fallback_opts["num_ctx"] = max(effective_ctx * 2, 16384)
                        fallback_payload["options"] = fallback_opts
                    else:
                        # 備援：若部分版本 Ollama 不接受特定 JSON Schema 語法，自動降級為標準 json 模式
                        fallback_payload["format"] = "json"
                    raw_text = await self._post_chat(fallback_payload)
                else:
                    raise
            json_str = extract_json_payload(raw_text)
            return schema.model_validate(json.loads(json_str))
        except Exception as exc:
            detail = ""
            if isinstance(exc, httpx.HTTPStatusError) and exc.response is not None:
                detail = f" ({exc.response.text[:200]})"
            raise LLMProviderError(f"Ollama ({model}) 結構化輸出失敗：{exc}{detail}") from exc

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
            "keep_alive": self.keep_alive,
            "options": {"temperature": temperature, "num_ctx": self.num_ctx},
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
        self._cache: dict[str, BaseLLMProvider] = {}
        self.warmup_status: dict[str, Any] = {
            "status": "idle",
            "model": self.settings.ollama_model,
            "num_ctx": self.settings.ollama_num_ctx,
            "elapsed_sec": None,
            "error": None,
        }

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

        if provider_name not in self._cache:
            if provider_name == "gemini":
                self._cache[provider_name] = GeminiProvider(
                    api_key=self.settings.gemini_api_key,
                    default_model=self.settings.gemini_model,
                )
            else:
                self._cache[provider_name] = OllamaProvider(
                    base_url=self.settings.ollama_base_url,
                    default_model=self.settings.ollama_model,
                    num_ctx=self.settings.ollama_num_ctx,
                    keep_alive=self.settings.ollama_keep_alive,
                )
        return self._cache[provider_name], model_name

    async def get_ollama_health(self) -> dict[str, Any]:
        provider = self._cache.get("ollama")
        if not isinstance(provider, OllamaProvider):
            provider = OllamaProvider(
                base_url=self.settings.ollama_base_url,
                default_model=self.settings.ollama_model,
                num_ctx=self.settings.ollama_num_ctx,
                keep_alive=self.settings.ollama_keep_alive,
            )
            self._cache["ollama"] = provider
        return await provider.check_health()

    async def aclose(self) -> None:
        for provider in list(self._cache.values()):
            close_fn = getattr(provider, "aclose", None)
            if callable(close_fn):
                await close_fn()

    async def warmup_ollama(self, model_override: str | None = None) -> dict[str, Any]:
        provider, model_name = self.get_provider(
            "player", provider_override="ollama", model_override=model_override
        )
        assert isinstance(provider, OllamaProvider)
        self.warmup_status = {
            "status": "warming",
            "model": model_name,
            "num_ctx": provider.num_ctx,
            "elapsed_sec": None,
            "error": None,
        }
        res = await provider.warmup(model_name)
        self.warmup_status = {
            "status": "ready" if res["ok"] else "error",
            "model": model_name,
            "num_ctx": provider.num_ctx,
            "elapsed_sec": res.get("elapsed_sec"),
            "error": res.get("error"),
        }
        return self.warmup_status
