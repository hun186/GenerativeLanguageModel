# -*- coding: utf-8 -*-
"""
llm_caller.py
集中管理 LLM 呼叫（含 Qwen/Qwen3 的 /no_think 判斷），
並提供函式式 API（CallLLMAPI）與物件式封裝（LLMCaller）。

依賴：
- openai>=1.x
- httpx
- czjLLM.prompt_pipeline.prompt_generator.should_disable_think
- czjLLM.prompt_pipeline.prompt_generator.append_no_think_if_applicable
- utils.utilities.tlog（若缺則 fallback 到 print）
"""

from __future__ import annotations

import time
from contextvars import ContextVar
from typing import Any, Dict, Optional, Tuple

import httpx
import inspect

from openai import OpenAI
from openai import (
    APIConnectionError, APITimeoutError, RateLimitError, APIError,
    APIStatusError, APIResponseValidationError,
)
from czjLLM.model_configs.model_probe_utils import EndpointCheck, endpoint_event, http_failure

_inference_http_status = ContextVar("inference_http_status", default=None)


def _observe_inference_http(response):
    _inference_http_status.set(response.status_code)


def inference_failure(error: BaseException, model_name: str) -> EndpointCheck | None:
    """Get a safe failure reason at the inference boundary or from its wrapper."""
    if isinstance(error, RuntimeError) and isinstance(error.__cause__, APIConnectionError):
        error = error.__cause__
    if isinstance(error, APITimeoutError):
        return EndpointCheck("timeout")
    if isinstance(error, APIConnectionError):
        return EndpointCheck("connection_error")
    if isinstance(error, APIStatusError):
        return EndpointCheck(
            http_failure(error.status_code, error.body, model_name, chat=True), error.status_code,
        )
    if isinstance(error, APIResponseValidationError):
        return EndpointCheck("invalid_response", error.status_code)
    if isinstance(error, APIError):
        return EndpointCheck("invalid_response")
    return None

try:
    # 專案既有的輕量日誌工具
    from utils.utilities import tlog  # type: ignore
except Exception:
    def tlog(msg: str) -> None:  # 極簡 fallback
        print(msg)


def inference_error_text(error: BaseException, model_name: str) -> str:
    failure = inference_failure(error, model_name)
    if failure is None:
        return str(error)
    return f"LLM_INFERENCE {failure.reason.replace('_', ' ')} (HTTP {failure.http_status or 'unknown'})"


def classify_llm_call_exception(error: BaseException) -> str:
    """Classify only typed SDK evidence, never error messages or endpoints.

    The legacy CallLLMAPI timeout/connection wrappers retain the original
    SDK exception in __cause__. An arbitrary RuntimeError or plain OSError
    is intentionally unclassified, not labeled as remote provider failure.
    """
    source = error
    if isinstance(error, RuntimeError) and isinstance(
        error.__cause__, (APITimeoutError, APIConnectionError)
    ):
        source = error.__cause__
    if isinstance(source, APITimeoutError):
        return "WORKER_LLM_TIMEOUT_EXCEPTION"
    if isinstance(source, APIConnectionError):
        return "WORKER_LLM_CONNECTION_EXCEPTION"
    if isinstance(source, RateLimitError):
        return "WORKER_LLM_RATE_LIMIT_EXCEPTION"
    if isinstance(source, APIResponseValidationError):
        return "WORKER_LLM_RESPONSE_VALIDATION_EXCEPTION"
    if isinstance(source, APIStatusError):
        status = source.status_code
        if isinstance(status, int) and 500 <= status <= 599:
            return "WORKER_LLM_HTTP_SERVER_EXCEPTION"
        if isinstance(status, int) and 400 <= status <= 499:
            return "WORKER_LLM_HTTP_CLIENT_EXCEPTION"
    return "WORKER_LLM_CALL_EXCEPTION"


# ===== Qwen /no_think 能力整合 =====
# 經由 prompt_generator 暴露的統一介面，不再硬寫 "qwen"
from czjLLM.prompt_pipeline.prompt_generator import finalize_llm_user_content
from czjLLM.utilities.json_rule_policy import rebind_source_span_after_no_think
from czjLLM.utilities.llm_call_audit import resolve_context_limit
from czjLLM.prompt_pipeline.request_policy import request_policy, stream_response_enabled
from czjLLM.prompt_pipeline.stream_completion import collect_text_completion
from czjLLM.prompt_pipeline.stream_activity import StreamActivity, format_stream_activity


