"""Startup eligibility and explicit diagnostics for OpenAI-compatible endpoints."""
from __future__ import annotations

import json
import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from ssl import CERT_REQUIRED, SSLContext
from urllib.parse import urlsplit

import httpx


@dataclass(frozen=True)
class EndpointCheck:
    reason: str
    http_status: int | None = None


@dataclass(frozen=True)
class ModelEndpointProbe:
    catalog: EndpointCheck
    listed: bool | None
    existence: str
    inference: EndpointCheck | None

    @property
    def eligible(self) -> bool:
        # A catalog hit without a chat probe preserves cold-model startup.
        return (self.listed is True if self.inference is None
                else self.inference.reason == "completion_validated")


def endpoint_origin(base_url: str) -> str:
    """Display scheme/host/port only. Paths may carry private routing tokens."""
    try:
        parts = urlsplit(base_url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return ""
        host = parts.hostname
        if not re.fullmatch(r"[A-Za-z0-9.:%_\-]+", host):
            return ""
        if ":" in host:
            host = f"[{host.split('%', 1)[0]}]"
        return f"{parts.scheme}://{host}" + (f":{parts.port}" if parts.port else "")
    except (ValueError, TypeError, AttributeError):
        return ""


def endpoint_event(phase, base_url, model_name, check, *, probe=None) -> str:
    model = (model_name if isinstance(model_name, str)
             and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/+\-]{0,159}", model_name)
             else None)
    event = {
        "phase": phase, "endpoint": endpoint_origin(base_url) or None,
        "model": model, "http_status": check.http_status, "reason": check.reason,
    }
    if probe is not None:
        event.update(listed=probe.listed, existence=probe.existence)
    return "[ModelEndpoint] " + json.dumps(event, ensure_ascii=True)


def log_model_probe(url, model, report):
    print(endpoint_event("catalog_probe", url, model, report.catalog, probe=report), flush=True)
    print(endpoint_event(
        "completion_probe", url, model, report.inference or EndpointCheck("not_run"),
    ), flush=True)


