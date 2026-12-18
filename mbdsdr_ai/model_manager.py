# SPDX-License-Identifier: MIT
"""
MBDSDR AI 内核 - 模型管理器
============================
管理 LLM 模型的列表查询、切换、参数设置、API 调用。

核心能力：
- 模型列表查询（GET /v1/models）
- 模型切换（弱模型/强模型）
- 模型参数设置（temperature, top_p, max_tokens）
- Chat Completions API 调用（支持 tool calling）
- 多 provider 支持（硅基流动、OpenAI 兼容接口）
- 错误处理、重试、超时
- 调用统计（token 用量、调用次数、延迟）
"""

import ipaddress
import json
import logging
import time
import requests
from dataclasses import dataclass
from typing import List, Dict, Any, Optional, Tuple
from urllib.parse import urlsplit

from .error_catalog import user_message, retryable

logger = logging.getLogger(__name__)


def is_local_endpoint(base_url: str) -> bool:
    """``base_url`` 是否指向本机/内网（本地推理服务通常不需要 API Key）。

    Ollama(11434)、vLLM(8000)、LM Studio(1234) 都是 OpenAI 兼容且默认
    无鉴权；此前「没有 api_key 就不查模型、不开口对话」把这类端点当成
    云端服务，导致端点体检显示「可用」而聊天仍报 api_key 未设置。
    只按主机名/IP 判断，不看端口；解析失败一律 False——宁可多要一个 Key，
    也不把云端地址误当免 Key 端点。
    """
    raw = (base_url or "").strip()
    if not raw:
        return False
    if "://" not in raw:
        raw = "//" + raw
    try:
        host = (urlsplit(raw).hostname or "").strip("[]").lower()
    except ValueError:
        return False
    if not host:
        return False
    if host in ("localhost", "host.docker.internal") \
            or host.endswith(".localhost") or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return ip.is_loopback or ip.is_private or ip.is_link_local


def classify_llm_exception(exc: BaseException, timeout: float) -> Tuple[str, str]:
    """异常 → (错误码, 用户文案)。码与文案都取自 docs/error-catalog.md。"""
    if isinstance(exc, requests.exceptions.HTTPError):
        status = exc.response.status_code if exc.response is not None else 0
        body = (exc.response.text[:200] if exc.response is not None else "")
        if status == 429:
            code = "llm_rate_limited"
        elif status >= 500:
            code = "llm_http_5xx"
        else:
            code = "llm_http_4xx"
        return code, user_message(code, status=status, detail=body,
                                  retry_in=60)
    if isinstance(exc, requests.exceptions.Timeout):
        return "llm_timeout", user_message("llm_timeout", timeout=timeout)
    if isinstance(exc, requests.exceptions.ConnectionError):
        return "llm_unreachable", user_message(
            "llm_unreachable", detail=f"{type(exc).__name__}: {exc}")
    return "llm_unexpected", user_message(
        "llm_unexpected", exc_type=type(exc).__name__,
        detail=str(exc) or "（异常无文本描述）")


@dataclass
class ModelInfo:
    """模型信息。"""
    id: str
    object: str = "model"
    created: int = 0
    owned_by: str = ""
    description: str = ""
    context_window: int = 0
    is_weak: bool = False  # 弱模型标记（用于工具调用兼容性测试）

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "object": self.object,
            "created": self.created,
            "owned_by": self.owned_by,
            "description": self.description,
            "context_window": self.context_window,
            "is_weak": self.is_weak,
        }


@dataclass
class CallStats:
    """API 调用统计。"""
    total_calls: int = 0
    successful_calls: int = 0
    failed_calls: int = 0
    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_latency_ms: float = 0.0
    last_call_time: Optional[float] = None
    last_latency_ms: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "total_calls": self.total_calls,
            "successful_calls": self.successful_calls,
            "failed_calls": self.failed_calls,
            "total_prompt_tokens": self.total_prompt_tokens,
            "total_completion_tokens": self.total_completion_tokens,
            "avg_latency_ms": round(self.total_latency_ms / max(1, self.successful_calls), 1),
            "last_latency_ms": self.last_latency_ms,
        }