# ===== httpx 客戶端工廠 =====
def _create_http_client() -> httpx.Client:
    """
    建立共用 httpx.Client（多版相容）：
    - 控制連線上限
    - 合理 timeout
    - 關閉系統 Proxy 與環境變數干擾（避免 192.168.* 被誤導）
    - httpx 0.27 有 proxies=；0.28+ 移除，改用 mounts=
    """
    limits = httpx.Limits(
        max_connections=64,
        max_keepalive_connections=32,
    )

    # 部分舊版 httpx.Timeout 沒有 pool 參數，做個備援
    try:
        timeout = httpx.Timeout(connect=10.0, read=240.0, write=240.0, pool=120.0)
    except TypeError:
        timeout = httpx.Timeout(connect=10.0, read=240.0, write=240.0)

    client_kwargs = dict(
        timeout=timeout,
        limits=limits,
        trust_env=False,  # 不讀取 HTTP(S)_PROXY / NO_PROXY 等環境變數
        event_hooks={"response": [_observe_inference_http]},
    )

    # 0.27 及更早：支援 proxies 參數 → 明確給空 dict 代表不使用代理
    # 0.28+：已移除 proxies → 不要帶這個鍵
    try:
        params = inspect.signature(httpx.Client.__init__).parameters
        if "proxies" in params:
            client_kwargs["proxies"] = {}  # 或 None；給 {} 更明確
    except Exception:
        # 安全失敗：若檢查失敗，保持不帶 proxies（相容 0.28+）
        pass

    return httpx.Client(**client_kwargs)


# ===== DeepSeek 成本估算（TWD） =====
def _estimate_cost_twd(response: Any, model: str) -> float:
    """
    以你現有邏輯估算新臺幣成本（DeepSeek）
    - 單位價格（TWD/token）：
        prompt:      4 * 33 / 1e6
        completion: 12 * 33 / 1e6
        prompt cache hit: 上述 prompt 單價 / 8
    """
    model_lower = (model or "").lower()
    if model_lower not in {"deepseek-chat", "deepseek-coder"}:
        return 0.0

    # 安全地取 usage 欄位
    usage = getattr(response, "usage", None)
    if usage is None:
        return 0.0

    prompt_tks = getattr(usage, "prompt_tokens", 0) or 0
    completion_tks = getattr(usage, "completion_tokens", 0) or 0
    prompt_cache_hit_tks = getattr(usage, "prompt_cache_hit_tokens", 0) or 0
    prompt_cache_miss_tks = getattr(usage, "prompt_cache_miss_tokens", 0) or 0

    unit_price_prompt = 4 * 33 / 10**6
    unit_price_completion = 12 * 33 / 10**6
    unit_price_prompt_cache_hit = unit_price_prompt / 8.0

    cost = (
        prompt_cache_hit_tks * unit_price_prompt_cache_hit
        + prompt_cache_miss_tks * unit_price_prompt
        + completion_tks * unit_price_completion
    )
    return float(cost)


def _calc_token_stats(response: Any) -> Tuple[int, int, int]:
    """
    回傳 (prompt_tokens, completion_tokens, total_tokens)，缺省給 0。
    """
    usage = getattr(response, "usage", None)
    if not usage:
        return 0, 0, 0
    p = getattr(usage, "prompt_tokens", 0) or 0
    c = getattr(usage, "completion_tokens", 0) or 0
    total = p + c
    return int(p), int(c), int(total)