def http_failure(status: int, payload: object, model_name: str, *, chat: bool) -> str:
    """Use only allowlisted signals from a response; never return provider text."""
    error = payload.get("error", payload) if isinstance(payload, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    error_type = error.get("type") if isinstance(error, dict) else None
    message = error.get("message") if isinstance(error, dict) else error
    message = message[:512].strip() if isinstance(message, str) else ""

    if status in (401, 403):
        return "authentication_required" if status == 401 else "permission_denied"
    if status == 429:
        return "rate_limited"
    if status == 408:
        return "timeout"
    if chat and status in (400, 404, 422) and isinstance(model_name, str):
        name = re.escape(model_name)
        if ("model_not_found" in (code, error_type)
                or message.lower().rstrip(".") in ("unknown model", "model not found", "no such model")
                or re.fullmatch(rf"model\s+(?:['\"`]{name}['\"`]|{name})\s+(?:was\s+)?not found(?:[.,].*)?",
                                message, re.I)):
            return "model_not_found"
    if chat and status == 400 and code in ("context_length_exceeded", "context_window_exceeded"):
        return "context_length_exceeded"
    if status == 404:
        # A bare/proxy 404 does not establish that the model is missing.
        return "route_or_resource_not_found"
    if status in (409, 425, 503) and (
        code in ("model_loading", "model_warming_up", "model_not_ready")
        or re.fullmatch(
            r"(?:the )?model (?:is )?(?:still )?(?:loading|warming up|not ready)[.!]?",
            message, re.I,
        )
    ):
        return "model_loading"
    if 500 <= status < 600:
        return "service_error"
    if 300 <= status < 400:
        return "redirect"
    return "request_rejected"


def _request(client, method, url, model_name, *, headers, payload=None, timeout):
    # Bound decoded bytes. A gateway error page or response is never emitted.
    check = EndpointCheck("connection_error")
    body = bytearray()
    try:
        with client.stream(method, url, headers=headers, json=payload, timeout=timeout) as response:
            check = EndpointCheck("invalid_response", response.status_code)
            body_limit = 1_048_576 if method == "GET" else 65_536
            for chunk in response.iter_bytes(chunk_size=16_384):
                if len(body) + len(chunk) > body_limit:
                    break
                body.extend(chunk)
            else:
                try:
                    data = json.loads(body)
                except (ValueError, RecursionError):
                    data = None
                status = response.status_code
                if 200 <= status < 300:
                    return check, data
                return EndpointCheck(
                    http_failure(status, data, model_name, chat=method == "POST"), status,
                ), None
    except httpx.TimeoutException:
        return EndpointCheck("timeout", check.http_status), None
    except (httpx.InvalidURL, httpx.TransportError):
        return EndpointCheck("connection_error", check.http_status), None
    except httpx.DecodingError:
        pass
    if check.http_status is not None and not 200 <= check.http_status < 300:
        return EndpointCheck(
            http_failure(check.http_status, None, model_name, chat=method == "POST"),
            check.http_status,
        ), None
    return check, None


def _catalog(client, base, model, headers, timeout):
    check, data = _request(client, "GET", base + "/models", model, headers=headers, timeout=timeout)
    items = data.get("data") if isinstance(data, dict) and "error" not in data else data
    if not isinstance(items, list):
        return check, None
    listed = any(
        item == model if isinstance(item, str)
        else isinstance(item, dict) and model in (item.get("id"), item.get("name"), item.get("model"))
        for item in items
    )
    return EndpointCheck("catalog_readable", check.http_status), listed


def _probe_chat_completion(client, base, model, headers, timeout):
    payload = {"model": model, "messages": [{"role": "user", "content": "ping"}], "max_tokens": 1}
    check, data = _request(
        client, "POST", base + "/chat/completions", model,
        headers=headers, payload=payload, timeout=timeout,
    )
    if not isinstance(data, dict) or "error" in data:
        return check
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return check
    message = choices[0].get("message")
    if not isinstance(message, dict) or not (
        isinstance(message.get("content"), str)
        or (message.get("content") is None and (
            isinstance(message.get("reasoning_content"), str)
            or isinstance(message.get("reasoning"), str)
        ))
    ):
        return check
    return EndpointCheck("completion_validated", check.http_status)


def probe_model_endpoint(
    base_url: str, api_key: str | None, model_name: str, *,
    force_chat: bool = False, fallback_chat: bool = True,
    catalog_timeout: float = 2.0, chat_timeout: float = 3.0,
    ssl_context: SSLContext | None = None,
) -> ModelEndpointProbe:
    """Catalog hit is admission evidence, and leaves inference unverified by default."""
    if (not endpoint_origin(base_url) or not isinstance(model_name, str) or not model_name
            or (ssl_context is not None and (
                not ssl_context.check_hostname or ssl_context.verify_mode != CERT_REQUIRED
            ))):
        return ModelEndpointProbe(EndpointCheck("invalid_configuration"), None, "unknown", None)
    parts = urlsplit(base_url)
    if (parts.username is not None or parts.password is not None or "?" in base_url or "#" in base_url
            or (api_key and (not isinstance(api_key, str) or not re.fullmatch(r"[!-~]+", api_key)))):
        return ModelEndpointProbe(EndpointCheck("invalid_configuration"), None, "unknown", None)
    base = base_url.rstrip("/")
    # Match the actual inference transport on proxies and reject redirects.
    headers = {"Authorization": f"Bearer {api_key or 'EMPTY'}"}
    with httpx.Client(trust_env=False, follow_redirects=False,
                      verify=ssl_context if ssl_context is not None else True) as client:
        catalog, listed = _catalog(client, base, model_name, headers, catalog_timeout)
        inference = None
        # Catalog permissions can differ from inference permissions. Preserve
        # one fallback on route-level rejection, but do not probe through
        # rate limiting or a transport/server outage.
        if force_chat or (fallback_chat and listed is not True and catalog.reason in (
            "catalog_readable", "route_or_resource_not_found", "invalid_response",
            "request_rejected", "authentication_required", "permission_denied",
        )):
            inference = _probe_chat_completion(client, base, model_name, headers, chat_timeout)

    if inference is not None and inference.reason == "model_not_found":
        existence = "not_found"
    elif listed or (inference is not None and inference.reason == "completion_validated"):
        existence = "present"
    else:
        existence = "unknown"
    return ModelEndpointProbe(catalog, listed, existence, inference)


def _filter_one(config, verbose):
    model = config.get("model_name") or config.get("model")
    urls = config.get("base_url")
    if not model or not urls:
        return None
    urls = [urls] if isinstance(urls, str) else list(dict.fromkeys(urls))
    eligible_urls = []
    inference_verified = False
    for url in urls:
        report = probe_model_endpoint(url, config.get("api_key"), model)
        if verbose:
            log_model_probe(url, model, report)
        if report.eligible:
            eligible_urls.append(url)
            inference_verified |= report.inference is not None
    if not eligible_urls:
        return None
    return dict(config, base_url=eligible_urls, model_name=model,
                _probe_inference_verified=inference_verified)


def filter_available_models(model_setting: dict, max_workers: int = 8, verbose: bool = False) -> dict:
    """Keep eligible URLs per exact model alias without changing other model pools."""
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        futures = {key: executor.submit(_filter_one, config, verbose)
                   for key, config in model_setting.items()}
        models = {}
        for key, future in futures.items():
            try:
                config = future.result()
            except Exception:
                # A malformed model configuration or failed probe cannot
                # disable unrelated models or echo private configuration.
                if verbose:
                    print(endpoint_event("startup_probe", "", None,
                                         EndpointCheck("probe_failed")), flush=True)
                continue
            if config is not None:
                models[key] = config
    return models


def model_admission_label(config: dict) -> str:
    if config.get("_probe_inference_verified") is True:
        return "至少一端點已通過合成推論探測"
    if config.get("_probe_inference_verified") is False:
        return "清單已列出，推論未驗證"
    return "推論未驗證"