# 内置模型列表（API 不可用时的 fallback）
BUILTIN_MODELS = [
    ModelInfo(id="Qwen/Qwen3-VL-8B-Thinking", owned_by="Qwen", description="通义千问 3-VL 8B 视觉/多模态推理（上下文 256K）", context_window=262144, is_weak=False),
    ModelInfo(id="Qwen/Qwen3.6-35B-A3B", owned_by="Qwen", description="通义千问 3.6 35B (MoE A3B 激活)", context_window=131072, is_weak=False),
    ModelInfo(id="Qwen/Qwen3.5-4B", owned_by="Qwen", description="通义千问 3.5 4B 轻量版（弱模型测试用）", context_window=32768, is_weak=True),
    ModelInfo(id="Qwen/Qwen3.5-9B", owned_by="Qwen", description="通义千问 3.5 9B", context_window=32768, is_weak=True),
    ModelInfo(id="deepseek-ai/DeepSeek-V3", owned_by="DeepSeek", description="深度求索 V3", context_window=131072, is_weak=False),
    ModelInfo(id="deepseek-ai/DeepSeek-R1", owned_by="DeepSeek", description="深度求索 R1 推理模型", context_window=131072, is_weak=False),
]


class ModelManager:
    """
    模型管理器。

    管理 LLM API 调用、模型列表、参数设置。
    兼容 OpenAI API 格式（硅基流动、OpenAI、本地 vLLM 等）。
    """

    def __init__(
        self,
        api_key: str = "",
        base_url: str = "https://api.siliconflow.cn/v1",
        model: str = "Qwen/Qwen3-VL-8B-Thinking",
        temperature: float = 0.7,
        top_p: float = 0.9,
        max_output_tokens: int = 2048,
        timeout: int = 60,
        max_retries: int = 2,
    ):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.temperature = temperature
        self.top_p = top_p
        self.max_output_tokens = max_output_tokens
        self.timeout = timeout
        self.max_retries = max_retries

        self.available_models: List[ModelInfo] = list(BUILTIN_MODELS)
        self.stats = CallStats()
        self._session = requests.Session()
        self._last_error = None
        self._last_error_code = ""

    def _request_headers(self) -> Dict[str, str]:
        """请求头；空 Key 时不发 ``Authorization: Bearer ``。

        本地服务通常忽略空 Bearer，但反向代理/网关会把它当坏凭据拒掉；
        没有 Key 就不该声称自己带了认证。
        """
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    # ── 模型列表查询 ────────────────────────────────────

    def fetch_models(self, force_refresh: bool = False) -> List[ModelInfo]:
        """
        从 API 查询可用模型列表（GET /v1/models）。
        如果 API 不可用，返回内置列表。
        """
        if not force_refresh and self.available_models and len(self.available_models) > len(BUILTIN_MODELS):
            return self.available_models

        # 离线门：不联网，直接给内置列表并如实标注来源（内置列表是本地的、静态的）
        from .net_policy import network_disabled
        if network_disabled():
            self._last_error = (
                "离线模式（MBDSDR_OFFLINE）：未查询模型列表，"
                "使用内置模型列表（本地静态，无时效问题）")
            return self.available_models

        # 无 Key 时只有本机/内网端点才值得查询：本地推理服务默认无鉴权，
        # 云端端点缺 Key 一定 401，不浪费一次往返。
        if not self.api_key and not is_local_endpoint(self.base_url):
            self._last_error = (
                "api_key 为空，且端点不是本机/内网，使用内置模型列表")
            return self.available_models

        try:
            url = f"{self.base_url}/models"
            headers = self._request_headers()
            resp = self._session.get(url, headers=headers, timeout=self.timeout)
            resp.raise_for_status()
            data = resp.json()

            models = []
            for item in data.get("data", []):
                mid = item.get("id", "")
                models.append(ModelInfo(
                    id=mid,
                    object=item.get("object", "model"),
                    created=item.get("created", 0),
                    owned_by=item.get("owned_by", ""),
                    description=item.get("description", ""),
                    context_window=item.get("context_window", 0),
                    is_weak=self._is_weak_model(mid),
                ))

            if models:
                self.available_models = models
            return self.available_models

        except Exception as e:
            code, self._last_error = classify_llm_exception(e, self.timeout)
            self._last_error_code = code
            self._last_error = f"模型列表：{self._last_error}"
            return self.available_models

    def _is_weak_model(self, model_id: str) -> bool:
        """判断是否为弱模型（用于工具调用兼容性测试）。"""
        weak_keywords = ["1.5B", "1b", "0.5B", "tiny", "small", "7B"]
        return any(kw.lower() in model_id.lower() for kw in weak_keywords)

    def list_models(self) -> List[Dict[str, Any]]:
        """返回模型列表（字典格式，用于展示）。"""
        return [m.to_dict() for m in self.available_models]

    def get_model_info(self, model_id: str = None) -> Optional[ModelInfo]:
        """获取指定模型的信息。"""
        mid = model_id or self.model
        for m in self.available_models:
            if m.id == mid:
                return m
        return ModelInfo(id=mid, description="未知模型（未在列表中）")

    # ── 模型切换 ────────────────────────────────────────

    def switch_model(self, model_id: str) -> Tuple[bool, str]:
        """
        切换当前模型。
        返回 (成功, 消息)。
        """
        # 检查是否在可用列表中
        found = any(m.id == model_id for m in self.available_models)
        if not found:
            # 不在列表中也允许切换（可能是新模型），但给出警告
            self.available_models.append(ModelInfo(id=model_id, description="用户指定模型"))

        old_model = self.model
        self.model = model_id
        return True, f"模型已切换: {old_model} -> {model_id}"

    def set_params(self, **kwargs):
        """设置模型参数。"""
        if "temperature" in kwargs:
            self.temperature = max(0.0, min(2.0, kwargs["temperature"]))
        if "top_p" in kwargs:
            self.top_p = max(0.0, min(1.0, kwargs["top_p"]))
        if "max_output_tokens" in kwargs:
            self.max_output_tokens = max(1, kwargs["max_output_tokens"])
        if "timeout" in kwargs:
            self.timeout = max(1, kwargs["timeout"])

    # ── API 调用 ────────────────────────────────────────

    def chat(
        self,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]] = None,
        tool_choice: str = "auto",
        temperature: float = None,
        max_tokens: int = None,
        stream: bool = False,
    ) -> Dict[str, Any]:
        """
        调用 Chat Completions API。

        返回标准响应字典：
        {
            "success": bool,
            "content": str,
            "tool_calls": list,
            "usage": {"prompt_tokens": int, "completion_tokens": int, "total_tokens": int},
            "model": str,
            "latency_ms": float,
            "error": str (if failed),
        }
        """
        start_time = time.time()
        self.stats.total_calls += 1

        # 离线门：模型 API 纯在线，无本地替代；明确拒绝而不是重试到超时
        from .net_policy import network_disabled
        if network_disabled():
            err = user_message("llm_offline")
            self.stats.failed_calls += 1
            self._last_error = err
            self._last_error_code = "llm_offline"
            return {
                "success": False, "content": "", "tool_calls": [], "usage": {},
                "model": self.model, "latency_ms": 0.0,
                "error": err, "error_code": "llm_offline", "offline": True,
            }

        url = f"{self.base_url}/chat/completions"
        headers = self._request_headers()

        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature if temperature is not None else self.temperature,
            "top_p": self.top_p,
            "max_tokens": max_tokens if max_tokens is not None else self.max_output_tokens,
            "stream": stream,
        }

        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice
        # Qwen3 文本模型在 SiliconFlow 默认开启思考，会为短回复消耗数百
        # reasoning token；显式关闭以控制用量（2026-12-17 实测 283→0）。
        if "Qwen3" in str(self.model) and "VL" not in str(self.model):
            payload["enable_thinking"] = False

        # 重试循环
        last_error = None
        last_error_code = ""
        for attempt in range(self.max_retries + 1):
            try:
                resp = self._session.post(url, headers=headers, json=payload, timeout=self.timeout)
                resp.raise_for_status()
                data = resp.json()

                latency_ms = (time.time() - start_time) * 1000
                choice = data.get("choices", [{}])[0]
                message = choice.get("message", {})

                result = {
                    "success": True,
                    "content": message.get("content", "") or "",
                    "tool_calls": message.get("tool_calls", []),
                    "usage": data.get("usage", {}),
                    "model": data.get("model", self.model),
                    "latency_ms": round(latency_ms, 1),
                    "finish_reason": choice.get("finish_reason", ""),
                }

                # 更新统计
                self.stats.successful_calls += 1
                self.stats.total_prompt_tokens += result["usage"].get("prompt_tokens", 0)
                self.stats.total_completion_tokens += result["usage"].get("completion_tokens", 0)
                self.stats.total_latency_ms += latency_ms
                self.stats.last_call_time = time.time()
                self.stats.last_latency_ms = latency_ms

                return result

            except requests.exceptions.HTTPError as e:
                last_error_code, last_error = classify_llm_exception(e, self.timeout)
                if e.response is not None and e.response.status_code in (
                        429, 500, 502, 503, 504):
                    # 可重试错误
                    if attempt < self.max_retries:
                        time.sleep(1 * (attempt + 1))
                        continue
                else:
                    # 4xx 等不可重试错误：立即放弃，不烧剩余重试次数
                    # （否则一次 400 会白打 max_retries+1 个请求）
                    break
            except requests.exceptions.Timeout as e:
                last_error_code, last_error = classify_llm_exception(e, self.timeout)
                if attempt < self.max_retries:
                    time.sleep(1)
                    continue
            except requests.exceptions.ConnectionError as e:
                last_error_code, last_error = classify_llm_exception(e, self.timeout)
                if attempt < self.max_retries:
                    time.sleep(1)
                    continue
            except Exception as e:
                last_error_code, last_error = classify_llm_exception(e, self.timeout)
                break

        # 所有重试失败
        latency_ms = (time.time() - start_time) * 1000
        self.stats.failed_calls += 1
        if not last_error_code:
            last_error_code = "llm_unexpected"
            last_error = user_message(
                "llm_unexpected", exc_type="（无异常记录）",
                detail="重试耗尽但未记录具体异常")
        self._last_error = last_error
        self._last_error_code = last_error_code
        return {
            "success": False,
            "content": "",
            "tool_calls": [],
            "usage": {},
            "model": self.model,
            "latency_ms": round(latency_ms, 1),
            "error": last_error,
            "error_code": last_error_code,
        }

    # ── 工具调用辅助 ────────────────────────────────────

    def chat_stream(self, messages, tools=None, tool_choice="auto",
                    temperature=None, max_tokens=None):
        """
        流式调用 Chat Completions（SSE）。逐块 yield 文本增量，
        最后 yield 一个 {"done": True, ...完整结果...} 字典。

        用法：
            for ev in mgr.chat_stream(messages):
                if ev.get("done"):
                    result = ev
                else:
                    print(ev["delta"], end="", flush=True)
        """
        start_time = time.time()
        self.stats.total_calls += 1

        # 离线门：与 chat 同一口径，不发起任何请求
        from .net_policy import network_disabled
        if network_disabled():
            err = user_message("llm_offline")
            self.stats.failed_calls += 1
            self._last_error = err
            self._last_error_code = "llm_offline"
            yield {
                "done": True, "success": False, "content": "",
                "reasoning_content": "", "tool_calls": [], "usage": {},
                "model": self.model, "latency_ms": 0.0,
                "error": err, "error_code": "llm_offline", "offline": True,
            }
            return

        url = f"{self.base_url}/chat/completions"
        headers = self._request_headers()
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature if temperature is not None else self.temperature,
            "top_p": self.top_p,
            "max_tokens": max_tokens if max_tokens is not None else self.max_output_tokens,
            "stream": True,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = tool_choice
        if "Qwen3" in str(self.model) and "VL" not in str(self.model):
            payload["enable_thinking"] = False

        # Sprint 8：流式重试冗余。chat_stream 是 agent 主循环实际走的路径，
        # 此前零重试——单次瞬时 429/5xx/timeout/断连就整轮失败，而非流式 chat
        # 有 max_retries 退避重试。这里补齐，但**只在首字节前**失败时重试：
        # emitted 标记是否已向调用方 yield 过增量。一旦 emitted，绝不重试
        # （否则调用方/UI 会看到重复输出），按 interrupted+partial 诚实回报。
        # 可重试判据走 error_catalog.retryable（与 Sprint 1 同源、catalog 驱动）：
        # llm_rate_limited/llm_http_5xx/llm_timeout/llm_unreachable 可重试，
        # llm_http_4xx/llm_unexpected 立即放弃。无瞬时失败时行为逐字不变（零回归）。
        last_error = None
        last_error_code = ""
        full_content = ""
        full_reasoning = ""
        tool_calls_acc = {}
        usage = {}
        for attempt in range(self.max_retries + 1):
            # 每次尝试都重置累积器：重试是一次全新请求，绝不接续半截状态。
            full_content = ""
            full_reasoning = ""
            tool_calls_acc = {}
            usage = {}
            emitted = False
            try:
                resp = self._session.post(url, headers=headers, json=payload,
                                          timeout=self.timeout, stream=True)
                resp.raise_for_status()
                for raw in resp.iter_lines():
                    if not raw:
                        continue
                    line = raw.decode("utf-8") if isinstance(raw, bytes) else raw
                    if not line.startswith("data:"):
                        continue
                    chunk_str = line[5:].strip()
                    if chunk_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(chunk_str)
                    except json.JSONDecodeError:
                        continue
                    if chunk.get("usage"):
                        usage = chunk["usage"]
                    choice = (chunk.get("choices") or [{}])[0]
                    delta = choice.get("delta", {})
                    rc = delta.get("reasoning_content")
                    if rc:
                        full_reasoning += rc
                        emitted = True
                        yield {"delta": "", "reasoning_delta": rc}
                    piece = delta.get("content")
                    if piece:
                        full_content += piece
                        emitted = True
                        yield {"delta": piece}
                    # 累积流式 tool_calls
                    for tc in delta.get("tool_calls", []) or []:
                        idx = tc.get("index", 0)
                        slot = tool_calls_acc.setdefault(idx, {
                            "id": tc.get("id", ""), "type": "function",
                            "function": {"name": "", "arguments": ""}})
                        if tc.get("id"):
                            slot["id"] = tc["id"]
                        fn = tc.get("function", {})
                        if fn.get("name"):
                            slot["function"]["name"] += fn["name"]
                        if fn.get("arguments"):
                            slot["function"]["arguments"] += fn["arguments"]
                latency_ms = (time.time() - start_time) * 1000
                self.stats.successful_calls += 1
                self.stats.total_prompt_tokens += usage.get("prompt_tokens", 0)
                self.stats.total_completion_tokens += usage.get("completion_tokens", 0)
                self.stats.total_latency_ms += latency_ms
                yield {
                    "done": True, "success": True,
                    "content": full_content,
                    "reasoning_content": full_reasoning,
                    "tool_calls": [tool_calls_acc[k] for k in sorted(tool_calls_acc)],
                    "usage": usage, "model": self.model,
                    "latency_ms": round(latency_ms, 1),
                }
                return
            except Exception as e:
                code, err = classify_llm_exception(e, self.timeout)
                # 已 emit 过增量 → 绝不重试（避免重复输出）；非瞬时码（4xx/
                # 未预期）→ 不重试；仅「首字节前的瞬时失败」且还有额度 → 退避重试。
                if (not emitted and retryable(code)
                        and attempt < self.max_retries):
                    last_error = err
                    last_error_code = code
                    time.sleep(1 * (attempt + 1))
                    continue
                last_error = err
                last_error_code = code
                break

        # 所有尝试失败（或不可重试）：诚实回报，保留已收到的部分内容。
        latency_ms = (time.time() - start_time) * 1000
        self.stats.failed_calls += 1
        if not last_error_code:
            last_error_code = "llm_unexpected"
            last_error = user_message(
                "llm_unexpected", exc_type="（无异常记录）",
                detail="重试耗尽但未记录具体异常")
        self._last_error = last_error
        self._last_error_code = last_error_code
        yield {"done": True, "success": False, "content": full_content,
               "tool_calls": [], "usage": usage, "model": self.model,
               "latency_ms": round(latency_ms, 1), "error": last_error,
               "error_code": last_error_code,
               # P7.2：流中断不谎报成功，也不丢弃已收到的部分内容；
               # 半截 tool_calls 一律不返回（参数可能被截断，执行必错）。
               "interrupted": True, "partial": bool(full_content)}

    # ── 工具调用辅助 ────────────────────────────────────

    def extract_tool_calls(self, response: Dict[str, Any]) -> List[Dict[str, Any]]:
        """从 API 响应中提取工具调用。"""
        if not response.get("success"):
            return []
        return response.get("tool_calls", [])

    def parse_tool_call_args(self, tool_call: Dict[str, Any]) -> Dict[str, Any]:
        """解析工具调用的参数（处理 JSON 解析错误）。"""
        fn = tool_call.get("function", {})
        args_str = fn.get("arguments", "{}")
        try:
            return json.loads(args_str)
        except json.JSONDecodeError:
            # 尝试修复常见的 JSON 错误
            try:
                fixed = args_str.replace("'", '"').replace("True", "true").replace("False", "false")
                return json.loads(fixed)
            except Exception as exc:
                # 连「修一遍」也解析不了 → 原样回传（_parse_error 已标，调用方可判）
                logger.debug("model_manager 工具参数二次解析失败（原样回传）: %s", exc)
                return {"_raw": args_str, "_parse_error": True}

    # ── 弱模型文本工具调用兜底解析 ────────────────────────

    # 匹配 <tool_call>...</tool_call>、```json ... ```、裸 JSON 片段
    _TOOL_TAG_RE = __import__("re").compile(
        r"<\s*tool_call\s*>(.*?)<\s*/\s*tool_call\s*>", __import__("re").DOTALL)
    _JSON_FENCE_RE = __import__("re").compile(
        r"```(?:json)?\s*(.*?)```", __import__("re").DOTALL)

    @staticmethod
    def _coerce_tool_json(raw: str, valid_names: set) -> List[Dict[str, Any]]:
        """把一段 JSON 文本转成标准 tool_call 列表；只接受引用真实工具名的。"""
        try:
            data = json.loads(raw)
        except Exception as exc:
            # 容错：单引号/尾逗号/Python 布尔
            logger.debug("model_manager 弱模型 JSON 直解失败，试容错修复: %s", exc)
            try:
                fixed = raw.strip().replace("'", '"').replace("True", "true") \
                    .replace("False", "false").replace("None", "null")
                fixed = __import__("re").sub(r",\s*([}\]])", r"\1", fixed)
                data = json.loads(fixed)
            except Exception as exc2:
                # 修复也失败 → 返回空列表（等于「这段文本里没有可用工具调用」），必须留痕
                logger.debug("model_manager 弱模型 JSON 容错修复仍失败（按无调用处理）: %s",
                             exc2)
                return []

        candidates = data if isinstance(data, list) else [data]
        out = []
        for i, obj in enumerate(candidates):
            if not isinstance(obj, dict):
                continue
            # 工具名：多种常见键
            name = (obj.get("name") or obj.get("tool") or obj.get("tool_name")
                    or obj.get("action") or (obj.get("function") or {}).get("name"))
            if not name or name not in valid_names:
                continue
            # 参数：多种常见键
            args = (obj.get("arguments") if "arguments" in obj else
                    obj.get("args") if "args" in obj else
                    obj.get("parameters") if "parameters" in obj else
                    obj.get("input") if "input" in obj else
                    (obj.get("function") or {}).get("arguments", {}))
            if args is None:
                args = {}
            if isinstance(args, str):
                args_str = args
            else:
                args_str = json.dumps(args, ensure_ascii=False)
            out.append({
                "id": obj.get("id", f"call_text_{i}"),
                "type": "function",
                "function": {"name": name, "arguments": args_str},
            })
        return out

    def parse_tool_calls_from_text(self, content: str,
                                   valid_tool_names: set) -> List[Dict[str, Any]]:
        """
        从模型正文里兜底提取工具调用（弱模型不支持原生 function calling 时）。

        依次尝试：<tool_call> 标签 → ```json 代码块 → 花括号裸 JSON。
        只有引用了真实工具名的 JSON 才被采纳，避免把普通说明文字误判成调用。
        返回标准 OpenAI tool_call 结构列表。
        """
        if not content or not valid_tool_names:
            return []

        found: List[Dict[str, Any]] = []

        # 1) <tool_call>...</tool_call>
        for m in self._TOOL_TAG_RE.finditer(content):
            found += self._coerce_tool_json(m.group(1), valid_tool_names)

        # 2) ```json ... ``` 代码块
        if not found:
            for m in self._JSON_FENCE_RE.finditer(content):
                found += self._coerce_tool_json(m.group(1), valid_tool_names)

        # 3) 花括号裸 JSON（截取所有 {...} 平衡片段）
        if not found:
            for start, end in self._iter_json_objects(content):
                found += self._coerce_tool_json(content[start:end], valid_tool_names)

        # 去重（同名同参数只保留一次）
        uniq, seen = [], set()
        for tc in found:
            key = (tc["function"]["name"], tc["function"]["arguments"])
            if key not in seen:
                seen.add(key)
                uniq.append(tc)
        return uniq

    @staticmethod
    def _iter_json_objects(text: str):
        """枚举文本中花括号平衡的 JSON 对象区间（跳过字符串内括号）。"""
        opens = 0
        start = -1
        in_str = False
        esc = False
        for i, ch in enumerate(text):
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                if opens == 0:
                    start = i
                opens += 1
            elif ch == "}":
                opens -= 1
                if opens == 0 and start >= 0:
                    yield start, i + 1
                    start = -1


    # ── 状态查询 ────────────────────────────────────────

    def get_status(self) -> Dict[str, Any]:
        """获取模型管理器状态。"""
        return {
            "current_model": self.model,
            "base_url": self.base_url,
            "api_key_set": bool(self.api_key),
            "credential_state": "(已设置)" if self.api_key else "(未设置)",
            "temperature": self.temperature,
            "top_p": self.top_p,
            "max_output_tokens": self.max_output_tokens,
            "timeout": self.timeout,
            "available_models_count": len(self.available_models),
            "stats": self.stats.to_dict(),
            "last_error": self._last_error,
        }

    def get_status_text(self) -> str:
        """获取人类可读的状态文本。"""
        s = self.get_status()
        lines = [
            "=== MBDSDR 模型管理器 ===",
            f"当前模型: {s['current_model']}",
            f"API: {s['base_url']}",
            f"API Key: {s['credential_state']}",
            f"参数: temperature={s['temperature']}, top_p={s['top_p']}, max_tokens={s['max_output_tokens']}",
            f"可用模型: {s['available_models_count']} 个",
            f"调用统计: 成功 {s['stats']['successful_calls']}/{s['stats']['total_calls']}, "
            f"平均延迟 {s['stats']['avg_latency_ms']}ms",
        ]
        if s["last_error"]:
            lines.append(f"上次错误: {s['last_error']}")
        return "\n".join(lines)