# ===== 對外函式：CallLLMAPI =====
def CallLLMAPI(
    content: str,
    model_spec: Optional[Dict[str, Any]] = None,
    api_key: str = "",
    base_url: str = "https://api.deepseek.com",
    model: str = "deepseek-chat",
    max_tokens: int = 8192,
    temperature: float = 1.0,
    NoThinkProcess: bool = True,  # 是否啟用 /no_think 自動附加
    http_client: Optional[httpx.Client] = None,
    stream_activity_sink=None,
    source_span_receipt=None,
    source_receipt_out: Optional[dict] = None,
    repair_call_observation_out: Optional[dict] = None,
    request_observation_out: Optional[dict] = None,
) -> Tuple[Any, float]:
    """
    呼叫 OpenAI 相容端點的簡化函式。

    參數優先序：model_spec > 顯式參數（api_key/base_url/model）
      - model_spec 可帶：
        - "api_key": str
        - "base_url": str
        - "model_name": str
        - "no_think_suffix": Optional[str]  # 覆寫 /no_think（None=強制不加、"/no_think"=強制加）

    回傳： (response, cost_twd)
    - response：openai.ChatCompletion 物件
    - cost_twd：估算新臺幣成本（僅 DeepSeek chat/coder 會計價，其他為 0）
    """
    # The optional per-call sink contains only a receipt, never raw content.
    # Clear stale receipts even if the request subsequently fails.
    receipt_sink = source_receipt_out if type(source_receipt_out) is dict else None
    if receipt_sink is not None:
        receipt_sink.clear()
    repair_sink = repair_call_observation_out if type(repair_call_observation_out) is dict else None
    if repair_sink is not None:
        repair_sink.clear()
    original_content = content if receipt_sink is not None or repair_sink is not None else None
    model_spec = model_spec or {}
    read_timeout, max_retries, effort = request_policy(model_spec)
    stream_enabled = stream_response_enabled(model_spec)

    # 以 model_spec 覆蓋顯式參數
    model = model_spec.get("model_name", model) or model
    base_url = model_spec.get("base_url", base_url) or base_url
    api_key = model_spec.get("api_key", api_key) or api_key

    # Finalize exactly the user content that will be dispatched. Audit
    # prompt-component counting calls the same boundary to avoid drift.
    content = finalize_llm_user_content(
        content,
        model_spec=model_spec,
        model_name=model,
        no_think_process=NoThinkProcess,
    )

    dispatched_receipt = None
    if receipt_sink is not None and source_span_receipt is not None:
        try:
            dispatched_receipt = rebind_source_span_after_no_think(
                original_content, source_span_receipt, content,
            )
        except Exception:
            # Provenance is optional and never changes provider request behavior.
            pass

    # 建立（或重用）http_client 與 OpenAI 客戶端
    http_client = http_client or _create_http_client()
    client = OpenAI(
        api_key=api_key or "EMPTY",
        base_url=(base_url or "").rstrip("/"),
        http_client=http_client,
        **({"max_retries": max_retries} if max_retries is not None else {}),
    )
    request_options = {}
    if read_timeout is not None:
        original = http_client.timeout
        request_options["timeout"] = httpx.Timeout(
            connect=original.connect, read=read_timeout,
            write=original.write, pool=original.pool,
        )
    if effort is not None:
        # Use extra_body so named efforts also work with older OpenAI SDKs.
        # The configured provider must support reasoning_effort.
        request_options["extra_body"] = {"reasoning_effort": effort}

    if stream_enabled:
        request_options.update(stream=True, stream_options={"include_usage": True})
    start_ts = time.time()
    started_at = time.monotonic() if stream_enabled else None
    def observe_stream(event):
        if stream_activity_sink is not None:
            try:
                stream_activity_sink(dict(event))
            except Exception:
                pass
        tlog(format_stream_activity(event))

    activity = (StreamActivity(observe_stream, started_at=started_at)
                if stream_enabled else None)
    assembled = False

    messages = [
        {"role": "system", "content": "You are a helpful assistant"},
        {"role": "user", "content": content},
    ]
    observation = request_observation_out if type(request_observation_out) is dict else None
    if observation is not None:
        # Explicit caller-owned evidence. Never attach credentials, endpoint,
        # SDK request objects or private connection configuration.
        observation.clear()
        observation.update(messages=messages, max_output_tokens=max_tokens,
                           temperature=temperature, reasoning_effort=effort,
                           stream=stream_enabled, sdk_retries=max_retries,
                           read_timeout_seconds=request_options.get("timeout", http_client.timeout).read)
    observed_start = time.monotonic() if observation is not None else None
    status_context = _inference_http_status.set(None)
    try:
        response = client.chat.completions.create(
            model=model,
            messages=messages,
            max_tokens=max_tokens,
            temperature=temperature,
            **request_options,
        )
        if stream_enabled:
            # The SDK wraps transport errors while opening the request, but
            # reading the SSE body can raise raw httpx transport exceptions.
            # Preserve the existing typed uncertainty contract for both paths.
            stream_request = response.response.request
            try:
                response = collect_text_completion(response, started_at=started_at, activity=activity)
                assembled = True
            except httpx.TimeoutException as exc:
                raise APITimeoutError(request=stream_request) from exc
            except httpx.TransportError as exc:
                raise APIConnectionError(request=stream_request) from exc
    except (APITimeoutError, APIConnectionError) as e:
        failure = inference_failure(e, model)
        tlog(endpoint_event("inference", base_url, model, failure))
        raise RuntimeError("LLM_CALL_TIMEOUT_OR_CONN") from e
    except APIError as e:
        tlog(endpoint_event("inference", base_url, model, inference_failure(e, model)))
        raise
    finally:
        if observation is not None:
            observation["request_seconds"] = time.monotonic() - observed_start
        http_status = _inference_http_status.get()
        _inference_http_status.reset(status_context)
        if activity is not None:
            activity.close(completed=assembled)

    elapsed = max(time.time() - start_ts, 0.0)
    p_tks, c_tks, total_tks = _calc_token_stats(response)
    tps = (total_tks / elapsed) if elapsed > 0 else float(total_tks)

    try:
        setattr(response, "_czjllm_elapsed_seconds", elapsed)
        setattr(response, "_czjllm_processing_tps", tps)
    except Exception:
        pass

    if stream_enabled:
        def observed(value):
            return "unknown" if value is None else f"{value:.2f}s"
        tlog("[LLM stream completion] "
             f"first_text={observed(response._czjllm_ttft_seconds)} | "
             f"first_thinking={observed(response._czjllm_first_thinking_seconds)} | "
             f"first_content={observed(response._czjllm_first_content_seconds)} | "
             f"chunks={response._czjllm_stream_chunks}")
    cost_twd = _estimate_cost_twd(response, model=model)
    context_limit, context_source = resolve_context_limit(model_spec, response=response)
    if context_limit > 0:
        context_pct = (float(total_tks) / float(context_limit)) * 100.0
        token_line = (
            f"Tokens(API) In/Out: {p_tks}/{c_tks}  |  Total: {total_tks}"
            f"  |  Context: {context_pct:.2f}% ({total_tks}/{context_limit}, {context_source})"
        )
    else:
        token_line = (
            f"Tokens(API) In/Out: {p_tks}/{c_tks}  |  Total: {total_tks}"
            "  |  Context: unknown"
        )

    # 簡潔日誌
    tlog(
        "\n".join(
            [
                "~" * 50,
                endpoint_event("inference", base_url, model, EndpointCheck("sdk_returned", http_status)),
                token_line,
                f"耗時：{elapsed:.2f}s  |  處理速率：{tps:.2f} tok/s",
                f"新臺幣成本（估）：{cost_twd:.3f} 元",
            ]
        )
    )

    if receipt_sink is not None and dispatched_receipt is not None:
        receipt_sink["receipt"] = dispatched_receipt
    if repair_sink is not None:
        from .repair_worker_evidence import observe_returned_repair_call
        observation = observe_returned_repair_call(original_content, content, response)
        if observation is not None:
            repair_sink["observation"] = observation
    return response, cost_twd


# ===== 物件式封裝：LLMCaller =====
class LLMCaller:
    """
    輕量級包裝器，重用 httpx.Client 與模型設定。
    使用方式：
        caller = LLMCaller(model_spec={"api_key": "...", "base_url": "...", "model_name": "qwen3-..."})
        resp, cost = caller.call("你的提示詞")
    """

    def __init__(
        self,
        model_spec: Optional[Dict[str, Any]] = None,
        *,
        max_tokens: int = 8192,
        temperature: float = 1.0,
        no_think: bool = True,
        http_client: Optional[httpx.Client] = None,
    ) -> None:
        self.model_spec = dict(model_spec or {})
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.no_think = no_think
        self.http_client = http_client or _create_http_client()

        # 預先建 client（若 api_key/base_url 隨時會變，可改為延遲建立）
        api_key = self.model_spec.get("api_key", "") or "EMPTY"
        base_url = (self.model_spec.get("base_url", "") or "").rstrip("/")
        self.client = OpenAI(api_key=api_key, base_url=base_url, http_client=self.http_client)

    def call(self, content: str) -> Tuple[Any, float]:
        """
        執行一次 LLM 呼叫；回傳 (response, cost_twd)。
        內部沿用 CallLLMAPI 的邏輯以保持一致。
        """
        # 為了最大相容、少重複，直接轉呼 CallLLMAPI，但重用既有 http_client
        # （此舉也確保 /no_think、成本估算、日誌等行為完全一致）
        # 註：若你偏好完全使用 self.client，可在此改為 self.client.chat.completions.create 的流程。
        return CallLLMAPI(
            content=content,
            model_spec=self.model_spec,
            api_key=self.model_spec.get("api_key", ""),
            base_url=self.model_spec.get("base_url", ""),
            model=self.model_spec.get("model_name", ""),
            max_tokens=self.max_tokens,
            temperature=self.temperature,
            NoThinkProcess=self.no_think,
            http_client=self.http_client,
        )
